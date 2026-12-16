# Templates: sets of questions for a kind of camera

A **template** is a name, a short description of the camera view it suits, and a set of asks
(the questions, each with its answer kind and options). A template has **no video and no link**.
You use it by pasting your own camera's link: Open-Span-03 makes the stream and puts the template's
asks on it. The Templates page of the app has the four built-in templates, any you made yourself,
and, in a small separate section, the [demo clips](demos.md), which are something else (a
ready-made clip on the server).

The built-in questions are **suggestions**. They are written to the wording that works with the fast
model (one concrete, visible thing per question, nothing about who a person is), each set was run once on real
footage (below), and **no accuracy is claimed for them**: none of the four sets
was measured on footage from that kind of camera, only tried on one or two clips. Look at the answers on your own camera before you
rely on one.

![The Templates page: the heading, a line about what a template is, the Camera templates section and the first two built-in templates, Front door / entrance and Driveway / parking, each with its questions and the buttons Use this template, Add to a stream and Duplicate to edit](img/templates.webp)

The picture is of the page on a stack with the perception service and the real models ([img/README.md](img/README.md)).

## The four built-in templates

Each ask is a normal ask: its kind, answer options, target (what a heatmap or boxes are drawn for)
and cadence are set the way the compiler would set them, and you can change any of it on the live
page afterwards. "Alert suggested" means the template carries an alert rule for that ask; it is **off
unless you tick it** when you use the template.

### Front door / entrance

*A camera looking at a door, porch or entrance hall from a short distance.*

| Ask | Kind | Target | Notes |
|---|---|---|---|
| Is a person at the door? | yes/no, 2 x/s | person | alert suggested: when yes, after 2 s, at most every 2 minutes |
| How many people are in view? | count, 0 to 10 and more | person | |
| Is a package on the ground near the door? | yes/no | package | |

### Driveway / parking

*A camera over a driveway, a parking space or a small car park.* These questions count every vehicle in the camera's view, including a street or car park in the background, so they suit a camera that sees only your own driveway.

| Ask | Kind | Target | Notes |
|---|---|---|---|
| Is a car in the driveway? | yes/no | car | |
| How many vehicles are in view? | count, 0 to 10 and more | vehicle | |
| Is a person in view? | yes/no, 2 x/s | person | alert suggested: when yes, after 2 s, at most every 2 minutes |
| Is a vehicle driving? | window ask: the last 4 s of frames, 0.5 x/s | vehicle | judged over several frames, not one; a parked vehicle is not driving; see "What was tried" |

### Yard / wildlife feeder

*A camera looking at a garden, a yard or a bird and wildlife feeder.*

| Ask | Kind | Target | Notes |
|---|---|---|---|
| Is an animal in view? | yes/no | animal | |
| Which animal is in view? | one of: bird, squirrel, deer, raccoon, rabbit, cat, dog, none, something else | animal | |
| How many animals are in view? | count, 0 to 10 and more | animal | people do not count |
| Is a person in view? | yes/no | person | |

### Shop or office interior

*A camera inside a shop, a waiting room or an office, looking along the room.*

| Ask | Kind | Target | Notes |
|---|---|---|---|
| How many people are in view? | count, 0 to 10 and more | person | |
| Is anyone at the counter or desk? | yes/no | person | |

The sets are in `backend/src/openspan03/services/camera_templates.py`; every spec goes through the
domain `AskSpec`, so a built-in ask is exactly as runnable as one you typed.

### What was tried on real pictures

Two of the sets were run once each on a real demo clip with the real model servers: Front door / entrance on
`security-v1.mp4` (90 s) and Yard / wildlife feeder on `wildlife-v1-h264.mp4` (40 s) ([demos.md](demos.md)). The
script, the logs and the tables are in [benchmarks/template-trial.md](benchmarks/template-trial.md); what follows is
only what those logs say, read at the sampled seconds (every 6 s and every 3 s). **None of it was compared with a
label**, so no answer is called right or wrong here, and no accuracy is claimed.

- **Front door, answers of the model.** *Is a person at the door?* answered no from 12 s to 60 s (0.99 up to 54 s,
  0.89 at 60 s), and yes from 66 s to the end (0.91, 0.74, 0.99, 0.96). *How many people are in view?*
  answered 0 from 6 s to 54 s and 1 from 60 s. *Is a package on the ground near the door?* answered no at every
  sampled second. *Is the door open?* (a 1.1.0 ask, removed since, see below) answered no at every sampled second except 6 s, where it gave no clear answer.
- **Yard, answers of the model.** *Is an animal in view?* answered yes at 6 to 12 s and 18 to 30 s, no at 3, 15 and
  39 s, and gave no clear answer at 33 and 36 s. *Which animal is in view?* answered deer at 6, 9, 18, 21, 27, 30 and
  36 s, none at 3, 15 and 39 s, and gave no clear answer at 12 s (0.47), 24 s (0.33) and 33 s (0.51). *How many
  animals are in view?* answered 1 at 6 to 12 s, 2 at 18, 21, 27 and 30 s and 0 at 3 and 39 s, with no clear answer
  at 15, 24, 33 and 36 s. *Is a person in view?* answered yes only at 15 s (0.98) and no at every other sampled
  second, except 3 s (no clear answer).
- **The shown state lags.** The state the page shows changes only after a few readings, so it follows these answers
  a few seconds late (for example the yard's "animal" state is still on at 33 to 39 s, where the answer is no or
  unclear). A count's state follows the detector's count when there is one, so it can also differ from the model's
  answer. The front door count state was 1 from 61 s, two seconds after the first answer of 1; in the first run of
  this trial (version 1.1.0) it stayed 0 to the end because of a fault in the app, fixed in 1.1.2
  ([benchmarks/template-trial.md](benchmarks/template-trial.md)).

**The other two sets, and what changed.** The Driveway / parking and Shop or office interior sets were run once on two open
surveillance clips each (MEVA, CC BY 4.0; a campus pad and road, and a lobby with a counter), and the answers were compared with a
timeline written by eye before the runs: [benchmarks/template-trial-more.md](benchmarks/template-trial-more.md) has the clips, the
timeline, the tables and the reading of each ask. In short: "Is a person in view?" and "Is anyone at the counter or desk?" agreed
with the timeline at nearly every sample; the vehicle count counted every vehicle in the picture, including the full car park
behind the pad (hence the sentence under Driveway / parking above); the people count agreed where it answered and abstained
at times; the first "Is a vehicle moving?" said yes almost all the time, so it was replaced by "Is a vehicle driving?", which
told a driving vehicle from a parked one on both clips (with more abstentions where only tiny far cars moved). **Removed because they did not work**:
"Are the lights on?" (yes in an unlit room) and "Is the entrance door open?" (yes with the doors shut) from Shop or office interior, and
"Is the door open?" from Front door / entrance. You can still write such asks yourself, but on these clips they did not work. The Shop set
has two asks because the two replacements tried did not show they add anything. The page for the first trial shows the sets as they were in 1.1.0.

These runs were made on version 1.1.0, before the count fix of 1.1.2 ([changelog](../CHANGELOG.md#112)): the people and vehicle count states in these logs include the stale-count fault that release fixed, and the shop-2 count state that "stuck at 1" is that fault; the logs were not edited and the trial was not run again.

What was **not** tried: no alert was ticked, so none was seen to fire; the answers were compared with a timeline made by eye (not a
label set); one run of each set per clip, and a second run of the same set gives different readings; the clips are not a home driveway or a shop till.

## Using a template

On the Templates page, **Use this template** opens a dialog:

1. Paste your camera's link into the same box the Monitors page has: an `rtsp://` or `rtsps://`
   address, an HLS or MJPEG address, a YouTube Live link or a webcam page. It is checked as it is
   everywhere else ([sources.md](sources.md), [webcams.md](webcams.md)): a link that cannot work shows
   its reason, and you can still add it ("Add it anyway"). The server applies its own address rules
   when the stream is made; nothing was loosened.
2. Name the stream.
3. The template's asks are listed with a checkbox each (all on). Leave out any you do not want. An
   alert the template suggests is its own checkbox under the ask, off until you tick it.
4. **Create the stream.** One request makes the stream and its asks together
   (`POST /api/v1/camera-templates/{id}/apply`), and the live page opens.

**The stream is not started.** The live page shows the asks and a *Start analysing* button. This
differs from *Watch this* on a public cam, which starts watching at once: that button says "watch",
and the cam's questions are the point of it, while here you may want to read and change the questions
before anything is sent to a model, and the link is your own camera, which you may want to check
first. Nothing is recorded unless you set that up.

**Add to a stream** (second button on each template) adds the ticked asks to a stream that already
exists. An ask the stream already asks, in the same words (case, spacing and a closing question mark
do not count), is left out and reported; asks the stream has archived do not count as asked. If the
stream cannot hold them all (`OPENSPAN03_MAX_ASKS_PER_STREAM`, default 50), nothing is added and the
message says how many it has and how many the template would add.

**If something fails nothing is half made.** Making the stream and adding its asks is one database
transaction on the server. A link the server refuses, a stream name already in use, the limit of
streams or of asks leaves nothing behind, and the dialog says "Nothing was created" (or "Nothing was
added") with the reason, and stays open with the first field focused.

**The perception service is optional.** Boxes and heatmaps need it ([perception.md](perception.md)); the
questions themselves work without. When the install has none, the Templates page says so once, in a quiet line above
the list, and the question lines do not repeat it; when the service is set up, there is no note and each line says what
the question locates. The page takes this from the same system status as the live page's asks.

## Your own templates

- **New template** on the Templates page: a name, an optional description (what camera view it
  suits) and the asks. Each ask is typed in plain English and compiled like on the live page, so you see
  what it becomes before adding it. Per ask you can switch the heatmap for its target off (boxes
  only) and, for a yes/no ask, suggest an alert. Order them with the arrows.
- **Save as template** from a stream: on the live page, the small menu beside the *Asks* heading
  has "Save these asks as a template…". It opens the editor with the stream's asks (not the archived
  ones; at most 12 fit), to name and trim before saving.
- **Duplicate** copies any template, a built-in one included, to a template of your own named
  "… (copy)", which you can then edit.
- **Edit** and **Delete** (after a question) work on your own templates only. A built-in template
  answers 403 `camera_template.builtin` to a change or a delete.

Choices made, and why:

- **Per install, not per user.** Everyone who signs in to the install sees and can change the same
  templates, like streams, monitors and webhooks. Nothing in the data model is per user.
- **Names are unique per install**, ignoring case, spacing, look-alike forms of a character (Unicode NFKC: the
  full-width "Ｃ" and "C" are one letter) and invisible characters such as a zero-width space, and cannot be a built-in
  name:
  two templates with the same name could not be told apart in the list or in a log. Duplicating gives
  "(copy)", "(copy 2)" ... .
- **Limits:** name 1 to 80 characters, description up to 500, 1 to 12 asks, each question 1 to 500
  characters (the limit of an ask) with a full, validated ask spec, and 100 templates of your own
  (`OPENSPAN03_MAX_CAMERA_TEMPLATES`, 409 `limit.camera_templates`). 12 asks is far below the 50 a
  stream holds.
- **Editing a template does not touch streams made from it earlier**, and deleting one leaves them
  alone too: a stream's asks are its own once made.

## Where it is stored

Table `camera_templates` (migration `0013`): `id`, `name`, `name_key` (the name without case and
spacing, unique), `description`, `asks` (JSON: a list of `{question, spec}`) and the two times. The
built-in templates are code, not rows. The backup tool takes its table list from the schema, so
`tools/openspan03-backup` and its restore carry the table; `alembic downgrade 0012` drops it
([upgrade.md](upgrade.md)).

## API

Under `/api/v1/camera-templates`, next to (not instead of) the demo clips' `/api/v1/templates`:
list, make, read, change, delete and apply. Reading needs a read token, writing a write token;
creating, changing and deleting are audited. The routes, bodies and error codes are in
[api.md](api.md#camera-templates). The MCP tools `list_camera_templates` and `use_camera_template` list the
templates and use one on a new link or an existing stream ([mcp.md](mcp.md)); they do not make or change templates.

## Not measured, not covered

- No built-in set was measured on footage from its kind of camera: each was run once on one or two clips (above), and
  nothing here is an accuracy. The window ask of the driveway set, "Is a vehicle driving?", was tried on two
  clips only; the benchmark has no window asks.
- No export or import of templates as a file.
- No per-user templates, and no sharing between installs.
