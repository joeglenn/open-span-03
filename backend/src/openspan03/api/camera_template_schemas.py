"""Request and response bodies of the camera template routes (docs/templates.md)."""

from __future__ import annotations

from typing import Annotated, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from openspan03.api.schemas import AskOut, StreamName, StreamOut, StreamUri
from openspan03.domain.asks import AskSpec
from openspan03.domain.camera_templates import (
    DESCRIPTION_MAX,
    MAX_TEMPLATE_ASKS,
    NAME_MAX,
    QUESTION_MAX,
    CameraTemplate,
)


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CameraTemplateAskIn(_In):
    question: Annotated[str, Field(min_length=1, max_length=QUESTION_MAX)]
    spec: AskSpec | None = Field(
        default=None,
        description="The compiled spec (from POST /asks/compile, possibly edited), with its alert "
        "rule when the template suggests one. Without one the question is compiled now.",
    )


class CameraTemplateCreateIn(_In):
    name: Annotated[str, Field(min_length=1, max_length=NAME_MAX)]
    description: Annotated[str, Field(max_length=DESCRIPTION_MAX)] = ""
    asks: Annotated[list[CameraTemplateAskIn], Field(min_length=1, max_length=MAX_TEMPLATE_ASKS)]


class CameraTemplateUpdateIn(_In):
    """Only what is given changes; `asks` replaces the whole list."""

    name: Annotated[str, Field(min_length=1, max_length=NAME_MAX)] | None = None
    description: Annotated[str, Field(max_length=DESCRIPTION_MAX)] | None = None
    asks: Annotated[list[CameraTemplateAskIn], Field(min_length=1, max_length=MAX_TEMPLATE_ASKS)] | None = (
        None
    )


class CameraTemplateAskOut(BaseModel):
    question: str
    spec: AskSpec
    preview: str = Field(description="One line describing the spec (kind, cadence, target).")
    suggests_alert: bool = Field(description="The spec carries an alert rule the template suggests.")


class CameraTemplateOut(BaseModel):
    id: str
    name: str
    description: str
    builtin: bool = Field(description="Part of the application: read-only, copy it to change it.")
    asks: list[CameraTemplateAskOut]
    created_at: AwareDatetime | None = Field(description="Null for a built-in template.")
    updated_at: AwareDatetime | None

    @classmethod
    def of(cls, template: CameraTemplate, previews: list[str]) -> Self:
        return cls(
            id=template.id,
            name=template.name,
            description=template.description,
            builtin=template.builtin,
            asks=[
                CameraTemplateAskOut(
                    question=a.question,
                    spec=a.spec,
                    preview=previews[i],
                    suggests_alert=a.spec.alert is not None,
                )
                for i, a in enumerate(template.asks)
            ],
            created_at=template.created_at,
            updated_at=template.updated_at,
        )


class ApplyAskIn(_In):
    index: Annotated[int, Field(ge=0, lt=MAX_TEMPLATE_ASKS)] = Field(
        description="Position in the template's asks."
    )
    alert: bool = Field(default=False, description="Keep the alert rule the template suggests for this ask.")


class CameraTemplateApplyIn(_In):
    """Use a template: either `uri` and `name` (a new stream, not started) or `stream_id` (add
    the asks to a stream that exists). One request, one transaction: nothing is half made."""

    uri: StreamUri | None = Field(
        default=None,
        description="The camera's link (rtsp://, rtsps://, https:// or a YouTube Live link). Goes through "
        "the same checks as POST /streams.",
    )
    name: StreamName | None = Field(default=None, description="The new stream's name; needed with `uri`.")
    stream_id: Annotated[str, Field(min_length=1, max_length=64)] | None = None
    asks: Annotated[list[ApplyAskIn], Field(min_length=1, max_length=MAX_TEMPLATE_ASKS)] | None = Field(
        default=None,
        description="Which asks to use (default: all, with no alerts). Each index at most once.",
    )
    if_updated_at: AwareDatetime | None = Field(
        default=None,
        description="The template's `updated_at` as the caller saw it (null for a built-in one). If it "
        "was changed since, nothing is made (409 `resource.conflict`), so the asks added are the ones the "
        "caller looked at. Omit to skip the check.",
    )

    @model_validator(mode="after")
    def _one_target(self) -> Self:
        if (self.uri is None) == (self.stream_id is None):
            raise ValueError("give either a link (uri and name) for a new stream, or a stream_id")
        if self.uri is not None and not (self.name or "").strip():
            raise ValueError("a new stream needs a name")
        if self.stream_id is not None and self.name is not None:
            raise ValueError("name is for a new stream; an existing stream keeps its name")
        if self.asks is not None and len({a.index for a in self.asks}) != len(self.asks):
            raise ValueError("an ask index is listed twice")
        return self


class CameraTemplateApplyOut(BaseModel):
    stream: StreamOut
    created_stream: bool
    added: list[AskOut] = Field(description="The asks that were added, in order.")
    skipped: list[str] = Field(
        description="Questions not added because the stream already asks the same thing."
    )
