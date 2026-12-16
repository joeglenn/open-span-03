# Known issues and limits

What is known to be wrong, weak or unproven in this release. Nothing here loses data, crashes
the app or opens a security hole as far as is known; things of that kind are fixed before a
release, not listed. Each entry says what you will see and, where there is one, what to do
about it.

## Speed with several cameras

- **Cameras share the fast model, one at a time.** The fast model server has one slot and the
  cameras take turns ([operations.md](operations.md), "Cameras sharing the model"). Seen on
  2026-12-12 with three public cameras and eight asks in all, 400 s, nothing else using the
  GPU: each camera got an answer about every 5 s (median 4.8 to 5.0 s) and no beat failed.
  One camera alone with two asks gets about two answers a second.
- **The link between the app and the model server costs more than the model.** In that run the
  app host reached the model host over Wi-Fi (ping about 110 ms on average). Every ask sends
  the picture again and the asks of a beat are sent one after the other, so each pays the
  round trip. Put the two machines on a wired link, or on one machine. How much a wired link
  gains has **not been measured**.
- **Background work slows the cameras when everything shares one GPU.** The deep model
  (confirmations and notes) and the perception service use the same GPU as the fast model. A
  busy camera that changes state often makes work for the deep model and every camera waits a
  little longer. The System page shows the deep model's busy share. Nothing makes background
  work yield to cameras.

## Accuracy

- **Robot footage is below the bar.** Yes/no asks on the robot clips score about 63 to 66 %
  balanced accuracy against a bar of 80 % ([benchmarks/robot-accuracy.md](benchmarks/robot-accuracy.md)).
- **Counting animals at the default picture size is weak.** 54 % on the wildlife clips at
  448 px through the app. A larger picture size per camera helps ([models.md](models.md)).
- **The deep model's confirmation has not been shown to catch mistakes.**  On the robot asks
  it answered "correct" to every one of 601 proposed changes, wrong ones included
  ([asks.md](asks.md)). Treat a confirmed state as the fast model's answer.
- **A heatmap can be shown dark for something that is there.** A heatmap is shown only when
  its peak reaches 0.99. On the five heron photos used by the acceptance check the peaks are
  0.987 to 0.997, so one or two of them read dark.
- **A still scene can still get a note that says nothing new.** Notes that the deep model
  marks as "nothing new" are dropped ([memory.md](memory.md)); the mark is the model's
  judgement and some empty notes get through.

## Boxes and heatmaps

- **Some subjects get no box, and then the detector count reads 0.** The detector's score for
  a subject has to reach 0.35 to count. On the entrance-camera demo clip a person seen from
  above scored 0.21 to 0.31 at best, so no box was drawn in a whole run and the card showed
  "Detector 0" beside the model's correct count of 1. In a check by hand the general word "animal" scored 0.25
  to 0.33 on a deer that the word "deer" found at 0.68 to 0.82, and a marker was found on a
  table but not once it was held in a gripper. Naming the subject exactly helps; the answers
  themselves do not depend on the boxes. Measurements: [img/README.md](img/README.md).
- **Not every frame is located.** When answers come faster than the perception service works,
  it takes the newest frame and skips the rest, so in a fast file run some frames have no
  boxes or heatmap.
- **Boxes can pause for 5 s under load.** If the perception service does not answer within 5 s
  the app pauses localization for 5 s and logs it. The answers go on.
- **"localization batch not written (referenced record not found)"** has been seen in the log
  when a stream stops. Cause not traced; nothing else was seen to go wrong.
- **Speed on a CPU is not measured.** The perception service is optional and in practice
  wants a GPU ([perception.md](perception.md)).

## Sources

- **Public feeds stall.** A public camera link can stop sending for 10 s or more; the stream
  shows "degraded (source stalled)", reconnects, and leaves a gap in the answers.
- **A blocked link can be blamed on the wrong camera.** When the outgoing-connection filter
  refuses a host, the camera to mark "blocked" is found by time; two cameras refused within
  the same seconds can swap labels.
- **Playlists.** The limit on what an HLS playlist may point at is described in
  [threat-model.md](threat-model.md) and [sources.md](sources.md).

## Camera templates

- **The built-in questions are suggestions, not measured.** Each of the four sets was run once on real footage, two on demo
  clips without labels ([benchmarks/template-trial.md](benchmarks/template-trial.md)) and two on open surveillance clips against a
  timeline made by eye ([benchmarks/template-trial-more.md](benchmarks/template-trial-more.md)); no accuracy is claimed for any of
  them. The Driveway questions count every vehicle in view, background included, and the window ask "Is a vehicle driving?" was
  tried on two clips only.
- **A client that listed the built-in templates before an upgrade and applies one afterwards chooses asks by position**, so it could get a different ask: the built-in templates carry no version. Open the template again after an upgrade (1.1.3 removed asks from two of them).
- **No export or import of templates.** A template lives in one install's database; there is no file
  to move it to another install (the backup carries it with everything else).
- **The MCP tools list and use templates, but do not make, change or delete them.** `list_camera_templates` and
  `use_camera_template` ([mcp.md](mcp.md)); making or editing a template is for the web page and the REST routes.
- **Two creates of templates at the cap can both pass the count.** At the cap minus one, two requests at the same moment
  can leave the cap plus one templates; webhooks and tokens have the same pattern. Harmless.
- **`alert: true` on an ask without a suggested alert is accepted and ignored** when a template is used, and a template
  that lists one question twice has its second copy reported as "already asked".
- **Adding a template's questions to a file stream** answers with `upload: null` for that stream in the response.
- **A copy of a template with a name near 80 characters** gets "(copy N)" suffixes that can pass 80 characters after
  nine copies; the editor then shows the length error and the name has to be shortened by hand.
- **Changing a built-in template in a later release changes nothing already made.** Streams and copies made from it
  have their own questions; only a new use sees the new set.
- **The audit log now also holds template changes** (`camera_template.create`, `.update`, `.delete`), next to the
  security events it described before; using a template is not audited, as making a stream is not.
- **The built-in Shop or office interior set counts people and asks who is at the counter.** These are ordinary
  questions for a shop camera and carry no identity, but filming people at work or in a shop is subject to the notice
  and privacy rules of the place; the app does not check that.
- **No search or paging on the Templates page.** With up to 100 templates of your own the page is a long grid.
- **Using a template picks questions by position, and the page checks the template did not change meanwhile** (the
  request carries the `updated_at` the page saw: 409 if it differs). A built-in template has no `updated_at`, so it
  is not checked, and cannot change within a release.
- **A template is shared by everyone who signs in to the install.** There are no per-user templates.
- **Editing a template does not change the streams made from it earlier.** They keep the asks they
  were given.

## Memory

- **The API process's memory may still grow slowly over weeks.** In a 12-hour run with two cameras it grew about
  2 MB an hour (from 182 to 230 MB), flattening but not clearly. Two structures that only grew were found and fixed
  (events a note would never carry, and the runtime, lock and metric series of a deleted stream). Whether anything
  else grows has not been settled: no run long enough has been measured since.
- **The picture index of a finished run stays in memory** until its frames are removed (up to 10 minutes of frame
  times per run, about 0.3 MB) and is rebuilt from disk at start. Many runs without a retention setting
  add up slowly.

## Storage and retention

- **Retention removes data for good.** Raising or clearing `retention_days` stops further
  removal; it does not bring back what is gone. Only a backup has it. A lowered setting waits a
  day first (`OPENSPAN03_RETENTION_HOLD_HOURS`; setting it back cancels it); after that it is final.
- **The database does not shrink on disk.** Rows removed by retention leave free space inside
  PostgreSQL's files, which new rows reuse; the files themselves only shrink when a whole
  decisions partition is dropped (when every stream lets go of a month). So with retention set,
  the database stops growing rather than getting smaller.
- **One stream that keeps everything keeps every decisions partition.** The other streams'
  old decisions are then deleted row by row, which is slower and leaves more free space inside
  the files than dropping a month.
- **A stream's database share is an estimate** (its rows times the bytes a row takes, from the
  column statistics), about 10 % under the tables' real size in the check in
  [operations.md](operations.md#disk-use-per-stream); notes and vectors were not part of that
  check. The figures are up to 30 minutes old (`as_of`).
- **The decisions retention reads a run's whole month for each batch.** Each batch of 200 old
  decisions sorts the run's rows in that month's partition by time (44 ms for 360,000 rows in the
  check); a stream that has run 24/7 for a month with many asks takes longer per pass. This
  statement is older than this release and unchanged by it.
- **A "would remove" count does not include kept frames** whose event would go in the same pass:
  while events are only counted, their pictures are still in use.
- **A switched-off monitor keeps its last N days of data** (N days counted back from its newest
  data, not from today) until new data arrives; so its "oldest data kept" can be much older than N
  days. Older than that goes, all of it but what retention always keeps (open events, the newest
  standing change of each ask and state, unacknowledged alerts for 30 more days).
- **An unacknowledged alert older than N days cannot be watched in the Watch view** (it is kept up
  to N + 30 days): its picture is on the Events page, but a link to its moment opens where the run's
  kept history starts.
- **An unacknowledged alert without a picture on a run that is still going is kept until that run
  ends**: its age cannot be proven from the run's kept frames (media time and wall time are only
  tied together by them), so it is not removed at N + 30 days.
- **The costs at real size were measured on synthetic rows only** (see the retention measurement in
  [operations.md](operations.md#retention)); a real install's mix of asks and events may differ.
- **The clock-jump check is loose with a long maintenance interval**: it allows three intervals
  plus an hour, so with `OPENSPAN03_MEMORY_MAINTENANCE_INTERVAL_S` set to hours a jump of a day can
  pass unseen; the newest-data rule still keeps N days of the stream's own data.
- **A stream created after the last refresh of the disk-use figures is missing from the panel** until
  the next refresh (up to 30 minutes, `OPENSPAN03_STORAGE_USAGE_INTERVAL_S`), and nothing says so; when
  no stream existed at that refresh (a refresh a minute after a fresh start, before the first stream),
  the panel says "No streams yet." although there are streams.
- **A crash right after a retention pass loses that pass's subtraction from the disk-use
  figures**: the counts stay overstated for those runs (cosmetic).
- **A resumed run is briefly treated as ended** in the database (until its first write after the
  resume): a retention pass in that moment does not apply the "still going on" rule to its events;
  the newest standing change of each ask and state is still kept.
- **Retention assumes a run's media time grows with wall time.** A resumed run whose replay starts
  before the run's retention mark would write rows that the next pass takes for old ones; this has
  not been seen, and is not tested.
- **The disk-use figures do not subtract every removal**: kept frames removed with expired scene
  notes, and frames the frame age or low-disk passes remove, stay in a stream's database share
  (a counted run is not counted again). The first refresh after this version first runs counts every
  run once (a long, read-only refresh on a large install).
- **Removal counters count a file as removed when it was already gone** (the low-disk pass, or the
  repair of a crashed pass, got there first).
- **A stream with a retention but no data at all** (a camera that never connected), or one waiting
  after its setting went from empty to a number, keeps every decisions month: the other streams' old
  decisions then go row by row, which is slower (not less safe).
- **A disk-use walk in progress delays the app's exit** until it ends or Docker stops the process.
- **Going back across migration 0014 by `alembic downgrade` is not tested end to end**; the
  documented and tested way back is restoring the backup `tools/deploy` takes before the upgrade.
- **The newest-data lookup probes every run of every stream** at each pass (two index probes per
  run); measured at 1830 runs (55 ms), not at tens of thousands.
- **A month partition drop holds its streams' rows while it waits for the decisions table**: a
  change of those streams' retention setting waits as long as the drop does.
- **The downgrade of 0014 leaves the disk-use row-count cache** (`storage.row_counts`): after a
  downgrade and a later upgrade the disk-use figures start from old counts until runs are counted again.
- **A failing hourly frame age pass also skips the low-disk pass** of the same hour: both are in one
  step, so while the age pass fails (shown on the System page) the low-disk safety net does not run.
- **A pass that fails in the rollups or the scene-note rule publishes nothing**: the System page keeps
  the previous pass's "no failure" (and its removal line) although retention did not run that pass;
  only the log says "memory maintenance pass failed".
- **The count of unacknowledged alerts that would go (the first 1.2.1 day) can read low** while a
  pass is running: it is counted up again stream by stream during each pass.
- **After a failed plan the System page keeps the last good pass's mode**: next to "Retention did not
  run on the last pass" it can still say e.g. that retention only reports until a time.
- **Webhook delivery copies of an alert are never pruned**: the outbox keeps every delivery's copy of
  the alert for ever, and a delivery sent again later carries links to an alert (and picture) that
  retention may have removed, which then answer "not found".
- **Hand edits of the retention settings rows are not checked**: a `retention.unacked_since` (or
  `retention.live_since`) value without a time zone makes every retention plan fail (shown as
  "Retention did not run"); a value in the future makes its grace last longer.
- **`OPENSPAN03_STORAGE_USAGE_INTERVAL_S` can be set as low as 10 s**, and every refresh walks the whole
  frame directory: on a large install a low value keeps the disk busy almost all the time.
- **The newest-data cap is checked in the app, not in the database**: the statements check the
  stream's setting and its wait themselves, but not "N days back from the newest data".
- **If the retention plan fails, the scene-note rule runs without the clock-jump pause.**

## Not run or not proven

- **NVIDIA hardware.** Every measurement is from one AMD machine. The `gpu-12gb` profile and
  the one-machine install are worked out on paper ([models.md](models.md)).
- **The low-disk clean-up with a real full disk.** It is tested against a simulated disk.
- **Three failure paths against real servers.** A model server that refuses requests, a
  provider host name that does not resolve, and an embeddings model of the wrong size are
  tested against stand-in servers only ([acceptance.md](acceptance.md) lists what the test
  stack fakes).

## Tests

- **Timing tests fail under load.** Three tests that measure time (`ribbon-perf`, the webcam
  link check count, the frame-retention loop gap) have failed when several test runs shared
  the machine and passed when run again. Cause not traced.
- **A Firefox page crash in the phone-width accessibility test** appears now and then in the
  end-to-end run and passes on the retry. Cause unknown.
- **Memory search order among equal matches.** One test that pages through 120 near-identical
  notes failed once in about twenty full runs: the second-best hit differed between a page of
  7 and a page of 50. Not traced; the likely place is the vector query, which cuts its
  candidates off before ties are broken by id. Nothing is lost or shown twice.

## Installs upgraded from builds before 1.0.0

- **A few megabytes of kept frames may never be cleaned up.** Frames pinned for notes that
  were later merged or failed stayed pinned on older builds. New ones are no longer created.
