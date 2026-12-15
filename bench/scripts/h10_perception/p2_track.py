"""Tracker step (T5): coast between instance detections; ByteTrack vs SAM 2.1-tiny.

Clips are decoded at 5 fps (the product's frame rate), first ``--seconds``.
The detector is YOLOE-26 (ultralytics, AGPL-3.0, installed separately) with a
fixed vocabulary (person, car, truck, bus, motorcycle, bicycle, dog), run on
every frame as the re-detection reference.

Measured per clip:
- ByteTrack (the ultralytics implementation, Kalman + two-stage IoU
  association), fed with detections at 5 Hz (every frame) and at 1 Hz (every
  5th frame, Kalman prediction only in between): CPU ms per update; for each
  track alive at detection k, the Kalman-predicted box at detection k+1 against
  the box it is matched to (IoU), and the share of tracks that keep their ID;
  IDs created per clip.
- SAM 2.1-tiny (transformers Sam2Video, streaming): prompted with the
  detector's boxes at a detection frame, propagated frame by frame for 1 s
  (5 frames); mask bounding box at +1 s against the best-matching re-detection
  (IoU); GPU ms per propagated frame (all objects of the clip together).

Usage: python p2_track.py --clips A.mp4 B.mp4 --weights yoloe-26l-seg.pt --sam DIR --out track.jsonl
"""

from __future__ import annotations

import argparse
import copy
import os
import time
from pathlib import Path
from typing import Any

import numpy as np
import p2_common as pc

VOCAB = ["person", "car", "truck", "bus", "motorcycle", "bicycle", "dog"]


def frames_at(path: str, fps: float, seconds: float) -> list[np.ndarray]:
    import cv2

    cap = cv2.VideoCapture(path)
    src = cap.get(cv2.CAP_PROP_FPS) or 25.0
    out, i, nxt = [], 0, 0.0
    while len(out) < int(fps * seconds):
        ok, f = cap.read()
        if not ok:
            break
        if i / src >= nxt:
            out.append(f)
            nxt += 1.0 / fps
        i += 1
    cap.release()
    return out


class Dets:
    """Minimal results object for BYTETracker (numpy, boolean indexing)."""

    def __init__(self, xyxy: np.ndarray, conf: np.ndarray, cls: np.ndarray) -> None:
        self.xyxy, self.conf, self.cls = xyxy, conf, cls
        self.xywh = np.stack([(xyxy[:, 0] + xyxy[:, 2]) / 2, (xyxy[:, 1] + xyxy[:, 3]) / 2,
                              xyxy[:, 2] - xyxy[:, 0], xyxy[:, 3] - xyxy[:, 1]], 1) if len(xyxy) else np.zeros((0, 4))

    def __len__(self) -> int:
        return len(self.conf)

    def __getitem__(self, m: Any) -> Dets:
        return Dets(self.xyxy[m], self.conf[m], self.cls[m])


def bytetrack_eval(dets: list[Dets], step: int, fps: float) -> dict[str, Any]:
    from types import SimpleNamespace

    from ultralytics.trackers.byte_tracker import BYTETracker, STrack

    args = SimpleNamespace(track_high_thresh=0.25, track_low_thresh=0.1, new_track_thresh=0.25,
                           track_buffer=max(2, int(round(fps / step * 2))), match_thresh=0.8,
                           fuse_score=True)
    trk = BYTETracker(args)
    ious, kept, total, ms, ids = [], 0, 0, [], set()
    for k in range(0, len(dets), step):
        pred: dict[int, np.ndarray] = {}
        cur = [t for t in trk.tracked_stracks if t.is_activated]
        if cur:
            cp = copy.deepcopy(cur)
            STrack.multi_predict(cp)
            pred = {t.track_id: t.xyxy for t in cp}
        t0 = time.perf_counter()
        out = trk.update(dets[k])
        ms.append((time.perf_counter() - t0) * 1000)
        now = {int(r[4]): r[:4] for r in out}
        ids |= set(now)
        for tid, pb in pred.items():
            total += 1
            if tid in now:
                kept += 1
                ious.append(pc.iou(tuple(pb), tuple(now[tid])))
    return {"update_ms_p50": round(pc.pct(ms, 50), 3), "update_ms_p95": round(pc.pct(ms, 95), 3),
            "pred_iou_mean": round(float(np.mean(ious)), 3) if ious else None,
            "pred_iou_ge07": round(float(np.mean([i >= 0.7 for i in ious])), 3) if ious else None,
            "id_kept": round(kept / total, 3) if total else None, "ids_created": len(ids),
            "pairs": total}


def sam_eval(sam_dir: str, frames: list[np.ndarray], dets: list[Dets], fps: int) -> dict[str, Any]:
    import torch
    from transformers import Sam2VideoModel, Sam2VideoProcessor

    dev = torch.device("cuda")
    model = Sam2VideoModel.from_pretrained(sam_dir).to(dev, dtype=torch.bfloat16).eval()
    proc = Sam2VideoProcessor.from_pretrained(sam_dir)
    ious, ms, nobj = [], [], []
    rgb = [f[:, :, ::-1].copy() for f in frames]
    for start in range(0, len(frames) - fps, fps):
        d = dets[start]
        sel = np.flatnonzero(d.conf >= 0.4)[:8]
        if not len(sel):
            continue
        sess = proc.init_video_session(inference_device=dev, dtype=torch.bfloat16)
        for j in range(fps + 1):
            inp = proc(images=rgb[start + j], device=dev, return_tensors="pt")
            if j == 0:
                proc.add_inputs_to_inference_session(
                    inference_session=sess, frame_idx=0, obj_ids=[int(i) + 1 for i in sel],
                    input_boxes=[[d.xyxy[i].tolist() for i in sel]], original_size=inp.original_sizes[0])
            torch.cuda.synchronize()
            t0 = time.perf_counter()
            with torch.no_grad():
                o = model(inference_session=sess, frame=inp.pixel_values[0])
            torch.cuda.synchronize()
            if j > 0:
                ms.append((time.perf_counter() - t0) * 1000)
        masks = proc.post_process_masks([o.pred_masks], original_sizes=inp.original_sizes, binarize=True)[0]
        ref = dets[start + fps]
        for m in masks[:, 0].cpu().numpy() if masks.ndim == 4 else masks.cpu().numpy():
            ys, xs = np.nonzero(m)
            if not len(xs):
                ious.append(0.0)
                continue
            b = (xs.min(), ys.min(), xs.max() + 1, ys.max() + 1)
            ious.append(max((pc.iou(b, tuple(r)) for r in ref.xyxy), default=0.0))
        nobj.append(len(sel))
    return {"sam_ms_per_frame_p50": round(pc.pct(ms, 50), 1), "sam_ms_per_frame_p95": round(pc.pct(ms, 95), 1),
            "sam_objects_mean": round(float(np.mean(nobj)), 1) if nobj else None,
            "sam_iou_1s_mean": round(float(np.mean(ious)), 3) if ious else None,
            "sam_iou_1s_ge07": round(float(np.mean([i >= 0.7 for i in ious])), 3) if ious else None,
            "sam_torch_peak_mb": round(torch.cuda.max_memory_allocated() / 2**20)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--clips", nargs="+", required=True)
    ap.add_argument("--weights", default="yoloe-26l-seg.pt")
    ap.add_argument("--sam")
    ap.add_argument("--fps", type=int, default=5)
    ap.add_argument("--seconds", type=float, default=12.0)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    os.environ.setdefault("YOLO_AUTOINSTALL", "False")
    from ultralytics import YOLOE

    yolo = YOLOE(a.weights)
    yolo.set_classes(VOCAB)
    for clip in a.clips:
        frames = frames_at(clip, a.fps, a.seconds)
        dets, dms = [], []
        for f in frames:
            t0 = time.perf_counter()
            r = yolo.predict(f, imgsz=640, conf=0.1, device="cuda:0", verbose=False)[0]
            dms.append((time.perf_counter() - t0) * 1000)
            b = r.boxes
            dets.append(Dets(b.xyxy.cpu().numpy(), b.conf.cpu().numpy(), b.cls.cpu().numpy()))
        row: dict[str, Any] = {"clip": Path(clip).stem, "frames": len(frames),
                               "w": frames[0].shape[1] if frames else 0, "h": frames[0].shape[0] if frames else 0,
                               "dets_per_frame": round(float(np.mean([int((d.conf >= 0.25).sum()) for d in dets])), 1),
                               "detector_ms_p50_unlocked": round(pc.pct(dms[2:], 50), 1)}
        for hz, step in ((5, 1), (1, a.fps)):
            row |= {f"bt{hz}hz_{k}": v for k, v in bytetrack_eval(dets, step, a.fps).items()}
        if a.sam:
            with pc.gpu_lock():
                row |= {"gpu_busy_before": pc.gpu_busy()} | sam_eval(a.sam, frames, dets, a.fps)
        pc.append_jsonl(a.out, row)
        print(row, flush=True)


if __name__ == "__main__":
    main()
