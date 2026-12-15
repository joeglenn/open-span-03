"""A seeded memory corpus: scene notes, keyframe captions and questions whose answer is a
known note (task 4.5: the expected note is in the top 3 for at least 20 queries).

Fake keyframe "JPEGs" are their caption bytes: the fake image embedder embeds them as
text, so image search runs without pixels.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

# (note text, keyframe caption)
NOTES: list[tuple[str, str]] = [
    ("A red delivery van parks at the loading dock and the driver unloads three boxes.", "van dock boxes"),
    ("A man in a yellow raincoat walks a brown dog along the fence.", "raincoat dog fence"),
    ("Two children ride bicycles across the courtyard toward the gate.", "kids bikes courtyard"),
    ("A white pickup truck backs into the garage and the door closes.", "white pickup garage"),
    ("A woman waters the tomato plants in the garden beds.", "woman hose garden"),
    ("A forklift carries a pallet of bricks to the north corner.", "forklift pallet"),
    ("The front door opens and a courier leaves a parcel on the doormat.", "courier parcel doormat"),
    ("Heavy rain falls and water pools near the drain by the steps.", "rain puddle drain"),
    ("A black cat jumps onto the recycling bin and knocks the lid off.", "black cat bin"),
    ("Snow covers the driveway and a person shovels a path to the street.", "snow shovel driveway"),
    ("A blue sedan stops at the barrier and the guard checks a badge.", "blue car barrier guard"),
    ("Smoke rises from the barbecue grill while three people eat at the table.", "grill smoke table"),
    ("A ladder leans against the wall and a worker repairs the gutter.", "ladder gutter worker"),
    ("The street lights switch on and the parking lot is empty.", "empty lot lamps"),
    ("A cyclist chains a green bike to the rack beside the entrance.", "green bike rack"),
    ("A crowd gathers around a food truck selling tacos at lunch.", "crowd food truck"),
    ("A deer crosses the lawn at dawn and disappears into the trees.", "deer lawn dawn"),
    ("The garbage truck empties the dumpster behind the kitchen.", "garbage truck dumpster"),
    ("An ambulance with flashing lights parks in front of the lobby.", "ambulance lobby lights"),
    ("A drone hovers above the roof and then flies away to the east.", "drone roof sky"),
    ("Two men carry a sofa up the stairs into the apartment.", "sofa stairs movers"),
    ("A kid kicks a soccer ball against the garage wall.", "soccer ball wall"),
    ("The window cleaner lowers a platform down the glass facade.", "window cleaner platform"),
    ("A fox sniffs around the chicken coop at night.", "fox coop night"),
]

# (question, index of the note that answers it)
QUERIES: list[tuple[str, int]] = [
    ("When did the delivery van unload boxes?", 0),
    ("Who walked a dog along the fence?", 1),
    ("Were there children on bicycles?", 2),
    ("Did a pickup truck go into the garage?", 3),
    ("Who watered the tomato plants?", 4),
    ("Where did the forklift take the pallet of bricks?", 5),
    ("Did a courier leave a parcel?", 6),
    ("Was there rain water near the drain?", 7),
    ("Did the cat knock the lid off the bin?", 8),
    ("When was snow shovelled from the driveway?", 9),
    ("Did the guard check a badge at the barrier?", 10),
    ("Was anyone using the barbecue grill?", 11),
    ("Was a worker repairing the gutter on a ladder?", 12),
    ("When was the parking lot empty under the street lights?", 13),
    ("Who locked a green bike at the rack?", 14),
    ("Was a food truck selling tacos?", 15),
    ("Did a deer cross the lawn?", 16),
    ("When did the garbage truck empty the dumpster?", 17),
    ("Did an ambulance come to the lobby?", 18),
    ("Was a drone flying over the roof?", 19),
    ("Who carried a sofa up the stairs?", 20),
    ("Did a kid kick a soccer ball?", 21),
    ("Was the window cleaner on the glass facade?", 22),
    ("Was there a fox near the chicken coop?", 23),
]

UNANSWERABLE = "Did a giraffe eat pancakes on a submarine?"

CORPUS_START = datetime(2026, 6, 1, 8, 0, tzinfo=UTC)
NOTE_STEP = timedelta(minutes=7)


def note_time(i: int) -> datetime:
    return CORPUS_START + i * NOTE_STEP
