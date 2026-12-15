# Templates: sets of questions for a kind of camera

A **template** is a name, a short description of the camera view it suits, and a set of asks
(the questions, each with its answer kind and options). A template has **no video and no link**.
You use it by pasting your own camera's link: Open-Span-03 makes the stream and puts the template's
asks on it. The Templates page of the app has the four built-in templates, any you made yourself,
and, in a small separate section, the [demo clips](demos.md), which are something else (a
ready-made clip on the server).

The built-in questions are **suggestions**. They are written to the wording that works with the fast
model (one concrete, visible thing per question, nothing about who a person is), they were tried by
hand on a few real pictures (below), and **no accuracy is claimed for them**: none of the four sets
was measured on footage from that kind of camera. Look at the answers on your own camera before you
rely on one.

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
| Is the door open? | yes/no | none | |

### Driveway / parking

*A camera over a driveway, a parking space or a small car park.*

| Ask | Kind | Target | Notes |
|---|---|---|---|
| Is a car in the driveway? | yes/no | car | |
| How many vehicles are in view? | count, 0 to 10 and more | vehicle | |
| Is a person in view? | yes/no, 2 x/s | person | alert suggested: when yes, after 2 s, at most every 2 minutes |
| Is a vehicle moving? | window ask: the last 4 s of frames, 0.5 x/s | vehicle | judged over several frames, not one; see "Not measured" |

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
| Are the lights on? | yes/no | none | |
| Is the entrance door open? | yes/no | none | |

The sets are in `backend/src/openspan03/services/camera_templates.py`; every spec goes through the
domain `AskSpec`, so a built-in ask is exactly as runnable as one you typed.

### What was tried on real pictures

Two of the sets were run once on real footage with the real models (the production images of a
sandbox pointed at the model servers; the fast reader Decision-4B, the perception service and the
others as in [docs/img/README.md](img/README.md); GPU shared with other work, so nothing about speed
is claimed). I looked at the frames by eye and compared them with what the app answered at the same
moments. One run each: an indication, not a measurement.

| Set | Footage | What the app answered | Sensible? |
|---|---|---|---|
| Front door / entrance | the school entrance hall of the demo clips (MEVA, 90 s, an empty hall until a person comes in at about 58 s), every 6 s | *Is a person at the door?* no with 99 % until 54 s, 89 % at 60 s (the person is on the stairs, not at the door), then yes at 66 s (the person walks in front of the doors) to the end, 72 % at 84 s; *how many people?* 0 until 54 s, 1 from 60 s; *is a package?* no throughout (there is none); *is the door open?* no throughout (the doors look closed in every frame I looked at) | yes for all four. A hall seen from above is not a doorstep: *package* was only ever tested on "no" |
| Yard / wildlife feeder | the camera-trap photos of the demo clips (27 photos, 40 s) every 3 s | *Is an animal in view?* yes for the deer (6 to 12 s, 99 %), no for a person walking past (15 s), yes for two deer (18 s) and two chickens (24 s), yes 76 % for a very small animal far off (33 s), no for the empty path (36 and 39 s); *which animal?* deer at the deer photos, none at the person and the empty path, **no clear answer for the two chickens** (24 s, 26 %; "bird" is an option); *how many animals?* 1, 2, 2 right at 9, 18 and 24 s, no clear answer at 33 s; *is a person in view?* yes at the person (15 s, 96 %), no at all others | yes, with one miss (the chickens) and one doubtful (33 s). The yes/no state lingers about 5 s after the picture changed, as for every yes/no ask |

No asks were reworded: none was plainly wrong on these pictures. What was **not** tried: there was
no real footage of a driveway or of a shop interior, so those two sets were not run on real pictures at
all; the *package* and *door open* asks of the front door set were only ever shown "no"; no alert was
ticked, so no alert was seen to fire.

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
- **Names are unique per install**, ignoring case and spacing, and cannot be a built-in name:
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

- No built-in set was measured on footage from its kind of camera, and two were never run on real
  pictures (above). The window ask of the driveway set, "Is a vehicle moving?", has no measurement behind
  it: the benchmark has no window asks.
- No export or import of templates as a file.
- No per-user templates, and no sharing between installs.
