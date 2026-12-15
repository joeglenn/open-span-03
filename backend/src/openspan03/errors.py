"""Typed exception hierarchy. Every error the app raises on purpose derives from OpenSpan03Error.

Each class carries one HTTP status and one stable problem code (RFC 9457, see
openspan03.api.problem). Codes are part of the public API: never rename one.
`expose` says whether the message may be shown to API clients; messages of
internal errors can contain configuration details and are replaced by a title.
"""

from __future__ import annotations

import math
from typing import ClassVar


class OpenSpan03Error(Exception):
    """Root of all Open-Span-03 errors."""

    status: ClassVar[int] = 500
    code: ClassVar[str] = "internal"
    title: ClassVar[str] = "Internal error"
    expose: ClassVar[bool] = False


class ConfigError(OpenSpan03Error):
    """A setting is missing or invalid. `setting` is the environment variable name."""

    code = "config.invalid"
    title = "Invalid configuration"

    def __init__(self, setting: str, message: str) -> None:
        super().__init__(f"{setting}: {message}")
        self.setting = setting


class DatabaseUnavailable(OpenSpan03Error):
    """The database cannot be reached (down, restarting, or refusing connections)."""

    status = 503
    code = "database.unavailable"
    title = "Database unavailable"
    expose = False

    def __init__(self, message: str = "", retry_after_s: float = 5.0) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s  # sent as the Retry-After header


class SourceError(OpenSpan03Error):
    """A video source cannot be opened or stopped delivering frames.

    `reason` is a stable machine-readable cause set by the source adapter
    (for example not_found, exited, killed); the problem code stays the same.
    """

    status = 502
    code = "stream.source_unreachable"
    title = "Video source unreachable"
    expose = True

    def __init__(self, *args: object, reason: str = "unreachable") -> None:
        super().__init__(*args)
        self.reason = reason


class InferenceError(OpenSpan03Error):
    """Base of the errors talking to an inference endpoint."""

    status = 502
    code = "inference.error"
    title = "Inference error"
    expose = True


class InferenceUnavailable(InferenceError):
    status = 503
    code = "inference.unavailable"
    title = "Inference endpoint unavailable"


class InferenceTimeout(InferenceError):
    status = 504
    code = "inference.timeout"
    title = "Inference endpoint timed out"


class InferenceProtocolError(InferenceError):
    """The endpoint answered, but not in the expected shape."""

    status = 502
    code = "inference.protocol_error"
    title = "Unexpected answer from inference endpoint"


class EmbedSizePinned(InferenceError):
    """The embedding server returns vectors of another size than `OPENSPAN03_EMBED_DIM` pins. Every
    embedding would fail on it, so the embedder refuses to say it is available."""

    code = "embed.size_pinned"
    title = "Embedding size does not match the pinned size"

    def __init__(self, message: str, *, got: int = 0, pinned: int = 0) -> None:
        super().__init__(message)
        self.got, self.pinned = got, pinned

    @classmethod
    def of(cls, model: str, got: int, pinned: int) -> EmbedSizePinned:
        return cls(
            f"{model}: the embedding server returns {got}-wide vectors but OPENSPAN03_EMBED_DIM pins "
            f"{pinned}",
            got=got,
            pinned=pinned,
        )


class InferenceRefused(InferenceProtocolError):
    """The endpoint refused the request with an HTTP 4xx of its own (a model server without its
    image projector, a model name it does not know, a text-only model): asking again unchanged
    gets the same answer. The runtime counts these as a refusal, not as a malformed answer."""

    code = "inference.refused"
    title = "Inference endpoint refused the request"


class FastProviderMissing(InferenceError):
    """A stream cannot start: no fast model is configured (docs/providers.md)."""

    status = 409
    code = "provider.fast_missing"
    title = "No fast model set up"
    expose = True


class AuthRequired(OpenSpan03Error):
    status = 401
    code = "auth.required"
    title = "Authentication required"
    expose = True


class InvalidCredentials(OpenSpan03Error):
    status = 401
    code = "auth.invalid_credentials"
    title = "Invalid credentials"
    expose = True


class PermissionDenied(OpenSpan03Error):
    status = 403
    code = "auth.forbidden"
    title = "Not allowed"
    expose = True


class TokenReadOnly(PermissionDenied):
    code = "token.read_only"
    title = "Read-only token"


class RateLimited(OpenSpan03Error):
    status = 429
    code = "auth.rate_limited"
    title = "Too many attempts"
    expose = True

    def __init__(self, message: str = "too many attempts", retry_after_s: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s

    @classmethod
    def after(cls, seconds: float) -> RateLimited:
        """Locked out for `seconds` more (sent as the Retry-After header)."""
        whole = max(1, math.ceil(seconds))
        return cls(f"too many attempts; try again in {whole} s", retry_after_s=whole)


class ValidationFailed(OpenSpan03Error):
    status = 422
    code = "request.invalid"
    title = "Invalid request"
    expose = True


class FrameSizeInvalid(ValidationFailed):
    """`frame_max_side` is not one of the steps (domain/frame_side.FRAME_SIDE_STEPS)."""

    code = "stream.frame_size_invalid"
    title = "Not a picture size this app offers"


class AskCompileFailed(OpenSpan03Error):
    status = 422
    code = "ask.compile_failed"
    title = "The question could not be compiled"
    expose = True


class NotFound(OpenSpan03Error):
    status = 404
    code = "resource.not_found"
    title = "Not found"
    expose = True


class NoEvidence(OpenSpan03Error):
    """Memory holds nothing that answers the question."""

    status = 404
    code = "memory.no_evidence"
    title = "No evidence in memory"
    expose = True


class Conflict(OpenSpan03Error):
    status = 409
    code = "resource.conflict"
    title = "Conflict"
    expose = True


class LimitReached(Conflict):
    """An install-wide cap (a setting) is reached: delete something or raise the setting."""

    code = "limit.reached"
    title = "Limit reached"


class StreamLimit(LimitReached):
    code = "limit.streams"
    title = "Too many streams"


class AskLimit(LimitReached):
    code = "limit.asks"
    title = "Too many asks on this stream"


class TokenLimit(LimitReached):
    code = "limit.tokens"
    title = "Too many API tokens"


class WebhookLimit(LimitReached):
    code = "limit.webhooks"
    title = "Too many webhooks"


class CameraTemplateLimit(LimitReached):
    code = "limit.camera_templates"
    title = "Too many camera templates"


class CameraTemplateBuiltin(PermissionDenied):
    """A built-in camera template is part of the application: copy it to change it."""

    code = "camera_template.builtin"
    title = "Built-in templates cannot be changed"


class UploadTooLarge(OpenSpan03Error):
    status = 413
    code = "upload.too_large"
    title = "Upload too large"
    expose = True
