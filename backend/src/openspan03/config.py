"""Application settings, read from OPENSPAN03_* environment variables.

The inference addresses (OPENSPAN03_FAST_URL, _DEEP_URL, _EMBED_URL, _PERCEPTION_URL and the
high-detail fast server OPENSPAN03_FAST_HD_URL) are a headless preset: the admin can save
others in Settings > Models, which win (docs/providers.md). Without a fast address the app
starts, streams refuse to start and the UI sends the user to Settings > Models.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import AnyHttpUrl, Field, TypeAdapter, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from openspan03.errors import ConfigError

ENV_PREFIX = "OPENSPAN03_"
_HTTP_URL: TypeAdapter[AnyHttpUrl] = TypeAdapter(AnyHttpUrl)


def _http_url(value: str | None) -> str | None:
    if value is None:
        return None
    _HTTP_URL.validate_python(value)  # raises ValidationError for non-http(s) or malformed URLs
    return value.rstrip("/")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix=ENV_PREFIX, extra="ignore", frozen=True)

    fast_url: str | None = None
    deep_url: str | None = None
    perception_url: str | None = None
    embed_url: str | None = None
    # Optional second fast server at a higher image-token count (docs/models.md, "High
    # detail"). Streams set to high detail send their asks there; without it they use
    # the fast endpoint and the stream reports that high detail is not in effect.
    fast_hd_url: str | None = None
    inference_key_file: Path | None = None
    database_url: str = "postgresql+asyncpg://openspan03@localhost:5432/openspan03"
    data_dir: Path = Path("/data")
    # Key that encrypts stream URIs and webhook secrets at rest; created (0600) if missing.
    secret_key_file: Path | None = None  # default: <data_dir>/secret.key
    # Send the session cookie only over HTTPS (as __Host-openspan03_session); turn on when a
    # TLS proxy is in front.
    cookie_secure: bool = False
    # Extra origins (comma separated, e.g. https://openspan03.example) whose pages may send
    # state-changing requests with the session cookie, for proxies that rewrite Host.
    trusted_origins: str = ""
    # Largest request body the API reads (bytes); larger ones get 413 upload.too_large.
    max_body_bytes: int = 1024 * 1024
    # Largest video POST /api/v1/uploads accepts (bytes), enforced while it streams to disk;
    # the route is exempt from max_body_bytes.
    max_upload_bytes: int = 2 * 1024**3
    # An uploaded video that no stream uses is deleted by the maintenance pass once it
    # is this many hours old (the form uploads first and creates the stream second, so one that
    # failed in between leaves a file behind). 0: never.
    unattached_upload_hours: float = Field(default=6.0, ge=0)
    # File holding the database password (a mounted secret), read instead of PGPASSWORD.
    database_password_file: Path | None = None
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    # How long an API request waits for the database before it answers 503
    # `database.unavailable` with Retry-After (docs/operations.md). The engine's own
    # writes and the housekeeping (rollups, retention, backups, migrations) are not limited.
    db_acquire_timeout_s: float = Field(default=5.0, gt=0)  # a connection from the pool
    db_connect_timeout_s: float = Field(default=3.0, gt=0)  # opening a new connection
    db_command_timeout_s: float = Field(default=8.0, gt=0)  # one statement, client side
    db_statement_timeout_s: float = Field(default=6.0, gt=0)  # one statement, server side
    db_lock_timeout_s: float = Field(default=4.0, gt=0)  # waiting for a lock
    # Memory (docs/memory.md). Text vector size; unset: one probe request to the embed
    # endpoint finds it.
    embed_dim: int | None = Field(default=None, ge=1)
    # Scene notes are kept this many days, then live on only inside rollups.
    memory_note_days: int = Field(default=30, ge=1)
    # Seconds between memory maintenance passes (rollups, retention).
    memory_maintenance_interval_s: float = Field(default=300.0, gt=0)
    # Notes written while the embedding service was away get their text vectors later
    # (docs/memory.md): `memory_backfill_batch` notes per request, `memory_backfill_pause_s`
    # between batches while work remains; off: they are never embedded.
    memory_backfill: bool = True
    memory_backfill_batch: int = Field(default=16, ge=1, le=256)
    memory_backfill_pause_s: float = Field(default=1.0, gt=0)
    # The data disk (docs/operations.md, "Disk space"), as percent of the volume that is free.
    # Status shows a warning under `disk_warn_free_percent`; under `disk_low_water_percent` the
    # emergency pass deletes the oldest frames first until `disk_high_water_percent` is free.
    # Frames that events or notes use are kept unless `disk_last_resort` is on.
    disk_warn_free_percent: float = Field(default=10.0, gt=0, le=50)
    disk_low_water_percent: float = Field(default=5.0, gt=0, le=50)
    disk_high_water_percent: float = Field(default=8.0, gt=0, le=50)
    disk_emergency_sweep: bool = True
    disk_last_resort: bool = False
    # Ceilings of the marks, in GB: the mark is min(percent of the volume, ceiling).
    disk_low_water_max_gb: float = Field(default=20.0, gt=0)
    disk_high_water_max_gb: float = Field(default=30.0, gt=0)
    disk_warn_max_gb: float = Field(default=50.0, gt=0)
    disk_keep_recent_hours: float = Field(
        default=24.0, ge=0
    )  # the emergency pass keeps younger frames; 0: no floor
    disk_delete_anyway: bool = False  # delete although Open-Span-03's frames cannot reach the high-water mark
    disk_pass_max_frames: int = Field(default=20_000, ge=1)
    disk_pass_max_gb: float = Field(default=10.0, gt=0)
    disk_check_s: float = Field(default=30.0, gt=0)  # between looks at the disk
    disk_age_pass_s: float = Field(default=3600.0, gt=0)  # between passes of each stream's retention_days
    # Between refreshes of the disk-use figures per stream (System page; the first one comes a
    # minute after the start). A refresh walks the frame directory and counts new rows.
    storage_usage_interval_s: float = Field(default=1800.0, ge=10)
    # Retention on live runs (docs/operations.md, "Retention"): for this many hours after this
    # version first runs, the new kinds of removal (events, localizations, kept frames and scene
    # notes of a stream's `retention_days`) only log what they would remove; 0: no grace.
    retention_grace_hours: float = Field(default=24.0, ge=0)
    # After a stream's retention is shortened (or set where it was empty), removal keeps the
    # previous setting for this many hours (the user's undo window); 0: no wait.
    retention_hold_hours: float = Field(default=24.0, ge=0)
    # Retention removes nothing at all (decisions included); it only logs what it would remove.
    retention_dry_run: bool = False
    # An alert nobody has acknowledged is kept this many days past its stream's retention (with its
    # event and picture), then removed like the rest; 0: no extra time. Streams that keep
    # everything keep every alert.
    retention_unacked_extra_days: int = Field(default=30, ge=0, le=36500)
    # Evidence thresholds of memory search: a hit is evidence when this share of the
    # query's words is in the note, or a vector is within this cosine distance.
    memory_min_text_coverage: float = Field(default=0.5, ge=0, le=1)
    memory_max_vector_distance: float = Field(default=0.6, ge=0, le=2)
    memory_max_image_distance: float = Field(default=0.7, ge=0, le=2)
    # How decisions read the option probabilities: "auto" uses llama.cpp's logit-bias
    # route when the fast endpoint is llama-server, else the portable logprobs route.
    readout_route: Literal["auto", "logit-bias", "openai-logprobs"] = "auto"
    # Live sources (docs/sources.md). Camera URLs that reach link-local (cloud metadata),
    # multicast, unspecified or reserved addresses are always refused, when saved (address
    # literals) and when ffmpeg connects (resolved names). Loopback too, unless this is on:
    # for a camera relay (restreamer) running on the same host.
    allow_loopback_sources: bool = False
    # The same for webhook targets: a receiver on this host.
    allow_loopback_webhooks: bool = False
    # Longest a camera's (or webhook's) name lookup may take when it connects; longer is a
    # `dns_timeout`, refused for this attempt and retried with the normal backoff.
    dns_timeout_s: float = Field(default=5.0, gt=0)
    # Page links (docs/webcams.md): a YouTube Live or webcam page link is looked up by the
    # optional yt-dlp resolver (`pip install 'openspan03[webcams]'`). Off: only direct stream
    # addresses work. `resolver_extractors`: comma-separated names of the sites the
    # resolver may use (yt-dlp extractor names, e.g. "youtube,twitch"); empty: all of
    # yt-dlp's site extractors (the generic page extractor is always off).
    link_resolver: bool = True
    resolver_extractors: str = ""
    resolver_max_concurrent: int = Field(default=2, ge=1, le=8)  # lookups at once, per install
    resolver_min_interval_s: float = Field(default=10.0, ge=0)  # same stream, same link
    resolver_timeout_s: float = Field(default=45.0, gt=0)  # one lookup
    resolver_preview_per_minute: int = Field(default=12, ge=1)  # POST /streams/resolve-check
    resolver_hold_s: float = Field(default=3600.0, gt=0)  # a resolved address without an expiry
    # Caps on what a signed-in client can pile up (docs/threat-model.md). Far above a home
    # install's needs; reaching one gives a coded 409 (`limit.*`) or, for sockets, close 4430.
    max_streams: int = Field(default=200, ge=1)
    max_asks_per_stream: int = Field(default=50, ge=1)
    max_api_tokens: int = Field(default=100, ge=1)
    max_webhooks: int = Field(default=50, ge=1)
    max_camera_templates: int = Field(default=100, ge=1)  # the user's own, not the built-in ones
    ws_max_per_credential: int = Field(default=32, ge=1)  # open WebSockets of one session or token
    ws_max_total: int = Field(default=256, ge=1)  # open WebSockets of the whole install
    memory_max_concurrent_searches: int = Field(default=8, ge=1)  # more: 429 `memory.busy`
    # Browser push (/ws/push/{stream}): per-frame limits and timeouts.
    push_max_bytes: int = Field(default=2 * 1024 * 1024, ge=1024, le=16 * 1024 * 1024)
    push_max_fps: float = Field(default=10.0, gt=0, le=60)
    push_burst: int = Field(default=5, ge=1, le=60)
    # Frames are scaled to at most this many pixels on the long side by every source (file,
    # camera, browser push) before any model sees them. 448 is the default; a small target
    # (an animal at the edge of a camera-trap frame) is a few pixels at that size, and
    # 896 gave much better counts and species in the benchmark (docs/benchmarks/
    # wildlife-loop.md). Larger frames cost bytes to the inference node and, on the
    # high-detail server, more image tokens: the rate was not measured.
    frame_max_side: int = Field(default=448, ge=224, le=1920)
    # The most a stream may ask for (a stream's own `frame_max_side`, docs/models.md "Picture
    # size"): an operator with a small GPU caps it here. A stream above the cap runs at the
    # cap and says so (note `capped_by_operator`). The install default is held to it too.
    frame_max_side_limit: int = Field(default=1920, ge=224, le=1920)
    push_max_width: int = Field(default=3840, ge=16, le=8192)
    push_max_height: int = Field(default=2160, ge=16, le=8192)
    # A push run stops after this long without a frame; the socket closes after push_ws_idle_s.
    push_idle_timeout_s: float = Field(default=30.0, gt=0)
    push_ws_idle_s: float = Field(default=60.0, gt=0)
    # Live preview (/ws/preview/{run}): analysis frames kept per watched run.
    preview_frames: int = Field(default=32, ge=4, le=1024)
    # Monitors (docs/operations.md): how often schedules and health are checked.
    monitor_tick_s: float = Field(default=5.0, gt=0)
    # Demo templates (docs/demos.md): the manifest (default: demos/manifest.json of the
    # source tree or image) and where fetched clips go (default: <data_dir>/demos).
    demos_manifest_file: Path | None = None
    # Starter list of public webcams (docs/webcams.md; default: demos/webcams.json).
    webcams_file: Path | None = None
    # This install's own cams: every *.json in the directory is added to the shipped list
    # (default: <data_dir>/webcams.d).
    webcams_dir: Path | None = None
    demo_clips_dir: Path | None = None
    # Background model work (file analyses, notes, ask compiles, answers from memory) beside busy cameras:
    # after this many camera calls in a row one waiting background call goes first. At the
    # default of 4 background work gets one model turn in five while it has anything
    # waiting and cameras keep four in five (docs/operations.md, "Background model work beside cameras").
    inference_batch_every: int = Field(default=4, ge=1, le=100)

    @field_validator("fast_url", "fast_hd_url", "deep_url", "perception_url", "embed_url", mode="after")
    @classmethod
    def _check_url(cls, value: str | None) -> str | None:
        try:
            return _http_url(value)
        except ValidationError as exc:
            raise ValueError("must be an http:// or https:// URL") from exc

    @model_validator(mode="after")
    def _check_disk_marks(self) -> Settings:
        if not self.disk_low_water_percent < self.disk_high_water_percent <= self.disk_warn_free_percent:
            raise ValueError(
                "disk marks must satisfy OPENSPAN03_DISK_LOW_WATER_PERCENT < "
                "OPENSPAN03_DISK_HIGH_WATER_PERCENT "
                "<= OPENSPAN03_DISK_WARN_FREE_PERCENT"
            )
        if not 0 < self.disk_low_water_max_gb < self.disk_high_water_max_gb <= self.disk_warn_max_gb:
            raise ValueError(
                "disk ceilings must satisfy OPENSPAN03_DISK_LOW_WATER_MAX_GB < "
                "OPENSPAN03_DISK_HIGH_WATER_MAX_GB "
                "<= OPENSPAN03_DISK_WARN_MAX_GB"
            )
        return self

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @field_validator("database_url", mode="after")
    @classmethod
    def _check_database_url(cls, value: str) -> str:
        if not value.startswith(("postgresql://", "postgresql+asyncpg://")):
            raise ValueError("must be a postgresql:// or postgresql+asyncpg:// URL")
        return value

    @field_validator("inference_key_file", mode="after")
    @classmethod
    def _check_key_file(cls, value: Path | None) -> Path | None:
        if value is not None and not value.is_file():
            raise ValueError("file does not exist")
        return value

    def resolver_extractor_list(self) -> tuple[str, ...]:
        return tuple(n.strip() for n in self.resolver_extractors.split(",") if n.strip())

    def trusted_origin_list(self) -> list[str]:
        return [o.strip().rstrip("/") for o in self.trusted_origins.split(",") if o.strip()]

    def database_password(self) -> str | None:
        """The database password from OPENSPAN03_DATABASE_PASSWORD_FILE, or None when not set."""
        if self.database_password_file is None:
            return None
        return self.database_password_file.read_text(encoding="utf-8").strip()

    def secret_key_path(self) -> Path:
        return self.secret_key_file or self.data_dir / "secret.key"

    def inference_key(self) -> str | None:
        """The preset bearer key for the model endpoints, or None when no key file is set or it is empty."""
        if self.inference_key_file is None:
            return None
        # An empty file means "no key": the compose file always mounts the secret file, and a
        # provider that needs no key leaves it empty.
        return self.inference_key_file.read_text(encoding="utf-8").strip() or None

    def demo_clips_path(self) -> Path:
        return self.demo_clips_dir or self.data_dir / "demos"


def load_settings() -> Settings:
    """Read settings from the environment; raise ConfigError naming the first bad setting."""
    try:
        return Settings()  # values come from the environment
    except ValidationError as exc:
        error = exc.errors()[0]
        # An error of the whole settings object (marks that must be in order) has no field.
        setting = f"{ENV_PREFIX}{str(error['loc'][0]).upper()}" if error["loc"] else f"{ENV_PREFIX}*"
        if error["type"] == "missing":
            raise ConfigError(setting, "is required but not set") from None
        message = str(error["msg"]).removeprefix("Value error, ")
        raise ConfigError(setting, f"invalid value: {message}") from None
