"""The ByteTrack-style tracker (domain/tracks.py): exact logic on computed tracks."""

import itertools

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from openspan03.domain.tracks import Detection, Tracker, TrackerConfig, iou_matrix, linear_assignment

DT = 0.2  # 5 fps


def box_at(cx: float, cy: float, w: float = 0.1, h: float = 0.2) -> tuple[float, float, float, float]:
    return (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)


def det(cx: float, cy: float, score: float = 0.9, w: float = 0.1, h: float = 0.2) -> Detection:
    return Detection(box=box_at(cx, cy, w, h), score=score)


def centre(box: tuple[float, float, float, float]) -> tuple[float, float]:
    return ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)


def test_one_object_keeps_its_id_and_follows_the_detections() -> None:
    tr = Tracker()
    ids = set()
    for k in range(20):
        out = tr.step(k * DT, [det(0.1 + 0.02 * k, 0.5)])
        assert len(out) == 1
        ids.add(out[0].id)
        assert centre(out[0].box)[0] == pytest.approx(0.1 + 0.02 * k, abs=0.01)
        assert out[0].age_s == 0.0
    assert ids == {1}


def test_identity_survives_an_occlusion_gap_shorter_than_max_lost() -> None:
    tr = Tracker(TrackerConfig(max_lost_s=2.0))
    for k in range(10):
        (first,) = tr.step(k * DT, [det(0.1 + 0.02 * k, 0.5)])
    # 1.2 s behind a pillar: the detector runs and finds nothing
    for k in range(10, 16):
        tr.step(k * DT, [])
    out = tr.step(16 * DT, [det(0.1 + 0.02 * 16, 0.5)])
    assert [o.id for o in out] == [first.id]


def test_a_gap_longer_than_max_lost_gives_a_new_id() -> None:
    tr = Tracker(TrackerConfig(max_lost_s=1.0))
    for k in range(5):
        tr.step(k * DT, [det(0.3, 0.5)])
    reported = [len(tr.step(k * DT, [])) for k in range(5, 12)]
    assert reported[0] == 1  # briefly reported while lost
    assert reported[-1] == 0
    assert tr._tracks == []  # removed after 1 s
    tr.step(12 * DT, [det(0.3, 0.5)])
    out = tr.step(13 * DT, [det(0.3, 0.5)])  # tentative -> confirmed
    assert [o.id for o in out] == [2]


def test_low_score_detections_keep_a_track_alive_but_never_start_one() -> None:
    tr = Tracker(TrackerConfig(high_score=0.5, low_score=0.1, new_track_score=0.5))
    for k in range(5):
        (o,) = tr.step(k * DT, [det(0.2 + 0.02 * k, 0.5)])
    # partly occluded: scores drop to 0.2 (second-stage match)
    for k in range(5, 10):
        out = tr.step(k * DT, [det(0.2 + 0.02 * k, 0.5, score=0.2), det(0.8, 0.2, score=0.3)])
        assert [x.id for x in out] == [o.id]
        assert out[0].score == pytest.approx(0.2)
        assert out[0].age_s == 0.0
    assert tr.next_id == 2  # the 0.3 detection elsewhere never became a track


def test_crossing_objects_keep_their_ids() -> None:
    tr = Tracker()
    left_id = right_id = 0
    for k in range(25):
        a = det(0.1 + 0.03 * k, 0.50)  # moves right
        b = det(0.85 - 0.03 * k, 0.56)  # moves left, slightly lower in the frame
        out = tr.step(k * DT, [a, b])
        assert len(out) == 2
        by_x = {o.id: centre(o.box)[0] for o in out}
        if k == 0:
            left_id = min(by_x, key=lambda i: by_x[i])
            right_id = max(by_x, key=lambda i: by_x[i])
        else:
            assert set(by_x) == {left_id, right_id}
            assert by_x[left_id] == pytest.approx(0.1 + 0.03 * k, abs=0.02)
            assert by_x[right_id] == pytest.approx(0.85 - 0.03 * k, abs=0.02)


def test_birth_needs_confirmation_after_the_first_step() -> None:
    tr = Tracker(TrackerConfig(confirm_within_s=0.5))
    assert [o.id for o in tr.step(0.0, [det(0.2, 0.5)])] == [1]  # first step: no history, confirmed
    out = tr.step(DT, [det(0.2, 0.5), det(0.7, 0.5)])
    assert [o.id for o in out] == [1]  # the newcomer is tentative
    out = tr.step(2 * DT, [det(0.2, 0.5), det(0.7, 0.5)])
    assert [o.id for o in out] == [1, 2]
    # a one-off false positive is never reported and its id is spent
    tr.step(3 * DT, [det(0.2, 0.5), det(0.7, 0.5), det(0.45, 0.1)])
    for k in range(4, 9):
        out = tr.step(k * DT, [det(0.2, 0.5), det(0.7, 0.5)])
    assert [o.id for o in out] == [1, 2]
    assert tr.next_id == 4


def test_detections_below_the_birth_threshold_start_nothing() -> None:
    tr = Tracker(TrackerConfig(new_track_score=0.6))
    for k in range(5):
        assert tr.step(k * DT, [det(0.5, 0.5, score=0.55)]) == []


def test_death_after_max_lost_and_reporting_window() -> None:
    tr = Tracker(TrackerConfig(max_lost_s=1.0, report_lost_s=0.4))
    for k in range(3):
        tr.step(k * DT, [det(0.5, 0.5)])
    assert len(tr.step(3 * DT, [])) == 1  # lost 0.2 s ago: still reported
    assert tr.step(2 * DT + 0.39, None)[0].age_s == pytest.approx(0.39, abs=1e-6)
    assert len(tr.step(5 * DT, [])) == 0  # lost 0.6 s: kept, not reported
    assert len(tr._tracks) == 1
    tr.step(5 * DT + 1.01, [])
    assert tr._tracks == []


def test_predict_only_steps_coast_between_detections() -> None:
    """The detector at 2 Hz, the tracker on every 5 fps frame: the box moves in between."""
    tr = Tracker()
    xs = []
    for k in range(30):
        t = k * DT
        x = 0.1 + 0.1 * t  # 0.1 frame widths per second
        detections = [det(x, 0.5)] if k % 3 == 0 else None
        out = tr.step(t, detections)
        assert len(out) == 1
        xs.append(centre(out[0].box)[0])
        if k >= 12:
            assert xs[-1] == pytest.approx(x, abs=0.01)
    assert all(b >= a - 1e-9 for a, b in itertools.pairwise(xs[6:]))  # moves steadily right


def test_time_must_not_go_backwards_and_config_is_checked() -> None:
    tr = Tracker()
    tr.step(1.0, [])
    with pytest.raises(ValueError, match="backwards"):
        tr.step(0.5, [])
    with pytest.raises(ValueError, match="low_score"):
        TrackerConfig(high_score=0.1, low_score=0.5)
    with pytest.raises(ValueError, match="positive"):
        TrackerConfig(max_lost_s=-1)


def test_invalid_boxes_and_the_track_cap_are_ignored() -> None:
    tr = Tracker(TrackerConfig(max_tracks=2))
    flat = Detection(box=(0.2, 0.2, 0.2, 0.4), score=0.9)
    out = tr.step(0.0, [flat, det(0.1, 0.5), det(0.5, 0.5), det(0.9, 0.5)])
    assert [o.id for o in out] == [1, 2]


def test_iou_matrix_and_assignment() -> None:
    assert iou_matrix([], [box_at(0.5, 0.5)]).shape == (0, 1)
    m = iou_matrix([box_at(0.5, 0.5)], [box_at(0.5, 0.5), box_at(0.9, 0.9)])
    assert m[0, 0] == pytest.approx(1.0)
    assert m[0, 1] == 0.0
    assert linear_assignment(np.zeros((0, 3))) == []
    cost = np.array([[4.0, 1.0, 3.0], [2.0, 0.0, 5.0], [3.0, 2.0, 2.0]])
    assert linear_assignment(cost) == [(0, 1), (1, 0), (2, 2)]
    for sub in (cost[:, :2], cost[:2].T):  # rectangular, both ways: two pairs of total cost 3
        pairs = linear_assignment(sub)
        assert len(pairs) == 2
        assert sum(sub[r, c] for r, c in pairs) == pytest.approx(3.0)


@settings(max_examples=80, deadline=None)
@given(
    st.integers(1, 4),
    st.integers(1, 4),
    st.lists(st.floats(0, 10, allow_nan=False), min_size=16, max_size=16),
)
def test_assignment_is_optimal(n: int, m: int, values: list[float]) -> None:
    cost = np.array(values[: n * m]).reshape(n, m) if n * m <= 16 else np.zeros((n, m))
    pairs = linear_assignment(cost)
    assert len(pairs) == min(n, m)
    assert len({r for r, _ in pairs}) == len({c for _, c in pairs}) == len(pairs)
    best = min(
        sum(cost[r, c] for r, c in zip(rows, cols, strict=False))
        for rows in itertools.permutations(range(n), min(n, m))
        for cols in itertools.permutations(range(m), min(n, m))
    )
    assert sum(cost[r, c] for r, c in pairs) == pytest.approx(best)


_det = st.builds(
    det,
    st.floats(0.05, 0.95),
    st.floats(0.1, 0.9),
    st.floats(0.0, 1.0),
)
_step = st.one_of(st.none(), st.lists(_det, max_size=6))


@settings(max_examples=150, deadline=None)
@given(st.lists(st.tuples(st.floats(0.01, 1.0), _step), min_size=1, max_size=40))
def test_no_id_is_ever_reused_and_runs_are_deterministic(
    steps: list[tuple[float, list[Detection] | None]],
) -> None:
    def run() -> list[list[tuple[int, tuple[float, float, float, float]]]]:
        tr = Tracker()
        t = 0.0
        born: set[int] = set()  # every id a track was ever created with
        alive_before: set[int] = set()
        history = []
        for dt, dets in steps:
            t += dt
            out = tr.step(t, dets)
            alive = {x.id for x in tr._tracks}
            new = alive - alive_before
            assert not (new & born), "a new track got an id that was used before"
            born |= new
            alive_before = alive
            ids = [o.id for o in out]
            assert len(set(ids)) == len(ids)
            assert set(ids) <= alive
            assert all(1 <= i < tr.next_id for i in ids)
            for o in out:
                assert all(0.0 <= v <= 1.0 for v in o.box)
                assert o.box[0] <= o.box[2]
                assert o.box[1] <= o.box[3]
            history.append([(o.id, o.box) for o in out])
        assert tr.next_id == len(born) + 1  # ids are consecutive, none skipped or repeated
        return history

    assert run() == run()
