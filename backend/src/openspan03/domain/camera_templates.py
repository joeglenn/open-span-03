"""Camera templates: a name, a short description of the camera view it suits, and a set of
asks. A template has no video and no address: using one adds its asks to a stream whose link
the user pastes (docs/templates.md). Not to be confused with the demo clips, which the
`/templates` routes still serve (docs/demos.md).

Limits come from what an ask already allows: the question text is at most 500 characters
(the ask's own limit) and the spec is an ordinary `AskSpec`, validated and clamped like
every spec. A template holds at most MAX_TEMPLATE_ASKS asks, so adding one to a stream never
comes near the stream's own limit on its own.
"""

from __future__ import annotations

import unicodedata
from typing import Annotated

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

from openspan03.domain.asks import AskSpec

MAX_TEMPLATE_ASKS = 12
NAME_MAX = 80
DESCRIPTION_MAX = 500
QUESTION_MAX = 500

TemplateName = Annotated[str, Field(min_length=1, max_length=NAME_MAX)]
TemplateDescription = Annotated[str, Field(max_length=DESCRIPTION_MAX)]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class TemplateAsk(_Frozen):
    """One ask of a template: the question and its full spec (answer kind, options, target,
    per-ask localization options and, when the template suggests one, an alert rule)."""

    question: Annotated[str, Field(min_length=1, max_length=QUESTION_MAX)]
    spec: AskSpec

    @field_validator("question")
    @classmethod
    def _plain(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("the question is empty")
        return stripped


class CameraTemplate(_Frozen):
    id: str
    name: TemplateName
    description: TemplateDescription = ""
    asks: Annotated[list[TemplateAsk], Field(min_length=1, max_length=MAX_TEMPLATE_ASKS)]
    builtin: bool = False
    created_at: AwareDatetime | None = None  # None for the built-in ones
    updated_at: AwareDatetime | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        stripped = " ".join(value.split())
        if not stripped:
            raise ValueError("the name is empty")
        return stripped


def name_key(name: str) -> str:
    """What makes two names the same: case, spacing, the form a character is written in (NFKC: "ﬁ"
    and "fi", a full-width letter and its plain one) and invisible format characters (a zero-width
    space) do not count."""
    plain = "".join(c for c in unicodedata.normalize("NFKC", name) if unicodedata.category(c) != "Cf")
    return " ".join(plain.split()).casefold()
