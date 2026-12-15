"""Request and response models of /api/v1/providers (Settings > Models)."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

ProviderRole = Literal["fast", "deep", "embed", "fast_hd", "perception"]
ProviderSource = Literal["environment", "saved", "none"]
ProviderState = Literal["unknown", "ready", "warming", "down"]


class ProviderOut(BaseModel):
    """One role. A key is never returned: `has_key` says whether one is set."""

    role: ProviderRole
    required: bool = Field(description="Only the fast model is required.")
    source: ProviderSource = Field(
        description="`saved`: set in Settings > Models and wins; `environment`: the OPENSPAN03_*_URL "
        "setting; `none`: nothing set. A saved entry without an address switches the role off."
    )
    configured: bool
    url: str | None = Field(description="Without user, query or fragment.")
    has_key: bool
    model: str | None = Field(
        description="The model name the admin set, sent as `model`; null: the server's own."
    )
    reported_model: str | None = Field(
        description="Untrusted text: the name in force or the server reported."
    )
    state: ProviderState
    detail: str | None = Field(description="Untrusted text: why the provider is warming or down.")
    environment_url: str | None = Field(
        description="What the environment names for this role (what 'reset to environment' returns to)."
    )
    address_warning: str | None = Field(
        default=None,
        description="Only in the answer to a save: the address is a name that did not resolve, so it could "
        "not be checked against the address policy now. It is saved anyway (the server may be down); the "
        "test call looks the name up again.",
    )


class ProvidersOut(BaseModel):
    providers: list[ProviderOut]


class ProviderIn(BaseModel):
    """Save a role's provider. `url: null` switches an optional role off.

    `key`: leave it out to keep the saved key (kept only while the address stays the same);
    `null` or an empty string removes it; a string sets it.
    """

    model_config = ConfigDict(extra="forbid")

    url: Annotated[str, Field(min_length=1, max_length=2048)] | None
    key: Annotated[str, Field(max_length=4096)] | None = None
    model: Annotated[str, Field(max_length=200)] | None = None


class ProviderTestIn(BaseModel):
    """What to test: the values in the form, saved or not. Leave `url` out to test what is in force.

    `key` left out: the saved key is sent only to the saved address, never to a different one.
    """

    model_config = ConfigDict(extra="forbid")

    url: Annotated[str, Field(min_length=1, max_length=2048)] | None = None
    key: Annotated[str, Field(max_length=4096)] | None = None
    model: Annotated[str, Field(max_length=200)] | None = None


class CheckOut(BaseModel):
    id: str = Field(
        description="reach, kind, model, picture, probabilities, sample, thinking, json, embedding, ..."
    )
    status: Literal["pass", "warn", "fail", "skipped"]
    text: str = Field(description="Plain words; may quote the server (untrusted text, show as text only).")


class EmbedderChangeOut(BaseModel):
    """What saving this embedder means for the memory already stored (docs/memory.md)."""

    changes: bool
    current_model: str | None
    current_dim: int | None
    note: str


class ProviderTestOut(BaseModel):
    role: ProviderRole
    ok: bool = Field(description="Nothing failed; warnings may remain.")
    code: str | None = Field(description="The first failure's reason code, e.g. unreachable, key_refused.")
    advice: str | None = Field(description="One sentence on what to do about `code` (or about a warning).")
    server_kind: Literal["llama_cpp", "openai_compatible", "perception", "unknown"]
    models: list[str] = Field(description="Model ids the server lists. Untrusted text.")
    model_used: str | None
    readout_route: str | None = Field(
        description="fast roles: `logit-bias` (llama.cpp) or `openai-logprobs` (generic) for real decisions."
    )
    embed_dim: int | None
    detectors: list[str]
    heatmaps: bool | None
    checks: list[CheckOut]
    embedder_change: EmbedderChangeOut | None = None
