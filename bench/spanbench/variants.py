"""Ask-wording variants for the robot asks (bench only).

A variant rewrites the rule compiler's `AskSpec` for one question: the probe (the sentence the
model reads) and/or the option descriptions. Nothing else changes (options, letters, aggregate,
cadence), so the stored answers replay through the same tracker. `events_runner run --variant`
applies one; the winners, if any, become compile rules in `domain/ask_rules.py`.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

CONTAINMENT = re.compile(
    r"^is (?:the |a |an )?(?P<obj>.+?) (?:in|inside|into) (?:the |a |an )?(?P<cont>.+?)\?*$", re.I
)
GRIPPER = re.compile(r"\bgripper\b.*\b(closed|open)\b|\b(closed|open)\b.*\bgripper\b", re.I)

ABSTAIN_DESCRIPTION = "The frame does not show enough to tell."


def _with_descriptions(spec: Any, descriptions: dict[str, str]) -> Any:
    options = [
        o.model_copy(update={"description": descriptions.get(o.key, o.description)})
        for o in spec.options
    ]
    return spec.model_copy(update={"options": options})


def containment_options(spec: Any) -> Any:
    """\"Is X in Y?\": the yes and no options say what counts (inside, not next to or above)."""
    m = CONTAINMENT.match(spec.probe.strip())
    if not m:
        return spec
    obj, cont = m["obj"], m["cont"]
    return _with_descriptions(
        spec,
        {
            "yes": f"Yes: the {obj} is clearly inside the {cont}.",
            "no": (
                f"No: the {obj} is outside the {cont} (next to it, on it, above it or held in "
                "the gripper), or it cannot be seen."
            ),
        },
    )


def containment_probe(spec: Any) -> Any:
    """\"Is X in Y?\" asked as \"inside, not just next to it\"."""
    m = CONTAINMENT.match(spec.probe.strip())
    if not m:
        return spec
    probe = (
        f"Is the {m['obj']} inside the {m['cont']}, not just next to it, on it or held above it?"
    )
    return spec.model_copy(update={"probe": probe})


def containment_both(spec: Any) -> Any:
    return containment_options(containment_probe(spec))


def gripper_options(spec: Any) -> Any:
    """\"Is the gripper closed?\": says what closed looks like."""
    if not GRIPPER.search(spec.probe):
        return spec
    return _with_descriptions(
        spec,
        {
            "yes": "Yes: the gripper's two fingers are pressed together or clamped on an object.",
            "no": "No: the fingers are open and apart.",
            "abstain": "The gripper is out of view or too small to see.",
        },
    )


def gripper_holding(spec: Any) -> Any:
    """\"Is the gripper closed?\" asked as \"holding something or pinched shut\"."""
    if not GRIPPER.search(spec.probe):
        return spec
    return spec.model_copy(
        update={"probe": "Is the robot gripper holding an object or pinched shut?"}
    )


def both_robot(spec: Any) -> Any:
    return gripper_options(containment_both(spec))


VARIANTS: dict[str, Callable[[Any], Any]] = {
    "in-options": containment_options,
    "in-probe": containment_probe,
    "in-both": containment_both,
    "grip-options": gripper_options,
    "grip-holding": gripper_holding,
    "robot-both": both_robot,
}
