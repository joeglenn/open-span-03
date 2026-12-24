"""StreamManager: start, stop and watch many streams on one shared scheduler (task 2.12).

The routers call this; it owns one StreamRuntime per running stream and shares the
InferenceScheduler, the decision backend, the frame store, the event bus, the thread
pools and the persistence store between them. Streams are independent: each runs its
own pipeline tasks and nothing here holds a lock around per-stream work.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Final, Literal

from openspan03.adapters.inference.deep import LlamaChatClient
from openspan03.adapters.inference.endpoints import HIGH_DETAIL, EndpointRegistry
from openspan03.adapters.inference.llama_chat import (
    LOGIT_BIAS,
    OPENAI_LOGPROBS,
    LlamaDecisionBackend,
    RouteChoice,
)
from openspan03.adapters.inference.prompts import profile_for
from openspan03.adapters.perception.client import PerceptionHttpClient
from openspan03.adapters.sources.ffmpeg import FfmpegFileSource
from openspan03.clock import Clock
from openspan03.domain.aggregation import BoolState
from openspan03.domain.asks import AskSpec
from openspan03.domain.frame_side import (
    HIGH_DETAIL_IMAGE_TOKENS,
    STANDARD_IMAGE_TOKENS,
    FrameSide,
    exceeds_model_input,
    reference_frame,
)
from openspan03.domain.models import Ask, Run, RunMode, Stream, StreamKind, new_id
from openspan03.errors import (
    Conflict,
    FastProviderMissing,
    InferenceProtocolError,
    NotFound,
    ValidationFailed,
)
from openspan03.metrics import BreakerState, EndpointState, Metrics
from openspan03.ports.eventbus import EventBus
from openspan03.ports.inference import (
    ChatClient,
    ChatMessage,
    DecisionBackend,
    DecisionRequest,
    DecisionResult,
)
from openspan03.ports.perception import LocalizationClient
from openspan03.ports.repositories import Store
from openspan03.ports.sources import FrameSource
from openspan03.ports.storage import FrameStore
from openspan03.services.ask_compiler import DEFAULT_TIMEOUT_S as DEFAULT_COMPILE_TIMEOUT_S
from openspan03.services.ask_compiler import AskCompiler
from openspan03.services.escalation import Confirmer, DeepConfirmer
from openspan03.services.executors import Executors
from openspan03.services.health_cause import HealthNote, notes_for
from openspan03.services.inference_scheduler import InferenceScheduler
from openspan03.services.memory import event_history
from openspan03.services.source_factory import default_source_factories
from openspan03.services.storage_health import StorageHealth
from openspan03.services.stream_runtime import (
    APP_SHUTDOWN,
    ASKS_CHANGED,
    FAST,
    STATUS_TOPIC,
    AskPriming,
    HighDetail,
    ResumeState,
    RuntimeAsk,
    RuntimeConfig,
    RuntimeDeps,
    SourceFactory,
    StreamRuntime,
    StreamStatus,
)

_log = logging.getLogger(__name__)

# Sources that watch one place over time: a latched ask that fired stays ON in their next
# run. A new run of a file (or a demo clip) is a new look at the media: latches start afresh.
LIVE_MONITORS: Final = frozenset({StreamKind.RTSP, StreamKind.HTTP, StreamKind.PUSH})


def keeps_latches(stream: Stream) -> bool:
    """The default of `keep_latches` for a new run of `stream`."""
    return stream.kind in LIVE_MONITORS


NO_ASKS: Final = "no enabled asks"

ReadoutRouteSetting = Literal["auto", "logit-bias", "openai-logprobs"]
_ROUTES: dict[str, RouteChoice] = {
    "auto": "auto",
    "logit-bias": LOGIT_BIAS,
    "openai-logprobs": OPENAI_LOGPROBS,
}


def default_source_factory(stream: Stream, mode: RunMode) -> SourceFactory:
    """Files (and demo clips) through ffmpeg; live mode replays them in real time.

    Cameras (RTSP, HTTP) and browser push: services.source_factory (Phase 5).
    """
    if stream.kind not in (StreamKind.FILE, StreamKind.DEMO) or not stream.uri:
        return default_source_factories().for_stream(stream, mode)
    path = Path(stream.uri)

    def make(start_ms: int) -> FrameSource:
        factories = default_source_factories()
        base = factories.file  # the installed rate and quality; the size is the stream's own choice
        options = replace(
            base,
            max_side=factories.side_for(stream.frame_max_side).side,
            realtime=mode is RunMode.LIVE,
            start_ms=start_ms,
        )
        return FfmpegFileSource(path, options=options)

    return make


class RegistryDecisionBackend:
    """The fast endpoint's LlamaDecisionBackend, built from what the probe learned
    (model name, parallel slots) and rebuilt when the server's model changes. With
    `endpoint="fast_hd"` it serves the optional high-detail server the same way; its model
    profile comes from its own name (`decision-4b-hd` is a decision model) and, before the
    first probe, from the standard server's."""

    def __init__(
        self,
        registry: EndpointRegistry,
        *,
        endpoint: str = FAST,
        route: ReadoutRouteSetting = "auto",
        metrics: Metrics | None = None,
        clock: Clock | None = None,
        executors: Executors | None = None,
    ) -> None:
        self._registry = registry
        self._name = endpoint
        self._route = _ROUTES[route]
        self._metrics = metrics
        self._clock = clock
        self._executors = executors
        self._backend: LlamaDecisionBackend | None = None
        self._key: tuple[str, int, int] | None = None

    def slots(self) -> int:
        endpoint = self._registry.get(self._name)
        return (endpoint.capabilities.slots if endpoint is not None else None) or 1

    def _profile_name(self, model: str) -> str:
        """The name the model profile is looked up by."""
        if self._name == FAST or model != self._name:
            return model
        standard = self._registry.get(FAST)  # not probed yet: same model files as the fast server
        return (standard.capabilities.model if standard is not None else None) or model

    def _current(self) -> LlamaDecisionBackend:
        endpoint = self._registry.require(self._name)
        model = endpoint.capabilities.model or self._name
        key = (model, self.slots(), id(endpoint.client))  # a new provider is a new client
        if self._backend is None or key != self._key:
            self._backend = LlamaDecisionBackend(
                endpoint.client,
                model=model,
                profile=profile_for(self._profile_name(model)),
                route=self._route,
                capabilities=lambda: endpoint.capabilities,
                slots=key[1],
                metrics=self._metrics,
                clock=self._clock,
                executor=self._executors.image if self._executors is not None else None,
            )
            self._key = key
        return self._backend

    async def decide(self, request: DecisionRequest) -> DecisionResult:
        return await self._current().decide(request)


def deep_chat(registry: EndpointRegistry) -> Callable[[], ChatClient | None]:
    """The deep endpoint as a ChatClient (None while it is not configured)."""

    def make() -> ChatClient | None:
        endpoint = registry.get("deep")
        if endpoint is None:
            return None
        model = endpoint.capabilities.model or "deep"
        return LlamaChatClient(endpoint.client, model=model, profile=profile_for(model))

    return make


def perception_client(
    registry: EndpointRegistry, executors: Executors
) -> Callable[[], LocalizationClient | None]:
    """The perception endpoint as a localization client (None while it is not configured)."""

    def make() -> LocalizationClient | None:
        endpoint = registry.get("perception")
        if endpoint is None:
            return None
        return PerceptionHttpClient(endpoint.client, executor=executors.image)

    return make


@dataclass(slots=True)
class EndpointView:
    """How the runtimes see the endpoints (registry-backed, or always ready in tests)."""

    registry: EndpointRegistry | None = None
    storage: StorageHealth | None = None  # the data disk: a full one is a problem of every stream

    def usable(self, name: str) -> bool:
        if self.registry is None:
            return True
        endpoint = self.registry.get(name)
        if endpoint is None:
            return False
        if endpoint.breaker.state is BreakerState.OPEN:
            return False
        return endpoint.state is not EndpointState.DOWN  # unprobed counts as usable

    def configured(self, name: str) -> bool:
        return self.registry is None or self.registry.get(name) is not None

    def problems(self, specs: Sequence[AskSpec]) -> list[str]:
        out = self._endpoint_problems(specs)
        if self.storage is not None and (disk := self.storage.problem()) is not None:
            out.append(disk)
        return out

    def _endpoint_problems(self, specs: Sequence[AskSpec]) -> list[str]:
        out: list[str] = []
        if any(s.escalate.on_transition for s in specs) and not self.usable("deep"):
            what = "not configured" if not self.configured("deep") else "down"
            out.append(f"deep endpoint {what}: state changes are not confirmed")
        if any(s.target for s in specs) and not self.usable("perception"):
            what = "not configured" if not self.configured("perception") else "down"
            out.append(f"perception endpoint {what}: no heatmaps")
        return out

    def notes(self, specs: Sequence[AskSpec]) -> list[HealthNote]:
        """The same problems with stable codes (deep_not_configured, perception_down, ...)."""
        notes = list(notes_for(self._endpoint_problems(specs)))
        if self.storage is not None and (disk := self.storage.note()) is not None:
            notes.append(disk)
        return notes


class DeepJsonChat:
    """The ask compiler's JsonChat over the deep endpoint (json_schema, thinking off)."""

    def __init__(self, registry: EndpointRegistry) -> None:
        self._registry = registry

    @property
    def model_id(self) -> str:
        endpoint = self._registry.require("deep")
        return endpoint.capabilities.model or "deep"

    async def complete_json(
        self,
        system: str,
        user_text: str,
        schema: Mapping[str, Any],
        *,
        image_jpeg: bytes | None = None,
        timeout_s: float = DEFAULT_COMPILE_TIMEOUT_S,
    ) -> dict[str, Any]:
        endpoint = self._registry.require("deep")
        model = self.model_id
        chat = LlamaChatClient(endpoint.client, model=model, profile=profile_for(model), timeout_s=timeout_s)
        images = (image_jpeg,) if image_jpeg is not None else ()
        answer = await chat.complete(
            [ChatMessage("system", system), ChatMessage("user", user_text, images=images)],
            json_schema=dict(schema),
        )
        value = json.loads(answer)
        if not isinstance(value, dict):
            raise InferenceProtocolError("deep: the answer is not a JSON object")
        return value


def ask_compiler(
    registry: EndpointRegistry, clock: Clock, scheduler: InferenceScheduler | None = None
) -> AskCompiler:
    """The compiler with the deep model while one is configured, heuristic-only otherwise
    (looked up on every compile: a provider saved in Settings applies at once).
    With `scheduler`, compiles queue behind live escalations on the deep slot (review M3)."""
    chat = DeepJsonChat(registry)
    return AskCompiler(
        None,
        clock=clock,
        scheduler=scheduler,
        chat_source=lambda: chat if registry.get("deep") is not None else None,
    )


def _specs(asks: Sequence[RuntimeAsk]) -> list[tuple[str, AskSpec]]:
    return [(a.id, a.spec) for a in asks]


class StreamManager:
    def __init__(
        self,
        *,
        scheduler: InferenceScheduler,
        backend: DecisionBackend,
        bus: EventBus,
        frame_store: FrameStore,
        executors: Executors,
        clock: Clock,
        store: Store | None = None,
        confirmer: Confirmer | None = None,
        metrics: Metrics | None = None,
        registry: EndpointRegistry | None = None,
        config: RuntimeConfig | None = None,
        slots: Callable[[], int] | None = None,
        perception: Callable[[], LocalizationClient | None] | None = None,
        sources: Callable[[Stream, RunMode], SourceFactory] | None = None,
        high_detail: HighDetail | None = None,
    ) -> None:
        self._high_detail = high_detail  # None: no high-detail server on this install
        # (stream id) -> (alerts held for the database, lost beyond the hold's cap); the app sets it
        self.alert_health: Callable[[str], tuple[int, int]] = lambda stream_id: (0, 0)
        # (stream id, run id) -> the `notes_*` counters of the run's note writer; the app sets it
        self.note_stats: Callable[[str, str], Mapping[str, int]] = lambda stream_id, run_id: {}
        # Called with the stream id when a deleted stream is forgotten: services that keep a
        # per-stream entry of their own drop it (the app adds the memory service and the alerts).
        self.on_forget: list[Callable[[str], None]] = []
        # Called with (run id, the stream's asks) on every ask change: the alerts drop what they
        # cached of an ask deleted or edited while the run goes on.
        self.on_asks: list[Callable[[str, Sequence[Ask]], None]] = []
        self._perception = perception  # boxes, tracks and counts for asks with a target
        self._sources = sources or default_source_factory  # a stream's frames unless a call passes some
        self._scheduler = scheduler
        self._backend = backend
        self._bus = bus
        self._frame_store = frame_store
        self._executors = executors
        self._clock = clock
        self._store = store
        self._confirmer = confirmer
        self._metrics = metrics
        self._endpoints = EndpointView(registry)
        self.config = config or RuntimeConfig()
        self._slots = slots or (lambda: 1)
        self._runtimes: dict[str, StreamRuntime] = {}
        self._started = 0
        self._closed = False

    @classmethod
    def from_registry(
        cls,
        registry: EndpointRegistry,
        *,
        scheduler: InferenceScheduler,
        bus: EventBus,
        frame_store: FrameStore,
        executors: Executors,
        clock: Clock,
        store: Store | None,
        metrics: Metrics | None = None,
        route: ReadoutRouteSetting = "auto",
        config: RuntimeConfig | None = None,
    ) -> StreamManager:
        backend = RegistryDecisionBackend(
            registry, route=route, metrics=metrics, clock=clock, executors=executors
        )
        # Built whether or not a deep or high-detail provider exists now: the admin can add one
        # while the app runs, and each answers "not there" until then.
        confirmer = DeepConfirmer(deep_chat(registry))
        hd_backend = RegistryDecisionBackend(
            registry,
            endpoint=HIGH_DETAIL,
            route=route,
            metrics=metrics,
            clock=clock,
            executors=executors,
        )
        view = EndpointView(registry)
        high_detail = HighDetail(
            backend=hd_backend,
            present=lambda: view.configured(HIGH_DETAIL),
            usable=lambda: view.usable(HIGH_DETAIL),
            capacity=lambda: scheduler.capacity().get(HIGH_DETAIL),
            slots=hd_backend.slots,
        )
        return cls(
            scheduler=scheduler,
            backend=backend,
            bus=bus,
            frame_store=frame_store,
            executors=executors,
            clock=clock,
            store=store,
            confirmer=confirmer,
            metrics=metrics,
            registry=registry,
            config=config,
            slots=backend.slots,
            perception=perception_client(registry, executors),
            high_detail=high_detail,
        )

    def set_storage_health(self, health: StorageHealth | None) -> None:
        """Streams report a full data disk as a problem (code `disk_full`) while it lasts."""
        self._endpoints.storage = health

    # --- queries ---------------------------------------------------------------------------

    def runtime(self, stream_id: str) -> StreamRuntime | None:
        return self._runtimes.get(stream_id)

    def forget(self, stream_id: str) -> bool:
        """The stream was deleted: drop its finished runtime (frame windows, queues, aggregators),
        its drop count and its metric series. False, and nothing dropped, while its run is still
        going (a stopping run is not done). No `await`, so no other task runs in between: a
        request that comes after finds no runtime, never a half-removed one."""
        runtime = self._runtimes.get(stream_id)
        if runtime is not None and not runtime.done:
            return False
        self._runtimes.pop(stream_id, None)
        self._scheduler.forget_stream(stream_id)
        if self._metrics is not None:
            self._metrics.forget_stream(stream_id)
        for hook in self.on_forget:
            hook(stream_id)
        return True

    def status(self, stream_id: str) -> StreamStatus | None:
        runtime = self._runtimes.get(stream_id)
        return runtime.status() if runtime is not None else None

    def statuses(self) -> list[StreamStatus]:
        return [r.status() for r in self._runtimes.values()]

    def demand_hz(self) -> float:
        """Answers per second all running streams ask for."""
        return sum(r.demand_hz() for r in self._runtimes.values() if not r.done)

    def capacity_hz(self) -> float | None:
        """The fast endpoint's measured answers per second (over the last 10 s)."""
        return self._scheduler.capacity().get(FAST)

    def high_detail_configured(self) -> bool:
        """Whether this install has a high-detail server (OPENSPAN03_FAST_HD_URL)."""
        if self._high_detail is None:
            return False
        registry = self._endpoints.registry
        return registry is None or registry.get(HIGH_DETAIL) is not None

    def detail_in_effect(self, detail: str) -> str:
        """What a stream's `detail` setting means on this install: `high` needs the server
        to be configured (whether it answers right now is the running stream's status)."""
        return "high" if detail == "high" and self.high_detail_configured() else "standard"

    def frame_side(self, requested: int | None) -> FrameSide:
        """What a stream's `frame_max_side` (None: the install default) comes to on this install:
        the size a start now would use, held to the operator's cap."""
        return default_source_factories().side_for(requested)

    def frame_side_bounds(self) -> tuple[int, int]:
        """(install default, operator's cap) of the picture size."""
        factories = default_source_factories()
        return factories.file.max_side, factories.frame_side_limit

    def frame_side_view(self, stream: Stream) -> tuple[int, tuple[str, ...]]:
        """(side, note codes) a start of `stream` would use now, for the stream's own page: the
        cap, and whether the image tokens of its detail setting can carry that size."""
        fs = self.frame_side(stream.frame_max_side)
        tokens = (
            HIGH_DETAIL_IMAGE_TOKENS
            if self.detail_in_effect(stream.detail) == "high"
            else STANDARD_IMAGE_TOKENS
        )
        notes: tuple[str, ...] = fs.notes
        if exceeds_model_input(*reference_frame(fs.side), tokens):
            notes = (*notes, "beyond_model_input")
        return fs.side, notes

    def demand_by_server(self) -> dict[str, float]:
        """Answers per second the running streams ask of each fast server (standard, high detail)."""
        out = {FAST: 0.0, HIGH_DETAIL: 0.0}
        for runtime in self._runtimes.values():
            if not runtime.done:
                server = HIGH_DETAIL if runtime.detail_in_effect == "high" else FAST
                out[server] += runtime.demand_hz()
        return out

    def set_detail(self, stream_id: str, detail: str) -> bool:
        """Apply a changed `detail` setting to the stream's running run (from its next
        request; nothing restarts). False when the stream is not running."""
        runtime = self._runtimes.get(stream_id)
        if runtime is None or runtime.done:
            return False
        runtime.set_detail(detail)
        return True

    # --- control ---------------------------------------------------------------------------

    def _deps(self) -> RuntimeDeps:
        return RuntimeDeps(
            scheduler=self._scheduler,
            backend=self._backend,
            bus=self._bus,
            frame_store=self._frame_store,
            executors=self._executors,
            clock=self._clock,
            store=self._store,
            confirmer=self._confirmer if self._endpoints.configured("deep") else None,
            metrics=self._metrics,
            fast_ready=lambda: self._endpoints.usable(FAST),
            optional_problems=self._endpoints.problems,
            optional_notes=self._endpoints.notes,
            capacity=self.capacity_hz,
            perception=self._perception,
            high_detail=self._high_detail,
            alerts_held=self.alert_health,
            note_stats=self.note_stats,
        )

    @staticmethod
    def _runtime_asks(asks: Iterable[Ask]) -> list[RuntimeAsk]:
        out = [
            RuntimeAsk(a.id, a.spec)
            for a in sorted(asks, key=lambda a: (a.position, a.id))
            if a.enabled and a.spec
        ]
        if not out:
            raise ValidationFailed("the stream has no enabled, compiled asks")
        return out

    def _check_free(self, stream_id: str) -> None:
        if self._closed:
            raise ValidationFailed("the app is shutting down")
        self._check_fast_provider()
        current = self._runtimes.get(stream_id)
        if current is not None and not current.done:
            raise Conflict(f"stream {stream_id} is already running")

    def _check_fast_provider(self) -> None:
        """No fast model, no decisions: refuse with a reason the UI turns into a link to
        Settings > Models. Not applied when a test hands the manager a backend."""
        registry = self._endpoints.registry
        if registry is not None and registry.get(FAST) is None:
            raise FastProviderMissing("no fast model is set up: add its address under Settings > Models")

    async def start(
        self,
        stream: Stream,
        asks: Sequence[Ask],
        *,
        mode: RunMode,
        source_factory: SourceFactory | None = None,
        config: RuntimeConfig | None = None,
        keep_latches: bool | None = None,
    ) -> StreamStatus:
        """Start a new run of `stream` with its enabled asks; returns the first status.

        With `keep_latches`, a latched ask ("has X happened?") that fired in an earlier
        run of the stream starts ON (task 4.8). Default: kept for live monitors (cameras,
        browser push), not for a new run of a file (Phase 2 review M1)."""
        if keep_latches is None:
            keep_latches = keeps_latches(stream)
        self._check_free(stream.id)
        runtime_asks = self._runtime_asks(asks)
        factory = source_factory or self._sources(stream, mode)
        history: dict[str, str] = {}
        if keep_latches and self._store is not None:
            history = await event_history(self._store, stream.id, _specs(runtime_asks), latched_only=True)
        run = Run(
            id=new_id(), stream_id=stream.id, mode=mode, models=self._models(), started_at=self._clock.now()
        )
        return await self._launch(
            stream.id,
            run,
            runtime_asks,
            factory,
            config,
            resume=None,
            history=history,
            kind=stream.kind,
            detail=stream.detail,
            frame_side=self.frame_side(stream.frame_max_side),
        )

    async def resume(
        self,
        stream: Stream,
        asks: Sequence[Ask],
        run_id: str,
        *,
        source_factory: SourceFactory | None = None,
        config: RuntimeConfig | None = None,
    ) -> StreamStatus:
        """Continue a run that stopped or crashed from its last stored decision.

        Replayed beats add nothing twice (the writes are idempotent)."""
        if self._store is None:
            raise ValidationFailed("resuming needs a database")
        self._check_free(stream.id)
        runtime_asks = self._runtime_asks(asks)
        async with self._store.unit_of_work() as uow:
            run = await uow.runs.get(run_id)
            if run is None or run.stream_id != stream.id:
                raise NotFound(f"run {run_id}")
            last = {d.ask_id: d for d in await uow.decisions.last_for_run(run_id)}
            changes = await uow.events.latest_state_changes([run_id])
        open_events = {e.ask_id: e for e in changes if e.ask_id is not None and e.end_ms is None}
        resume = ResumeState(
            run=run.model_copy(update={"ended_at": None}), last=last, open_events=open_events
        )
        factory = source_factory or self._sources(stream, run.mode)
        specs = _specs(runtime_asks)
        history = await event_history(self._store, stream.id, specs, run_id=run_id)  # this run
        if keeps_latches(stream):  # and, for a live monitor, latches from every run (task 4.8)
            history |= await event_history(self._store, stream.id, specs, latched_only=True)
        return await self._launch(
            stream.id,
            run,
            runtime_asks,
            factory,
            config,
            resume=resume,
            history=history,
            kind=stream.kind,
            detail=stream.detail,
            frame_side=self.frame_side(stream.frame_max_side),
        )

    def tell_asks(self, stream_id: str, asks: Sequence[Ask]) -> None:
        """An ask change that the engine need not follow, only the `on_asks` hooks of a running run."""
        runtime = self._runtimes.get(stream_id)
        if runtime is not None and not runtime.done:
            for hook in self.on_asks:
                hook(runtime.run_id, asks)

    async def apply_asks(self, stream: Stream, asks: Sequence[Ask], run_id: str) -> str:
        """Make the engine follow the stream's asks after an ask change; `run_id` is the run
        to resume when nothing runs. Returns what was done: "stopped" (no enabled ask
        left), "restarted" (stop, then resume of the same run with the new asks),
        "resumed" (the run was not running), or "idle" (nothing to run)."""
        enabled = any(a.enabled and a.spec is not None for a in asks)
        runtime = self._runtimes.get(stream.id)
        for hook in self.on_asks:
            hook(runtime.run_id if runtime is not None else run_id, asks)
        if runtime is not None and not runtime.done and enabled:
            runtime_asks = self._runtime_asks(asks)
            blocker = runtime.swap_blocker(runtime_asks)
            if blocker is None:
                joining = [a for a in runtime_asks if a.id not in runtime.ask_ids]
                primed = await self._priming(stream, runtime.run_id, joining)
                blocker = runtime.swap_blocker(runtime_asks)  # the run may have ended during the read
                if blocker is None:
                    runtime.swap_asks(runtime_asks, primed)
                    return "swapped"
            _log.info("stream %s: ask change by restart: %s", stream.id, blocker)
        if runtime is not None and not runtime.done:
            await runtime.stop(ASKS_CHANGED if enabled else NO_ASKS)
            if not enabled:
                return "stopped"
            try:
                await self.resume(stream, asks, runtime.run_id)
            except BaseException:  # those who kept the run's state for the resume let go of it
                ended = replace(runtime.status(), reason="not restarted with the changed asks")
                self._bus.publish(STATUS_TOPIC, ended)
                raise
            return "restarted"
        if not enabled:
            return "idle"
        await self.resume(stream, asks, runtime.run_id if runtime is not None else run_id)
        return "resumed"

    async def _priming(
        self, stream: Stream, run_id: str, asks: Sequence[RuntimeAsk]
    ) -> dict[str, AskPriming]:
        """Where asks joining a running run start: their last stored state in this run, a
        latch that fired in any run, their open event (the same rules as a resume)."""
        if not asks or self._store is None:
            return {}
        ids = {a.id for a in asks}
        async with self._store.unit_of_work() as uow:
            last = {d.ask_id: d for d in await uow.decisions.last_for_run(run_id) if d.ask_id in ids}
            changes = await uow.events.latest_state_changes([run_id])
        open_events = {e.ask_id: e for e in changes if e.ask_id is not None}
        specs = _specs(asks)
        standing = await event_history(self._store, stream.id, specs, run_id=run_id)
        latched = (
            await event_history(self._store, stream.id, specs, latched_only=True)
            if keeps_latches(stream)
            else {}
        )
        out: dict[str, AskPriming] = {}
        for ask in asks:
            state = last[ask.id].state if ask.id in last else None
            if state in (None, BoolState.UNKNOWN.value):  # stored while stale: what the events say
                state = standing.get(ask.id)
            if latched.get(ask.id) == "on":
                state = "on"
            standing_event = open_events.get(ask.id)
            if standing_event is not None and standing_event.end_ms is not None:
                standing_event = None  # closed: it stays closed
            out[ask.id] = AskPriming(state=state, open_event=standing_event)
        return out

    async def auto_resume(self, stream_ids: Iterable[str]) -> list[StreamStatus]:
        """Hook for monitors (Phase 5): resume the latest unfinished live run of each stream."""
        if self._store is None:
            return []
        out: list[StreamStatus] = []
        for stream_id in stream_ids:
            async with self._store.unit_of_work() as uow:
                stream = await uow.streams.get(stream_id)
                asks = await uow.asks.list_for_stream(stream_id)
                runs = await uow.runs.list_for_stream(stream_id)
            if stream is None or not runs or runs[0].ended_at is not None or runs[0].mode is not RunMode.LIVE:
                continue
            try:
                out.append(await self.resume(stream, asks, runs[0].id))
            except (ValidationFailed, Conflict, NotFound) as exc:
                _log.warning("auto-resume of stream %s skipped: %s", stream_id, exc)
        return out

    async def _launch(
        self,
        stream_id: str,
        run: Run,
        asks: list[RuntimeAsk],
        factory: SourceFactory,
        config: RuntimeConfig | None,
        *,
        resume: ResumeState | None,
        history: dict[str, str] | None = None,
        kind: StreamKind | None = None,
        detail: str = "standard",
        frame_side: FrameSide | None = None,
    ) -> StreamStatus:
        slots = max(1, self._slots())
        self._scheduler.set_concurrency(FAST, slots)
        if self._high_detail is not None:  # its own limit: the two servers never wait for each other
            self._scheduler.set_concurrency(HIGH_DETAIL, max(1, self._high_detail.slots()))
        slot = self._started % slots
        self._started += 1
        runtime = StreamRuntime(
            stream_id=stream_id,
            run=run,
            asks=asks,
            source_factory=factory,
            deps=self._deps(),
            config=config or self.config,
            slot=slot,
            resume=resume,
            history=history,
            source_kind=kind.value if kind is not None else None,
            detail=detail,
            frame_side=frame_side,
        )
        self._runtimes[stream_id] = runtime
        await runtime.start()
        return runtime.status()

    def _models(self) -> dict[str, str]:
        registry = self._endpoints.registry
        if registry is None:
            return {}
        return {e.name: e.capabilities.model for e in registry.endpoints if e.capabilities.model is not None}

    async def stop(self, stream_id: str, reason: str = "stopped by user") -> StreamStatus:
        runtime = self._runtimes.get(stream_id)
        if runtime is None:
            raise NotFound(f"stream {stream_id} is not running")
        return await runtime.stop(reason)

    async def shutdown(self, reason: str = APP_SHUTDOWN) -> None:
        """Stop every stream, flushing what each has buffered."""
        self._closed = True
        running = [r for r in self._runtimes.values() if not r.done]
        await asyncio.gather(*(r.stop(reason) for r in running), return_exceptions=True)
