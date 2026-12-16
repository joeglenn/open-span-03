"""Health, readiness, metrics and system status."""

from __future__ import annotations

import asyncio
import logging
import weakref
from dataclasses import asdict
from importlib.metadata import PackageNotFoundError, version
from typing import Literal

from fastapi import APIRouter, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST

from openspan03.adapters.inference.endpoints import EndpointRegistry
from openspan03.api.schemas import (
    BackgroundOut,
    CapacityOut,
    EgressOut,
    EgressSideOut,
    EndpointCapacity,
    EndpointStatus,
    FrameSizeOut,
    HealthOut,
    HighDetailOut,
    MemoryVectorsOut,
    PerceptionModelOut,
    PerceptionOut,
    ReadyOut,
    RetentionPassOut,
    StorageAgeOut,
    StorageEmergencyOut,
    StorageNoteOut,
    StorageOut,
    StorageUsageOut,
    StreamShare,
    StreamStorageOut,
    SystemStatusOut,
)
from openspan03.domain.frame_side import FRAME_SIDE_STEPS
from openspan03.metrics import render
from openspan03.ports.repositories import Store
from openspan03.services.inference_scheduler import EndpointUsage
from openspan03.services.memory_backfill import VectorBackfill
from openspan03.services.retention import MemoryMaintenance
from openspan03.services.storage_health import StorageHealth
from openspan03.services.storage_usage import StorageUsage
from openspan03.services.stream_manager import StreamManager
from openspan03.services.stream_runtime import FAST, HIGH_DETAIL, TERMINAL

READY_TIMEOUT_S = 2.0  # /readyz answers within this plus scheduling noise (docs/operations.md)

_log = logging.getLogger(__name__)
router = APIRouter()


def app_version() -> str:
    try:
        return version("openspan03")
    except PackageNotFoundError:  # running from a source tree without installing
        return "0.0.0+source"


_probes: weakref.WeakKeyDictionary[Store, asyncio.Task[None]] = weakref.WeakKeyDictionary()


async def database_ready(store: Store, timeout: float) -> bool:
    """Whether the database answers a ping within `timeout`, and the caller is never kept longer.

    `asyncio.wait_for` would also wait for the cancelled ping to unwind, and a ping on a frozen
    connection unwinds only when the driver's own limit (8 s) is hit: the answer came 10 s
    late. So the ping runs as its own task, the caller stops waiting after `timeout`, and
    the task finishes (or fails) by itself. A probe that is still running counts as down:
    probes during a long freeze do not pile up behind each other.
    """
    running = _probes.get(store)
    if running is not None and not running.done():
        return False
    ping = asyncio.ensure_future(_ping(store))
    ping.add_done_callback(lambda t: t.cancelled() or t.exception())  # never "not retrieved"
    _probes[store] = ping
    done, _ = await asyncio.wait({ping}, timeout=timeout)
    if ping not in done:
        return False
    return not ping.cancelled() and ping.exception() is None


async def _ping(store: Store) -> None:
    try:
        await store.ping()
    except Exception as exc:  # any failure means not ready
        _log.warning("readiness: database down: %s", type(exc).__name__)
        raise


@router.get("/healthz", response_model=HealthOut, tags=["system"])
async def healthz() -> HealthOut:
    """The process is up (no dependencies checked)."""
    return HealthOut()


@router.get("/readyz", response_model=ReadyOut, responses={503: {"model": ReadyOut}}, tags=["system"])
async def readyz(request: Request) -> ReadyOut | JSONResponse:
    """Ready to serve: the database answers and the housekeeping steps (partitions, setup
    code, retention) have passed; failed steps are retried every 30 s."""
    checks: dict[str, Literal["ok", "down"]] = {"database": "ok", "maintenance": "ok"}
    if not await database_ready(request.app.state.store, READY_TIMEOUT_S):
        checks["database"] = "down"
    if request.app.state.maintenance.failed:
        checks["maintenance"] = "down"
    if "down" in checks.values():
        body = ReadyOut(status="not_ready", checks=checks)
        return JSONResponse(body.model_dump(), status_code=503)
    return ReadyOut(status="ready", checks=checks)


@router.get(
    "/metrics",
    response_class=Response,
    responses={200: {"content": {CONTENT_TYPE_LATEST: {}}}},
    tags=["system"],
)
async def metrics(request: Request) -> Response:
    """Prometheus metrics (needs a session or an API token)."""
    return Response(render(request.app.state.metrics.registry), media_type=CONTENT_TYPE_LATEST)


BACKGROUND_NOTE_SHARE = 0.25  # the System page says the deep model is busy from this share of the minute


def background_of(usage: EndpointUsage, *, overloaded: bool, configured: bool) -> BackgroundOut:
    """The deep model's counters and, when it matters, the sentence that names it."""
    if not configured:
        return BackgroundOut(
            deep_busy_share=None, confirmations_per_min=0.0, notes_per_min=0.0, other_per_min=0.0, note=None
        )
    per_min = usage.per_min
    confirmations = per_min.get("confirmation", 0.0)
    notes = per_min.get("note", 0.0)
    other = sum(n for kind, n in per_min.items() if kind not in ("confirmation", "note"))
    sentence = None
    if overloaded and usage.busy_share >= BACKGROUND_NOTE_SHARE:
        sentence = (
            f"The deep model was busy {usage.busy_share * 100:.0f} % of the last minute "
            f"({confirmations:.0f} confirmations and {notes:.0f} notes a minute) on the same graphics card, "
            "so the cameras' readings take longer meanwhile."
        )
    return BackgroundOut(
        deep_busy_share=round(usage.busy_share, 3),
        confirmations_per_min=round(confirmations, 1),
        notes_per_min=round(notes, 1),
        other_per_min=round(other, 1),
        note=sentence,
    )


async def capacity_of(
    streams: StreamManager,
    store: Store,
    measured_by_endpoint: dict[str, float],
    deep_usage: EndpointUsage | None = None,
    *,
    deep_configured: bool = False,
) -> CapacityOut:
    """Demand against the measured capacity of each endpoint, and each running stream's
    share of the fast endpoints' answers (task 5.6). Streams on the High detail server ask
    of `fast_hd`, whose rate is its own (slower: more image tokens); the top-level figures
    are the standard fast server's."""
    statuses = [s for s in streams.statuses() if s.state not in TERMINAL]
    measured = streams.capacity_hz()
    by_server = streams.demand_by_server()
    demand = by_server[FAST]
    names: dict[str, str] = {}
    if statuses:
        async with store.unit_of_work() as uow:
            names = {s.id: s.name for s in await uow.streams.list_all()}
    total = sum(s.answers_hz for s in statuses)
    endpoints = [EndpointCapacity(name=FAST, capacity_hz=_round(measured), demand_hz=round(demand, 3))]
    endpoints += [
        EndpointCapacity(
            name=name,
            capacity_hz=_round(hz),
            demand_hz=round(by_server[HIGH_DETAIL], 3) if name == HIGH_DETAIL else None,
        )
        for name, hz in sorted(measured_by_endpoint.items())
        if name != FAST
    ]
    if streams.high_detail_configured() and HIGH_DETAIL not in measured_by_endpoint:
        endpoints.append(
            EndpointCapacity(name=HIGH_DETAIL, capacity_hz=None, demand_hz=round(by_server[HIGH_DETAIL], 3))
        )
    shares = [
        StreamShare(
            stream_id=s.stream_id,
            name=names.get(s.stream_id),
            state=s.state.value,
            demand_hz=round(s.demand_hz, 3),
            answers_hz=round(s.answers_hz, 3),
            effective_hz=round(s.effective_hz, 3),
            limited_by=s.limited_by,
            source_hz=round(s.source_hz, 3),
            carried_hz=round(s.carried_hz, 3),
            overloaded=s.limited_by == "model",
            share=round(s.answers_hz / total, 4) if total > 0 else 0.0,
        )
        for s in sorted(statuses, key=lambda s: s.stream_id)
    ]
    overloaded = any(share.overloaded for share in shares)
    return CapacityOut(
        demand_hz=round(demand, 3),
        capacity_hz=_round(measured),
        overloaded=overloaded,
        endpoints=endpoints,
        streams=shares,
        background=background_of(
            deep_usage or EndpointUsage(), overloaded=overloaded, configured=deep_configured
        ),
    )


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 3)


@router.get("/api/v1/system/status", response_model=SystemStatusOut, tags=["system"])
async def system_status(request: Request) -> SystemStatusOut:
    """Version and inference endpoints with the health monitor's states (probed every
    few seconds), circuit breakers, models and the reason when one is not ready; demand
    against measured capacity and each running stream's share (`capacity`)."""
    registry: EndpointRegistry = request.app.state.registry
    streams: StreamManager | None = getattr(request.app.state, "streams", None)
    return SystemStatusOut(
        version=app_version(),
        server_time=request.app.state.clock.now(),
        endpoints=[EndpointStatus.model_validate(view.as_dict()) for view in registry.status()],
        high_detail=HighDetailOut.model_validate(asdict(registry.high_detail_status())),
        perception=_perception(registry),
        frame_size=_frame_size(streams),
        capacity=(
            await capacity_of(
                streams,
                request.app.state.store,
                request.app.state.scheduler.capacity(),
                request.app.state.scheduler.usage("deep"),
                deep_configured=registry.get("deep") is not None,
            )
            if streams is not None
            else None
        ),
        egress=_egress(request),
        storage=await _storage(request),
        memory_vectors=_memory_vectors(request),
    )


def _perception(registry: EndpointRegistry) -> PerceptionOut:
    view = registry.perception_status()
    report = view.report
    if report is None:
        return PerceptionOut(configured=view.configured, state=view.state)
    return PerceptionOut(
        configured=True,
        state=view.state,
        reported=report.detailed,
        stale=view.stale,
        age_s=view.age_s,
        status=report.status,
        version=report.version,
        runtime=report.runtime,
        idle_unload_seconds=report.idle_unload_seconds,
        gpu_memory_mb=report.gpu_memory_mb,
        queue=report.queue,
        models=[PerceptionModelOut.model_validate(asdict(m)) for m in report.models],
        problems=list(report.problems),
        capabilities=list(report.capabilities),
        not_installed=list(report.not_installed),
    )


def _egress(request: Request) -> EgressOut | None:
    cameras = getattr(request.app.state, "egress", None)
    pages = getattr(request.app.state, "egress_public", None)
    if cameras is None or pages is None:
        return None
    return EgressOut(
        cameras=EgressSideOut.model_validate(cameras.stats.as_dict()),
        pages=EgressSideOut.model_validate(pages.stats.as_dict()),
    )


def _frame_size(streams: StreamManager | None) -> FrameSizeOut | None:
    if streams is None:
        return None
    default, limit = streams.frame_side_bounds()
    return FrameSizeOut(default=default, limit=limit, steps=list(FRAME_SIDE_STEPS))


async def _storage(request: Request) -> StorageOut | None:
    health: StorageHealth | None = getattr(request.app.state, "storage", None)
    if health is None:
        return None
    await health.refresh()  # a worker thread; the answer is never older than this request
    snap = health.snapshot()
    return StorageOut(
        level=snap.level,
        path=snap.path,
        total_bytes=snap.total_bytes,
        free_bytes=snap.free_bytes,
        free_percent=snap.free_percent,
        warn_free_percent=snap.warn_free_percent,
        low_water_percent=snap.low_water_percent,
        high_water_percent=snap.high_water_percent,
        warn_free_bytes=snap.warn_free_bytes,
        low_water_bytes=snap.low_water_bytes,
        high_water_bytes=snap.high_water_bytes,
        keep_recent_hours=snap.keep_recent_hours,
        delete_anyway=snap.delete_anyway,
        note=None if snap.note is None else StorageNoteOut(**asdict(snap.note)),
        writes_failing=snap.writes_failing,
        frames_skipped=snap.frames_skipped,
        emergency=StorageEmergencyOut(
            enabled=snap.emergency_enabled, last_resort=snap.last_resort, **asdict(snap.emergency)
        ),
        age=StorageAgeOut(**asdict(snap.age)),
        usage=await _usage(request),
        retention=_retention(request),
    )


async def _usage(request: Request) -> StorageUsageOut | None:
    usage: StorageUsage | None = getattr(request.app.state, "storage_usage", None)
    snap = None if usage is None else usage.snapshot
    if snap is None:
        return None
    # the figures are as of `as_of`; each stream's setting and cooling-off are as of now
    async with request.app.state.store.unit_of_work() as uow:
        current = {s.id: s for s in await uow.streams.list_all()}
    return StorageUsageOut(
        as_of=snap.as_of,
        took_s=snap.took_s,
        frames_bytes=snap.frames_bytes,
        unattributed_frames_bytes=snap.unattributed_frames_bytes,
        database_bytes=snap.database_bytes,
        streams=[
            StreamStorageOut(
                stream_id=s.stream_id,
                name=s.name,
                retention_days=current[s.stream_id].retention_days
                if s.stream_id in current
                else s.retention_days,
                retention_hold_until=current[s.stream_id].retention_hold_until
                if s.stream_id in current
                else None,
                frames_bytes=s.frames_bytes,
                frame_files=s.frame_files,
                database_bytes=s.database_bytes,
                total_bytes=s.total_bytes,
                per_day_bytes=s.per_day_bytes,
                measured_hours=s.measured_hours,
                oldest_at=s.oldest_at,
            )
            for s in snap.streams
            if s.stream_id in current  # a stream deleted since the refresh is not listed
        ],
    )


def _retention(request: Request) -> RetentionPassOut | None:
    maintenance: MemoryMaintenance | None = getattr(request.app.state, "memory_maintenance", None)
    if maintenance is None:
        return None
    stats = maintenance.retention_stats
    return RetentionPassOut(
        passes=stats.passes,
        dry_run=stats.dry_run,
        dry_run_setting=maintenance.config.dry_run,
        cooling_off_hours=request.app.state.settings.retention_hold_hours,
        unacked_extra_days=request.app.state.settings.retention_unacked_extra_days,
        unacked_grace_until=stats.unacked_grace_until,
        unacked_would_remove=stats.unacked_would_remove,
        paused_until=stats.paused_until,
        grace_until=stats.grace_until,
        failures=stats.failures,
        plan_failure=stats.plan_failure,
        last_failure=stats.last_failure,
        last_failure_at=stats.last_failure_at,
        removed=dict(stats.removed),
        would_remove=dict(stats.would_remove),
        backlog=stats.backlog,
        last_at=stats.last_at,
        last=list(stats.last),
    )


def _memory_vectors(request: Request) -> MemoryVectorsOut | None:
    backfill: VectorBackfill | None = getattr(request.app.state, "memory_backfill", None)
    return None if backfill is None else MemoryVectorsOut.model_validate(asdict(backfill.status()))


@router.websocket("/ws/ping")
async def ws_ping(ws: WebSocket) -> None:
    """Diagnostic: answers each text message with "pong". Needs a session or token like every
    WebSocket, so it shows that WebSockets work end to end (proxy, server, auth)."""
    await ws.accept()
    try:
        while True:
            await ws.receive_text()
            await ws.send_text("pong")
    except WebSocketDisconnect:
        return
