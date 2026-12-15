from prometheus_client import CollectorRegistry

from openspan03.metrics import BreakerState, EndpointState, Metrics, render


def sample(metrics: Metrics, name: str, labels: dict[str, str]) -> float | None:
    return metrics.registry.get_sample_value(name, labels)


def test_plan_metric_names_are_exposed() -> None:
    m = Metrics(CollectorRegistry())
    m.stage_latency.labels(stage="decide").observe(0.05)
    m.effective_hz.labels(stream="s1").set(2.1)
    m.dropped_beats.labels(stream="s1").inc()
    m.queue_depth.labels(queue="inference").set(3)
    m.set_endpoint_state("fast", EndpointState.READY)
    m.set_breaker_state("fast", BreakerState.OPEN)
    m.source_reconnects.labels(stream="s1").inc()
    text = render(m.registry).decode()
    for name in (
        "openspan03_stage_latency_seconds_bucket",
        "openspan03_effective_hz",
        "openspan03_dropped_beats_total",
        "openspan03_queue_depth",
        "openspan03_endpoint_state",
        "openspan03_breaker_state",
        "openspan03_source_reconnects_total",
    ):
        assert name in text


def test_endpoint_state_is_one_hot() -> None:
    m = Metrics(CollectorRegistry())
    m.set_endpoint_state("deep", EndpointState.WARMING)
    m.set_endpoint_state("deep", EndpointState.DOWN)
    values = {
        s.value: sample(m, "openspan03_endpoint_state", {"endpoint": "deep", "state": s.value})
        for s in EndpointState
    }
    assert values == {"ready": 0.0, "warming": 0.0, "down": 1.0}


def test_breaker_state_is_numeric() -> None:
    m = Metrics(CollectorRegistry())
    m.set_breaker_state("fast", BreakerState.HALF_OPEN)
    assert sample(m, "openspan03_breaker_state", {"endpoint": "fast"}) == 1.0
    m.set_breaker_state("fast", BreakerState.CLOSED)
    assert sample(m, "openspan03_breaker_state", {"endpoint": "fast"}) == 0.0


def test_separate_registries_do_not_clash() -> None:
    Metrics(CollectorRegistry())
    Metrics(CollectorRegistry())
