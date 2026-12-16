"""Prometheus metrics (plan: per-stage latency, effective Hz, dropped beats, queue depth,
endpoint and breaker states, source reconnects).

Metrics live on a registry passed in, so tests and several app instances do not clash.
"""

from __future__ import annotations

import contextlib
from enum import IntEnum, StrEnum

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest

# 5 ms to 10 s: covers a cached ask (~30 ms) up to a cold deep-model call.
LATENCY_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.2, 0.35, 0.5, 0.75, 1.0, 2.0, 5.0, 10.0)


class EndpointState(StrEnum):
    READY = "ready"
    WARMING = "warming"
    DOWN = "down"


class BreakerState(IntEnum):
    CLOSED = 0
    HALF_OPEN = 1
    OPEN = 2


class Metrics:
    def __init__(self, registry: CollectorRegistry | None = None) -> None:
        self.registry = registry if registry is not None else CollectorRegistry()
        r = self.registry
        self.stage_latency = Histogram(
            "openspan03_stage_latency_seconds",
            "Latency of one pipeline stage (decode, change, decide, localize, persist, beat).",
            ["stage"],
            buckets=LATENCY_BUCKETS,
            registry=r,
        )
        self.effective_hz = Gauge(
            "openspan03_effective_hz", "Beats evaluated per second, per stream.", ["stream"], registry=r
        )
        self.dropped_beats = Counter(
            "openspan03_dropped_beats", "Beats dropped because a newer one arrived.", ["stream"], registry=r
        )
        self.queue_depth = Gauge("openspan03_queue_depth", "Items waiting in a queue.", ["queue"], registry=r)
        self.endpoint_state = Gauge(
            "openspan03_endpoint_state",
            "Inference endpoint health, one-hot over states.",
            ["endpoint", "state"],
            registry=r,
        )
        self.breaker_state = Gauge(
            "openspan03_breaker_state",
            "Circuit breaker per endpoint: 0 closed, 1 half-open, 2 open.",
            ["endpoint"],
            registry=r,
        )
        self.alerts_held = Gauge(
            "openspan03_alerts_held",
            "Alerts and state changes held in memory because the database cannot be reached.",
            registry=r,
        )
        self.alerts_lost = Counter(
            "openspan03_alerts_lost",
            "Alerts or state changes lost because the hold for an unreachable database was full.",
            registry=r,
        )
        self.source_reconnects = Counter(
            "openspan03_source_reconnects", "Reconnects of a video source.", ["stream"], registry=r
        )

    def forget_stream(self, stream_id: str) -> None:
        """Drop the series that carry this stream's id (it was deleted): a series per stream ever
        created would make /metrics longer for the life of the install."""
        for metric in (self.effective_hz, self.dropped_beats, self.source_reconnects):
            with contextlib.suppress(KeyError):  # never written: nothing to drop
                metric.remove(stream_id)

    def forget_queue(self, queue: str) -> None:
        """Drop one `queue_depth` series (the persistence queue of a run that ended)."""
        with contextlib.suppress(KeyError):
            self.queue_depth.remove(queue)

    def set_endpoint_state(self, endpoint: str, state: EndpointState) -> None:
        for candidate in EndpointState:
            self.endpoint_state.labels(endpoint=endpoint, state=candidate.value).set(
                1.0 if candidate is state else 0.0
            )

    def set_breaker_state(self, endpoint: str, state: BreakerState) -> None:
        self.breaker_state.labels(endpoint=endpoint).set(int(state))


def render(registry: CollectorRegistry) -> bytes:
    """Prometheus text exposition for /metrics."""
    return generate_latest(registry)
