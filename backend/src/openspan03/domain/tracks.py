"""Multi-object tracking for instance boxes: a compact ByteTrack-style tracker.

Written for Open-Span-03 after the method in Zhang et al., "ByteTrack: Multi-Object
Tracking by Associating Every Detection Box" (ECCV 2022): a constant-velocity Kalman
filter per track, IoU association solved as an assignment problem, and two-stage
matching - high-score detections first against every live track, then the low-score
leftovers against the tracks still unmatched, so a briefly occluded or blurred object
(low score) keeps its track instead of starting a new one. No code from the reference
implementation is used. Pure numpy, deterministic, no clock: the caller passes the
media time of every step.

Open-Span-03 specifics:
- Steps without detections (the detector runs at its own cadence, e.g. 2 Hz, while
  the tracker steps on every evaluated frame) only predict: tracks coast and are not
  counted as missed.
- Time is in seconds, not frames, so irregular steps (dropped frames, 2 Hz detections
  between 5 Hz beats) predict the right distance.
- Boxes are fractions of the frame (x0, y0, x1, y1). Track ids start at 1 and are never
  reused within one tracker.

Lifecycle: a high-score detection that matches nothing starts a *tentative* track
(score >= `new_track_score`); it is *confirmed* when it matches again within
`confirm_within_s` (immediately on the tracker's first detection step, when there is
no history to confirm against). A confirmed track that misses a detection step is
*lost* and coasts; it is removed after `max_lost_s` without a match. Only confirmed,
currently matched-or-coasting-within-`report_lost_s` tracks are reported.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum

import numpy as np
import numpy.typing as npt

from openspan03.domain.heatmap import BoxXYXY

FloatArray = npt.NDArray[np.float64]


@dataclass(frozen=True, slots=True)
class TrackerConfig:
    high_score: float = 0.35  # first-stage detections (default: the detector's count threshold)
    low_score: float = 0.1  # second stage: low_score <= score < high_score
    new_track_score: float = 0.35  # an unmatched detection starts a track at this score or more
    match_iou: float = 0.2  # first stage: IoU >= this to match (ByteTrack: distance 0.8)
    low_match_iou: float = 0.5  # second stage
    tentative_match_iou: float = 0.3  # tentative tracks against the remaining high detections
    confirm_within_s: float = 1.5  # a tentative track must match again within this
    max_lost_s: float = 2.0  # a lost track is removed after this long without a match
    report_lost_s: float = 0.6  # a lost track is still reported (predicted box) this long
    nominal_dt_s: float = 0.2  # the step the process noise is scaled to (5 fps)
    max_tracks: int = 100

    def __post_init__(self) -> None:
        if not 0.0 <= self.low_score <= self.high_score <= 1.0:
            raise ValueError("need 0 <= low_score <= high_score <= 1")
        if self.max_lost_s < 0 or self.confirm_within_s < 0 or self.nominal_dt_s <= 0:
            raise ValueError("times must be positive")


@dataclass(frozen=True, slots=True)
class Detection:
    box: BoxXYXY
    score: float


@dataclass(frozen=True, slots=True)
class TrackOut:
    id: int
    box: BoxXYXY
    score: float  # the score of the last matched detection
    age_s: float  # time since the last matched detection (0: matched this step)


class TrackState(StrEnum):
    TENTATIVE = "tentative"
    TRACKED = "tracked"
    LOST = "lost"


# --- Kalman filter on (cx, cy, aspect w/h, h) with velocities -----------------------------

_STD_POS = 1.0 / 20.0
_STD_VEL = 1.0 / 160.0


def _xyah(box: BoxXYXY) -> FloatArray:
    x0, y0, x1, y1 = box
    w, h = max(x1 - x0, 1e-6), max(y1 - y0, 1e-6)
    return np.array([x0 + w / 2, y0 + h / 2, w / h, h], dtype=np.float64)


def _box(mean: FloatArray) -> BoxXYXY:
    cx, cy, a, h = (float(v) for v in mean[:4])
    h = max(h, 1e-6)
    w = max(a * h, 1e-6)
    return (
        min(max(cx - w / 2, 0.0), 1.0),
        min(max(cy - h / 2, 0.0), 1.0),
        min(max(cx + w / 2, 0.0), 1.0),
        min(max(cy + h / 2, 0.0), 1.0),
    )


@dataclass(slots=True)
class _Kalman:
    mean: FloatArray
    cov: FloatArray

    @classmethod
    def start(cls, box: BoxXYXY) -> _Kalman:
        m = _xyah(box)
        h = m[3]
        pos, vel = 2 * _STD_POS * h, 10 * _STD_VEL * h
        std = np.array([pos, pos, 1e-2, pos, vel, vel, 1e-5, vel])
        return cls(mean=np.concatenate([m, np.zeros(4)]), cov=np.diag(std**2))

    def predict(self, steps: float) -> None:
        """Advance by `steps` nominal frames (fractional allowed)."""
        if steps <= 0:
            return
        f = np.eye(8)
        f[:4, 4:] = np.eye(4) * steps
        h = self.mean[3]
        q = np.array(
            [_STD_POS * h, _STD_POS * h, 1e-2, _STD_POS * h, _STD_VEL * h, _STD_VEL * h, 1e-5, _STD_VEL * h]
        )
        self.mean = f @ self.mean
        self.cov = f @ self.cov @ f.T + np.diag((q**2) * steps)

    def update(self, box: BoxXYXY) -> None:
        z = _xyah(box)
        h = self.mean[3]
        r = np.diag(np.array([_STD_POS * h, _STD_POS * h, 1e-1, _STD_POS * h]) ** 2)
        hm = np.eye(4, 8)
        s = hm @ self.cov @ hm.T + r
        k = np.linalg.solve(s, (self.cov @ hm.T).T).T
        self.mean = self.mean + k @ (z - hm @ self.mean)
        self.cov = (np.eye(8) - k @ hm) @ self.cov
        self.mean[3] = max(self.mean[3], 1e-6)


@dataclass(slots=True)
class _Track:
    id: int
    kf: _Kalman
    score: float
    state: TrackState
    born_s: float
    last_match_s: float
    hits: int = 1

    @property
    def box(self) -> BoxXYXY:
        return _box(self.kf.mean)


# --- association ------------------------------------------------------------------------


def iou_matrix(a: Sequence[BoxXYXY], b: Sequence[BoxXYXY]) -> FloatArray:
    if not a or not b:
        return np.zeros((len(a), len(b)))
    aa = np.asarray(a, dtype=np.float64)
    bb = np.asarray(b, dtype=np.float64)
    x0 = np.maximum(aa[:, None, 0], bb[None, :, 0])
    y0 = np.maximum(aa[:, None, 1], bb[None, :, 1])
    x1 = np.minimum(aa[:, None, 2], bb[None, :, 2])
    y1 = np.minimum(aa[:, None, 3], bb[None, :, 3])
    inter = np.clip(x1 - x0, 0, None) * np.clip(y1 - y0, 0, None)
    area_a = (aa[:, 2] - aa[:, 0]) * (aa[:, 3] - aa[:, 1])
    area_b = (bb[:, 2] - bb[:, 0]) * (bb[:, 3] - bb[:, 1])
    union = area_a[:, None] + area_b[None, :] - inter
    out: FloatArray = np.where(union > 0, inter / np.maximum(union, 1e-12), 0.0)
    return out


def linear_assignment(cost: FloatArray) -> list[tuple[int, int]]:  # noqa: PLR0912 - the textbook loop
    """Minimum-cost assignment of rows to columns (Hungarian method, shortest augmenting
    paths, O(n^3)); rectangular matrices allowed. Pairs sorted by row."""
    rows, cols = cost.shape
    if rows == 0 or cols == 0:
        return []
    transposed = rows > cols
    c = cost.T if transposed else cost
    n, m = c.shape  # n <= m
    inf = float("inf")
    u = np.zeros(n + 1)
    v = np.zeros(m + 1)
    p = np.zeros(m + 1, dtype=np.int64)  # p[j]: row (1-based) assigned to column j
    way = np.zeros(m + 1, dtype=np.int64)
    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minv = np.full(m + 1, inf)
        used = np.zeros(m + 1, dtype=bool)
        while True:
            used[j0] = True
            i0 = p[j0]
            delta = inf
            j1 = 0
            for j in range(1, m + 1):
                if used[j]:
                    continue
                cur = c[i0 - 1, j - 1] - u[i0] - v[j]
                if cur < minv[j]:
                    minv[j] = cur
                    way[j] = j0
                if minv[j] < delta:
                    delta = minv[j]
                    j1 = j
            for j in range(m + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break
    pairs = [(int(p[j]) - 1, j - 1) for j in range(1, m + 1) if p[j] != 0]
    if transposed:
        pairs = [(b, a) for a, b in pairs]
    return sorted(pairs)


def _match(
    tracks: Sequence[_Track], dets: Sequence[Detection], min_iou: float
) -> tuple[list[tuple[int, int]], list[int], list[int]]:
    """IoU matching; (track index, detection index) pairs, unmatched tracks, unmatched dets."""
    if not tracks or not dets:
        return [], list(range(len(tracks))), list(range(len(dets)))
    ious = iou_matrix([t.box for t in tracks], [d.box for d in dets])
    cost = 1.0 - ious
    cost[ious < min_iou] = 1e6  # forbidden pairs
    pairs = [(t, d) for t, d in linear_assignment(cost) if ious[t, d] >= min_iou]
    mt = {t for t, _ in pairs}
    md = {d for _, d in pairs}
    return pairs, [i for i in range(len(tracks)) if i not in mt], [j for j in range(len(dets)) if j not in md]


# --- the tracker ------------------------------------------------------------------------


@dataclass(slots=True)
class Tracker:
    config: TrackerConfig = field(default_factory=TrackerConfig)
    _tracks: list[_Track] = field(default_factory=list)
    _next_id: int = 1
    _last_t: float | None = None
    _detect_steps: int = 0

    @property
    def next_id(self) -> int:
        return self._next_id

    def step(self, t_s: float, detections: Sequence[Detection] | None) -> list[TrackOut]:
        """Advance to media time `t_s` (seconds). `detections` None: no detector result
        this step (predict only); a list (maybe empty): the detector ran."""
        cfg = self.config
        if self._last_t is not None and t_s < self._last_t:
            raise ValueError("time must not go backwards")
        dt = 0.0 if self._last_t is None else t_s - self._last_t
        self._last_t = t_s
        for tr in self._tracks:
            tr.kf.predict(dt / cfg.nominal_dt_s)
        if detections is not None:
            self._associate(t_s, detections)
        self._tracks = [
            tr
            for tr in self._tracks
            if not (tr.state is TrackState.LOST and t_s - tr.last_match_s > cfg.max_lost_s)
            and not (tr.state is TrackState.TENTATIVE and t_s - tr.last_match_s > cfg.confirm_within_s)
        ]
        return self.tracks(t_s)

    def tracks(self, t_s: float) -> list[TrackOut]:
        """Confirmed tracks to show at `t_s`, ordered by id."""
        out = [
            TrackOut(
                id=tr.id,
                box=tr.box,
                score=round(tr.score, 4),
                age_s=round(max(0.0, t_s - tr.last_match_s), 3),
            )
            for tr in self._tracks
            if tr.state is TrackState.TRACKED
            or (tr.state is TrackState.LOST and t_s - tr.last_match_s <= self.config.report_lost_s)
        ]
        return sorted(out, key=lambda o: o.id)

    def _associate(self, t_s: float, detections: Sequence[Detection]) -> None:
        cfg = self.config
        self._detect_steps += 1
        valid = [d for d in detections if d.box[2] > d.box[0] and d.box[3] > d.box[1]]
        high = [d for d in valid if d.score >= cfg.high_score]
        low = [d for d in valid if cfg.low_score <= d.score < cfg.high_score]
        live = [tr for tr in self._tracks if tr.state is not TrackState.TENTATIVE]
        tentative = [tr for tr in self._tracks if tr.state is TrackState.TENTATIVE]
        # 1. high detections against every confirmed track, tracked or lost
        pairs, rest_tracks, rest_high = _match(live, high, cfg.match_iou)
        for ti, di in pairs:
            self._hit(live[ti], high[di], t_s)
        # 2. low detections against the confirmed tracks still unmatched and not lost
        remaining = [live[i] for i in rest_tracks if live[i].state is TrackState.TRACKED]
        pairs2, rest2, _ = _match(remaining, low, cfg.low_match_iou)
        for ti, di in pairs2:
            self._hit(remaining[ti], low[di], t_s)
        for i in rest2:
            remaining[i].state = TrackState.LOST
        # 3. tentative tracks against the high detections left over
        left = [high[i] for i in rest_high]
        pairs3, _, rest_left = _match(tentative, left, cfg.tentative_match_iou)
        for ti, di in pairs3:  # unmatched tentative tracks expire after confirm_within_s
            self._hit(tentative[ti], left[di], t_s)
        # 4. new tracks from what is left, best score first
        first = self._detect_steps == 1
        for d in sorted((left[i] for i in rest_left), key=lambda d: -d.score):
            if d.score < cfg.new_track_score or len(self._tracks) >= cfg.max_tracks:
                continue
            self._tracks.append(
                _Track(
                    id=self._next_id,
                    kf=_Kalman.start(d.box),
                    score=d.score,
                    state=TrackState.TRACKED if first else TrackState.TENTATIVE,
                    born_s=t_s,
                    last_match_s=t_s,
                )
            )
            self._next_id += 1

    @staticmethod
    def _hit(tr: _Track, det: Detection, t_s: float) -> None:
        tr.kf.update(det.box)
        tr.score = det.score
        tr.last_match_s = t_s
        tr.hits += 1
        tr.state = TrackState.TRACKED
