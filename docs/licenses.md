# Licences

Open-Span-03 is Apache-2.0. Its runtime dependencies must be under permissive licences
(no GPL or AGPL); `./x audit` checks the Python and npm packages. This page covers the
parts that are not Python or npm packages: FFmpeg and the libraries it uses.

## FFmpeg

The API image and the dev/test image carry the same FFmpeg, built from source by
`deploy/ffmpeg/build.sh` in a separate Docker stage (`ffmpeg`). Tests run against the
binary that ships.

| | |
|---|---|
| Version | 9.1 (`deploy/ffmpeg/VERSION`) |
| Source | <https://ffmpeg.org/releases/ffmpeg-9.1.tar.xz> |
| SHA-256 | `1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433` (`deploy/ffmpeg/SHA256`) |
| Signature | `ffmpeg-9.1.tar.xz.asc`, checked at every build with `sqv` against FFmpeg's release key `FCF9 86EA 15E6 E293 A564 4F10 B432 2F04 D676 58D8` (`deploy/ffmpeg/ffmpeg-devel.asc`) |
| Licence | LGPL-2.1-or-later: no `--enable-gpl`, `--enable-version3`, `--enable-nonfree`, `--enable-openssl` or `--enable-gmp` |
| In the image | `/usr/local/bin/ffmpeg`, `/usr/local/bin/ffprobe`; FFmpeg's `COPYING.LGPLv2.1`, `LICENSE.md` and `BUILD` (version, source, hash, configure line) in `/usr/share/licenses/ffmpeg/` |
| Linked | FFmpeg's own libraries statically into the two programs; dynamically (`DT_NEEDED`) only GnuTLS, libdav1d, zlib and glibc, all Debian packages; GnuTLS brings its own dependencies (table below) |

Configure line (also printed by `ffmpeg -version`):

```
./configure --prefix=/opt/ffmpeg --disable-everything --disable-autodetect \
  --disable-shared --enable-static --disable-doc --disable-debug --disable-ffplay \
  --enable-pthreads --enable-zlib --enable-gnutls --enable-libdav1d \
  --enable-protocol=file,pipe,tcp,udp,rtp,http,https,tls,crypto \
  --enable-demuxer=mov,matroska,mpegts,avi,flv,image2,image2pipe,image_png_pipe,image_jpeg_pipe,mjpeg,rtsp,rtp,sdp,hls,mpjpeg \
  --enable-muxer=image2,image2pipe,mov,mp4,null,rtsp,rtp,mpegts,hls \
  --enable-decoder=h264,hevc,vp8,vp9,libdav1d,mpeg4,mpeg2video,mjpeg,prores,rawvideo,png,wrapped_avframe \
  --enable-encoder=mjpeg,mpeg4,wrapped_avframe \
  --enable-parser=h264,hevc,vp8,vp9,av1,mpeg4video,mpegvideo,mjpeg,png \
  --enable-bsf=h264_mp4toannexb,hevc_mp4toannexb,extract_extradata,vp9_superframe_split,av1_frame_split \
  --enable-filter=fps,scale,format,null,setpts,trim,crop,transpose,hflip,vflip,movie,realtime,testsrc,testsrc2,color \
  --enable-indev=lavfi --enable-swscale
```

What is in it and why:

| Part | Enabled | Used by |
|---|---|---|
| Decoders | h264, hevc, vp8, vp9, AV1 through libdav1d, mpeg4, mpeg2video, mjpeg, prores, rawvideo, png | inputs the product accepts (FFmpeg's own AV1 decoder only works with a hardware decoder, so AV1 goes through libdav1d) |
| Demuxers | mov/mp4, matroska/webm, mpegts, avi, flv, image2, mjpeg, mpjpeg, rtsp, rtp, sdp, hls | files, cameras, streams (mpjpeg: MJPEG over HTTP) |
| Protocols | file, pipe, tcp, udp, rtp, http, https, tls (GnuTLS), crypto | files; RTSP and RTSPS (the rtsp demuxer over tls); HLS, including AES-128 (crypto). FFmpeg 9.1 has no separate `hls` protocol: the hls demuxer reads over http/https |
| Filters | fps, scale, format, null, setpts, trim, crop, transpose, hflip, vflip, movie, realtime | the product command (`fps`, `scale`), `-ss`, automatic rotation of phone videos; the camera source (`movie` opens the camera URL inside a filter graph read from a pipe, so the URL is not on the command line; `realtime` paces HLS) |
| Encoders, muxers | mjpeg, image2pipe, image2 | the product command (JPEG frames on stdout) |
| For tests | lavfi device with testsrc, testsrc2, color; mpeg4 encoder; mov/mp4 muxer; null muxer and wrapped_avframe; rtsp, rtp, mpegts and hls muxers | `backend/tests` generate their clips; the test RTSP feeder publishes clips to MediaMTX and the HLS tests write live playlists (`deploy/compose.test.yml`) |
| Not built | audio codecs (`-an`), libx264, libx265 and every other GPL part, hardware acceleration | |

`backend/tests/integration/test_ffmpeg_build.py` checks the configure line, `ffmpeg -L`,
that every part above is present, and HTTPS for real: it serves a clip from a local
HTTPS server with a fresh self-signed certificate and reads it with `ffprobe` and
`ffmpeg` (`-ca_file`, `-tls_verify 1`), and checks that an unknown certificate is
rejected. `deploy/ffmpeg/build.sh` refuses to finish if the binary was configured with a
GPL, version-3, non-free, OpenSSL or GMP flag, if TLS is not GnuTLS, or if `ffmpeg`
links libgmp or OpenSSL directly. CI runs `deploy/ffmpeg/check-image.sh` on the dev and
the API image (the same flag checks, no Debian `ffmpeg` or `libav*` package, licence
files present).

### TLS: GnuTLS and what it pulls in

TLS (https, tls, RTSPS) goes through GnuTLS, which is LGPL-2.1-or-later like FFmpeg.
In FFmpeg 9.1's `configure`, `gnutls` is in the plain external-library list: it needs
no `--enable-version3`, `--enable-gpl` or `--enable-nonfree`. GMP is in the version-3
list (`--enable-gmp` would turn FFmpeg into LGPL v3); it is not enabled, and `ffmpeg`
does not link libgmp itself (checked by `build.sh` with `readelf`). OpenSSL is not used.

The runtime images install `libgnutls30t64` and `libdav1d7` from Debian 13. Libraries
the `ffmpeg` binary loads (`ldd`), with the licence of the library itself (Debian
copyright files list more licences for the tools and tests in the same source
packages):

| Library (Debian package) | Licence | Loaded through |
|---|---|---|
| GnuTLS (`libgnutls30t64` 3.8.9) | LGPL-2.1-or-later | ffmpeg |
| Nettle, Hogweed (`libnettle8t64`, `libhogweed6t64` 3.10.1) | LGPL-3.0-or-later OR GPL-2.0-or-later | GnuTLS |
| GMP (`libgmp10` 6.3.0) | LGPL-3.0-or-later OR GPL-2.0-or-later | Hogweed |
| p11-kit (`libp11-kit0` 0.25.5) | BSD-3-Clause | GnuTLS |
| libtasn1 (`libtasn1-6` 4.20.0) | LGPL-2.1-or-later | GnuTLS |
| libidn2 (`libidn2-0` 2.3.8) | LGPL-3.0-or-later OR GPL-2.0-or-later | GnuTLS |
| libunistring (`libunistring5` 1.3) | LGPL-3.0-or-later OR GPL-2.0-or-later | GnuTLS, libidn2 |
| libffi (`libffi8` 3.4.8, already in the Python base image) | MIT | p11-kit |
| libdav1d (`libdav1d7` 1.5.1) | BSD-2-Clause | ffmpeg |
| zlib (`zlib1g`, base image) | Zlib | ffmpeg |

None of them is GPL-only. Four are dual-licensed LGPL-3.0-or-later or GPL-2.0-or-later,
and Open-Span-03 takes them under the LGPL-3.0-or-later. They are separate shared libraries
from Debian that GnuTLS loads, not part of the FFmpeg build. Because FFmpeg is
LGPL-2.1-or-later, it may be combined with LGPL-3.0 libraries. The FFmpeg binary is still
configured as LGPL v2.1 or later (`ffmpeg -L`).

### Hardware decoding

Not built. VAAPI (libva, MIT) would stay LGPL, but it only helps once the image also
carries a VA driver, the container gets `/dev/dri`, and the product passes `-hwaccel`.
None of that exists yet.

### Your rights under the LGPL

- Open-Span-03 runs `ffmpeg` and `ffprobe` as separate programs and talks to them through
  pipes and files; it does not link to FFmpeg.
- The source of the FFmpeg in an image is the tarball named above (URL and hash), built
  with the configure line above; nothing is patched.
- To rebuild FFmpeg differently, edit `deploy/ffmpeg/build.sh` (or `VERSION` and
  `SHA256`) and rebuild the image (`docker compose -f deploy/compose.yaml build api`).
- To replace it without rebuilding Open-Span-03, put another `ffmpeg` and `ffprobe` first
  on `PATH` in the container (for example by mounting them into `/usr/local/bin`).
- The libjpeg-derived DCT code in FFmpeg requires this credit: this software is based in
  part on the work of the Independent JPEG Group.

### Updating FFmpeg

1. Pick the latest release on <https://ffmpeg.org/download.html>.
2. Download the tarball and its `.asc`, verify it:
   `gpg --import deploy/ffmpeg/ffmpeg-devel.asc && gpg --verify ffmpeg-X.Y.tar.xz.asc ffmpeg-X.Y.tar.xz`
   (the key fingerprint must be the one above).
3. Put the version in `deploy/ffmpeg/VERSION` and `sha256sum` of the tarball in
   `deploy/ffmpeg/SHA256`, then update the version and hash here and in `NOTICE`.
4. `./x gate`: the build checks the hash, the signature and the licence; the tests
   check the components.

## FFmpeg inside opencv-python-headless

The `opencv-python-headless` wheel (5.1.0.95 in `backend/uv.lock`) bundles its own
FFmpeg in `opencv_python_headless.libs/` (libavcodec, libavformat, libavutil,
libswscale, libswresample, with libvpx, libdav1d, libaom and libavif). Inspected in the
dev image: every one of these libraries reports `LGPL version 2.1 or later`, and their
configure line is `--enable-openssl --enable-libvpx --enable-shared --enable-pic
--enable-libdav1d` with no GPL, version-3 or non-free flag; the only external codec
libraries are libdav1d, libvpx and libvpx-vp9. The wheel's
`cv2/LICENSE-3RD-PARTY.txt` lists FFmpeg under the LGPL v2.1. Open-Span-03 uses OpenCV for
images; it does not decode video through it.
