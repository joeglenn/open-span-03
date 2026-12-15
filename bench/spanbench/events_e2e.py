"""Real clips end to end through the runtime, with the model's saved answers replayed.

    python -m spanbench.events_e2e --rows RUN.jsonl --frames FRAMES --clips sece004,rbe021 \\
        --bench-root DIR --events-root DIR

The clip is decoded by the product's file source, every frame carries its media time as a
JPEG comment, and the replay backend serves the answer the model gave to that frame (the
rows `spanbench.events_runner` stored) as the readout of a decision. Everything else is the
product: the compiled asks, the beat loop (change gate, carry, due beats), the tracker,
persistence, the events written and the alert rule. The events and the states stored are
then compared with `spanbench.events.replay_clip` over the same rows, which is what the
event report scores. No GPU, no network: the answers are saved ones.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from spanbench import events, events_report
from spanbench.events_runner import clips_of, cut_ms, load_labels, load_meta

from openspan03.adapters.eventbus.memory import InMemoryEventBus
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.adapters.sources.ffmpeg import FfmpegFileSource
from openspan03.adapters.storage.fake import InMemoryFrameStore
from openspan03.clock import SystemClock
from openspan03.domain.ask_rules import heuristic_spec
from openspan03.domain.asks import Alert
from openspan03.domain.models import Ask, Run, RunMode, Stream, StreamKind, new_id
from openspan03.errors import InferenceProtocolError
from openspan03.ports.inference import DecisionRequest, DecisionResult
from openspan03.ports.sources import Frame
from openspan03.services.alerts import AlertService
from openspan03.services.executors import Executors
from openspan03.services.inference_scheduler import InferenceScheduler
from openspan03.services.persistence_writer import WriterConfig
from openspan03.services.stream_runtime import (
    EVENTS_TOPIC,
    RunEvent,
    RuntimeAsk,
    RuntimeConfig,
    RuntimeDeps,
    StreamRuntime,
)

T0 = datetime(2026, 1, 1, tzinfo=UTC)
TAG = b"ospan-t="


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def tag_jpeg(jpeg: bytes, t_ms: int) -> bytes:
    """The same picture with its media time in a JPEG comment segment (after SOI)."""
    body = TAG + str(t_ms).encode()
    return jpeg[:2] + b"\xff\xfe" + (len(body) + 2).to_bytes(2, "big") + body + jpeg[2:]


def read_tag(jpeg: bytes) -> int:
    i = jpeg.find(TAG, 0, 64)
    if i < 0:
        raise InferenceProtocolError("a frame without its media time tag")
    j = i + len(TAG)
    k = j
    while jpeg[k : k + 1].isdigit():
        k += 1
    return int(jpeg[j:k])


class TaggedSource:
    """The product's file source of a clip, cut where the saved answers end."""

    live = False

    def __init__(self, path: Path, limit_ms: int) -> None:
        self._inner = FfmpegFileSource(path)
        self._limit = limit_ms

    async def frames(self) -> AsyncIterator[Frame]:
        async for frame in self._inner.frames():
            if frame.t_media_ms > self._limit:
                return
            yield replace(frame, jpeg=tag_jpeg(frame.jpeg, frame.t_media_ms))

    async def close(self) -> None:
        await self._inner.close()


@dataclass
class ReplayBackend:
    """A DecisionBackend that returns the saved model answer for (ask, frame time)."""

    rows: dict[tuple[str, int], dict[str, Any]]
    label_of_probe: dict[str, str]
    served: int = 0

    async def decide(self, request: DecisionRequest) -> DecisionResult:
        t = read_tag(request.images[-1])
        readouts, abstained = [], []
        for spec in request.asks:
            label_id = self.label_of_probe[spec.probe]
            row = self.rows.get((label_id, t))
            if row is None:
                raise InferenceProtocolError(f"no saved answer for {label_id} at {t} ms")
            assert [spec.key_for(lb) for lb in row["labels"]] == row["keys"], "option order differs"
            readout, low_mass = events_report.readout_of(row)
            readouts.append(readout)
            abstained.append(low_mass)
            self.served += 1
        return DecisionResult(
            readouts=readouts, latency_ms=0.0, model="replay", abstained=abstained
        )


def load_rows(path: Path) -> dict[tuple[str, int], dict[str, Any]]:
    out: dict[tuple[str, int], dict[str, Any]] = {}
    with path.open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                row = json.loads(line)
                out[(row["label_id"], int(row["t_ms"]))] = row
    return out


async def run_clip(
    group: Sequence[dict[str, Any]],
    rows: dict[tuple[str, int], dict[str, Any]],
    meta: dict[str, Any],
    media: Path,
    executors: Executors,
) -> dict[str, Any]:
    specs = {
        lb["id"]: heuristic_spec(lb["question"]).model_copy(update={"alert": Alert(on="yes")})
        for lb in group
    }
    kinds = {lid: s.kind for lid, s in specs.items()}
    assert set(kinds.values()) == {"bool"}, f"compiled to {kinds}"
    store = InMemoryStore()
    stream = Stream(id=new_id(), name=f"e2e-{group[0]['clip_id']}", kind=StreamKind.FILE, uri=str(media), created_at=T0)
    asks = {
        lid: Ask(id=new_id(), stream_id=stream.id, question=spec.probe, spec=spec, position=i, created_at=T0)
        for i, (lid, spec) in enumerate(specs.items())
    }
    async with store.unit_of_work() as uow:
        await uow.streams.add(stream)
        for ask in asks.values():
            await uow.asks.add(ask)
        await uow.commit()
    bus = InMemoryEventBus()
    bus_events = bus.subscribe(EVENTS_TOPIC, maxsize=10_000)
    run = Run(id=new_id(), stream_id=stream.id, mode=RunMode.BATCH, started_at=T0)
    backend = ReplayBackend(rows, {s.probe: lid for lid, s in specs.items()})
    limit = cut_ms(group)
    clock = SystemClock()
    runtime = StreamRuntime(
        stream_id=stream.id,
        run=run,
        asks=[RuntimeAsk(a.id, specs[lid]) for lid, a in asks.items()],
        source_factory=lambda start: TaggedSource(media, limit),
        deps=RuntimeDeps(
            scheduler=InferenceScheduler(clock, concurrency={"fast": 4, "deep": 1}),
            backend=backend,
            bus=bus,
            frame_store=InMemoryFrameStore(),
            executors=executors,
            clock=clock,
            store=store,
        ),
        config=RuntimeConfig(writer=WriterConfig(flush_interval_s=0.05)),
    )
    await runtime.start()
    status = await asyncio.wait_for(runtime.wait(), 600)
    async with store.unit_of_work() as uow:
        decisions = await uow.decisions.in_range(run.id)
        stored = await uow.events.list_for_run(run.id)
    alerts_service = AlertService(bus=InMemoryEventBus(), store=store, clock=clock)
    messages: list[RunEvent] = []
    while bus_events._queue:  # type: ignore[attr-defined]
        messages.append(bus_events._queue.popleft())  # type: ignore[attr-defined]
    alerts = [a for m in messages if (a := await alerts_service.handle(m)) is not None]
    async with store.unit_of_work() as uow:
        persisted = [e for e in await uow.events.list_for_run(run.id) if e.kind.value == "alert"]

    # what the report replays: the same rows through the same loop, the product's defaults
    answers = {
        lid: [
            events_report.to_answer(r) if (r := rows.get((lid, t))) else None for t in meta["t_ms"]
        ]
        for lid in specs
    }
    replay = events.replay_clip(answers, meta["changes"], meta["t_ms"], events.PRODUCT)
    index = {t: i for i, t in enumerate(meta["t_ms"])}
    id_of = {a.id: lid for lid, a in asks.items()}
    state_mismatches = [
        (id_of[d.ask_id], d.t_media_ms, d.state, replay.states[id_of[d.ask_id]][index[d.t_media_ms]])
        for d in decisions
        if d.state != replay.states[id_of[d.ask_id]][index[d.t_media_ms]]
    ]
    runtime_events = {
        lid: sorted((e.from_state, e.to_state, e.start_ms) for e in stored if e.ask_id == a.id)
        for lid, a in asks.items()
    }
    replay_events = {lid: sorted(ev) for lid, ev in replay.events.items()}
    return {
        "clip": group[0]["clip_id"],
        "status": f"{status.state.value}: {status.reason}",
        "beats": len(meta["t_ms"]),
        "decisions": len(decisions),
        "carried_decisions": sum(1 for d in decisions if d.carried),
        "answers_served": backend.served,
        "events_runtime": runtime_events,
        "events_replay": replay_events,
        "events_match": runtime_events == replay_events,
        "state_mismatches": len(state_mismatches),
        "first_state_mismatches": state_mismatches[:5],
        "alerts": [(id_of[a.ask_id], a.start_ms) for a in alerts],
        "alerts_persisted": len(persisted),
    }


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="spanbench.events_e2e", description=__doc__)
    ap.add_argument("--rows", required=True)
    ap.add_argument("--frames", required=True)
    ap.add_argument("--clips", required=True, help="clip ids, comma separated")
    ap.add_argument("--bench-root", required=True)
    ap.add_argument("--events-root", required=True)
    args = ap.parse_args(argv)
    roots = {"bench": Path(args.bench_root), "events": Path(args.events_root)}
    rows = load_rows(Path(args.rows))
    labels = clips_of(load_labels())
    executors = Executors.create(image_threads=2, io_threads=2)
    results = []
    try:
        for cid in args.clips.split(","):
            group = labels[cid]
            meta = load_meta(Path(args.frames), cid)
            media = roots[group[0]["root"]] / group[0]["media"]
            log(f"{cid}: {media.name}, {len(meta['t_ms'])} beats")
            results.append(asyncio.run(run_clip(group, rows, meta, media, executors)))
    finally:
        executors.shutdown()
    json.dump(results, sys.stdout, indent=1, default=str)
    return 0 if all(r["events_match"] and not r["state_mismatches"] for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
