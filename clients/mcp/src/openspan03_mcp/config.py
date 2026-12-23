"""Settings from flags and the environment. The API token is a `Secret`: it never prints."""

from __future__ import annotations

import os
import ssl
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from openspan03_mcp.errors import OpenSpan03Error

DEFAULT_URL = "http://127.0.0.1:8600"
MAX_WAIT_S = 300.0  # the longest `wait_for` may block, whatever the caller asks
DEFAULT_WAIT_S = 30.0
FRAME_MAX_PX = 768
FRAME_MAX_PX_LIMIT = 1568
LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})


class Secret:
    """A string that hides itself in repr, str, logs and tracebacks. `reveal()` is the one way out."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "Secret('***')"

    __str__ = __repr__

    def __bool__(self) -> bool:
        return bool(self._value)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Secret) and other._value == self._value

    def __hash__(self) -> int:
        return hash(self._value)


def _read_secret_file(path: str, what: str) -> Secret:
    try:
        text = Path(path).expanduser().read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise OpenSpan03Error(f"Cannot read the {what} file {path}: {exc.strerror}") from None
    if not text:
        raise OpenSpan03Error(f"The {what} file {path} is empty.")
    return Secret(text)


@dataclass(frozen=True)
class Config:
    base_url: str = DEFAULT_URL
    token: Secret = field(default_factory=lambda: Secret(""))
    tls_verify: bool | str = True  # True, False, or the path of a CA bundle
    read_only: bool = False
    timeout_s: float = 20.0
    max_wait_s: float = MAX_WAIT_S
    frame_max_px: int = FRAME_MAX_PX
    transport: str = "stdio"  # stdio | http
    host: str = "127.0.0.1"
    port: int = 8765
    http_token: Secret = field(default_factory=lambda: Secret(""))

    @property
    def exposed(self) -> bool:
        """True when the HTTP transport listens beyond this machine."""
        return self.host not in LOOPBACK

    def ssl_context(self) -> ssl.SSLContext | bool:
        if isinstance(self.tls_verify, str):
            return ssl.create_default_context(cafile=self.tls_verify)
        if self.tls_verify:
            return True
        context = ssl.create_default_context()  # not False: websockets refuses it
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        return context

    def validate(self) -> None:
        if not self.token:
            raise OpenSpan03Error(
                "No API token. Set OPENSPAN03_API_TOKEN or OPENSPAN03_API_TOKEN_FILE, or pass --token-file."
            )
        if not self.base_url.startswith(("http://", "https://")):
            raise OpenSpan03Error("The base URL must start with http:// or https://.")
        if self.transport not in ("stdio", "http"):
            raise OpenSpan03Error("The transport must be stdio or http.")
        if self.transport == "http" and self.exposed and not self.http_token:
            raise OpenSpan03Error(
                f"Refusing to listen on {self.host} without a bearer token of its own: set "
                "OPENSPAN03_MCP_HTTP_TOKEN_FILE (or --http-token-file), or bind to 127.0.0.1."
            )
        if not 1 <= self.max_wait_s <= 3600:
            raise OpenSpan03Error("--max-wait-s must be between 1 and 3600.")
        if not 64 <= self.frame_max_px <= FRAME_MAX_PX_LIMIT:
            raise OpenSpan03Error(f"--frame-max-px must be between 64 and {FRAME_MAX_PX_LIMIT}.")


def _truthy(value: str | None) -> bool | None:
    if value is None or value == "":
        return None
    return value.strip().lower() in ("1", "true", "yes", "on")


def load_config(
    *,
    url: str | None = None,
    token_file: str | None = None,
    insecure: bool = False,
    ca_bundle: str | None = None,
    read_only: bool | None = None,
    transport: str | None = None,
    host: str | None = None,
    port: int | None = None,
    http_token_file: str | None = None,
    max_wait_s: float | None = None,
    frame_max_px: int | None = None,
    env: Mapping[str, str] | None = None,
) -> Config:
    """Flags win over the environment. Reads token files; raises OpenSpan03Error on a bad setting."""
    e = os.environ if env is None else env
    token = Secret("")
    token_path = token_file or e.get("OPENSPAN03_API_TOKEN_FILE")
    if token_path:
        token = _read_secret_file(token_path, "API token")
    elif e.get("OPENSPAN03_API_TOKEN"):
        token = Secret(e["OPENSPAN03_API_TOKEN"].strip())
    http_token = Secret("")
    http_path = http_token_file or e.get("OPENSPAN03_MCP_HTTP_TOKEN_FILE")
    if http_path:
        http_token = _read_secret_file(http_path, "HTTP bearer token")
    elif e.get("OPENSPAN03_MCP_HTTP_TOKEN"):
        http_token = Secret(e["OPENSPAN03_MCP_HTTP_TOKEN"].strip())
    verify: bool | str = True
    ca = ca_bundle or e.get("OPENSPAN03_CA_BUNDLE")
    if insecure or _truthy(e.get("OPENSPAN03_TLS_VERIFY")) is False:
        verify = False
    elif ca:
        verify = ca
    ro = read_only if read_only is not None else bool(_truthy(e.get("OPENSPAN03_MCP_READ_ONLY")))
    try:
        port_value = port if port is not None else int(e.get("OPENSPAN03_MCP_PORT") or 8765)
        wait_value = (
            max_wait_s if max_wait_s is not None else float(e.get("OPENSPAN03_MCP_MAX_WAIT_S") or MAX_WAIT_S)
        )
        px_value = (
            frame_max_px
            if frame_max_px is not None
            else int(e.get("OPENSPAN03_MCP_FRAME_MAX_PX") or FRAME_MAX_PX)
        )
    except ValueError:
        raise OpenSpan03Error("A number setting (port, max wait, frame size) is not a number.") from None
    config = Config(
        base_url=(url or e.get("OPENSPAN03_URL") or DEFAULT_URL).rstrip("/"),
        token=token,
        tls_verify=verify,
        read_only=ro,
        max_wait_s=wait_value,
        frame_max_px=px_value,
        transport=transport or e.get("OPENSPAN03_MCP_TRANSPORT") or "stdio",
        host=host or e.get("OPENSPAN03_MCP_HOST") or "127.0.0.1",
        port=port_value,
        http_token=http_token,
    )
    config.validate()
    return config
