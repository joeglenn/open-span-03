"""Model providers: where each role's model is, saved by the admin and applied at once.

A *role* is a job the app needs a model for (`fast`, `deep`, `embed`, `fast_hd`,
`perception`). A *provider* is an address, an optional bearer key and an optional model
name. The environment (`OPENSPAN03_FAST_URL`, ... and the shared key file) is the headless
preset; what the admin saves in Settings > Models is kept in the `settings` table under
the key `providers` and wins for that role:

- a role with a saved entry uses ONLY what was saved (address, key, model name); it does
  not borrow the environment's key, because the address may be another server;
- a role without one uses the environment;
- "reset to environment" deletes the saved entry;
- a saved entry with no address switches an optional role off even when the environment
  names one.

Keys are encrypted with the app's secret key (Fernet, like stream addresses and webhook
secrets) and never leave the service: views carry `has_key` only.

The address policy is NOT the camera one. Providers are set by the admin and usually sit
on private or loopback addresses, so those pass; link-local and cloud-metadata addresses,
multicast and unspecified ones are refused (an inference server never lives there) and
userinfo in the address is refused (a key belongs in the key field, not in a URL that is
logged).

A host NAME is resolved when the address is saved and again when it is tested, and the same
rules apply to every address it gives: a name that points at a link-local or metadata address
(`169.254.169.254.nip.io`) is refused with `url.rejected`. A name that does not resolve is saved
with a warning, not refused: a provider may be down when it is configured. NOT defended: a name
that answers differently later (DNS rebinding) or a server that redirects: the address is not
checked again when a request is made.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, replace
from typing import Final, Literal
from urllib.parse import SplitResult

from openspan03.adapters.inference.endpoints import (
    EndpointName,
    EndpointRegistry,
    ProviderConfig,
    environment_providers,
)
from openspan03.adapters.persistence.crypto import SecretBox
from openspan03.adapters.sources.url_policy import (
    DEFAULT_PORTS,
    WEBHOOK_SCHEMES,
    UrlPolicy,
    UrlRejected,
    display_url,
)
from openspan03.config import Settings
from openspan03.domain.model_names import MODEL_NAME
from openspan03.errors import ValidationFailed
from openspan03.metrics import EndpointState
from openspan03.ports.repositories import Store

_log = logging.getLogger(__name__)

SETTINGS_KEY: Final = "providers"
ROLES: Final[tuple[EndpointName, ...]] = ("fast", "deep", "embed", "fast_hd", "perception")
REQUIRED: Final = frozenset({"fast"})
MAX_KEY_CHARS: Final = 4096

# Admin-set addresses: private and loopback pass, metadata and the like do not.
PROVIDER_URL_POLICY: Final = UrlPolicy(WEBHOOK_SCHEMES, block_internal=True, allow_loopback=True)

Source = Literal["environment", "saved", "none"]


class _Unset:
    """Marker: the caller did not send this field (keep what is saved)."""

    def __repr__(self) -> str:
        return "UNSET"


UNSET: Final = _Unset()


def normalise_url(url: str) -> str:
    """The address as stored: policy-checked, no trailing slash, no trailing `/v1`.

    People paste `http://host:11434/v1` (the OpenAI client's base). The app adds the
    `/v1/...` paths itself, so a final `/v1` is dropped rather than doubled.
    """
    text = url.strip()
    parts: SplitResult = PROVIDER_URL_POLICY.check_literal(text)
    if parts.username is not None or parts.password is not None:
        raise ValidationFailed("the address must not contain a user name or password: use the key field")
    if parts.query or parts.fragment:
        raise ValidationFailed("the address must not contain a query or a fragment")
    path = parts.path.rstrip("/")
    if path.endswith("/v1"):
        path = path[: -len("/v1")]
    return SplitResult(parts.scheme.lower(), parts.netloc, path, "", "").geturl()


def check_model_name(model: str | None) -> str | None:
    if model is None:
        return None
    text = model.strip()
    if not text:
        return None
    if not MODEL_NAME.fullmatch(text):
        raise ValidationFailed(
            "the model name may use letters, digits and . _ : / @ + - (at most 200 characters)"
        )
    return text


def check_key(key: str | None) -> str | None:
    if key is None:
        return None
    text = key.strip()
    if not text:
        return None
    if len(text) > MAX_KEY_CHARS or re.search(r"[\x00-\x1f\x7f\s]", text):
        raise ValidationFailed("the key must be one line without spaces")
    return text


@dataclass(frozen=True, slots=True)
class ProviderView:
    """One role as the API shows it. Never holds a key."""

    role: EndpointName
    required: bool
    source: Source
    configured: bool
    url: str | None
    has_key: bool
    model: str | None  # the name the admin set (None: the server's own)
    reported_model: str | None  # what the server last reported or the effective name
    state: Literal["unknown", "ready", "warming", "down"]
    detail: str | None
    environment_url: str | None  # what the environment names for this role, key never shown
    address_warning: str | None = None  # a save only: the name did not resolve (saved anyway)


@dataclass(frozen=True, slots=True)
class _Saved:
    url: str | None
    key: str | None  # plaintext, in memory only
    model: str | None


class ProviderService:
    """Saved providers and the registry that uses them."""

    def __init__(self, store: Store, registry: EndpointRegistry, settings: Settings, box: SecretBox) -> None:
        self._store = store
        self._registry = registry
        self._settings = settings
        self._box = box
        self._lock = asyncio.Lock()  # one change at a time: a save is read, merged, written, applied
        self.policy = PROVIDER_URL_POLICY  # tests give it a resolver of their own

    async def check_address(self, url: str) -> str | None:
        """Resolve the host NAME of `url` (already through `normalise_url`) now and apply the
        provider policy to every address it gives. Raises `UrlRejected` (`url.rejected`) for a
        refused address. A name that does not resolve (or not within the lookup time) is not
        refused: the answer is a warning sentence, since a provider may be down when it is set up.
        An address written as numbers needs no lookup (`normalise_url` checked it)."""
        parts = self.policy.parse(url)
        host = parts.hostname or ""
        port = parts.port or DEFAULT_PORTS.get(parts.scheme.lower(), 0)
        try:
            await self.policy.check_host(host, port)
        except UrlRejected as exc:
            if exc.reason in ("dns", "dns_timeout"):
                return (
                    f"The name {host} could not be looked up just now, so the address could not be checked. "
                    "It is saved anyway (the server may be down); the test call looks the name up again."
                )
            raise
        return None

    # --- reading ---------------------------------------------------------------------------

    async def _load(self) -> dict[str, _Saved]:
        async with self._store.unit_of_work() as uow:
            raw = await uow.settings.get(SETTINGS_KEY)
        saved: dict[str, _Saved] = {}
        if not isinstance(raw, dict):
            return saved
        for role, entry in raw.items():
            if role not in ROLES or not isinstance(entry, dict):
                continue
            url = entry.get("url")
            token = entry.get("key_encrypted")
            key: str | None = None
            if isinstance(token, str) and token:
                try:
                    key = await self._box.adecrypt(token)
                except Exception:  # a lost secret key: the entry stays, the key is gone
                    _log.warning("provider %s: the saved key cannot be decrypted; set it again", role)
            model = entry.get("model")
            saved[role] = _Saved(
                url if isinstance(url, str) else None,
                key,
                model if isinstance(model, str) else None,
            )
        return saved

    async def _store_saved(self, saved: dict[str, _Saved]) -> None:
        raw: dict[str, dict[str, str | None]] = {}
        for role, entry in saved.items():
            raw[role] = {
                "url": entry.url,
                "key_encrypted": None if entry.key is None else await self._box.aencrypt(entry.key),
                "model": entry.model,
            }
        async with self._store.unit_of_work() as uow:
            if raw:
                await uow.settings.set(SETTINGS_KEY, raw)
            else:
                await uow.settings.delete(SETTINGS_KEY)
            await uow.commit()

    def _environment(self) -> dict[EndpointName, ProviderConfig]:
        return environment_providers(self._settings)

    def effective(self, saved: dict[str, _Saved]) -> dict[EndpointName, ProviderConfig | None]:
        """Per role the provider in force: saved wins, else the environment."""
        env = self._environment()
        out: dict[EndpointName, ProviderConfig | None] = {}
        for role in ROLES:
            entry = saved.get(role)
            if entry is None:
                out[role] = env.get(role)
            elif entry.url is None:
                out[role] = None
            else:
                out[role] = ProviderConfig(entry.url, entry.key, entry.model)
        return out

    async def current_config(self, role: EndpointName) -> ProviderConfig | None:
        """The provider in force for `role`, with its key (for the test call, never returned)."""
        return self.effective(await self._load())[role]

    # --- applying --------------------------------------------------------------------------

    async def apply_saved(self) -> None:
        """At startup: the saved providers replace the environment's for their roles."""
        async with self._lock:
            try:
                saved = await self._load()
            except Exception:  # the database is away: the environment stays in force
                _log.exception("saved providers could not be read; using the environment")
                return
            for role, config in self.effective(saved).items():
                await self._registry.apply(role, config)

    # --- views and changes -----------------------------------------------------------------

    async def views(self) -> list[ProviderView]:
        return self._views(await self._load())

    def _views(self, saved: dict[str, _Saved]) -> list[ProviderView]:
        env = self._environment()
        out: list[ProviderView] = []
        for role in ROLES:
            entry = saved.get(role)
            config = self.effective(saved)[role]
            source: Source = "saved" if entry is not None else ("environment" if role in env else "none")
            endpoint = self._registry.get(role)
            state = "unknown"
            detail = None
            reported = None
            if endpoint is not None:
                if endpoint.state is not None:
                    state = {
                        EndpointState.READY: "ready",
                        EndpointState.WARMING: "warming",
                        EndpointState.DOWN: "down",
                    }[endpoint.state]
                detail = endpoint.detail
                reported = endpoint.capabilities.model
            out.append(
                ProviderView(
                    role=role,
                    required=role in REQUIRED,
                    source=source,
                    configured=config is not None,
                    url=None if config is None else display_url(config.url),
                    has_key=config is not None and config.key is not None,
                    model=None if config is None else config.model,
                    reported_model=reported,
                    state=state,  # type: ignore[arg-type]
                    detail=detail,
                    environment_url=display_url(env[role].url) if role in env else None,
                )
            )
        return out

    async def save(
        self,
        role: EndpointName,
        *,
        url: str | None,
        key: str | _Unset | None = UNSET,
        model: str | None = None,
    ) -> ProviderView:
        """Save `role`'s provider and apply it now.

        `url=None` switches an optional role off. `key` unset keeps the saved key, but only
        when the address is the same one: a new address never receives the old key.
        """
        if role not in ROLES:
            raise ValidationFailed(f"unknown role {role!r}")
        if url is None and role in REQUIRED:
            raise ValidationFailed("the fast model is required: give an address, or reset to the environment")
        clean_url = None if url is None else normalise_url(url)
        clean_model = check_model_name(model)
        warning = None if clean_url is None else await self.check_address(clean_url)  # before the lock: DNS
        async with self._lock:
            saved = await self._load()
            before = self.effective(saved)[role]
            if isinstance(key, _Unset):
                keep = before is not None and clean_url is not None and before.url == clean_url
                clean_key = before.key if keep and before is not None else None
            else:
                clean_key = check_key(key)
            if clean_url is None:
                clean_key = None
                clean_model = None
            saved[role] = _Saved(clean_url, clean_key, clean_model)
            await self._store_saved(saved)
            await self._registry.apply(role, self.effective(saved)[role])
            view = next(v for v in self._views(saved) if v.role == role)
            return view if warning is None else replace(view, address_warning=warning)

    async def reset(self, role: EndpointName) -> ProviderView:
        """Forget the saved entry: `role` uses the environment again."""
        if role not in ROLES:
            raise ValidationFailed(f"unknown role {role!r}")
        async with self._lock:
            saved = await self._load()
            saved.pop(role, None)
            await self._store_saved(saved)
            await self._registry.apply(role, self.effective(saved)[role])
            return next(v for v in self._views(saved) if v.role == role)
