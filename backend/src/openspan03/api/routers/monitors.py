"""Monitors (task 5.4): GET /monitors, GET/PATCH /streams/{id}/monitor.

A monitor is a camera stream (`rtsp`, `http`) that runs by itself on a schedule
(services/monitors.py). PATCH applies at once: switching a monitor on starts the stream
(inside its schedule), switching it off stops it, and a new schedule takes effect now.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from openspan03.api.deps import AppClock, AppSettings, AppStore, Links, Monitors, Streams, problem_responses
from openspan03.api.routers.streams import (
    StreamKindUnsupported,
    check_frame_side,
    latest_run,
    link_fields,
    load_stream,
)
from openspan03.api.schemas import HealthNoteOut, MonitorHealthOut, MonitorOut, MonitorUpdateIn
from openspan03.domain.models import Stream
from openspan03.domain.retention import hold_update
from openspan03.errors import ValidationFailed
from openspan03.ports.repositories import UnitOfWork
from openspan03.services.links import LinkService
from openspan03.services.monitors import MONITOR_KINDS, MonitorConfig, MonitorService
from openspan03.services.stream_manager import StreamManager

router = APIRouter(prefix="/api/v1", tags=["monitors"], responses=problem_responses(401, 403))


async def monitor_out(
    uow: UnitOfWork,
    monitors: MonitorService,
    stream: Stream,
    links: LinkService | None = None,
    streams: StreamManager | None = None,
) -> MonitorOut:
    config = MonitorConfig.of(stream)
    run = await latest_run(uow, stream.id)
    asks = await uow.asks.list_for_stream(stream.id)
    health = monitors.health(stream, run, asks)
    return MonitorOut(
        **link_fields(stream, links),
        stream_id=stream.id,
        name=stream.name,
        kind=stream.kind,
        enabled=config.enabled,
        schedule=config.schedule,
        cadence_preset=stream.cadence_preset,
        retention_days=stream.retention_days,
        retention_hold_until=stream.retention_hold_until,
        retention_held_days=stream.retention_held_days if stream.retention_hold_until else None,
        frame_max_side=stream.frame_max_side,
        frame_side_in_effect=streams.frame_side(stream.frame_max_side).side if streams is not None else 448,
        health=MonitorHealthOut(
            state=health.state,
            reason=health.reason,
            detail=health.detail,
            raw=health.raw,
            notes=[HealthNoteOut(code=n.code, text=n.text, raw=n.raw) for n in health.notes],
            in_schedule=health.in_schedule,
            next_change=health.next_change,
            run_id=health.run_id,
            last_frame_age_s=health.last_frame_age_s,
            reconnects=health.reconnects,
            source_outages=health.source_outages,
            restarts=health.restarts,
            effective_hz=round(health.effective_hz, 3),
            demand_hz=round(health.demand_hz, 3),
            retry_in_s=health.retry_in_s,
        ),
    )


def _camera(stream: Stream) -> None:
    if stream.kind not in MONITOR_KINDS:
        raise StreamKindUnsupported(
            f"only camera streams (rtsp, http) can be monitors, not '{stream.kind.value}'"
        )


@router.get("/monitors", response_model=list[MonitorOut])
async def list_monitors(
    store: AppStore, monitors: Monitors, links: Links, streams: Streams
) -> list[MonitorOut]:
    """Every camera stream with its monitor settings and health, by name."""
    async with store.unit_of_work() as uow:
        cameras = [s for s in await uow.streams.list_all() if s.kind in MONITOR_KINDS]
        return [await monitor_out(uow, monitors, s, links, streams) for s in cameras]


@router.get("/streams/{stream_id}/monitor", response_model=MonitorOut, responses=problem_responses(404, 422))
async def get_monitor(
    stream_id: str, store: AppStore, monitors: Monitors, links: Links, streams: Streams
) -> MonitorOut:
    async with store.unit_of_work() as uow:
        stream = await load_stream(uow, stream_id)
        _camera(stream)
        return await monitor_out(uow, monitors, stream, links, streams)


@router.patch(
    "/streams/{stream_id}/monitor", response_model=MonitorOut, responses=problem_responses(404, 422)
)
async def update_monitor(
    *,
    stream_id: str,
    body: MonitorUpdateIn,
    store: AppStore,
    monitors: Monitors,
    links: Links,
    streams: Streams,
    settings: AppSettings,
    clock: AppClock,
) -> MonitorOut:
    """Switch the monitor on or off, set its schedule, cadence preset, retention or picture
    size (`frame_max_side`; it applies from the stream's next start)."""
    changes = body.model_dump(exclude_unset=True)
    check_frame_side(changes.get("frame_max_side"))
    if any(changes.get(k, "") is None for k in ("enabled", "schedule", "cadence_preset")):
        raise ValidationFailed("enabled, schedule and cadence_preset cannot be null")
    async with store.unit_of_work() as uow:
        stream = await load_stream(uow, stream_id, for_update=True)
        _camera(stream)
        before = MonitorConfig.of(stream)
        config = MonitorConfig(
            enabled=body.enabled if body.enabled is not None else before.enabled,
            schedule=body.schedule if body.schedule is not None else before.schedule,
        )
        update: dict[str, Any] = {"schedule": config.stored()}
        for key in ("cadence_preset", "frame_max_side"):
            if key in changes:
                update[key] = changes[key]
        if "retention_days" in changes:  # a shortened setting waits (cooling-off): domain.retention
            update |= hold_update(
                stream, changes["retention_days"], clock.now(), settings.retention_hold_hours
            )
        stream = stream.model_copy(update=update)
        await uow.streams.update(stream)
        await uow.commit()
    monitors.changed(stream_id)
    # "off" also stops a run started by hand: the Monitors page shows such a stream as on.
    if not config.enabled and (before.enabled or changes.get("enabled") is False):
        await monitors.stop_stream(stream_id)  # under the stream's watch lock
    await monitors.reconcile([stream_id])
    async with store.unit_of_work() as uow:
        return await monitor_out(uow, monitors, await load_stream(uow, stream_id), links, streams)
