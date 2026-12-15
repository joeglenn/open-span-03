"""Heuristic ask compiler and the fixed rules over the deep model's proposal (plan 2.4).

`heuristic_spec` turns a question into a runnable AskSpec from its wording alone:
"Is/Are/Does/Can ...?" -> bool, "How many ...?" -> count, "Which/What/Where/Who ...?" ->
choice, "Has/Did X happen ...?" -> an instantaneous probe plus a latched aggregate, and
progress/trend/direction wording -> a window ask over a strip of recent frames.

"or" in a question: "Is there X or other Y?" / "X or any Y" / "X or similar" and "X or Y"
where Y is a wider class of X ("a car or vehicle") ask one yes/no question about Y. Real
alternatives ("Is the light red or green?") are a choice with every word of each option;
a choice derived from a presence question ("Is there a dog or a cat?") also gets a "none"
option ("none of these"), distinct from "abstain" ("cannot tell").

`refine` takes the deep model's proposal (untrusted JSON) and keeps only what the model is
good at (probe wording, target, cadence, concrete choice options). Context, window and
latch polarity always come from the rules: the Phase 0 benchmark showed the model getting
exactly those wrong ("Has the motorcycle left?" latched on "still present"). The kind
comes from the rules too, unless the rules say they are unsure (`Analysis.kind_confidence`
under KIND_OVERRIDE_BELOW: a choice read from "A or B", a statement without a question
word, a rule failure); then the model may switch between bool, choice and count, and the
result is rebuilt by the rules for that kind and validated and clamped like any other.

Pure and deterministic: no I/O, no clock, and no input string makes it raise.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from pydantic import ValidationError

from openspan03.domain.asks import (
    DEFAULT_WINDOW_S,
    MAX_CADENCE_HZ,
    MAX_OPTIONS,
    MAX_WINDOW_S,
    MIN_CADENCE_HZ,
    AskKind,
    AskSpec,
)

MAX_QUESTION_CHARS = 300
MAX_PROBE_CHARS = 200
MAX_TARGET_CHARS = 80
MAX_TARGET_WORDS = 6
MAX_DESCRIPTION_CHARS = 160
MAX_KEY_CHARS = 40
MAX_NOTES_CHARS = 500
MIN_WINDOW_S = 2.0

ABSTAIN = "abstain"
SOMETHING_ELSE = "something_else"
NONE = "none"
ABSTAIN_DESCRIPTION = "The frame does not show enough to tell."
SOMETHING_ELSE_DESCRIPTION = "Something not listed above."
NONE_DESCRIPTION = "None of these is in view."

CADENCE_HZ: dict[str, float] = {"bool": 2.0, "count": 1.0, "choice": 1.0, "window": MIN_CADENCE_HZ}
DIRECTION_CADENCE_HZ = 0.5
DIRECTION_WINDOW_S = 10.0
ABSTAIN_BELOW = 0.55
ABSTAIN_BELOW_RANGE = (0.3, 0.8)
# Kind confidence of the rules. Under KIND_OVERRIDE_BELOW the deep model may change the
# kind (bool, choice, count only; never a latched or window ask).
KIND_OVERRIDE_BELOW = 0.6
KIND_SURE = 0.9
KIND_FIXED = 1.0  # events (latched) and windows: never changed
KIND_WIDENED = 0.8  # "X or other Y": one yes/no question
KIND_ALTERNATIVES = 0.5  # "A or B" read as a choice
KIND_STATEMENT = 0.5  # no question word
KIND_FALLBACK = 0.3  # a rule failed; asked as written
OVERRIDABLE_KINDS: tuple[AskKind, ...] = ("bool", "choice", "count")

GENERIC_PROBE = "Is anything notable happening in this frame?"
PLACEHOLDER_NOTE = "Options are placeholders from the wording: edit them, or compile with a sample frame."
EVENT_NOTE = (
    "Latched: set when a check sees it; something that happens between checks or out of view is missed."
)

Option = tuple[str, str]  # (key, description)


class ProposalRejected(ValueError):
    """The deep model's proposal cannot be used; the caller falls back to the heuristic spec."""


@dataclass(frozen=True, slots=True)
class Analysis:
    """What the rules read from a question."""

    question: str  # cleaned and capped
    spec: AskSpec
    warnings: tuple[str, ...] = ()
    fixed_probe: bool = False  # event and window probes: the model may not reword them
    fixed_options: bool = False  # options the user wrote ("A or B", "(x, y, z)")
    kind_confidence: float = KIND_SURE  # under KIND_OVERRIDE_BELOW the model may change the kind
    presence: bool = False  # "is there A or B": a choice needs a "none" option


@dataclass(frozen=True, slots=True)
class Refined:
    spec: AskSpec
    warnings: tuple[str, ...] = ()


# --- Text helpers ------------------------------------------------------------------------

_PUNCT_MAP = str.maketrans(
    {"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u00bf": " ", "\u00a1": " "}
)


def clean_text(text: str, limit: int) -> tuple[str, bool]:
    """NFKC, no control or invisible characters, single spaces, at most `limit` characters
    (cut at a word boundary). Returns (text, was_cut)."""
    raw = unicodedata.normalize("NFKC", text[: limit * 4]).translate(_PUNCT_MAP)
    chars: list[str] = []
    for ch in raw:
        category = unicodedata.category(ch)
        if category == "Cf":  # zero-width and direction marks
            continue
        chars.append(" " if category[0] in "CZ" else ch)
    out = " ".join("".join(chars).split())
    cut = len(text) > limit * 4
    if len(out) > limit:
        cut = True
        head = out[:limit]
        out = head.rsplit(" ", 1)[0] if " " in head else head
    return out, cut


def normalise_question(question: str) -> str:
    """The cache key form of a question: cleaned, capped, lower case."""
    return clean_text(question, MAX_QUESTION_CHARS)[0].lower()


def slugify(text: str) -> str:
    """A stable option key: ASCII letters, digits and underscores, at most 40 characters."""
    folded = unicodedata.normalize("NFKD", text[:200])
    stripped = "".join(ch for ch in folded if not unicodedata.combining(ch))
    ascii_text = stripped.encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "_", ascii_text.lower()).strip("_")
    return slug[:MAX_KEY_CHARS].strip("_")


def _sentence(text: str) -> str:
    text = text.strip()
    return text[:1].upper() + text[1:] if text else text


def _lower_first(text: str) -> str:
    """Lower-case the first letter unless the first word looks like a name or acronym."""
    return text[:1].lower() + text[1:] if text[1:2].islower() or len(text) < 2 else text


def _describe(text: str) -> str:
    desc = _sentence(text.replace("_", " "))
    return desc if desc.endswith(".") else desc + "."


# --- Lexicon -----------------------------------------------------------------------------


def _words(text: str) -> list[str]:
    return text.split()


_WORD = re.compile(r"[^\W_]+(?:['-][^\W_]+)*")
_AUX = frozenset(
    _words(
        "is are am was were be been being do does did can could will would should shall may might must "
        "has have had"
    )
)
_BOOL_START = frozenset(_words("is are am was were does do can could will would should shall may might must"))
_EVENT_START = frozenset({"has", "have", "had", "did"})
_CHOICE_START = frozenset({"which", "what", "where", "who", "whose", "whom"})
_PREPS = frozenset(
    _words(
        "in on at of from to into onto with without near by under over behind above below beneath inside "
        "outside through across along around toward towards off between beside next against for during "
        "about up down out away past like than"
    )
)
_HARD_STOP = (
    _AUX
    | _PREPS
    | frozenset(
        _words(
            "or but that which who while when if whether because so then not no still now currently right "
            "already ever yet just also really actually again here there"
        )
    )
)
_DET = frozenset(
    _words(
        "the a an any some this that these those my your his her its our their both all every each another"
    )
)
_POSSESSIVE = frozenset({"my", "your", "his", "her", "its", "our", "their"})
_PLURAL_DET = frozenset(
    _words("these those both all two three four five six seven eight nine ten many several")
)
_PERSON_WORDS = frozenset(_words("he she they him them someone somebody anyone anybody everyone everybody"))
_NO_TARGET = frozenset(
    _words("it this that anything something everything nothing nobody noone there here i we you me us")
)
_VAGUE_NOUNS = frozenset({"thing", "things", "one", "ones", "object", "objects", "item", "items", "stuff"})
_SCENE_CROWD = frozenset({"crowded", "busy", "packed", "deserted"})
_STATE_ADJ = frozenset(
    _words(
        "open closed shut empty full crowded busy packed deserted asleep awake lit dark bright visible "
        "present missing gone alone upright ok okay broken ajar locked unlocked wet dry clean dirty "
        "safe ready"
    )
)
_COLOURS = ("white", "black", "grey", "silver", "red", "blue", "green", "yellow", "orange", "brown")
_COLOUR_WORDS = frozenset((*_COLOURS, "gray", "pink", "purple"))
_ING_NOUNS = frozenset(
    _words(
        "thing something anything nothing everything building ceiling ring king string wing swing painting "
        "clothing railing morning evening parking sling spring sibling pudding awning wedding dumpling "
        "seedling earring lighting stuffing filling icing frosting housing landing booking"
    )
)
_ED_NOUNS = frozenset(
    _words(
        "red bed shed sled seed need speed feed weed hundred sacred naked wicked wed steed reed breed creed "
        "greed tweed deed med bred"
    )
)
_IRREGULAR_ING = {
    "left": "leaving", "gone": "going", "went": "going", "done": "doing", "seen": "seeing", "saw": "seeing",
    "made": "making", "taken": "taking", "took": "taking", "given": "giving", "gave": "giving",
    "eaten": "eating", "ate": "eating", "fallen": "falling", "fell": "falling", "run": "running",
    "ran": "running", "come": "coming", "came": "coming", "got": "getting", "gotten": "getting",
    "put": "putting", "sat": "sitting", "stood": "standing", "brought": "bringing", "thrown": "throwing",
    "threw": "throwing", "broken": "breaking", "broke": "breaking", "written": "writing", "wrote": "writing",
    "driven": "driving", "drove": "driving", "ridden": "riding", "rode": "riding", "worn": "wearing",
    "wore": "wearing", "drunk": "drinking", "drank": "drinking", "bought": "buying", "caught": "catching",
    "held": "holding", "kept": "keeping", "lost": "losing", "found": "finding", "shut": "shutting",
    "begun": "beginning", "began": "beginning", "hidden": "hiding", "hid": "hiding", "flown": "flying",
    "flew": "flying", "swum": "swimming", "swam": "swimming", "woken": "waking", "woke": "waking",
    "fed": "feeding", "led": "leading", "spilt": "spilling", "dug": "digging", "sent": "sending",
    "spent": "spending", "built": "building", "slept": "sleeping", "swept": "sweeping",
}  # fmt: skip
_IRREGULAR = frozenset(_IRREGULAR_ING)

# Event verbs, every form (base and past). Departure verbs need no particle; motion verbs
# depart only with "away", "off" or "out".
_DEPART = frozenset(
    _words("leave left depart departed exit exited disappear disappeared vanish vanished go gone went")
)
_AWAY_MOTION = frozenset(
    _words(
        "run ran walk walked drive driven drove move moved fly flown flew wander wandered ride ridden rode "
        "swim swum swam get got gotten pull pulled head headed"
    )
)
_AWAY_PARTICLES = frozenset({"away", "off", "out"})
_ARRIVE = frozenset(
    _words(
        "arrive arrived enter entered appear appeared come came return returned show shown showed "
        "reach reached"
    )
)
_STATE_VERBS = {
    "open": "open", "opened": "open", "close": "closed", "closed": "closed", "shut": "closed",
    "lock": "locked", "locked": "locked", "unlock": "unlocked", "unlocked": "unlocked",
    "park": "parked", "parked": "parked",
}  # fmt: skip
_SWITCH_VERBS = frozenset({"turn", "turned", "switch", "switched"})
_FALL = frozenset({"fall", "fell", "fallen"})
_USE = {
    "use": "holding or using", "used": "holding or using", "hold": "holding", "held": "holding",
    "carry": "carrying", "carried": "carrying", "grab": "holding", "grabbed": "holding",
    "pick": "holding", "picked": "holding", "touch": "touching", "touched": "touching",
    "wear": "wearing", "wore": "wearing", "worn": "wearing",
}  # fmt: skip
_HAPPEN = frozenset(_words("happen happened occur occurred start started begin began begun"))
_EVENT_FORMS = (
    _DEPART | _AWAY_MOTION | _ARRIVE | _SWITCH_VERBS | _FALL | _HAPPEN | set(_STATE_VERBS) | set(_USE)
)
_HOLD_VERBS = frozenset(_words("holding carrying using wearing touching"))
_EVENT_FILLER = frozenset({"ever", "already", "just", "yet", "recently", "today", "finally"})
_SINGULAR_S = frozenset(
    _words(
        "bus glass class grass gas boss dress cross lens status chess news species series address canvas "
        "campus virus bonus circus atlas iris"
    )
)
_PLURAL_NOUNS = frozenset(_words("people children men women police mice feet teeth geese cattle sheep"))
_NUMBER_WORDS = {
    "a": 1.0, "an": 1.0, "one": 1.0, "two": 2.0, "three": 3.0, "four": 4.0, "five": 5.0, "six": 6.0,
    "ten": 10.0, "fifteen": 15.0, "twenty": 20.0, "thirty": 30.0,
}  # fmt: skip

_WINDOW_RE = re.compile(
    r"\b(?:make|makes|making|made) (?:\w+ )?progress\b|\bprogress(?:ing)?\b"
    r"|\bstill (?:working|busy|typing|writing|moving|going|cooking|reading|playing|talking|eating|cleaning"
    r"|studying)\b"
    r"|\b(?:over|in|during|for) the (?:last|past)\b"
    r"|\bgetting (?:fuller|emptier|busier|quieter|longer|shorter|bigger|smaller|worse|better|closer|further"
    r"|farther|darker|lighter|faster|slower)\b"
    r"|\bspeeding up\b|\bslowing down\b|\b(?:increasing|decreasing|growing|shrinking)\b"
)
_DIRECTION_RE = re.compile(r"^(?:which|what) (?:way|direction)\b")
_DURATION_RE = re.compile(
    r"\b(?:last|past) "
    r"(?:(\d{1,6}(?:\.\d{1,3})?|a|an|one|two|three|four|five|six|ten|fifteen|twenty|thirty) )?"
    r"(seconds?|secs?|s|minutes?|mins?|min|hours?|hrs?)\b"
)
_PAREN_RE = re.compile(r"\(([^()]{1,200})\)")
_LIST_SPLIT_RE = re.compile(r"\s*(?:,|;|/|\bor\b|\band\b)\s*")

_VOCAB: dict[str, tuple[str, ...]] = {
    "vehicle": ("car", "truck", "bus", "van", "motorcycle", "bicycle"),
    "animal": ("dog", "cat", "bird", "horse", "cow", "sheep"),
}
_ACTIVITIES = ("standing", "sitting", "walking", "running", "lying_down")
_POSITIONS = ("left", "centre", "right")
_DIRECTIONS: tuple[Option, ...] = (
    ("left", "Moving to the left."),
    ("right", "Moving to the right."),
    ("toward_camera", "Moving toward the camera."),
    ("away_from_camera", "Moving away from the camera."),
    ("not_moving", "Not moving."),
)
_CATEGORY_IS_ATTRIBUTE = frozenset(_words("colour color way direction kind type sort shape size side part"))

# "or" followed by one of these widens the question instead of adding an alternative.
_GENERALISERS = frozenset(
    _words("other another any similar else anything something anyone someone anybody somebody whatever")
)
_GENERALISER_TAIL = frozenset(_words("other else similar kind kinds type types sort sorts of"))
_NOUN_GENERALISERS = frozenset(_words("other another any some"))  # "or other <noun>"
_NOT_ALTERNATIVE = frozenset(_words("not no either so maybe what"))
_PEOPLE = "man men woman women child children kid kids boy girl adult worker guard courier driver pedestrian"
# An indefinite person as the subject ("Is someone ...", "Is a person ...") asks whether any of
# the things after it is going on: the "or" joins parts of one predicate, a yes/no question.
_INDEFINITE_PRONOUNS = frozenset(_words("someone somebody anyone anybody anything something"))
_INDEFINITE_DET = frozenset({"a", "an", "any", "some"})
_AGENT_NOUNS = frozenset(_words(f"person people {_PEOPLE}"))
_WILD = "deer fox badger rabbit squirrel bear boar raccoon coyote wolf hedgehog owl bird"
# Y in "X or Y" that names a wider class of X: one yes/no question about Y.
_HYPERNYMS: dict[str, frozenset[str]] = {
    "vehicle": frozenset(
        _words(
            "car truck lorry bus coach van motorcycle motorbike bike bicycle scooter taxi suv tractor pickup "
            "jeep minivan ambulance"
        )
    ),
    "animal": frozenset(_words(f"dog cat horse cow sheep goat pig cattle mouse rat pet {_WILD}")),
    "pet": frozenset(_words("dog cat rabbit hamster bird parrot puppy kitten")),
    "wildlife": frozenset(_words(_WILD)),
    "person": frozenset(_words(_PEOPLE)),
    "people": frozenset(_words(_PEOPLE)),
    "weapon": frozenset(_words("knife gun rifle pistol bat machete axe")),
}


def _is_ing(w: str) -> bool:
    return len(w) > 4 and w.endswith("ing") and w not in _ING_NOUNS


def _is_ed(w: str) -> bool:
    return len(w) > 3 and w.endswith("ed") and w not in _ED_NOUNS


def _soft_stop(w: str) -> bool:
    return _is_ing(w) or _is_ed(w) or w in _IRREGULAR or w in _STATE_ADJ or w in _COLOUR_WORDS


def _ing(verb: str) -> str:  # noqa: PLR0911 - one return per spelling rule
    """Present participle of a past or base form ("boarded" -> "boarding", "bark" -> "barking")."""
    if verb in _IRREGULAR_ING:
        return _IRREGULAR_ING[verb]
    if verb.endswith("ied") and len(verb) > 4:
        return verb[:-3] + "ying"
    if verb.endswith("eed"):
        return verb[:-1] + "ing"
    if verb.endswith("ed") and len(verb) > 3:
        return verb[:-2] + "ing"  # "placed" -> "placing", "stopped" -> "stopping"
    if verb.endswith("ie"):
        return verb[:-2] + "ying"
    if verb.endswith("e") and not verb.endswith(("ee", "ye", "oe")) and len(verb) > 2:
        return verb[:-1] + "ing"
    vowels = "aeiou"
    if (
        len(verb) in (3, 4)
        and verb[-1] not in vowels + "wxy"
        and verb[-2] in vowels
        and verb[-3] not in vowels
        and (len(verb) == 3 or verb[-4] not in vowels)
    ):
        return verb + verb[-1] + "ing"  # "sit" -> "sitting"
    return verb + "ing"


# --- Tokens ------------------------------------------------------------------------------


@dataclass(slots=True)
class _Tokens:
    orig: list[str]
    low: list[str]

    def text(self, start: int, end: int | None = None) -> str:
        return " ".join(self.orig[start:end])


_CONTRACTIONS = {
    "isn't": ("is", "not"), "aren't": ("are", "not"), "wasn't": ("was", "not"), "weren't": ("were", "not"),
    "doesn't": ("does", "not"), "don't": ("do", "not"), "didn't": ("did", "not"), "hasn't": ("has", "not"),
    "haven't": ("have", "not"), "can't": ("can", "not"), "won't": ("will", "not"),
}  # fmt: skip
_S_CONTRACTED = frozenset(
    {"what's", "who's", "where's", "which's", "it's", "there's", "that's", "he's", "she's"}
)


def _tokenise(text: str) -> _Tokens:
    orig: list[str] = []
    low: list[str] = []
    for word in _WORD.findall(text):
        lw = word.lower()
        if lw in _CONTRACTIONS:
            a, b = _CONTRACTIONS[lw]
            orig += [a.capitalize() if word[:1].isupper() else a, b]
            low += [a, b]
        elif lw in _S_CONTRACTED:
            orig += [word[:-2], "is"]
            low += [lw[:-2], "is"]
        else:
            orig.append(word)
            low.append(lw)
    return _Tokens(orig, low)


def _np(low: Sequence[str], start: int) -> tuple[int, int]:
    """Span [start, end) of the noun phrase that starts at `start`."""
    i = start
    content = 0
    while i < len(low) and content < MAX_TARGET_WORDS + 2:
        w = low[i]
        if w in _HARD_STOP and not (w in _DET and content == 0):
            break
        if content and _soft_stop(w):
            break
        if w not in _DET:
            content += 1
        i += 1
    return start, i


def _target(words: Sequence[str]) -> str | None:
    kept = list(words)
    while kept and kept[0] in _DET:
        kept.pop(0)
    while kept and (kept[-1] == "and" or kept[-1] in _DET):
        kept.pop()
    if not kept:
        return None
    if len(kept) == 1 and kept[0] in _PERSON_WORDS:
        return "person"
    if len(kept) == 1 and (kept[0] in _NO_TARGET or kept[0] in _VAGUE_NOUNS):
        return None
    target = " ".join(kept[:MAX_TARGET_WORDS])[:MAX_TARGET_CHARS].strip()
    return target or None


def _plural(low_np: Sequence[str]) -> bool:
    if not low_np:
        return False
    if low_np[0] in _PLURAL_DET or low_np[0] in {"they", "we", "you"}:
        return True
    head = low_np[-1]
    if head in _PLURAL_NOUNS:
        return True
    if len(head) <= 2 or head in _SINGULAR_S:
        return False
    return head.endswith("s") and not head.endswith(("ss", "us", "is"))


def _be(low_np: Sequence[str]) -> str:
    return "Are" if _plural(low_np) else "Is"


def _phrase(tokens: _Tokens, start: int, end: int) -> str:
    """Original words of a phrase; "anyone" reads "someone" in a probe."""
    if end - start == 1 and tokens.low[start] in {"anyone", "anybody"}:
        return "someone"
    return tokens.text(start, end)


def _indefinite(tokens: _Tokens, start: int, end: int) -> str:
    """The object phrase with a possessive turned into "a"/"an" ("her phone" -> "a phone")."""
    words = tokens.orig[start:end]
    if words and tokens.low[start] in _POSSESSIVE:
        rest = words[1:]
        if not rest or _plural(tokens.low[start + 1 : end]):
            return " ".join(rest)
        article = "an" if rest[0][:1].lower() in "aeiou" else "a"
        return " ".join([article, *rest])
    return " ".join(words)


# --- Spec assembly -----------------------------------------------------------------------


def _options(content: Sequence[Option], *, other: bool) -> list[dict[str, str]]:
    keyed: list[Option] = list(content)
    if other:
        keyed.append((SOMETHING_ELSE, SOMETHING_ELSE_DESCRIPTION))
    keyed.append((ABSTAIN, ABSTAIN_DESCRIPTION))
    return [
        {"label": chr(ord("A") + i), "key": key, "description": desc[:MAX_DESCRIPTION_CHARS]}
        for i, (key, desc) in enumerate(keyed)
    ]


_YES_NO: tuple[Option, ...] = (("yes", "Yes."), ("no", "No."))
_COUNT_OPTIONS: tuple[Option, ...] = (
    *((str(n), "None." if n == 0 else f"{n}.") for n in range(11)),
    ("11_plus", "More than 10."),
)


def _probe(text: str) -> str:
    body = _sentence(text.strip().rstrip("?.!,;: "))
    return (body or GENERIC_PROBE.rstrip("?"))[: MAX_PROBE_CHARS * 2] + "?"


@dataclass(slots=True)
class _Draft:
    kind: AskKind
    probe: str
    target: str | None
    content: list[Option] = field(default_factory=list)
    context: Literal["frame", "strip"] = "frame"
    cadence_hz: float | None = None
    window_s: float | None = None
    latch_on: Literal["yes", "no"] | None = None
    latch_after: Literal["yes", "no"] | None = None
    notes: str = ""
    fixed_probe: bool = False
    fixed_options: bool = False
    kind_confidence: float = KIND_SURE
    presence: bool = False  # a choice gets a "none of these" option

    def build(self) -> AskSpec:
        aggregate: dict[str, Any]
        if self.kind == "count":
            options = _options(_COUNT_OPTIONS, other=False)
            aggregate = {"type": "median", "window": 5}
        elif self.kind == "bool" or (self.kind == "window" and not self.content):
            options = _options(_YES_NO, other=False)
            if self.latch_on is not None:
                aggregate = {"type": "hysteresis", "latch": True}
            elif self.kind == "window":
                # progress and trend asks: the pre-benchmark numbers (the event benchmark covered
                # state asks only); the counts keep their meaning
                aggregate = {
                    "type": "hysteresis",
                    "enter_p": 0.70,
                    "exit_p": 0.40,
                    "enter_beats": 2,
                    "exit_beats": 2,
                }
            else:
                aggregate = {"type": "hysteresis"}
        else:
            content = [o for o in self.content if not (self.presence and o[0] == NONE)]
            if self.presence:
                content = [*content[: MAX_OPTIONS - 3], (NONE, NONE_DESCRIPTION)]
            options = _options(content[: MAX_OPTIONS - 2], other=True)
            aggregate = (
                {"type": "majority", "window": 3, "min_votes": 2}
                if self.kind == "window"
                else {"type": "majority", "window": 5, "min_votes": 3}
            )
        latch = None if self.latch_on is None else {"on": self.latch_on, "after": self.latch_after}
        return AskSpec.model_validate(
            {
                "kind": self.kind,
                "probe": self.probe[:500],
                "options": options,
                "target": self.target,
                "cadence_hz": self.cadence_hz if self.cadence_hz is not None else CADENCE_HZ[self.kind],
                "context": self.context,
                "aggregate": aggregate,
                "abstain_below": ABSTAIN_BELOW,
                "alert": None,
                "latch": latch,
                "window_s": self.window_s,
                "notes": self.notes[:MAX_NOTES_CHARS],
            }
        )


# --- The rules ---------------------------------------------------------------------------


def _subject_start(low: Sequence[str], i: int) -> int:
    """Skip "not" ("Isn't the gate closed?"), "there" and "you see" after the opening auxiliary."""
    if i < len(low) and low[i] == "not":
        i += 1
    if i < len(low) and low[i] == "there":
        return i + 1
    if i + 1 < len(low) and low[i] == "you" and low[i + 1] in {"see", "spot", "notice", "find"}:
        return i + 2
    return i


def _bool_target(low: Sequence[str], start: int) -> str | None:
    if start < len(low) and low[start] == "it":
        return None  # "Is it day or night?": about the whole scene
    s, e = _np(low, start)
    target = _target(low[s:e])
    if e < len(low) and low[e] in _SCENE_CROWD:
        return "people"  # "Is the street crowded?" is about the people in it
    if target == "person" and e < len(low) and low[e] in _HOLD_VERBS:
        os_, oe = _np(low, e + 1)
        object_target = _target(low[os_:oe])
        if object_target is not None:
            return object_target  # "Is she holding food?" -> find the food
    return target


def _window_seconds(body: str) -> float | None:
    match = _DURATION_RE.search(body)
    if match is None:
        return None
    amount_text, unit = match.group(1), match.group(2)
    if amount_text is None:
        amount = 1.0
    elif amount_text in _NUMBER_WORDS:
        amount = _NUMBER_WORDS[amount_text]
    else:
        amount = float(amount_text)
    scale = 3600.0 if unit.startswith("h") else 60.0 if unit.startswith("m") else 1.0
    return min(MAX_WINDOW_S, max(MIN_WINDOW_S, amount * scale))


def _fmt_s(seconds: float) -> str:
    return f"{seconds:g}"


def _window(tokens: _Tokens, question: str, *, direction: bool) -> _Draft:
    low = tokens.low
    body = " ".join(low)
    if direction:
        i = 3 if len(low) > 2 and low[2] in _AUX else 2
        s, e = _np(low, i)
        window_s = _window_seconds(body) or DIRECTION_WINDOW_S
        target = _target(low[s:e])
        content = list(_DIRECTIONS)
        cadence: float | None = DIRECTION_CADENCE_HZ
    else:
        window_s = _window_seconds(body) or DEFAULT_WINDOW_S
        target = _bool_target(low, _subject_start(low, 1))
        content = []
        cadence = None
    return _Draft(
        kind="window",
        probe=_probe(f"Looking at these frames from the last {_fmt_s(window_s)} s, {_lower_first(question)}"),
        target=target,
        content=content,
        context="strip",
        cadence_hz=cadence,
        window_s=window_s,
        notes=f"Judged from a strip of frames over the last {_fmt_s(window_s)} s.",
        fixed_probe=True,
        fixed_options=direction,
    )


def _count(tokens: _Tokens, question: str) -> _Draft:
    low = tokens.low
    s, e = _np(low, 2)
    while e + 1 < len(low) and low[e] == "or":  # "How many cars or trucks": one count of both
        _, after = _np(low, e + 1)
        if after == e + 1:
            break
        e = after
    probe = question if e < len(low) else f"{tokens.text(0, e)} are in view"
    return _Draft(kind="count", probe=_probe(probe), target=_target(low[s:e]))


def _listed_options(items: Sequence[str]) -> list[Option]:
    seen: dict[str, Option] = {}
    for item in items:
        words = item.split()
        while words and words[0].lower() in _DET:
            words.pop(0)
        phrase = " ".join(words)
        key = slugify(phrase)
        if key and key not in {ABSTAIN, SOMETHING_ELSE} and key not in seen:
            seen[key] = (key, _describe(phrase))
    return list(seen.values())


@dataclass(frozen=True, slots=True)
class _Or:
    """What an "or" in a question means."""

    options: list[Option]  # the alternatives (empty when widened)
    widened: bool = False  # "X or other Y", "X or Y" with Y a wider class: one yes/no question
    target: str | None = None  # the wider class, for a widened question
    presence: bool = False  # the alternatives are what the question looks for ("is there A or B")


def _segments(question: str) -> tuple[_Tokens, list[int]]:
    """Tokens of the question and the token index after every comma."""
    orig: list[str] = []
    low: list[str] = []
    bounds: list[int] = []
    for i, part in enumerate(question.split(",")):
        if i:
            bounds.append(len(low))
        tokens = _tokenise(part)
        orig += tokens.orig
        low += tokens.low
    return _Tokens(orig, low), bounds


def _singular(word: str) -> str:
    if word in _HYPERNYMS or word in _PLURAL_NOUNS:
        return word
    return word[:-1] if word.endswith("s") and len(word) > 3 and not word.endswith("ss") else word


def _subject_end(low: Sequence[str], start: int) -> int:
    """End of the subject noun phrase (stops at a determiner after its first noun)."""
    i = start
    while i < len(low) and low[i] in _DET:
        i += 1
    if i < len(low) and low[i] in _NO_TARGET:
        return i + 1
    content = 0
    while i < len(low):
        w = low[i]
        if w in _HARD_STOP or w in _DET or (content and _soft_stop(w)):
            break
        if content and i + 2 < len(low) and low[i + 1] == "or" and low[i + 2] not in _DET:
            break  # "Is the dog bigger or smaller?": "bigger" is an option, not the subject
        content += 1
        i += 1
    return i


def _left_item(  # noqa: PLR0911 - one return per option shape
    low: Sequence[str], start: int, end: int, shape: str, width: int, *, strict: bool
) -> tuple[int, int] | None:
    """The option that ends at `end` (exclusive) in [start, end), shaped like the right one."""
    if end <= start:
        return None
    if shape == "prep":
        preps = [i for i in range(start, end) if low[i] in _PREPS]
        if preps:
            return preps[-1], end
        return None if strict else (end - 1, end)
    if shape == "det":
        dets = [i for i in range(start, end - 1) if low[i] in _DET]
        if dets:
            item = (dets[-1] + 1, end)
            if strict and any(_is_ing(w) or w in _AUX or w in _PREPS for w in low[item[0] : end]):
                return None
            return item
        if strict:
            return None
    words = list(low[max(start, end - width) : end])
    if not words or any(w in _HARD_STOP for w in words):
        return None if strict else ((end - 1, end) if low[end - 1] not in _HARD_STOP else None)
    if strict and width > 1:
        return None
    return max(start, end - width), end


def _widened(low: Sequence[str], j: int, seg_start: int, k: int, subject_at: int | None) -> _Or:
    """ "X or other Y", "X or similar", "X or anything else": one yes/no question about
    Y (or about X when no noun follows)."""
    takes_noun = low[j] in _NOUN_GENERALISERS
    while j < len(low) and (low[j] in _GENERALISERS or low[j] in _GENERALISER_TAIL or low[j] == "some"):
        j += 1
    rs, re_ = _np(low, j)
    wider = _target(low[rs:re_]) if takes_noun and j < len(low) and not _soft_stop(low[j]) else None
    left = _left_item(low, seg_start, k, "det", 1, strict=False)
    left_target = _target(low[left[0] : left[1]]) if left else None
    if left is not None and subject_at is not None and left[0] <= subject_at + 1:
        left_target = _bool_target(low, subject_at) or left_target
    return _Or([], widened=True, target=wider or left_target)


def _right_option(low: Sequence[str], j: int, *, with_det: bool) -> tuple[str, int, int]:
    """Shape ("prep", "det", "bare") and span of the option after "or"."""
    if low[j] in _PREPS:
        return "prep", j, max(_np(low, j + 1)[1], j + 1)
    if with_det:
        rs, re_ = _np(low, j)
        return "det", rs, max(re_, rs + 1)
    re_ = j + 1  # "dark blue", "resting": words up to a stop word or a determiner
    while re_ < len(low) and re_ - j < MAX_TARGET_WORDS and low[re_] not in _HARD_STOP | _DET:
        re_ += 1
    return "bare", j, re_


def _earlier_items(
    low: Sequence[str], bounds: Sequence[int], shape: str, width: int
) -> list[tuple[int, int]]:
    """Options before the last comma ("A, B or C"), first to last."""
    items: list[tuple[int, int]] = []
    for b_start, b_end in reversed(list(zip([0, *bounds], bounds, strict=False))):
        item = _left_item(low, b_start, b_end, shape, width, strict=True)
        if b_start > 0 and item is None and b_end - b_start <= MAX_TARGET_WORDS:
            item = (b_start, b_end)  # a middle list item: the whole segment
        if item is None:
            break
        items.insert(0, item)
    return items


def _or_phrase(question: str, subject_at: int | None) -> _Or | None:
    """Read the first "or" of a question. `subject_at`: where the subject starts in a
    yes/no question (None for which/what/where questions: never a presence question)."""
    tokens, commas = _segments(question)
    low = tokens.low
    k = next((i for i, w in enumerate(low) if w == "or" and 0 < i < len(low) - 1), None)
    if k is None or low[k + 1] in _NOT_ALTERNATIVE:
        return None
    j = k + 1
    seg_bounds = [b for b in commas if b <= k]
    seg_start = seg_bounds[-1] if seg_bounds else 0
    if low[j] in _GENERALISERS or low[j : j + 2] == ["some", "other"]:
        return _widened(low, j, seg_start, k, subject_at)
    with_det = False
    while j < len(low) - 1 and low[j] in _DET:
        j, with_det = j + 1, True
    shape, rs, re_ = _right_option(low, j, with_det=with_det)
    width = re_ - rs
    left = _left_item(low, seg_start, k, shape, width, strict=False)
    if left is None:
        return None
    if shape == "bare" and width > 1 and subject_at is not None:
        subj_end = _subject_end(low, subject_at)
        if left[0] < subj_end < left[1]:
            left = (subj_end, left[1])  # "Is the van white or dark blue?": not "van white"
    items = [*_earlier_items(low, seg_bounds, shape, width), left]
    options = _listed_options([tokens.text(a, b) for a, b in items] + [tokens.text(rs, re_)])
    if len(options) < 2:
        return None
    left_head, right_head = _singular(low[left[1] - 1]), _singular(low[re_ - 1])
    if len(options) == 2 and right_head in _HYPERNYMS and left_head in _HYPERNYMS[right_head]:
        return _Or([], widened=True, target=_target(low[rs:re_]))
    presence = False
    if subject_at is not None:
        first = subject_at
        while first < len(low) and low[first] in _DET:
            first += 1
        presence = items[0][0] == first
    return _Or(options, presence=presence)


def _choice_content(  # noqa: PLR0911 - one return per question shape
    first: str, head: str | None, verb: str, subject: str | None
) -> tuple[list[Option], bool]:
    """Options from the question word and category; True when they are placeholders."""
    singular = head[:-1] if head and head.endswith("s") and head[:-1] in _VOCAB else head
    if head in {"colour", "color"}:
        return [(c, _describe(c)) for c in _COLOURS], False
    if singular in _VOCAB:
        return [*((v, _describe(v)) for v in _VOCAB[singular]), ("none", f"No {singular} in view.")], False
    if first == "who":
        return [("nobody", "Nobody is there.")], True
    if first == "where":
        where = [(p, f"On the {p} of the frame.") for p in _POSITIONS]
        return [*where, ("not_visible", "Not in view.")], True
    if first == "which" and head is not None:
        return [*((p, f"The one on the {p}.") for p in _POSITIONS), ("none", "None of them.")], True
    if verb == "doing" and subject is not None:
        return [(a, _describe(a)) for a in _ACTIVITIES], True
    return [("nothing", "Nothing.")], True


def _choice(tokens: _Tokens, question: str) -> _Draft:
    low = tokens.low
    first = low[0]
    paren = _PAREN_RE.search(question)
    listed = _listed_options(_LIST_SPLIT_RE.split(paren.group(1))) if paren else []
    category: list[str] = []
    i = 1
    if first in {"which", "what", "whose"} and i < len(low) and low[i] not in _AUX and low[i] not in _PREPS:
        cs, ce = _np(low, i)
        if ce < len(low) and low[ce] == "of" and ce > cs and low[ce - 1] in _CATEGORY_IS_ATTRIBUTE:
            cs, ce = _np(low, ce + 1)  # "what kind of animal"
        category = [w for w in low[cs:ce] if w not in _DET]
        i = ce
    if i < len(low) and low[i] in _AUX:
        i += 1
    s, e = _np(low, i)
    subject = _target(low[s:e])
    if subject is None and e == i and e < len(low) and low[e] in _PREPS:
        ps, pe = _np(low, e + 1)
        subject = _target(low[ps:pe])  # "What is on the laptop screen?"
    verb = low[e] if e < len(low) else ""

    head = category[-1] if category else None
    if first == "who":
        target: str | None = "person"
    elif head is not None and head not in _CATEGORY_IS_ATTRIBUTE:
        target = _target(category)
    else:
        target = subject

    alt = None if listed else _or_phrase(_PAREN_RE.sub(" ", question), None)
    alternatives = alt.options if alt is not None else []
    if alternatives and first == "which" and not category:
        target = None  # "Which is closer, the dog or the cat?": the options are the things
    if listed or alternatives:
        content, placeholder = (listed or alternatives), False
    else:
        content, placeholder = _choice_content(first, head, verb, subject)
    return _Draft(
        kind="choice",
        probe=_probe(question),
        target=target,
        content=content,
        notes=PLACEHOLDER_NOTE if placeholder else "",
        fixed_options=bool(listed or alternatives),
        kind_confidence=KIND_ALTERNATIVES if alternatives and not listed else KIND_SURE,
    )


_EXAMPLES_RE = re.compile(r"\b(?:such as|for example|for instance|including|e g)\b")
_HAPPENING_RE = re.compile(r"\b(?:happening|occurring|taking place|going on)\b")


def _one_question_or(question: str, subject_at: int) -> bool:
    """Does the first "or" of an aux question join parts of one thing asked about?

    Yes/no, whatever the number of alternatives (is any of it so?):
    - an indefinite person's predicate: "Is someone breaking in or burgling this place?",
      "Is anyone fighting or arguing?", "Is there someone in the yard or the driveway?";
    - a passive in progress: "Is the shop being robbed or looted?";
    - examples of one class: "Is there any suspicious activity, such as loitering or trespassing?";
    - "any X or Y": "Are there any cars or trucks on the street?";
    - names of an event that is happening: "Is a fight or brawl taking place?".

    A choice, because the alternatives are the subject itself ("Is a dog or a cat on the sofa?":
    which one?) or the values of one definite thing ("Is the light red or green?", "Is the
    person sitting or standing?", "Is the man wearing a hat or a helmet?"): distinct categories.
    """
    low = _segments(question)[0].low
    k = next((i for i, w in enumerate(low) if w == "or" and 0 < i < len(low) - 1), None)
    if k is None or low[k + 1] in _NOT_ALTERNATIVE or subject_at >= k:
        return False
    before, after = " ".join(low[:k]), " ".join(low[k + 1 :])
    if _EXAMPLES_RE.search(before) or _HAPPENING_RE.search(after) or "being" in low[1:k]:
        return True
    predicate = any(
        _is_ing(w) or _is_ed(w) or w in _IRREGULAR or w in _PREPS for w in low[subject_at + 1 : k]
    )
    head = low[subject_at]
    if head == "any":
        return not predicate  # an "or" inside "any X or Y"; "any car moving or parked" is a state
    nxt = low[subject_at + 1] if subject_at + 1 < len(low) else ""
    person = head in _INDEFINITE_PRONOUNS or (
        head in _INDEFINITE_DET and (nxt in _AGENT_NOUNS or _singular(nxt) in _AGENT_NOUNS)
    )
    return person and predicate


def _bool(tokens: _Tokens, question: str) -> _Draft:
    low = tokens.low
    probe = question
    if low[0] in {"was", "were"}:  # ask about now: "Was the door open?" -> "Is the door open?"
        probe = ("Is" if low[0] == "was" else "Are") + question[len(tokens.orig[0]) :]
    subject_at = _subject_start(low, 1)
    target = _bool_target(low, subject_at)
    alt = _or_phrase(question, subject_at)
    if alt is not None and alt.widened:
        return _Draft(
            kind="bool", probe=_probe(probe), target=alt.target or target, kind_confidence=KIND_WIDENED
        )
    if alt is not None and _one_question_or(question, subject_at):
        return _Draft(kind="bool", probe=_probe(probe), target=target, kind_confidence=KIND_WIDENED)
    if alt is not None:
        subject = _target(low[subject_at : _subject_end(low, subject_at)])
        return _Draft(
            kind="choice",
            probe=_probe(question),
            target=subject or target,
            content=alt.options,
            fixed_options=True,
            kind_confidence=KIND_ALTERNATIVES,
            presence=alt.presence,
        )
    return _Draft(kind="bool", probe=_probe(probe), target=target)


def _find_event_verb(low: Sequence[str], start: int, *, did: bool) -> int | None:
    content = 0
    for j in range(start, len(low)):
        w = low[j]
        if content and (w in _EVENT_FORMS or w in _IRREGULAR or (not did and _is_ed(w))):
            return j
        if w == "been" and j + 1 < len(low):
            return j + 1
        if w not in _DET:
            content += 1
    if did:  # "Did the dog bark?": the verb follows a pronoun, or a determiner and one noun
        j = start + (2 if low[start] in _DET else 1)
        return j if j < len(low) else None
    return None


def _event(tokens: _Tokens, question: str) -> _Draft:  # noqa: PLR0911, PLR0912, PLR0915 - one branch per verb class
    low = tokens.low
    did = low[0] == "did"
    if low[1:3] == ["there", "been"]:
        s, e = _np(low, 3)
        return _Draft(
            kind="bool",
            probe=_probe(f"{_be(low[s:e])} there {tokens.text(s, e)} in view right now"),
            target=_target(low[s:e]),
            latch_on="yes",
            notes=EVENT_NOTE,
            fixed_probe=True,
        )
    v = _find_event_verb(low, 1, did=did)
    if v is None:
        return _bool(tokens, question)
    passive = low[v - 1] == "been"
    subj_idx = [i for i in range(1, v - 1 if passive else v) if low[i] not in _EVENT_FILLER]
    s, e = (subj_idx[0], subj_idx[-1] + 1) if subj_idx else (1, 1)
    subject = _phrase(tokens, s, e) or "something"
    subject_target = _target(low[s:e])
    be = _be(low[s:e])
    verb = low[v]
    rest = v + 1
    while rest < len(low) and low[rest] in _EVENT_FILLER:
        rest += 1
    particle = low[rest] if rest < len(low) and low[rest] in _PREPS else None

    def latched(
        probe: str,
        target: str | None,
        notes: str = EVENT_NOTE,
        *,
        on: Literal["yes", "no"] = "yes",
        after: Literal["yes", "no"] | None = None,
    ) -> _Draft:
        return _Draft(
            kind="bool", probe=_probe(probe), target=target, latch_on=on, latch_after=after, notes=notes,
            fixed_probe=True,
        )  # fmt: skip

    if verb in _DEPART or (verb in _AWAY_MOTION and particle in _AWAY_PARTICLES):
        after = rest + (1 if particle in _AWAY_PARTICLES else 0)
        if after < len(low) and low[after] == "from":
            ps, pe = _np(low, after + 1)
            probe = f"{be} {subject} near {tokens.text(ps, pe)}"
        else:
            probe = f"{be} {subject} in view"
        notes = (
            f"Latched: set once {subject} has been in view and then is no longer in view. "
            "Being hidden behind something also counts as having left."
        )
        return latched(probe, subject_target, notes, on="no", after="yes")
    if verb in _ARRIVE:
        after = rest + (1 if particle in {"in", "back", "up"} else 0)
        if verb in {"enter", "entered", "reach", "reached"} and after < len(low) and low[after] not in _PREPS:
            ps, pe = _np(low, after)
            place = f"{'in' if verb.startswith('enter') else 'at'} {tokens.text(ps, pe)}"
        elif after < len(low) and low[after] in {"at", "in", "on", "near", "into", "to"}:
            ps, pe = _np(low, after + 1)
            prep = {"into": "in", "to": "at"}.get(low[after], low[after])
            place = f"{prep} {tokens.text(ps, pe)}"
        else:
            place = "in view"
        notes = EVENT_NOTE + " Already being there when watching starts counts as arrived."
        return latched(f"{be} {subject} {place}", subject_target, notes)
    switch = verb in _SWITCH_VERBS
    if verb in _STATE_VERBS or switch:
        obj_start = rest + (1 if switch and particle in {"on", "off"} else 0)
        os_, oe = (s, e) if passive or obj_start >= len(low) else _np(low, obj_start)
        state = _STATE_VERBS.get(verb, "on")
        if switch:
            after_obj = low[oe] if oe < len(low) else ""
            state = next((w for w in (particle, after_obj) if w in {"on", "off"}), "on")
        obj = _phrase(tokens, os_, oe) or subject
        notes = EVENT_NOTE + f" Being {state} when watching starts counts."
        return latched(f"{_be(low[os_:oe])} {obj} {state} right now", _target(low[os_:oe]), notes)
    if verb in _FALL:
        return latched(f"{be} {subject} falling or lying on the ground right now", subject_target)
    if verb in _USE:
        os_, oe = _np(low, rest + (1 if particle == "up" else 0))
        phrase = f"{_USE[verb]} {_indefinite(tokens, os_, oe)}".strip()
        notes = (
            f"Latched: each check asks whether {subject} is {phrase} at that moment; "
            "a use between checks or out of view is missed."
        )
        return latched(f"{be} {subject} {phrase} right now", _target(low[os_:oe]) or subject_target, notes)
    if verb in _HAPPEN:
        return latched(f"{be} {subject} happening right now", subject_target)
    pairs = zip(tokens.orig[rest:], low[rest:], strict=True)
    tail = " ".join(w for w, lw in pairs if lw not in _EVENT_FILLER)
    return latched(f"{be} {subject} {_ing(verb)} {tail}".strip() + " right now", subject_target)


def _no_question_word(tokens: _Tokens, question: str) -> _Draft:
    low = tokens.low
    body = _lower_first(question.rstrip("?.!,;: "))
    s, e = _np(low, 0)
    target = _target(low[s:e])
    if any(w in _AUX for w in low):  # a statement: "The door is open."
        return _Draft(kind="bool", probe=_probe(f"Is it true that {body}"), target=target,
                      notes="Read as a yes/no question.", kind_confidence=KIND_STATEMENT)  # fmt: skip
    if _is_ing(low[0]):  # "Looking at the camera?"
        return _Draft(kind="bool", probe=_probe(f"Is someone {body}"), target="person")
    lead = low[0]
    if lead in _PLURAL_DET:
        probe = f"Are {body}"
    elif lead in _DET:
        probe = f"Is {body}"
    elif _plural(low[s:e]):
        probe = f"Are there {body}"
    else:
        probe = f"Is there {'an' if lead[:1] in 'aeiou' else 'a'} {body}"
    return _Draft(kind="bool", probe=_probe(probe), target=target, kind_confidence=KIND_STATEMENT)


def _draft(question: str) -> _Draft:  # noqa: PLR0911 - one return per question shape
    tokens = _tokenise(question)
    low = tokens.low
    first = low[0]
    body = " ".join(low)
    if low[:2] in (["how", "many"], ["how", "much"]):
        return _count(tokens, question)
    if _DIRECTION_RE.search(body):
        return _window(tokens, question, direction=True)
    if (first in _BOOL_START or first in _EVENT_START) and _WINDOW_RE.search(body):
        return _window(tokens, question, direction=False)
    if first in _CHOICE_START:
        return _choice(tokens, question)
    if first in _BOOL_START:
        return _bool(tokens, question)
    if first in _EVENT_START and len(low) > 1:
        return _event(tokens, question)
    return _no_question_word(tokens, question)


def analyse(question: str) -> Analysis:
    """Read a question with the rules. Never raises."""
    cleaned, cut = clean_text(question if isinstance(question, str) else "", MAX_QUESTION_CHARS)
    warnings: list[str] = []
    if cut:
        warnings.append(f"question shortened to {MAX_QUESTION_CHARS} characters")
    if not _WORD.search(cleaned):
        warnings.append("empty question: watching for anything notable")
        generic = _Draft(kind="bool", probe=GENERIC_PROBE, target=None).build()
        return Analysis(cleaned, generic, tuple(warnings))
    try:
        draft = _draft(cleaned)
        spec = draft.build()
    except (ValueError, IndexError, KeyError) as exc:  # a rule bug must never block adding an ask
        warnings.append(f"could not read the question ({type(exc).__name__}); asking it as written")
        draft = _Draft(kind="bool", probe=_probe(cleaned), target=None, kind_confidence=KIND_FALLBACK)
        spec = draft.build()
    confidence = KIND_FIXED if draft.fixed_probe or draft.latch_on is not None else draft.kind_confidence
    return Analysis(
        cleaned, spec, tuple(warnings), draft.fixed_probe, draft.fixed_options, confidence, draft.presence
    )


def heuristic_spec(question: str) -> AskSpec:
    return analyse(question).spec


# --- Fixed rules over the deep model's proposal ------------------------------------------

_ABSTAIN_ALIASES = frozenset(
    {ABSTAIN, "unknown", "cannot_tell", "cant_tell", "unsure", "unclear", "not_sure"}
)
_OTHER_ALIASES = frozenset({SOMETHING_ELSE, "other", "others", "else", "anything_else", "none_of_these"})


def _text_field(value: object, limit: int) -> str | None:
    """A short string from the model, or None when missing, not a string or too long."""
    if not isinstance(value, str) or len(value) > limit * 2:
        return None
    text, cut = clean_text(value, limit)
    return None if cut or not text else text


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _model_options(raw: object, warnings: list[str]) -> list[Option]:
    """Content options from the model: keys slugified, reserved ones dropped, duplicates merged."""
    if not isinstance(raw, list):
        return []
    seen: set[str] = set()
    out: list[Option] = []
    duplicates = 0
    for item in raw[:200]:
        if not isinstance(item, Mapping):
            continue
        desc_raw = item.get("description")
        desc = clean_text(desc_raw, MAX_DESCRIPTION_CHARS)[0] if isinstance(desc_raw, str) else ""
        key_raw = item.get("key")
        key = slugify(key_raw) if isinstance(key_raw, str) else ""
        if not key and desc:
            key = slugify(desc)
        if not key or key in _ABSTAIN_ALIASES or key in _OTHER_ALIASES:
            continue
        if key in seen:
            duplicates += 1
            continue
        seen.add(key)
        out.append((key, desc if len(desc) >= 2 else _describe(key)))
    if duplicates:
        warnings.append(f"merged {duplicates} duplicate option key(s) from the model")
    if len(out) > MAX_OPTIONS - 2:
        warnings.append(
            f"the model proposed {len(out) + 2} options with the two the app adds; "
            f"kept the first {MAX_OPTIONS}"
        )
        out = out[: MAX_OPTIONS - 2]
    return out


def _switch_kind(
    analysis: Analysis, kind: AskKind, proposal: Mapping[str, Any], warnings: list[str]
) -> AskSpec | None:
    """The rules' spec for the kind the model chose (None: the switch is not possible)."""
    base = analysis.spec
    draft = _Draft(kind=kind, probe=base.probe, target=base.target, presence=analysis.presence)
    if kind == "choice":
        draft.content = _model_options(proposal.get("options"), warnings)
        if not draft.content:
            warnings.append(f"no usable options from the model for a choice; kept kind '{base.kind}'")
            return None
    return draft.build()


def refine(question: str, proposal: object) -> Refined:  # noqa: PLR0912, PLR0915 - one branch per field
    """The rules' spec with what the deep model may change. Raises ProposalRejected."""
    if not isinstance(proposal, Mapping):
        raise ProposalRejected("the proposal is not a JSON object")
    analysis = analyse(question)
    base = analysis.spec
    warnings = list(analysis.warnings)
    options_from_model = False

    model_kind = proposal.get("kind")
    if model_kind is not None and model_kind != base.kind:
        shown = slugify(str(model_kind)[:20]) or "?"
        switched = None
        if (
            analysis.kind_confidence < KIND_OVERRIDE_BELOW
            and base.kind in OVERRIDABLE_KINDS
            and base.latch is None
            and model_kind in OVERRIDABLE_KINDS
        ):
            switched = _switch_kind(analysis, model_kind, proposal, warnings)
        if switched is not None:
            warnings.append(
                f"kind '{model_kind}' from the model: the wording was ambiguous "
                f"(the rules read '{base.kind}')"
            )
            options_from_model = switched.kind == "choice"
            base = switched
            analysis = replace(analysis, spec=switched, fixed_options=options_from_model)
        else:
            warnings.append(f"kind '{base.kind}' comes from the wording; the model proposed '{shown}'")
    data = base.model_dump()

    if not analysis.fixed_probe:
        probe = _text_field(proposal.get("probe"), MAX_PROBE_CHARS)
        if probe is not None:
            data["probe"] = _probe(probe)
    target = _text_field(proposal.get("target"), MAX_TARGET_CHARS)
    if target is not None and len(target.split()) <= MAX_TARGET_WORDS:
        data["target"] = target.rstrip(".").lower() or base.target

    if base.kind == "choice":
        if not analysis.fixed_options and "options" in proposal:
            content = _model_options(proposal.get("options"), warnings)
            if content:
                draft = _Draft(
                    kind="choice", probe="?", target=None, content=content, presence=analysis.presence
                )
                data["options"] = [o.model_dump() for o in draft.build().options]
                if data.get("notes") == PLACEHOLDER_NOTE:
                    data["notes"] = ""
            else:
                warnings.append("no usable options from the model; kept the options from the wording")
    elif {"yes", "no"} <= {o.key for o in base.options}:
        descriptions = dict(_model_options(proposal.get("options"), []))
        data["options"] = [
            {**o, "description": descriptions.get(o["key"], o["description"])} for o in data["options"]
        ]

    if base.kind != "window":
        cadence = _number(proposal.get("cadence_hz"))
        if cadence is not None and cadence > 0:
            clamped = min(MAX_CADENCE_HZ, max(MIN_CADENCE_HZ, cadence))
            if clamped != cadence:
                warnings.append(f"cadence {cadence:g} Hz clamped to {clamped:g} Hz")
            data["cadence_hz"] = clamped
    abstain_below = _number(proposal.get("abstain_below"))
    if abstain_below is not None:
        low, high = ABSTAIN_BELOW_RANGE
        clamped = min(high, max(low, abstain_below))
        if clamped != abstain_below:
            warnings.append(f"abstain_below {abstain_below:g} clamped to {clamped:g}")
        data["abstain_below"] = clamped

    try:
        spec = AskSpec.model_validate(data)
    except ValidationError as exc:  # pragma: no cover - every field above is already bounded
        raise ProposalRejected(f"refined spec is invalid: {exc.error_count()} error(s)") from exc
    return Refined(spec, tuple(warnings))


# --- Preview line for the UI -------------------------------------------------------------


def _cadence_text(hz: float) -> str:
    if hz >= 1:
        return f"checks {round(hz, 1):g}x/s"
    return f"checks every {round(1 / hz, 1):g} s"


def preview_line(spec: AskSpec, *, can_locate: bool = True) -> str:
    """One line summarising a spec, e.g. "Yes/No · checks 2x/s · locates 'person'"."""
    keys = [o.key for o in spec.options if o.key != ABSTAIN]
    if spec.kind == "count":
        numbers = sorted(int(k) for k in keys if k.isdigit())
        head = f"Count {numbers[0]}-{numbers[-1]}" if numbers else "Count"
    elif set(keys) <= {"yes", "no"}:
        head = "Yes/No"
    else:
        head = f"One of {len(keys)}"
    if spec.latch is not None:
        head += ", latched"
    if spec.kind == "window" and spec.window_s is not None:
        head += f" over a {_fmt_s(spec.window_s)} s window"
    parts = [head, _cadence_text(spec.cadence_hz)]
    if spec.target:
        # Boxes and heatmaps need the optional perception service: say so when it is not set up.
        parts.append(
            f"locates '{spec.target}'"
            if can_locate
            else f"cannot locate '{spec.target}' (no perception service)"
        )
    return " · ".join(parts)
