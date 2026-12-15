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

- **The built-in questions are suggestions, not measured.** Front door / entrance, Driveway /
  parking, Yard / wildlife feeder and Shop or office interior were tried by hand on a few real
  pictures ([templates.md](templates.md#what-was-tried-on-real-pictures)); no accuracy is claimed for
  them, and none of the four sets was measured on footage from that kind of camera. There was no real
  footage of a driveway or a shop interior at all. The window ask of the driveway set ("Is a
  vehicle moving?") has no measurement behind it for any footage.
- **No export or import of templates.** A template lives in one install's database; there is no file
  to move it to another install (the backup carries it with everything else).
- **Templates are not in the MCP tools.** An agent can list streams and add one with its questions
  (`add_stream`, `ask`), but cannot list or use the camera templates; the REST routes
  ([api.md](api.md#camera-templates)) can.
- **A template is shared by everyone who signs in to the install.** There are no per-user templates.
- **Editing a template does not change the streams made from it earlier.** They keep the asks they
  were given.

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
