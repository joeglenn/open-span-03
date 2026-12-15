"""SAM 3 video mode as a tracker vs our ByteTrack-style tracker (Phase 3 SAM 3 round, task 4).

Clips are decoded at 5 fps (the product's frame rate), first ``--seconds``. Stages, one
model at a time (each stage loads one model, writes JSON, exits):

- ``ref``: YOLOE-26l (ultralytics, AGPL-3.0, installed separately) on every frame, the
  re-detection reference of round 2's tracker table; boxes of the clip's class only.
- ``owl``: OWLv2 bf16 (the service's adapter) on every frame, the clip's text prompt.
- ``sam3img``: SAM 3 image mode (the service's adapter) on every frame, same prompt.
- ``video``: transformers ``Sam3VideoModel`` streaming (one frame at a time, text
  prompt), with ``max_num_objects`` capped by ``--cap``: per-frame ms, objects, ids, boxes.
- ``eval`` (CPU): our tracker (``backend/src/openspan03/domain/tracks.py``) on the OWLv2
  and SAM 3 image boxes with detections at 5 Hz and at 2 Hz (predict-only between), and
  the SAM 3 video tracks, all scored against the reference:
  * box IoU: each reported track box against the best reference box of that frame
    (mean, share >= 0.7);
  * ID kept: share of tracks reported at frame k that are reported with the same id
    at k + 1; ids created per clip;
  * 10 s survival: tracks reported at 1 s that match a reference box there and are
    still reported with the same id at 11 s;
  * jumps: consecutive boxes of one id with IoU < 0.3 (a likely swap to another object).
  No ground-truth tracks exist for these clips, so these are proxies, as in round 2.

Usage: python p3_track.py --stage ref|owl|sam3img|video|eval --clips A.mp4 ... --out DIR [--cap N]
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any

import numpy as np
import p2_common as pc

PROMPTS = {"gen012": "person", "sec007": "car", "gen000": "person"}
VOCAB = ["person", "car", "truck", "bus", "motorcycle", "bicycle", "dog", "horse"]


def frames_at(path: str, fps: float, seconds: float) -> list[np.ndarray]:
    import cv2

    cap = cv2.VideoCapture(path)
    src = cap.get(cv2.CAP_PROP_FPS) or 25.0
    out: list[np.ndarray] = []
    i, nxt = 0, 0.0
    while len(out) < int(fps * seconds):
        ok, f = cap.read()
        if not ok:
            break
        if i / src >= nxt:
            out.append(f[:, :, ::-1].copy())  # RGB
            nxt += 1.0 / fps
        i += 1
    cap.release()
    return out


def jpeg(rgb: np.ndarray) -> bytes:
    import cv2

    ok, buf = cv2.imencode(".jpg", rgb[:, :, ::-1], [cv2.IMWRITE_JPEG_QUALITY, 90])
    assert ok
    return bytes(buf)


def save(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def stage_ref(a: argparse.Namespace, clips: dict[str, list[np.ndarray]]) -> None:
    import os

    os.environ.setdefault("YOLO_AUTOINSTALL", "False")
    from ultralytics import YOLOE

    yolo = YOLOE(a.weights)
    yolo.set_classes(VOCAB)
    for name, frames in clips.items():
        cls = VOCAB.index(PROMPTS[name])
        per = []
        for f in frames:
            r = yolo.predict(f[:, :, ::-1], imgsz=640, conf=0.25, device="cuda:0", verbose=False)[0]
            b = r.boxes
            keep = (b.cls.cpu().numpy() == cls)
            per.append(b.xyxy.cpu().numpy()[keep].round(1).tolist())
        save(Path(a.out) / f"ref_{name}.json", {"boxes": per, "w": frames[0].shape[1], "h": frames[0].shape[0]})


def stage_image(a: argparse.Namespace, clips: dict[str, list[np.ndarray]], kind: str) -> None:
    import torch
    from openspan03_perception.detector import nms
    from openspan03_perception.encoder import read_snapshot

    snap = read_snapshot(a.model_dir)
    dev = torch.device("cuda")
    if kind == "owl":
        from openspan03_perception.detectors.owlv2 import BOX_THRESHOLD, Owlv2Detector, Owlv2Preparer

        det: Any = Owlv2Detector.load(snap, dev, torch.bfloat16)
        prep: Any = Owlv2Preparer.load(snap)
        keep_th = BOX_THRESHOLD
    else:
        from openspan03_perception.detectors.sam3 import BOX_THRESHOLD as SAM_BOX
        from openspan03_perception.detectors.sam3 import Sam3Detector, Sam3Preparer

        det = Sam3Detector.load(snap, dev, torch.bfloat16)
        prep = Sam3Preparer.load(snap)
        keep_th = 0.1  # the tracker's low stage needs the weaker boxes too
        _ = SAM_BOX
    for name, frames in clips.items():
        per, ms = [], []
        for f in frames:
            t0 = time.perf_counter()
            (raw,) = det.detect([prep(jpeg(f))], [[PROMPTS[name]]])
            torch.cuda.synchronize()
            ms.append((time.perf_counter() - t0) * 1000)
            s = raw.scores[0] if raw.scores.size else np.zeros(0, np.float32)
            idx = [i for i in nms(raw.boxes, s, 0.5) if s[i] >= keep_th]
            h, w = f.shape[:2]
            per.append([[*(raw.boxes[i] * [w, h, w, h]).round(1).tolist(), round(float(s[i]), 4)] for i in idx])
        save(Path(a.out) / f"{kind}_{name}.json", {"dets": per, "ms_p50": round(pc.pct(ms[2:], 50), 1)})


def stage_video(a: argparse.Namespace, clips: dict[str, list[np.ndarray]]) -> None:
    import torch
    from transformers import Sam3VideoConfig, Sam3VideoModel, Sam3VideoProcessor

    torch.backends.cudnn.enabled = False
    dev = torch.device("cuda")
    cfg = Sam3VideoConfig.from_pretrained(a.model_dir)
    if a.cap:
        cfg.max_num_objects = a.cap
    t0 = time.perf_counter()
    model = Sam3VideoModel.from_pretrained(a.model_dir, config=cfg).to(dev, dtype=torch.bfloat16).eval()
    proc = Sam3VideoProcessor.from_pretrained(a.model_dir)
    load_s = time.perf_counter() - t0
    for name, frames in clips.items():
        torch.cuda.reset_peak_memory_stats()
        sess = proc.init_video_session(inference_device=dev, processing_device="cpu",
                                       video_storage_device="cpu", dtype=torch.bfloat16)
        proc.add_text_prompt(sess, PROMPTS[name])
        per, ms, nobj = [], [], []
        busy = pc.gpu_busy()
        started = time.perf_counter()
        for f in frames:
            if time.perf_counter() - started > a.budget_s:
                break  # time budget: keep the frames done so far (the row says how many)
            inp = proc(images=f, device=dev, return_tensors="pt")
            torch.cuda.synchronize()
            t1 = time.perf_counter()
            with torch.inference_mode():
                out = model(inference_session=sess, frame=inp.pixel_values[0])
                post = proc.postprocess_outputs(sess, out, original_sizes=inp.original_sizes)
            torch.cuda.synchronize()
            ms.append((time.perf_counter() - t1) * 1000)
            ids = post["object_ids"].tolist()
            boxes = post["boxes"].float().cpu().numpy().round(1).tolist()
            scores = post["scores"].float().cpu().numpy().round(4).tolist()
            per.append([[*b, s, int(i)] for b, s, i in zip(boxes, scores, ids, strict=True)])
            nobj.append(len(ids))
        tag = f"video{a.cap or ''}"
        save(Path(a.out) / f"{tag}_{name}.json", {
            "tracks": per, "ms": [round(x, 1) for x in ms], "objects": nobj, "busy_before": busy,
            "torch_peak_mb": round(torch.cuda.max_memory_allocated() / 2**20), "load_s": round(load_s, 1),
            "cap": a.cap, "frames_done": len(per), "frames": len(frames)})
        del sess
        torch.cuda.empty_cache()


# --- evaluation (CPU) ---------------------------------------------------------------------


def bytetrack(dets: list[list[list[float]]], step: int, fps: float, w: int, h: int,
              high: float, low: float) -> list[list[list[float]]]:
    from openspan03.domain.tracks import Detection, Tracker, TrackerConfig

    trk = Tracker(TrackerConfig(high_score=high, low_score=low, new_track_score=high))
    out = []
    for k, frame in enumerate(dets):
        given = None
        if k % step == 0:
            given = [Detection(box=(d[0] / w, d[1] / h, d[2] / w, d[3] / h), score=d[4]) for d in frame]
        tracks = trk.step(k / fps, given)
        out.append([[t.box[0] * w, t.box[1] * h, t.box[2] * w, t.box[3] * h, t.score, t.id] for t in tracks])
    return out


def score(tracks: list[list[list[float]]], ref: list[list[list[float]]], fps: int) -> dict[str, Any]:
    ious, kept, total, jumps, pairs = [], 0, 0, 0, 0
    ids: set[int] = set()
    last: dict[int, tuple[float, ...]] = {}
    for k, frame in enumerate(tracks):
        now = {int(t[5]): tuple(t[:4]) for t in frame}
        ids |= set(now)
        for b in now.values():
            ious.append(max((pc.iou(b, tuple(r)) for r in ref[k]), default=0.0))  # type: ignore[arg-type]
        if k > 0:
            for tid, b in last.items():
                total += 1
                if tid in now:
                    kept += 1
                    pairs += 1
                    jumps += pc.iou(b, now[tid]) < 0.3  # type: ignore[arg-type]
        last = now
    s0, s1 = fps, fps * 11
    alive = []
    if len(tracks) > s1:
        start = {int(t[5]) for t in tracks[s0]
                 if max((pc.iou(tuple(t[:4]), tuple(r)) for r in ref[s0]), default=0.0) >= 0.5}  # type: ignore[arg-type]
        end = {int(t[5]) for t in tracks[s1]}
        alive = [tid in end for tid in start]
    return {
        "box_iou_mean": round(float(np.mean(ious)), 3) if ious else None,
        "box_iou_ge07": round(float(np.mean([i >= 0.7 for i in ious])), 3) if ious else None,
        "id_kept": round(kept / total, 3) if total else None,
        "ids_created": len(ids),
        "tracks_per_frame": round(float(np.mean([len(f) for f in tracks])), 1),
        "survive_10s": f"{sum(alive)}/{len(alive)}" if alive else "n/a",
        "jumps": int(jumps),
    }


def stage_eval(a: argparse.Namespace, names: list[str]) -> None:
    d = Path(a.out)
    rows = []
    for name in names:
        ref = json.loads((d / f"ref_{name}.json").read_text())
        w, h, rb = ref["w"], ref["h"], ref["boxes"]
        base = {"clip": name, "prompt": PROMPTS[name], "frames": len(rb),
                "ref_per_frame": round(float(np.mean([len(b) for b in rb])), 1)}
        for kind, (high, low) in (("owl", (0.35, 0.1)), ("sam3img", (0.6, 0.5))):
            f = d / f"{kind}_{name}.json"
            if not f.exists():
                continue
            data = json.loads(f.read_text())
            for hz, step in ((5, 1), (2, 2)):
                tr = bytetrack(data["dets"], step, a.fps, w, h, high, low)
                rows.append(base | {"tracker": f"ours on {kind} @{hz} Hz", "det_ms_p50": data["ms_p50"]}
                            | score(tr, rb, a.fps))
        for f in sorted(d.glob(f"video*_{name}.json")):
            v = json.loads(f.read_text())
            tr = [[[*t[:4], t[4], t[5]] for t in frame] for frame in v["tracks"]]
            rows.append(base | {"tracker": f"SAM 3 video (cap {v['cap'] or 'none'})",
                                "frames_done": len(tr),
                                "frame_ms_p50": round(pc.pct(v["ms"][3:], 50), 1),
                                "frame_ms_p95": round(pc.pct(v["ms"][3:], 95), 1),
                                "objects_mean": round(float(np.mean(v["objects"])), 1),
                                "torch_peak_mb": v["torch_peak_mb"], "busy_before": v["busy_before"]}
                        | score(tr, rb, a.fps))
    for r in rows:
        print(json.dumps(r))
    (d / "track_eval.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", required=True, choices=["ref", "owl", "sam3img", "video", "eval"])
    ap.add_argument("--clips", nargs="+", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--model-dir")
    ap.add_argument("--weights", default="yoloe-26l-seg.pt")
    ap.add_argument("--cap", type=int, default=0, help="video: max_num_objects (0 = model default)")
    ap.add_argument("--budget-s", type=float, default=400.0, help="video: stop a clip after this long")
    ap.add_argument("--fps", type=int, default=5)
    ap.add_argument("--seconds", type=float, default=12.0)
    a = ap.parse_args()
    names = [Path(c).stem for c in a.clips]
    if a.stage == "eval":
        stage_eval(a, names)
        return
    clips = {Path(c).stem: frames_at(c, a.fps, a.seconds) for c in a.clips}
    if a.stage == "ref":
        stage_ref(a, clips)
    elif a.stage == "video":
        stage_video(a, clips)
    else:
        stage_image(a, clips, a.stage)


if __name__ == "__main__":
    main()
