# Camera and push sources

Open-Span-03 watches four kinds of live source. Each becomes a `FrameSource` that delivers
JPEG frames at 5 fps, at most 448 px on the long side by default (`OPENSPAN03_FRAME_MAX_SIDE`; each stream can choose its own, [models.md](models.md#picture-size-per-camera)), never enlarged, with wall-clock media time.

| Kind | URL | Adapter |
|---|---|---|
| `rtsp` | `rtsp://`, `rtsps://` | `adapters/sources/network.py` (`NetworkSource`) |
| `http` | `http://`, `https://`: HLS, MJPEG over HTTP, other streams ffmpeg reads, or a page link (YouTube Live, a webcam page) looked up by the optional resolver ([Page links](#page-links)) | `NetworkSource` + `services/links.py` |
| `push` | none: the browser sends JPEG frames over a WebSocket | `adapters/sources/push.py` (`PushSource`, `PushHub`) |
| `file`, `demo` | a stored file | `adapters/sources/ffmpeg.py` |

`services/source_factory.py` maps a stream's kind to its source.
`stream_manager.default_source_factory` hands every kind except files to it.

## Camera source

ffmpeg runs as a child process without a shell and writes MJPEG to a pipe.

- **Transport and timeouts.** RTSP goes over TCP (`rtsp_transport=tcp`). Socket reads
  and connects time out after `io_timeout_s` (10 s). No first frame within
  `connect_timeout_s` (20 s) counts as a failed attempt.
- **Sampling.** The `fps` filter takes 5 frames per second.
  - RTSP keeps the camera's timestamps.
  - MJPEG over HTTP has no timestamps, so each packet is stamped when it arrives
    (`use_wallclock_as_timestamps`). Without that, ffmpeg would assume 25 fps.
  - HLS downloads a whole segment and decodes it at once. The `realtime` filter releases
    those frames at the pace of their timestamps. Playback starts at the newest segment
    (`live_start_index=-1`). A link is HLS when its path ends in `.m3u8` or `.m3u`, or when
    the server says so: the source asks it first (content type, then the first bytes,
    `#EXTM3U`; [Links and HLS detection](#links-and-hls-detection)). Delay behind real time:
    between one and two segment lengths.
- **Latest wins.** A reader task empties ffmpeg's pipe all the time and keeps only the
  newest frame. A frame the consumer has not taken is replaced, and `dropped` counts
  it. Frames closer together than half a sampling period are dropped too (a burst
  after a network hiccup). The source never queues, so it never falls behind real time.
- **Media time** is milliseconds since the run started, measured on the monotonic
  clock. The factory gives every source of a run the same `Timebase`, so time keeps
  running through reconnects and an outage shows as a gap.
- **Supervisor.** `frames()` reconnects by itself until `close()`. Each failed attempt
  waits with jittered exponential backoff: 1 s doubling to 30 s. After a wrong
  password it waits 60 s doubling to 10 minutes, so a bad password does not hammer the
  camera. The wait counter resets after a frame arrives.
- **Stall watchdog.** No frame for `stall_s` (10 s) after the first one kills ffmpeg
  and starts again. The source does its own watchdog, so the stream runtime skips its
  watchdog for camera and push sources (`supervises_stalls`).

### States and reasons

The source publishes a `SourceStatus` (`ports/sources.py`). The runtime shows a degraded
source as the stream state `degraded` with the reason `source <reason>: <detail>`, and
returns to `running` with the next frame. The same cause as data (stream status and monitor
health): `reason_code` / `health.reason` is `<reason>`, `detail` a fixed sentence for it,
`raw` the scrubbed, trimmed ffmpeg text (at most 500 characters, URL passwords and secret
values masked), and `notes` the endpoint facts that are not the cause.

| State | Reason | Meaning |
|---|---|---|
| `connecting` | `connecting` | first attempt, no frame yet |
| `running` | | frames are arriving |
| `degraded` | `auth_failed` | 401/403 from the camera; long backoff |
| `degraded` | `unreachable` | refused, timed out, no route, name not found, 404, 5xx, no first frame |
| `degraded` | `stalled` | frames stopped, or the connection broke after frames arrived |
| `degraded` | `bad_stream` | ffmpeg cannot read the data (no video stream, invalid data) |
| `degraded` | `ended` | the stream ended normally; reconnecting |
| `failed` | `blocked` | the URL policy refuses the address (raises `SourceError`) |
| `failed` | `ffmpeg_missing` | ffmpeg cannot be run (raises `SourceError`) |
| `degraded` | `link_expired` | a looked-up video address was refused or went away (403, 404, 410, a stall): the page is looked up again before ffmpeg reconnects |
| `degraded` | `resolver_missing`, `resolver_failed`, `resolver_timeout`, `resolver_busy`, `resolver_rate_limited`, `unsupported_link`, `site_not_allowed`, `no_live_format` | the page could not be looked up ([Page links](#page-links) lists each) |
| `degraded` | `feed_ended`, `feed_scheduled`, `feed_not_live`, `feed_private`, `feed_removed`, `feed_geo_blocked`, `feed_login_required` | the page is not a live feed now; asked again after 30 s, doubling to 5 minutes |
| `closed` | | `close()` was called |

A finite HTTP input (an HLS VOD playlist, a file served over HTTP) loses its very last
frame: the `movie` filter ends at the last frame's timestamp and the `fps` filter does
not emit it. Cameras never end, so this does not matter for them.

The reason comes from ffmpeg's error output. Its wording can change between ffmpeg
versions; anything unrecognised counts as `unreachable` or `stalled`.

### URL policy

`adapters/sources/url_policy.py`. The app builds one policy for camera URLs and one for
webhook targets at start, from its settings (`app.state.stream_policy`,
`app.state.webhook_policy`). The stream routes check saved URLs with it and the sources
check every connection with the same object, so the two cannot disagree.

- **Schemes.** Streams: `rtsp`, `rtsps`, `http`, `https`. Webhooks: `http`, `https`.
  ffmpeg protocol prefixes (`file:`, `concat:`, `subfile,`, `async:`, `cache:`,
  `data:`, `pipe:`, `hls+http:`, ...) fail this list, as do whitespace, control
  characters, backslashes and URLs over 2048 characters.
- **ffmpeg protocol whitelist.** RTSP may open only `tcp,tls`. HTTP may open only
  `http,https,tcp,tls,crypto` (and `httpproxy`, which ffmpeg needs to tunnel HTTPS through
  the egress proxy below). A playlist entry or a redirect cannot reach `file:` or any
  other protocol.
- **Egress proxy.** ffmpeg's HTTP(S) connections (the camera address, every redirect
  target, every HLS playlist, segment and key) go through a proxy the API runs on
  `127.0.0.1` (`adapters/sources/egress.py`, ffmpeg's `http_proxy` option). For each
  connection it resolves the name once, applies the URL policy to every address, and
  connects to an address it just checked, so a redirect or a playlist entry to a refused
  address, and a name that answers differently the second time, no longer reach ffmpeg.
  HTTPS stays an end-to-end TLS session between ffmpeg and the camera (the proxy only
  tunnels it). Addresses a page lookup returned use a second proxy that also refuses the
  private LAN ranges. A destination the policy refuses gets `451` from the proxy (a
  connection that failed gets `502`); a camera whose attempt ended that way shows the reason
  `blocked` with the refused host (no path or query), not `unreachable`, and the log names host
  and reason. ffmpeg prints the same generic text for any 4xx other than 400, 401, 403 and
  404, so the source reads the proxy's refusal log for the time the attempt ran: if another
  camera is refused during the same few seconds and this one fails with that generic text,
  it can be shown as `blocked` too. Counts are in `GET /system/status` (`egress`). RTSP does not go through it (ffmpeg has no
  proxy option for it). What this leaves open is in docs/threat-model.md.
- **Address block.**

| Address | Cameras | Webhooks |
|---|---|---|
| link-local (169.254.0.0/16, fe80::/10: the cloud metadata services), the metadata addresses of Alibaba Cloud, Azure (168.63.129.16) and AWS over IPv6 (fd00:ec2::254), the names `metadata`, `metadata.google.internal`, `metadata.azure.internal` | refused | refused |
| unspecified (0.0.0.0/8, ::), multicast, reserved (240.0.0.0/4) | refused | refused |
| loopback (127.0.0.0/8, ::1, `localhost`) | refused unless `OPENSPAN03_ALLOW_LOOPBACK_SOURCES=true` | refused unless `OPENSPAN03_ALLOW_LOOPBACK_WEBHOOKS=true` |
| private LAN (RFC 1918, fc00::/7), public | allowed | allowed |

  Under compose the private range includes the app's own compose network, so the other
  containers (`db:5432`, the web container) and the API on its compose-network address are
  reachable too (docs/threat-model.md).

  IPv4-mapped IPv6 addresses are unwrapped first.
- **When.**
  - Saved (POST/PATCH `/streams`, `/webhooks`): syntax, scheme, and the block applied
    to a host written as an address in any spelling libc and browsers accept (one
    number `2852039166`, hex `0xa9fea9fe`, octal, short `127.1`, trailing dot, mapped
    IPv6), `localhost`, the metadata names. Names are not resolved then.
  - Connected (every ffmpeg start, every webhook request): the name is resolved and
    every address it resolves to must pass. A refused camera fails for good
    (`failed`/`blocked`, no retry); a name that does not resolve is retried. The lookup is
    bounded: it runs in a small dedicated thread pool (4 threads) and gives up after
    `OPENSPAN03_DNS_TIMEOUT_S` (default 5 s). A lookup that times out is **not** allowed through
    (the policy has not seen the addresses): the camera shows `degraded` with the reason
    `dns_timeout` and tries again with the normal reconnect backoff (1 s doubling to 30 s).
    Test: `tests/unit/test_dns_timeout.py` (a fake resolver that answers after 30 s).
    Test: `test_a_camera_name_resolving_to_a_blocked_address_is_refused_at_connect` (a
    resolver stub answers 169.254.169.254 for a name that passed the save check).

`OPENSPAN03_ALLOW_LOOPBACK_SOURCES` is for a camera relay on the same host (a restreamer
such as MediaMTX or go2rtc re-serving cameras on `rtsp://127.0.0.1:8554/...`, a common
home setup). With it on, anyone who may add a stream can make ffmpeg connect to any
port of the app host, so leave it off unless you run such a relay
(docs/threat-model.md).

**DNS rebinding.** For ffmpeg's HTTP(S) connections the egress proxy resolves the name once
and connects to the address it checked (the TLS name and the `Host` header stay the
camera's, because ffmpeg still sends them). The remaining lookups that happen twice are
RTSP (ffmpeg resolves the name itself), the link sniff and webhook delivery (the policy
checks the name, then the HTTP client resolves it again) and yt-dlp's own requests. A
hostile DNS server can answer the second lookup with a blocked address there. Literal IP
addresses are not affected.

TLS: `rtsps://` and `https://` cameras are not certificate-checked by default
(`tls_verify=False`), because most cameras use self-signed certificates.
`NetworkOptions(tls_verify=True, ca_file=...)` turns checking on.

### Credentials

Stream URLs are stored encrypted (`adapters/persistence/crypto.py`). The decrypted URL
goes to ffmpeg and nowhere else.

| Where | Hidden? | How |
|---|---|---|
| ffmpeg's command line (`ps`, `/proc/<pid>/cmdline`, the host's process list) | yes | the input is a `movie` filter in a filter graph that ffmpeg reads from an inherited pipe (`-/filter_complex /dev/fd/N`). The command line shows `/dev/fd/N`, not the URL or the host |
| Log lines | yes | sources log `display_url()` (scheme, host, port, path; no user, password, query or fragment); ffmpeg's stderr is scrubbed of the URL's password and query, then `redact()` masks any `user:password@` |
| Error messages, `SourceStatus.detail`, `SourceError` | yes | built from `display_url()` and scrubbed stderr |
| `Stream` repr | yes | `uri` has `repr=False` |
| The pipe while ffmpeg starts | no | the URL is in the pipe buffer until ffmpeg reads it; only that process and root can read it |
| ffmpeg's memory, `/proc/<pid>/environ`, `/proc/<pid>/fd` | no | readable by the same user and root, as for any process |
| Network | no | `rtsp://` and `http://` send credentials in the clear (Digest for RTSP if the camera asks for it). Use `rtsps://` or `https://` where the camera supports it |
| The database | encrypted | Fernet, key in the key file (keep it with the backups) |

Tests: `tests/unit/test_network_source.py` (fake ffmpeg: what reaches argv, logs,
statuses and errors) and `tests/integration/test_camera_sources.py` (real ffmpeg
against MediaMTX with a password containing `;` and `=`: `/proc/*/cmdline` of every
process, the JSON log output, and the auth failure detail).

`hide_url=False` puts the URL back on the command line (`-i URL`), for debugging only.

## Links and HLS detection

`services/links.py` (`LinkService`) turns what a person pasted into what ffmpeg opens.
It runs before every connection attempt of an `http(s)` stream and keeps the answer for
the run (`LinkSession`; one per stream run).

| Pasted link | What happens |
|---|---|
| `rtsp://`, `rtsps://` | opened as it is (no lookup, no sniff) |
| a path ending `.m3u8`, `.m3u`, `.mjpg`, `.mjpeg` (or naming `mjpeg`, `mjpg`, `videostream`) | `direct`: opened as it is; HLS is paced |
| any other `http(s)` link | asked first (below): HLS or MJPEG feed -> `direct`; a web page -> looked up by the resolver -> `resolved` |

**Sniffing.** One `GET`, at most 64 KiB read, then the connection is closed (nothing is
downloaded). The URL policy checks the link and every redirect target before each request
(five redirects at most, followed by hand, so ffmpeg is handed the address that was
checked). Content type `application/vnd.apple.mpegurl`, `application/x-mpegurl` and
friends, or a body starting `#EXTM3U`, is HLS; `multipart/x-mixed-replace` is MJPEG;
`text/html` is a page; everything else is left to ffmpeg. For HLS, the hosts of the
playlist's absolute entries (segments, keys) go through the policy too. A server that
cannot be reached is left to ffmpeg, whose error is then classified as for any camera.
A 404 is `unreachable` at once; a 401 or 403 is left to ffmpeg (`auth_failed`).

For a link recognised as HLS, ffmpeg is told what it is: `-f hls` and
`extension_picky=0`. Without that its own probe refuses a playlist at `/live` or one
served as `text/plain` ("Not detecting m3u8/hls with non standard extension and non
standard mime type"). The protocols ffmpeg may open are unchanged (`http`, `https`, `tcp`,
`tls`, `crypto`).

Measured on a real 1080p H.264 clip cut into live HLS (1 s segments) and served at
`/live` with an HLS content type (`tests/integration/test_link_sources.py`, 10 s windows):

| How the source knew it was HLS | Frames | Rate | Dropped |
|---|---|---|---|
| by content (sniffed) | 50 | 4.94 fps | 1 |
| by the path only (the old rule: a path without `.m3u8` was read like MJPEG) | 12 | 1.19 fps | 35 |

### Delay behind real time

The source starts at the newest complete segment and the `realtime` filter releases its
frames at the pace of their timestamps. So the delay is the age of that segment plus the
time its frames wait: **between one and two segment lengths** (for 2 s segments 2 to 4 s,
for 6 s segments 6 to 12 s), plus about a second to download and decode. Latest wins is
unchanged: frames the consumer does not take are replaced, never queued, so the delay does
not grow. Measured numbers: [Measured](#measured) and docs/webcams.md.

## Page links

A page link (a YouTube Live link, a webcam page of a site the resolver knows) is looked up
by `adapters/links/ytdlp.py`, which runs **yt-dlp** (Unlicense) as a child process. yt-dlp
is optional: `pip install 'openspan03[webcams]'` (the Docker image has it). Open-Span-03 never
imports it; without it a page link gives `resolver_missing` with the sentence that says how
to enable it. A page that redirects (a short link) is resolved through the page the
redirects lead to.

- **Stored.** The stream keeps the link as pasted (encrypted, like any URI) and nothing
  else. The looked-up video address is held in memory with its expiry, never stored, never
  logged and never sent by the API. `link_kind` (`direct` | `resolved`), `link_title` and
  `link_resolved_at` are in memory too: known after the stream first connects
  (`link_kind` is `null` for a link whose kind only the server can tell, until then).
- **What is looked up.** The smallest live HLS picture at or above 448 px on the long side
  (video only where there is a choice, then the lower bit rate); if the page has none that
  large, the largest it has. Nothing is downloaded. DASH-only pages and pages that are not
  live are not used.
- **When it is looked up again.** Before each reconnect that follows a failure (a 403, 404
  or 410 from the video server, a stall, the end of the stream) and when the held address
  is past its expiry (read from the address, minus two minutes; else held for an hour, six
  at most). The wait before the next try is the usual jittered backoff; the lookup itself is
  not made sooner than `OPENSPAN03_RESOLVER_MIN_INTERVAL_S` (10 s) after the previous one for
  the same stream.
- **Limits.** `OPENSPAN03_RESOLVER_MAX_CONCURRENT` lookups at once per install (2). The
  preview (`POST /streams/resolve-check`) never queues for a slot (`resolver_busy`) and is
  limited to `OPENSPAN03_RESOLVER_PREVIEW_PER_MINUTE` (12) per install (429
  `link.rate_limited`, `Retry-After`). One lookup takes at most
  `OPENSPAN03_RESOLVER_TIMEOUT_S` (45 s) and 4 MiB of output.
- **Sites.** By default every site extractor of yt-dlp except `generic` (no scraping of
  arbitrary pages: a page no site extractor knows is `unsupported_link`).
  `OPENSPAN03_RESOLVER_EXTRACTORS=youtube,twitch` restricts it to the named extractors
  (anything else is `site_not_allowed`). `OPENSPAN03_LINK_RESOLVER=false` switches the
  resolver off.
- **Address policy.** The URL policy (above) checks the pasted link and **every** address a
  page resolves to, every redirect target and the hosts a playlist names. For pages the
  private LAN ranges are refused as well (a public page must not lead into the LAN), and
  loopback only with `OPENSPAN03_ALLOW_LOOPBACK_SOURCES`. A page on a private address is not
  looked up at all.

### Coded reasons

Shown as `reason_code` on the stream status and `health.reason` on the monitor, with the
sentence in `detail` and the scrubbed resolver text in `raw`:

| Code | Meaning | Next try |
|---|---|---|
| `resolver_missing` | the optional resolver is not installed: `pip install 'openspan03[webcams]'`, or paste a direct address | 30 s, doubling to 5 min |
| `resolver_failed` | the resolver could not read the page | usual backoff |
| `resolver_timeout` | the resolver took too long | usual backoff |
| `resolver_busy` | the install is already resolving as many links as it allows | usual backoff |
| `resolver_rate_limited` | looked up a moment ago | the stated wait, no failure counted |
| `unsupported_link` | not a stream and no supported site | 30 s, doubling |
| `site_not_allowed` | the site is not on `OPENSPAN03_RESOLVER_EXTRACTORS` | 30 s, doubling |
| `no_live_format` | the page has no live stream ffmpeg can read | 30 s, doubling |
| `feed_ended` | the live broadcast has ended | 30 s, doubling to 5 min |
| `feed_scheduled` | it has not started yet | same |
| `feed_not_live` | a recording, not a live feed | same |
| `feed_private` | the feed is private | same |
| `feed_removed` | removed or no longer exists | same |
| `feed_geo_blocked` | not available in this server's country | same |
| `feed_login_required` | asks for a sign-in or an age check, which Open-Span-03 does not do (no cookies, no login) | 30 s, doubling |
| `link_expired` | the looked-up address was refused or expired; it is looked up again | usual backoff |
| `blocked` | the address, or what the page resolved to, is refused by the URL policy | none: the run fails |
| `unreachable` | the link, or the video address it resolved to, cannot be reached | usual backoff |

### How the resolver is isolated

yt-dlp runs as `python -I -c <boot> ...` in its own process group, started from a worker
thread of a bounded pool (`openspan03-resolve_N`), never on the event loop:

- a fixed argument list, no shell, the link after `--`; `--ignore-config`, no cookies, no
  login, no plugins, no cache directory, `--skip-download`, the `generic` extractor off;
- an empty environment (no proxy variables, no Open-Span-03 secrets), an empty throw-away
  `HOME` and working directory, removed afterwards;
- limits set before yt-dlp is loaded: 1 GiB of address space, 40 s of CPU, 128 files, and
  no file may be written (`RLIMIT_FSIZE` 0);
- a deadline (the process group is killed) and a cap on its output; its error text is
  scrubbed like ffmpeg's, and every URL in it is cut to `scheme://host/...`.

What stays open (docs/threat-model.md): yt-dlp makes its own network requests, which
cannot go through the URL policy; the policy checks the link before and the address after.

### Terms of what you paste

Open-Span-03 does not know whether a feed may be watched this way. The terms of a pasted link
are the user's responsibility (docs/webcams.md); YouTube's terms in particular govern how
its streams may be accessed.


## Push source

A `push` stream gets its frames from the browser (webcam or screen capture) over the
WebSocket `/ws/push/{stream}` (docs/api.md has the messages). Starting a push stream
(`POST /streams/{id}/start`, live only) opens its `PushSource` in the app's `PushHub`;
the socket calls `await PushHub.push(stream_id, data)` for each binary message and
answers with the verdict. The checks run in this order:

| Check | Limit (default, setting) | Rejection reason |
|---|---|---|
| the stream is being watched | | `not_watching` / `closed` |
| size | 2 MiB (`OPENSPAN03_PUSH_MAX_BYTES`) | `too_large` |
| rate | 10 frames/s sustained (`OPENSPAN03_PUSH_MAX_FPS`), bursts of 5 (`OPENSPAN03_PUSH_BURST`) | `too_fast` |
| one complete JPEG, no trailing bytes, decodable | | `not_jpeg` |
| dimensions | 16 px to 3840 x 2160 (`OPENSPAN03_PUSH_MAX_WIDTH`, `_HEIGHT`) | `bad_dimensions` |

The socket adds `superseded` (a newer frame arrived while this one waited: latest wins,
one frame waits at most) and `not_binary` (a text message).

The JPEG checks, the decode and any downscale run in the image thread pool, not on the
event loop. Frames larger than the frame size (the stream's own `frame_max_side`, else 448 px unless `OPENSPAN03_FRAME_MAX_SIDE` says otherwise, never above `OPENSPAN03_FRAME_MAX_SIDE_LIMIT`) are scaled down and re-encoded there; smaller frames are kept as they are: the client decides what it sends, and the setting is only the largest it can be.

- Accepted frames go into a one-slot buffer: the newest wins.
- A frame that finishes validation after a newer one never replaces it.
- No frame for 30 s (`OPENSPAN03_PUSH_IDLE_TIMEOUT_S`) ends `frames()` with status
  `degraded`/`idle`, and the run stops as at the end of a file.
- One producer per stream: a second socket is closed with 4409. A producer that sends
  nothing for 60 s (`OPENSPAN03_PUSH_WS_IDLE_S`) is closed with 4408.

## Measured

CPU of the camera source on the app host (12th-gen Intel Core i7-12700, 20 threads),
software decode. (No date was recorded with these numbers and the measuring script is not
in the repository; they are not in `docs/benchmarks/`. Treat them as indicative.) Each stream was read from the test RTSP server at 5 fps for 60 s.
CPU is ffmpeg's user plus system time (`/proc/<pid>/stat`) divided by wall time, so it
is not affected by other load on the host. The Python side (pipe reading, MJPEG framing)
was 0.1 % of one core in every row.

| Stream (real footage, looped by MediaMTX) | Source fps | Frames out | ffmpeg CPU, % of one core |
|---|---|---|---|
| 1080p H.264 (re-encode of a 4K clip, key frame every 2 s) | 24 | 301 in 60.2 s | **13.9** |
| 720p H.264 (original clip, key frame every 10.4 s) | 24 | 300 in 60.0 s | 8.9 |
| 720p HEVC (re-encode, key frame every 2 s) | 24 | 301 in 60.2 s | 7.1 |

ffmpeg decodes every source frame (H.264 cannot skip frames), scales 5 of them per
second and encodes them as JPEG. A 30 fps camera costs about 30/24 of these numbers
(not measured). Not measured: 4K cameras, several streams at once, and other CPUs.

The first frame needs a key frame. On a real clip with a 10.4 s key-frame interval, the
first frame and the recovery after an outage took up to about 11 s. This is why
`connect_timeout_s` defaults to 20 s.

## Tests and footage

| Check | Footage |
|---|---|
| RTSP 5 fps sampling, frame spacing, JPEG decode (`test_frames_arrive_at_5_fps`) | real: 720p H.264, 1080p H.264, 720p HEVC |
| outage and recovery, stall watchdog, wrong password, credential hiding | real 720p H.264 (through a TCP proxy that drops or freezes the connection) |
| live HLS | real 1080p H.264 (stream copy into 1 s segments) |
| HLS at a path without `.m3u8` (sniffed), a plain-text playlist type, 6 s segments, MJPEG without a hint in the path, a resolved address whose token expires, ffmpeg killed (`test_link_sources.py`) | real 1080p H.264 (gen005, stream copy), real security-camera frames (MJPEG) |
| link resolver (choice of the picture, the child's isolation, limits, coded reasons, scrubbing), link service (policy on every address, caps, intervals), the source's re-lookup and offline backoff | synthetic (exact logic: a fake yt-dlp and a fake sniffer) |
| the starter list's public webcams through the whole runtime (`./x test-net`, opt-in, not in the gate) | real public feeds, see docs/webcams.md |
| MJPEG over HTTP | real frames cut from a 320x240 security clip, served at 10 fps |
| runtime end to end on RTSP (change gate, beats) | real 720p H.264 |
| push source: accept, downscale, dimension cap, malformed, oversized | real 320x240, 1280x720 and 4096x2160 clip frames, camera-trap photos 2048x1536 to 4000x3000 |
| the API flow: create an rtsp stream, ask, start, beats on `/ws/runs`, frames on `/ws/preview`, feed cut and restored -> `degraded` then `running` in the status and the monitor health (`test_live_api_real.py`) | real 720p H.264 (gen007, looped by MediaMTX, through a TCP proxy) |
| `/ws/push` with frames cut from a real clip at 5 fps, a 4096x2160 frame refused | real 1280x720 frames (gen007), real 4096x2160 frame (gen005) |
| supervisor logic (fake ffmpeg), URL policy, push limits, contract counts, push socket verdicts | synthetic (exact logic) |

The real clips come from `OPENSPAN03_BENCH_DIR` and `OPENSPAN03_BENCH_DERIVED_DIR`, mounted
read-only by `deploy/compose.test.yml`. Without them (CI), the RTSP feed is a generated
picture, and the 1080p, HEVC and real-frame tests are skipped.
