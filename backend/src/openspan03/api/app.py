"""Application factory: `uvicorn --factory openspan03.api.app:create_app`."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from argon2 import PasswordHasher
from fastapi import FastAPI, HTTPException
from pydantic.json_schema import models_json_schema
from starlette.datastructures import State
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.adapters.inference.endpoints import EndpointRegistry
from openspan03.adapters.inference.memory_embedders import PerceptionImageEmbedder, RegistryTextEmbedder
from openspan03.adapters.links.ytdlp import YtdlpOptions, YtdlpResolver
from openspan03.adapters.notify.webhooks import HttpWebhookSender
from openspan03.adapters.perception.client import PerceptionHttpClient
from openspan03.adapters.persistence.crypto import SecretBox
from openspan03.adapters.persistence.db import DbLimits, ensure_decision_partitions, make_engine
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.persistence.memory_fake import InMemoryMemoryRepository
from openspan03.adapters.persistence.memory_repo import SqlMemoryRepository
from openspan03.adapters.persistence.repositories import SqlStore
from openspan03.adapters.persistence.retention_fake import InMemoryRetentionRepository
from openspan03.adapters.persistence.retention_repo import SqlRetentionRepository
from openspan03.adapters.sources.egress import EgressProxy
from openspan03.adapters.sources.ffmpeg import FfmpegOptions
from openspan03.adapters.sources.network import NetworkOptions
from openspan03.adapters.sources.push import PushHub, PushLimits
from openspan03.adapters.sources.url_policy import UrlPolicy
from openspan03.adapters.storage.disk_frames import DiskFrameStore
from openspan03.adapters.storage.guide_leftovers import remove_guide_leftovers
from openspan03.api import ws
from openspan03.api.deps import AuthGate
from openspan03.api.problem import install_problem_handlers, problem_for, problem_response
from openspan03.api.routers import (
    answers,
    asks,
    auth,
    camera_templates,
    events,
    frames,
    memory,
    monitors,
    providers,
    runs,
    streams,
    system,
    templates,
    uploads,
    webcams,
    webhooks,
)
from openspan03.api.routers.streams import FRAME_BURST, FRAME_RATE_PER_S
from openspan03.api.routers.uploads import UPLOAD_PATH
from openspan03.api.schemas import MEMORY_EVENTS, WS_MESSAGES, WS_PUSH_MESSAGES
from openspan03.clock import Clock, SystemClock
from openspan03.config import Settings, load_settings
from openspan03.domain.memory import RetentionPolicy
from openspan03.domain.models import Stream
from openspan03.errors import UploadTooLarge
from openspan03.logging import configure_logging
from openspan03.metrics import Metrics
from openspan03.ports.inference import ChatClient, DecisionBackend
from openspan03.ports.memory import ImageEmbedder, MemoryRepository, TextEmbedder
from openspan03.ports.notify import WebhookSender
from openspan03.ports.perception import PerceptionClient
from openspan03.ports.repositories import Store
from openspan03.ports.retention import RetentionRepository
from openspan03.ports.storage import FrameStore
from openspan03.services.alerts import AlertService, DispatcherConfig, WebhookDispatcher
from openspan03.services.auth import CREDENTIAL_ENDED_TOPIC, AuthService
from openspan03.services.executors import Executors
from openspan03.services.frame_retention import FrameRetention
from openspan03.services.inference_scheduler import InferenceScheduler
from openspan03.services.links import LinkService, LinkSettings
from openspan03.services.memory import MemoryConfig, MemoryDeps, MemoryService
from openspan03.services.memory_backfill import BackfillConfig, VectorBackfill
from openspan03.services.memory_retrieval import RetrievalConfig
from openspan03.services.monitors import MonitorService
from openspan03.services.preview import PreviewTap
from openspan03.services.providers import ProviderService
from openspan03.services.retention import MaintenanceConfig, MemoryMaintenance
from openspan03.services.retention_plan import RetentionPlanner
from openspan03.services.source_factory import (
    SourceFactories,
    default_source_factories,
    set_default_source_factories,
)
from openspan03.services.storage_health import StorageConfig, StorageHealth
from openspan03.services.storage_usage import StorageUsage
from openspan03.services.stream_manager import StreamManager, ask_compiler, deep_chat
from openspan03.services.stream_runtime import TERMINAL, HighDetail, RuntimeConfig, SourceFactory
from openspan03.services.thumbnails import RequestLimiter, ThumbnailCache
from openspan03.services.uploads import UploadService

MAINTENANCE_EVERY_S = 6 * 3600.0  # partitions reach two months ahead: a few runs a day is plenty
MAINTENANCE_RETRY_S = 30.0  # after a failed step (for example while the database starts)
AUDIT_RETENTION = timedelta(days=90)

_log = logging.getLogger(__name__)


AUTH_THREADS = 2  # Argon2 hashes at once: each takes ~50 ms of CPU and 64 MiB


def _sql_store(settings: Settings) -> SqlStore:
    """No I/O here: the key file is read in startup, in a worker thread (SqlStore.open).
    This store has no time limits: it is the engine's and the housekeeping's."""
    box = SecretBox(key_file=settings.secret_key_path())
    return SqlStore(make_engine(settings.database_url, password=settings.database_password()), box)


def _stores(settings: Settings, given: Store | None) -> tuple[Store, Store]:
    """(the API's store, the engine's store). The API uses a store with time limits when the app
    owns its database engine; a store handed in (tests) serves both."""
    if given is not None:
        return given, given
    work = _sql_store(settings)
    return _api_store(settings, work), work


async def _close_stores(app: FastAPI) -> None:
    await app.state.work_store.close()
    if app.state.store is not app.state.work_store:
        await app.state.store.close()


def db_limits(settings: Settings) -> DbLimits:
    return DbLimits(
        acquire_s=settings.db_acquire_timeout_s,
        connect_s=settings.db_connect_timeout_s,
        command_s=settings.db_command_timeout_s,
        statement_s=settings.db_statement_timeout_s,
        lock_s=settings.db_lock_timeout_s,
    )


def _api_store(settings: Settings, work: SqlStore) -> SqlStore:
    """The API's view of the database: its own small pool with DbLimits, so a request
    answers 503 within seconds when the database is frozen, while the engine's writes
    (`work`) keep waiting."""
    limits = db_limits(settings)
    engine = make_engine(settings.database_url, password=settings.database_password(), limits=limits)
    return work.limited(engine, limits)


async def ensure_partitions(store: Store, now: datetime) -> None:
    """Monthly partitions of `decisions` for this month and the next (PostgreSQL only)."""
    if isinstance(store, SqlStore):
        async with store.engine.begin() as conn:
            await ensure_decision_partitions(conn, now, months=2)


class Maintenance:
    """Housekeeping at startup and then periodically.

    Each step runs on its own, so one failing step (say, partitions) does not skip the
    others (say, writing the setup code). Failed steps are retried every
    MAINTENANCE_RETRY_S seconds, and /readyz reports "maintenance": "down" until they pass.
    """

    def __init__(self, app: FastAPI) -> None:
        self._app = app
        self.failed: set[str] = set()

    def _steps(self) -> list[tuple[str, Callable[[], Awaitable[object]]]]:
        state = self._app.state
        store: Store = state.work_store  # no time limits: housekeeping waits
        clock: Clock = state.clock
        auth_service: AuthService = state.auth

        async def partitions() -> None:
            await ensure_partitions(store, clock.now())

        async def sessions() -> None:
            async with store.unit_of_work() as uow:
                await uow.sessions.delete_expired(clock.now())
                await uow.commit()

        async def audit() -> None:
            async with store.unit_of_work() as uow:
                await uow.audit.delete_before(clock.now() - AUDIT_RETENTION)
                await uow.commit()

        async def limits() -> None:
            auth_service.prune_limits()

        async def uploads() -> None:
            hours = state.settings.unattached_upload_hours
            service = getattr(state, "uploads", None)  # made with the engine, after the first pass
            if hours > 0 and service is not None:
                await service.sweep_unattached(timedelta(hours=hours))

        return [
            ("partitions", partitions),
            ("sessions", sessions),
            ("audit", audit),
            ("setup_code", auth_service.ensure_setup_code),
            ("limits", limits),
            ("uploads", uploads),
        ]

    async def run_once(self) -> bool:
        """Run every step; True when all of them passed."""
        for name, step in self._steps():
            try:
                await step()
            except Exception:
                _log.exception("maintenance step %r failed; retrying in %.0f s", name, MAINTENANCE_RETRY_S)
                self.failed.add(name)
            else:
                self.failed.discard(name)
        return not self.failed

    async def run_forever(self, ok: bool) -> None:
        while True:
            await asyncio.sleep(MAINTENANCE_EVERY_S if ok else MAINTENANCE_RETRY_S)
            ok = await self.run_once()


@dataclass(frozen=True, slots=True)
class EngineOverrides:
    """Test and live-check hooks: a decision backend instead of the fast endpoint's (the
    streams then treat the endpoints as always ready) and the runtime settings."""

    decision_backend: DecisionBackend | None = None
    # With `decision_backend`: a second backend standing for the High detail server.
    high_detail_backend: DecisionBackend | None = None
    runtime_config: RuntimeConfig | None = None
    # Memory: fakes instead of the deep, embed and perception endpoints (None: from them).
    memory_chat: Callable[[], ChatClient | None] | None = None
    text_embedder: TextEmbedder | None = None
    image_embedder: ImageEmbedder | None = None
    # Alerts: a webhook sender instead of HTTP (None: HttpWebhookSender with the app's policy).
    webhook_sender: WebhookSender | None = None
    dispatcher_config: DispatcherConfig | None = None
    # Monitors: the source of a monitored stream (None: the app's source factories).
    monitor_source_factory: Callable[[Stream], SourceFactory | None] | None = None


async def _start_engine(
    app: FastAPI,
    stack: contextlib.AsyncExitStack,
    executors: Executors,
    frame_store: FrameStore | None,
    overrides: EngineOverrides,
) -> None:
    """The scheduler, the frame ring and the StreamManager, undone by `stack` on exit."""
    state = app.state
    settings: Settings = state.settings
    clock: Clock = state.clock
    scheduler = InferenceScheduler(
        clock,
        concurrency={"fast": 1, "deep": 1},
        metrics=state.metrics,
        batch_every=settings.inference_batch_every,
    )
    stack.push_async_callback(scheduler.aclose)
    await executors.run_io(remove_guide_leftovers, settings.data_dir)  # before the ring scans its directory
    frames: FrameStore
    if frame_store is not None:
        frames = frame_store
    else:  # the ring's recovery scan reads the directory: in the I/O pool
        frames = await executors.run_io(
            lambda: DiskFrameStore(settings.data_dir / "frames", clock=clock, executor=executors.io)
        )
    disk = frames if isinstance(frames, DiskFrameStore) else None
    if disk is not None:
        stack.callback(disk.close)  # the disk-use walk's own thread
    # Every analysis frame passes the preview tap on its way to the store (/ws/preview).
    frames = PreviewTap(frames, clock, keep=settings.preview_frames)
    state.preview = frames
    state.frame_store = frames
    state.scheduler = scheduler
    if overrides.decision_backend is not None:
        state.streams = StreamManager(
            scheduler=scheduler,
            backend=overrides.decision_backend,
            bus=state.bus,
            frame_store=frames,
            executors=executors,
            clock=clock,
            store=state.work_store,
            metrics=state.metrics,
            config=overrides.runtime_config,
            high_detail=(
                HighDetail(backend=overrides.high_detail_backend)
                if overrides.high_detail_backend is not None
                else None
            ),
        )
    else:
        state.streams = StreamManager.from_registry(
            state.registry,
            scheduler=scheduler,
            bus=state.bus,
            frame_store=frames,
            executors=executors,
            clock=clock,
            store=state.work_store,
            metrics=state.metrics,
            route=settings.readout_route,
            config=overrides.runtime_config,
        )
    stack.push_async_callback(state.streams.shutdown)
    _start_storage(app, stack, disk)
    state.uploads = UploadService(
        data_dir=settings.data_dir,
        store=state.store,
        executors=executors,
        clock=clock,
        max_bytes=settings.max_upload_bytes,
    )
    state.streams.alert_health = state.alerts.held_for  # a stream's health says what waits for the database
    await state.uploads.open()
    _start_memory(app, stack, executors, overrides)
    monitors = MonitorService(
        store=state.work_store,
        streams=state.streams,
        bus=state.bus,
        clock=clock,
        locks=state.watch_locks,
        tap=state.preview,
        tick_s=settings.monitor_tick_s,
        source_factory=overrides.monitor_source_factory,
    )
    state.monitors = monitors
    await monitors.start()  # enabled monitors come back now (after a restart or a crash)
    stack.push_async_callback(monitors.stop)  # first to stop: it would restart the streams


async def _start_sources(app: FastAPI, stack: contextlib.AsyncExitStack, executors: Executors) -> None:
    """The live sources' factories: one URL policy (from the settings, also used by the
    routers), the push hub (its JPEG checks in the image pool). Restored on exit."""
    settings: Settings = app.state.settings
    hub = PushHub(
        limits=PushLimits(
            max_bytes=settings.push_max_bytes,
            max_fps=settings.push_max_fps,
            burst=settings.push_burst,
            max_width=settings.push_max_width,
            max_height=settings.push_max_height,
            max_side=settings.frame_max_side,
            idle_timeout_s=settings.push_idle_timeout_s,
        ),
        executor=executors.image,
        clock=SystemClock(),  # live media time is wall-clock time, also when tests fake the app's
    )
    resolver = (
        YtdlpResolver(
            YtdlpOptions(
                timeout_s=settings.resolver_timeout_s,
                extractors=settings.resolver_extractor_list(),
                workers=settings.resolver_max_concurrent,
            )
        )
        if settings.link_resolver
        else None
    )
    links = LinkService(
        app.state.stream_policy,
        resolver,
        LinkSettings(
            max_concurrent=settings.resolver_max_concurrent,
            min_interval_s=settings.resolver_min_interval_s,
            preview_per_minute=settings.resolver_preview_per_minute,
            hold_s=settings.resolver_hold_s,
        ),
        SystemClock(),
    )
    if resolver is not None:
        stack.callback(resolver.close)  # its named worker pool (openspan03-resolve_N)
    app.state.links = links
    # ffmpeg's HTTP(S) connections (redirects, playlist entries, name lookups) go through
    # these two local proxies, which apply the URL policy to every destination.
    egress = EgressProxy(app.state.stream_policy, name="cameras")
    egress_public = EgressProxy(links.public_policy, name="pages")
    for proxy in (egress, egress_public):
        await proxy.start()
        stack.push_async_callback(proxy.aclose)
    app.state.egress = egress
    app.state.egress_public = egress_public
    if resolver is not None:  # yt-dlp's own requests (page, redirects, the site's API) too
        resolver.proxy = lambda: egress_public.url
    factories = SourceFactories(
        policy=app.state.stream_policy,
        network=NetworkOptions(max_side=settings.frame_max_side),
        file=FfmpegOptions(max_side=settings.frame_max_side),
        push_hub=hub,
        clock=SystemClock(),
        links=links,
        egress=egress,
        egress_public=egress_public,
        frame_side_limit=settings.frame_max_side_limit,
    )
    stack.callback(set_default_source_factories, default_source_factories())
    set_default_source_factories(factories)
    app.state.push_hub = hub
    app.state.source_factories = factories


async def _start_alerts(app: FastAPI, stack: contextlib.AsyncExitStack, overrides: EngineOverrides) -> None:
    """Webhook delivery and the alert rules; stopped after the streams (their last
    events still alert), the HTTP client last."""
    state = app.state
    sender: WebhookSender
    if overrides.webhook_sender is not None:
        sender = overrides.webhook_sender
    else:
        http = HttpWebhookSender(state.webhook_policy)
        stack.push_async_callback(http.aclose)
        sender = http
    dispatcher = WebhookDispatcher(
        state.work_store, sender, state.clock, overrides.dispatcher_config or DispatcherConfig()
    )
    state.webhooks = dispatcher
    dispatcher.start()
    stack.push_async_callback(dispatcher.stop)
    alerts = AlertService(
        bus=state.bus,
        store=state.work_store,
        clock=state.clock,
        dispatcher=dispatcher,
        metrics=state.metrics,
    )
    state.alerts = alerts
    await alerts.start()
    stack.push_async_callback(alerts.stop)


def storage_config(settings: Settings) -> StorageConfig:
    return StorageConfig(
        warn_free_percent=settings.disk_warn_free_percent,
        low_water_percent=settings.disk_low_water_percent,
        high_water_percent=settings.disk_high_water_percent,
        check_s=settings.disk_check_s,
        emergency=settings.disk_emergency_sweep,
        last_resort=settings.disk_last_resort,
        low_water_max_bytes=int(settings.disk_low_water_max_gb * 1e9),
        high_water_max_bytes=int(settings.disk_high_water_max_gb * 1e9),
        warn_max_bytes=int(settings.disk_warn_max_gb * 1e9),
        keep_recent_hours=settings.disk_keep_recent_hours,
        delete_anyway=settings.disk_delete_anyway,
        pass_max_frames=settings.disk_pass_max_frames,
        pass_max_bytes=int(settings.disk_pass_max_gb * 1e9),
        age_pass_s=settings.disk_age_pass_s,
    )


def _start_storage(app: FastAPI, stack: contextlib.AsyncExitStack, disk: DiskFrameStore | None) -> None:
    """The data disk's health (a full disk shows on every stream) and the passes that free frames
    by age and when space runs low (services/frame_retention.py). Only for the disk frame store."""
    state = app.state
    state.storage = None
    state.storage_usage = None
    if disk is None:
        return
    settings: Settings = state.settings
    health = StorageHealth(disk, state.clock, disk.root, storage_config(settings))
    state.storage = health
    state.streams.set_storage_health(health)

    def active_runs() -> set[str]:
        return {s.run_id for s in state.streams.statuses() if s.state not in TERMINAL}

    retention_repo = _retention_repo(state.work_store)
    retention = FrameRetention(
        disk,
        _memory_repo(state.work_store),
        health,
        state.clock,
        active_runs=active_runs,
        retention=retention_repo,
        planner=_retention_planner(app),
    )
    stack.push_async_callback(
        _cancel, asyncio.create_task(retention.run(), name="openspan03-frame-retention")
    )

    def heads() -> dict[str, int]:
        out: dict[str, int] = {}
        for s in state.streams.statuses():
            head = s.stats.get("last_t_media_ms")
            if isinstance(head, int):
                out[s.run_id] = head
        return out

    usage = StorageUsage(
        retention_repo,
        state.work_store,
        state.clock,
        files=disk,
        heads=heads,
        interval_s=settings.storage_usage_interval_s,
    )
    state.storage_usage = usage
    _connect_usage(state)
    stack.push_async_callback(_cancel, asyncio.create_task(usage.run(), name="openspan03-storage-usage"))


def _connect_usage(state: State) -> None:
    """The disk-use figures take what each retention pass removed, right after the pass (whichever
    of the two is set up second connects them)."""
    usage: StorageUsage | None = getattr(state, "storage_usage", None)
    maintenance: MemoryMaintenance | None = getattr(state, "memory_maintenance", None)
    if usage is None or maintenance is None or usage.settle in maintenance.after_pass:
        return
    usage.attach(maintenance.ledger)
    maintenance.after_pass.append(usage.settle)


def _retention_planner(app: FastAPI) -> RetentionPlanner:
    """One planner for the jobs that remove data (the maintenance pass and the frame age pass):
    they share where each stream may be cut and the clock-jump check (services.retention_plan)."""
    state = app.state
    planner: RetentionPlanner | None = getattr(state, "retention_planner", None)
    if planner is None:
        settings: Settings = state.settings
        planner = RetentionPlanner(
            state.work_store,
            _retention_repo(state.work_store),
            state.clock,
            grace_hours=settings.retention_grace_hours,
            dry_run=settings.retention_dry_run,
            slack_s=3 * settings.memory_maintenance_interval_s + 3600.0,
            unacked_extra_days=settings.retention_unacked_extra_days,
        )
        state.retention_planner = planner
    return planner


def _retention_repo(store: Store) -> RetentionRepository:
    if isinstance(store, SqlStore):
        return SqlRetentionRepository(store.engine)  # the retention job's pool: it waits, never 503s
    if isinstance(store, InMemoryStore):
        return InMemoryRetentionRepository(store)
    raise TypeError(f"no retention repository for {type(store).__name__}")


def _memory_repo(store: Store) -> MemoryRepository:
    if isinstance(store, SqlStore):
        return SqlMemoryRepository(
            store.engine, acquire_s=None if store.limits is None else store.limits.acquire_s
        )
    if isinstance(store, InMemoryStore):
        return InMemoryMemoryRepository(store)
    raise TypeError(f"no memory repository for {type(store).__name__}")


def _perception(registry: EndpointRegistry, executors: Executors) -> Callable[[], PerceptionClient | None]:
    def make() -> PerceptionClient | None:
        endpoint = registry.get("perception")
        return None if endpoint is None else PerceptionHttpClient(endpoint.client, executor=executors.image)

    return make


def _start_memory(
    app: FastAPI, stack: contextlib.AsyncExitStack, executors: Executors, overrides: EngineOverrides
) -> None:
    """Note writers following the streams (MemoryService.run) and the periodic rollup and
    retention pass (MemoryMaintenance), both stopped by `stack` before the streams."""
    state = app.state
    settings: Settings = state.settings
    registry: EndpointRegistry = state.registry
    deps = MemoryDeps(
        repo=_memory_repo(state.work_store),
        api_repo=_memory_repo(state.store) if state.store is not state.work_store else None,
        bus=state.bus,
        frame_store=state.frame_store,
        clock=state.clock,
        chat=overrides.memory_chat or deep_chat(registry),
        text_embedder=overrides.text_embedder
        or RegistryTextEmbedder(registry, dimensions=settings.embed_dim),
        image_embedder=overrides.image_embedder or PerceptionImageEmbedder(_perception(registry, executors)),
        store=state.work_store,
        scheduler=state.scheduler,
        executors=executors,
    )
    retrieval = RetrievalConfig(
        min_text_coverage=settings.memory_min_text_coverage,
        max_vector_distance=settings.memory_max_vector_distance,
        max_image_distance=settings.memory_max_image_distance,
    )
    memory = MemoryService(
        deps,
        MemoryConfig(max_concurrent_searches=settings.memory_max_concurrent_searches),
        contexts=state.streams.runtime,
        retrieval=retrieval,
    )
    state.memory = memory
    state.streams.note_stats = memory.note_stats  # a run's stats show what its note writer skipped
    state.streams.on_forget.append(memory.forget_stream)
    state.streams.on_forget.append(state.alerts.forget_stream)
    state.streams.on_asks.append(state.alerts.follow_asks)
    state.text_embedder = (
        deps.text_embedder
    )  # the embedder in use (Settings > Models says what a change means)
    state.memory_repo = deps.repo
    state.memory_maintenance = MemoryMaintenance(
        deps,
        MaintenanceConfig(
            policy=RetentionPolicy(note_days=settings.memory_note_days),
            interval_s=settings.memory_maintenance_interval_s,
            grace_hours=settings.retention_grace_hours,
            dry_run=settings.retention_dry_run,
            unacked_extra_days=settings.retention_unacked_extra_days,
        ),
        retention=_retention_repo(state.work_store),
        planner=_retention_planner(app),
    )
    _connect_usage(state)
    stack.push_async_callback(memory.aclose)
    backfill = VectorBackfill(
        deps.repo,
        deps.text_embedder,
        state.clock,
        BackfillConfig(
            enabled=settings.memory_backfill,
            batch=settings.memory_backfill_batch,
            pause_s=settings.memory_backfill_pause_s,
        ),
    )
    state.memory_backfill = backfill
    jobs: list[tuple[str, Coroutine[Any, Any, None]]] = [
        ("openspan03-memory", memory.run()),
        ("openspan03-memory-maintenance", _memory_maintenance(state.memory_maintenance)),
    ]
    if settings.memory_backfill:
        jobs.append(("openspan03-memory-backfill", backfill.run()))
    for name, job in jobs:
        stack.push_async_callback(_cancel, asyncio.create_task(job, name=name))


async def _memory_maintenance(maintenance: MemoryMaintenance) -> None:
    """A pass every interval, on real time (MemoryMaintenance.run sleeps on the app's
    clock, which tests fake); a failed pass is logged and the next one retries."""
    while True:
        await asyncio.sleep(maintenance.config.interval_s)
        try:
            await maintenance.run_once()
        except Exception:
            _log.exception("memory maintenance pass failed")


async def _cancel(task: asyncio.Task[None]) -> None:
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


class BodyLimit:
    """Pure ASGI middleware: refuses request bodies larger than `max_bytes` with 413.

    A Content-Length above the limit is refused before anything is read; a body sent in
    chunks is cut off as soon as it passes the limit. The (method, path) pairs in `exempt`
    (only POST /api/v1/uploads, which enforces its own cap while streaming) pass through.
    """

    def __init__(
        self, app: ASGIApp, max_bytes: int, exempt: frozenset[tuple[str, str]] = frozenset()
    ) -> None:
        self.app = app
        self.max_bytes = max_bytes
        self.exempt = exempt

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or (scope["method"], scope["path"]) in self.exempt:
            await self.app(scope, receive, send)
            return
        message = f"the request body may have at most {self.max_bytes} bytes"
        length = next((v for k, v in scope.get("headers", []) if k.lower() == b"content-length"), None)
        if length is not None and (not length.isdigit() or int(length) > self.max_bytes):
            response = problem_response(problem_for(UploadTooLarge(message), instance=scope["path"]))
            await response(scope, receive, send)
            return
        received = 0

        async def limited() -> Message:
            nonlocal received
            event = await receive()
            if event["type"] == "http.request":
                received += len(event.get("body", b""))
                if received > self.max_bytes:
                    # An HTTPException, because FastAPI turns other errors raised while it
                    # reads a body into a 400; the problem handler maps 413 to upload.too_large.
                    raise HTTPException(413, message)
            return event

        await self.app(scope, limited, send)


def _live_state(app: FastAPI, settings: Settings) -> None:
    """One camera URL policy and one webhook URL policy: the routers check saved URLs with
    them, the sources and the webhook sender check every connection with the same ones."""
    app.state.stream_policy = UrlPolicy.for_streams(
        allow_loopback=settings.allow_loopback_sources, dns_timeout_s=settings.dns_timeout_s
    )
    app.state.webhook_policy = UrlPolicy.for_webhooks(
        allow_loopback=settings.allow_loopback_webhooks, dns_timeout_s=settings.dns_timeout_s
    )
    app.state.watch_locks = {}  # per-stream locks: start, stop, ask changes, monitors
    app.state.push_producers = set()  # streams with a /ws/push producer connected
    app.state.thumbs = ThumbnailCache()  # max_px pictures (the frame routes)
    app.state.frame_limiter = RequestLimiter(rate=FRAME_RATE_PER_S, burst=FRAME_BURST)


def _providers(app: FastAPI, store: Store, registry: EndpointRegistry) -> None:
    """Settings > Models: the saved providers, applied to `registry` at startup and on each save."""
    settings: Settings = app.state.settings
    app.state.provider_box = SecretBox(key_file=settings.secret_key_path())
    app.state.providers = ProviderService(store, registry, settings, app.state.provider_box)


def create_app(  # noqa: PLR0915 - one wiring list
    settings: Settings | None = None,
    *,
    store: Store | None = None,
    clock: Clock | None = None,
    password_hasher: PasswordHasher | None = None,
    metrics: Metrics | None = None,
    registry: EndpointRegistry | None = None,
    frame_store: FrameStore | None = None,
    image_threads: int | None = None,
    engine: EngineOverrides | None = None,
) -> FastAPI:
    """Build the app.

    Without `settings` (the production path: uvicorn calls the factory) the settings come
    from OPENSPAN03_* and the JSON log handler with credential redaction is installed for
    the root logger and uvicorn's loggers.

    The lifespan owns the engine: the thread pools (image, I/O), the endpoint health
    monitor, the live sources' factories (URL policy, push hub), webhook delivery and
    alert rules, the inference scheduler, the frame store with its preview tap, the
    StreamManager (`app.state.streams`) and the monitors, and stops them in reverse order
    on exit: monitors first (so nothing restarts), then the streams, flushing every
    running stream's buffered rows, then alerts, webhook delivery and its HTTP client,
    the pools last.
    """
    if settings is None:
        settings = load_settings()
        configure_logging(settings.log_level)
    owns_store = store is None
    store, work_store = _stores(settings, store)
    clock = clock or SystemClock()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if not settings.cookie_secure:
            _log.warning(
                "OPENSPAN03_COOKIE_SECURE is off: the session cookie travels in clear text and "
                "reaches every service on this host; use TLS (see docs/operations.md)"
            )
        await asyncio.to_thread(settings.data_dir.mkdir, parents=True, exist_ok=True)
        async with contextlib.AsyncExitStack() as stack:
            # Everything registered here is undone in reverse order on exit, also when a
            # later step of the startup fails.
            stack.callback(auth_pool.shutdown, wait=True, cancel_futures=True)
            if owns_store:
                stack.push_async_callback(_close_stores, app)
            executors = Executors.create(image_threads=image_threads)
            stack.callback(executors.shutdown, wait=True)
            app.state.executors = executors
            if isinstance(store, SqlStore):
                store.use_executor(executors.io)
                await store.open()
            stack.push_async_callback(endpoints.aclose)
            await app.state.provider_box.open()
            await app.state.providers.apply_saved()  # saved providers replace the environment's
            maintenance: Maintenance = app.state.maintenance
            ok = await maintenance.run_once()
            for name, job in (
                ("openspan03-maintenance", maintenance.run_forever(ok)),
                ("openspan03-endpoint-probes", endpoints.run()),
            ):
                stack.push_async_callback(_cancel, asyncio.create_task(job, name=name))
            overrides = engine or EngineOverrides()
            await _start_sources(app, stack, executors)
            await _start_alerts(app, stack, overrides)
            await _start_engine(app, stack, executors, frame_store, overrides)
            await maintenance.run_once()  # now with the services the first pass did not have yet
            app.state.ask_compiler = ask_compiler(endpoints, clock, scheduler=app.state.scheduler)
            yield

    app = FastAPI(
        title="Open-Span-03",
        version="1.2.1",
        summary="Watch a video stream and answer plain-English questions about it continuously.",
        description=(
            "Open-Span-03 is an unofficial, independent open-source project. It is not affiliated with "
            "Respan, the maker of Span-03, and contains none of its code or models."
        ),
        lifespan=lifespan,
        # One schema per model: AskSpec's serializer would otherwise make a loose output twin.
        separate_input_output_schemas=False,
    )
    app.state.settings = settings
    app.state.store, app.state.work_store = store, work_store
    app.state.clock = clock
    app.state.metrics = metrics or Metrics()
    app.state.bus = InMemoryEventBus()
    # Probes and breakers run on real time even when tests fake the app's clock.
    endpoints = registry or EndpointRegistry.from_settings(
        settings, clock=SystemClock(), metrics=app.state.metrics
    )
    app.state.registry = endpoints
    _providers(app, store, endpoints)
    # Password hashing runs in this pool, owned by the app and shut down with it.
    auth_pool = ThreadPoolExecutor(max_workers=AUTH_THREADS, thread_name_prefix="openspan03-auth")
    bus: InMemoryEventBus = app.state.bus
    app.state.auth = AuthService(
        store,
        clock,
        settings.data_dir,
        hasher=password_hasher,
        executor=auth_pool,
        hash_threads=AUTH_THREADS,
        ended=lambda credential_id: bus.publish(CREDENTIAL_ENDED_TOPIC, credential_id),
    )
    app.state.maintenance = Maintenance(app)
    _live_state(app, settings)
    install_problem_handlers(app)
    app.add_middleware(AuthGate)
    app.add_middleware(
        BodyLimit,
        max_bytes=settings.max_body_bytes,
        exempt=frozenset({("POST", UPLOAD_PATH)}),
    )
    for module in (
        system, auth, streams, answers, uploads, asks, runs, frames, templates, camera_templates, memory,
        webhooks, events, monitors, webcams, providers,
    ):  # fmt: skip
        app.include_router(module.router)
    app.include_router(ws.router)
    _document_websocket_messages(app)
    return app


def _document_websocket_messages(app: FastAPI) -> None:
    """Add the /ws/runs/{id} message models to the OpenAPI components (OpenAPI has no
    WebSocket paths), so the generated TypeScript types include them."""
    build = app.openapi

    def openapi() -> dict[str, Any]:
        if app.openapi_schema is not None:
            return app.openapi_schema
        schema = build()
        _, defs = models_json_schema(
            [(m, "validation") for m in (*WS_MESSAGES, *WS_PUSH_MESSAGES, *MEMORY_EVENTS)],
            ref_template="#/components/schemas/{model}",
        )
        components = schema.setdefault("components", {}).setdefault("schemas", {})
        for name, definition in defs.get("$defs", {}).items():
            components.setdefault(name, definition)
        return schema

    app.openapi = openapi  # type: ignore[method-assign]  # FastAPI's documented override
