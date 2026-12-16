"""Camera templates: the four built-in ones (code, read-only) and the rules for using one.

A template is a set of asks for a kind of camera view; it carries no video. The built-in
asks are suggestions: written to the wording that works with the fast model (one concrete,
visible thing per question, nothing about who a person is), tried by hand on a few real
pictures, and NOT measured. Nothing here claims an accuracy (docs/templates.md).

The spec of each ask is built by the small helpers below (the same shape the compiler
produces and the demo clips use) and validated through the domain `AskSpec`, so a built-in
ask is exactly as runnable as one a user typed.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any, Final

from openspan03.domain.asks import Alert, AskSpec
from openspan03.domain.camera_templates import CameraTemplate, TemplateAsk, name_key

ABSTAIN: Final = {"key": "abstain", "description": "The frame does not show enough to tell."}


def _options(rows: Sequence[tuple[str, str]]) -> list[dict[str, str]]:
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    return [{"label": letters[i], "key": key, "description": text} for i, (key, text) in enumerate(rows)]


def _bool(probe: str, *, target: str | None = None, hz: float = 1.0, alert: Alert | None = None) -> AskSpec:
    options = _options([("yes", "Yes."), ("no", "No."), (ABSTAIN["key"], ABSTAIN["description"])])
    return AskSpec.model_validate(
        {
            "kind": "bool",
            "probe": probe,
            "options": options,
            "target": target,
            "cadence_hz": hz,
            "alert": None if alert is None else alert.model_dump(),
        }
    )


def _count(probe: str, *, target: str) -> AskSpec:
    rows = [("0", "None.")] + [(str(n), f"{n}.") for n in range(1, 11)]
    rows += [("11_plus", "More than 10."), (ABSTAIN["key"], ABSTAIN["description"])]
    return AskSpec.model_validate(
        {
            "kind": "count",
            "probe": probe,
            "options": _options(rows),
            "target": target,
            "aggregate": {"type": "median", "window": 5},
        }
    )


def _choice(probe: str, kinds: Sequence[tuple[str, str]], *, target: str, none: str) -> AskSpec:
    rows = [
        *kinds,
        ("none", none),
        ("something_else", "Something not listed above."),
        (ABSTAIN["key"], ABSTAIN["description"]),
    ]
    return AskSpec.model_validate(
        {
            "kind": "choice",
            "probe": probe,
            "options": _options(rows),
            "target": target,
            "aggregate": {"type": "majority", "window": 3, "min_votes": 2},
        }
    )


def _window(probe: str, *, target: str, window_s: float) -> AskSpec:
    options = _options([("yes", "Yes."), ("no", "No."), (ABSTAIN["key"], ABSTAIN["description"])])
    return AskSpec.model_validate(
        {
            "kind": "window",
            "probe": probe,
            "options": options,
            "target": target,
            "cadence_hz": 0.5,
            "context": "strip",
            "window_s": window_s,
            "aggregate": {
                "type": "hysteresis",
                "enter_p": 0.7,
                "exit_p": 0.4,
                "enter_beats": 2,
                "exit_beats": 2,
                "exit_s": None,
            },
        }
    )


def _ask(question: str, spec: AskSpec) -> TemplateAsk:
    return TemplateAsk(question=question, spec=spec)


def _builtins() -> tuple[CameraTemplate, ...]:
    person_alert = Alert(on="yes", min_duration_s=2.0, cooldown_s=120.0)
    return (
        CameraTemplate(
            id="front-door",
            name="Front door / entrance",
            description="A camera looking at a door, porch or entrance hall from a short distance.",
            builtin=True,
            asks=[
                _ask(
                    "Is a person at the door?",
                    _bool(
                        "Is a person standing at or in front of the door?",
                        target="person",
                        hz=2.0,
                        alert=person_alert,
                    ),
                ),
                _ask(
                    "How many people are in view?",
                    _count("How many people are visible in this frame?", target="person"),
                ),
                _ask(
                    "Is a package on the ground near the door?",
                    _bool(
                        "Is there a package, box or parcel on the ground or step near the door?",
                        target="package",
                    ),
                ),
            ],
        ),
        CameraTemplate(
            id="driveway",
            name="Driveway / parking",
            description=(
                "A camera over a driveway, a parking space or a small car park. These questions count every "
                "vehicle in the camera's view, including a street or car park in the background, so they "
                "suit a camera that sees only your own driveway."
            ),
            builtin=True,
            asks=[
                _ask(
                    "Is a car in the driveway?",
                    _bool("Is a car parked in the driveway or parking space?", target="car"),
                ),
                _ask(
                    "How many vehicles are in view?",
                    _count("How many vehicles are visible in this frame?", target="vehicle"),
                ),
                _ask(
                    "Is a person in view?",
                    _bool("Is a person visible in this frame?", target="person", hz=2.0, alert=person_alert),
                ),
                _ask(
                    "Is a vehicle driving?",
                    _window(
                        "Looking at these frames from the last 4 s, is any vehicle driving, with its "
                        "position changing from frame to frame? A parked vehicle is not driving.",
                        target="vehicle",
                        window_s=4.0,
                    ),
                ),
            ],
        ),
        CameraTemplate(
            id="yard",
            name="Yard / wildlife feeder",
            description="A camera looking at a garden, a yard or a bird and wildlife feeder.",
            builtin=True,
            asks=[
                _ask("Is an animal in view?", _bool("Is an animal visible in this frame?", target="animal")),
                _ask(
                    "Which animal is in view?",
                    _choice(
                        "Which animal is in this frame?",
                        [
                            ("bird", "A bird."),
                            ("squirrel", "A squirrel."),
                            ("deer", "A deer."),
                            ("raccoon", "A raccoon."),
                            ("rabbit", "A rabbit."),
                            ("cat", "A cat."),
                            ("dog", "A dog."),
                        ],
                        target="animal",
                        none="No animal in view.",
                    ),
                ),
                _ask(
                    "How many animals are in view?",
                    _count("How many animals are visible? People do not count.", target="animal"),
                ),
                _ask("Is a person in view?", _bool("Is a person visible in this frame?", target="person")),
            ],
        ),
        CameraTemplate(
            id="shop-office",
            name="Shop or office interior",
            description="A camera inside a shop, a waiting room or an office, looking along the room.",
            builtin=True,
            asks=[
                _ask(
                    "How many people are in view?",
                    _count("How many people are visible in this frame?", target="person"),
                ),
                _ask(
                    "Is anyone at the counter or desk?",
                    _bool("Is a person standing or sitting at the counter or desk?", target="person"),
                ),
            ],
        ),
    )


BUILTIN_TEMPLATES: Final[tuple[CameraTemplate, ...]] = _builtins()


def builtin(template_id: str) -> CameraTemplate | None:
    for template in BUILTIN_TEMPLATES:
        if template.id == template_id:
            return template
    return None


def builtin_name_keys() -> set[str]:
    return {name_key(t.name) for t in BUILTIN_TEMPLATES}


_SPACES = re.compile(r"\s+")


def same_wording(a: str, b: str) -> bool:
    """Two questions that read the same, ignoring case, spacing and a closing question mark."""

    def key(text: str) -> str:
        return _SPACES.sub(" ", text.strip().casefold()).rstrip("?").strip()

    return key(a) == key(b)


def spec_with_alert(spec: AskSpec, keep: bool) -> AskSpec:
    """The spec as stored on a stream: the suggested alert stays only when the user kept it."""
    if keep or spec.alert is None:
        return spec
    data: dict[str, Any] = spec.model_dump(mode="json")
    data["alert"] = None
    return AskSpec.model_validate(data)
