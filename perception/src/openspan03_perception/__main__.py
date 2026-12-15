"""python -m openspan03_perception: run the perception service."""

from __future__ import annotations

import argparse
import json
import logging
import os
import stat
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from openspan03_perception.encoder import offline_environment

offline_environment()  # before torch/transformers are imported anywhere

import torch  # noqa: E402
from aiohttp import web  # noqa: E402

from openspan03_perception.app import SERVER_OPTIONS, Limits, build_app  # noqa: E402
from openspan03_perception.detector import DetectorModel, DetectorService, PreparedFrame  # noqa: E402
from openspan03_perception.detectors import owlv2, sam3, yoloe  # noqa: E402
from openspan03_perception.encoder import (  # noqa: E402
    SnapshotError,
    TipsEncoder,
    device_name,
    read_snapshot,
    resolve_device,
    resolve_dtype,
)
from openspan03_perception.heatmap import profile_for  # noqa: E402
from openspan03_perception.service import ModelInfo, PerceptionService  # noqa: E402

LOG = logging.getLogger("openspan03_perception")


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        prog="python -m openspan03_perception",
        description="Open-Span-03 perception: TIPSv2 heatmaps, image and text embeddings over HTTP.",
    )
    ap.add_argument("--host", default="127.0.0.1", help="bind address (default 127.0.0.1)")
    ap.add_argument("--port", type=int, default=8103)
    ap.add_argument("--key-file", required=True, help="file holding the bearer key")
    ap.add_argument("--model-dir", required=True, help="pinned local TIPSv2 snapshot")
    ap.add_argument("--device", default="auto", choices=["auto", "cuda", "cpu"])
    ap.add_argument("--dtype", default="auto", choices=["auto", "float32", "bfloat16"])
    ap.add_argument("--idle-unload-seconds", type=float, default=300.0, help="0 = never unload")
    ap.add_argument("--dark-threshold", type=float, default=None, help="override the model profile")
    ap.add_argument("--max-body-mb", type=float, default=8.0)
    ap.add_argument("--max-targets", type=int, default=16)
    ap.add_argument("--text-cache-size", type=int, default=4096, help="cached phrases")
    ap.add_argument("--frame-cache-size", type=int, default=8, help="cached frame encodes")
    ap.add_argument("--max-batch-frames", type=int, default=8)
    ap.add_argument("--max-queue", type=int, default=256, help="queued jobs before 503 busy")
    ap.add_argument("--cpu-threads", type=int, default=4, help="pool for JPEG decode and encoding")
    ap.add_argument("--threads", type=int, default=0, help="CPU threads for torch (0 = torch default)")
    ap.add_argument("--lazy", action="store_true", help="load the model on the first request")
    ap.add_argument(
        "--detector",
        default="owlv2",
        choices=["owlv2", "yoloe", "sam3", "none"],
        help="default instance detector for /v1/detect (yoloe needs the optional ultralytics package; "
        "sam3 needs --sam3-dir)",
    )
    ap.add_argument("--detector-dir", default=None, help="pinned local OWLv2 snapshot")
    ap.add_argument("--detector-weights", default=None, help="YOLOE weights file (.pt)")
    ap.add_argument("--detector-dtype", default="auto", choices=["auto", "float32", "bfloat16"])
    ap.add_argument("--detector-max-batch", type=int, default=4, help="frames per detector batch")
    ap.add_argument("--detector-text-cache-size", type=int, default=1024, help="cached detector phrases")
    ap.add_argument(
        "--sam3-dir",
        default=None,
        help="pinned local SAM 3 snapshot (gated repo, see docs/perception.md): adds the sam3 "
        'detector, picked per request with "detector": "sam3"',
    )
    ap.add_argument("--sam3-size", type=int, default=sam3.DEFAULT_SIZE, help="SAM 3 input side in px")
    ap.add_argument("--sam3-dtype", default="auto", choices=["auto", "float32", "bfloat16"])
    ap.add_argument(
        "--detector-residency",
        default="keep",
        choices=["keep", "swap"],
        help="keep: detectors stay loaded side by side; swap: loading one unloads the other "
        "(for GPUs without room for both)",
    )
    ap.add_argument("--log-level", default="INFO")
    args = ap.parse_args(argv)
    if args.dark_threshold is not None and not 0 <= args.dark_threshold <= 1:
        ap.error("--dark-threshold must be in [0, 1]")
    if args.sam3_size < 14 or args.sam3_size % 14:
        ap.error("--sam3-size must be a multiple of 14 (fastest: a multiple of 336)")
    return args


def read_key(path: str) -> str:
    p = Path(path).expanduser()
    key = p.read_text(encoding="utf-8").strip()
    if not key:
        raise ValueError(f"key file {p} is empty")
    if p.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        LOG.warning("key file %s is readable by group or others (use chmod 600)", p)
    return key


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=args.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    try:
        key = read_key(args.key_file)
        snapshot = read_snapshot(args.model_dir)
        device = resolve_device(args.device)
        dtype = resolve_dtype(args.dtype, device)
    except (OSError, ValueError, SnapshotError) as exc:
        LOG.error("%s", exc)
        return 2
    if args.threads > 0:
        torch.set_num_threads(args.threads)
    profile = profile_for(snapshot.repo)
    threshold = profile.dark_threshold if args.dark_threshold is None else args.dark_threshold
    dtype_name = str(dtype).removeprefix("torch.")
    LOG.info(
        "torch %s, device %s, dtype %s, model %s @ %s, dark threshold %.3f, pid %d",
        torch.__version__,
        device_name(device),
        dtype_name if dtype == torch.float32 else f"{dtype_name} autocast",
        snapshot.repo,
        snapshot.revision,
        threshold,
        os.getpid(),
    )

    def factory() -> TipsEncoder:
        return TipsEncoder.load(snapshot, device, dtype)

    # Geometry is read from the snapshot's config so /health can answer before loading.
    cfg = json.loads((snapshot.path / "config.json").read_text(encoding="utf-8"))
    vision = cfg.get("vision_config", {})
    image_size = int(vision.get("image_size", 448))
    info = ModelInfo(
        model_id=snapshot.repo,
        revision=snapshot.revision,
        device=device_name(device),
        dtype=dtype_name,
        embed_dim=int(vision.get("hidden_size", 768)),
        image_size=image_size,
        grid=image_size // int(vision.get("patch_size", 14)),
    )
    service = PerceptionService(
        factory,
        info=info,
        dark_threshold=threshold,
        idle_unload_seconds=args.idle_unload_seconds,
        text_cache_size=args.text_cache_size,
        frame_cache_size=args.frame_cache_size,
        max_batch_frames=args.max_batch_frames,
        max_queue=args.max_queue,
    )
    detector, problem = build_detector(args, device, service)
    if problem:
        LOG.warning("no instance detector: %s", problem)
    extra: dict[str, DetectorService] = {}
    extra_problems: dict[str, str] = {}
    if args.detector != "sam3":
        sam, why = build_sam3(args, device, service)
        if sam is not None:
            extra["sam3"] = sam
        elif why:
            extra_problems["sam3"] = why
    group = [d for d in (detector, *extra.values()) if d is not None]
    if args.detector_residency == "swap":
        for d in group:
            d.peers = [p for p in group if p is not d]
    limits = Limits(max_body_bytes=int(args.max_body_mb * 2**20), max_targets=args.max_targets)
    app = build_app(
        service,
        key,
        limits,
        cpu_threads=args.cpu_threads,
        detector=detector,
        detector_problem=problem,
        extra_detectors=extra,
        extra_problems=extra_problems,
    )

    async def on_startup(_: web.Application) -> None:
        await service.start(load_now=not args.lazy)
        if detector is not None:
            await detector.start(load_now=not args.lazy)
        for d in extra.values():  # extra detectors load on their first request
            await d.start(load_now=False)

    async def on_cleanup(_: web.Application) -> None:
        LOG.info("shutting down")
        for d in (*extra.values(), detector):  # first: they run on the service's model thread
            if d is not None:
                await d.close()
        await service.close()

    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    web.run_app(
        app,
        host=args.host,
        port=args.port,
        access_log=None,
        shutdown_timeout=30,
        print=None,
        **SERVER_OPTIONS,
    )
    return 0


def build_detector(  # noqa: PLR0911 - one return per reason there is no detector
    args: argparse.Namespace, device: torch.device, service: PerceptionService
) -> tuple[DetectorService | None, str | None]:
    """The configured detector on the service's model thread, or (None, why not)."""
    if args.detector == "none":
        return None, "disabled (--detector none)"
    if args.detector == "sam3":
        return build_sam3(args, device, service)
    dev = device_name(device)
    if args.detector == "owlv2":
        if not args.detector_dir:
            return None, "owlv2: no --detector-dir given"
        try:
            snap = read_snapshot(args.detector_dir)
            dtype = resolve_dtype(args.detector_dtype, device)
            preparer = owlv2.Owlv2Preparer.load(snap)
        except (OSError, ValueError, SnapshotError) as exc:
            return None, f"owlv2: {exc}"
        dtype_name = str(dtype).removeprefix("torch.")
        size = (
            int(preparer.processor.size.get("height", 960))
            if isinstance(preparer.processor.size, dict)
            else 960
        )
        info = owlv2.default_info(snap, dev, dtype_name, size)
        cache = args.detector_text_cache_size

        def owl() -> owlv2.Owlv2Detector:
            return owlv2.Owlv2Detector.load(snap, device, dtype, text_cache_size=cache)

        factory: Callable[[], DetectorModel] = owl
        prepare: Callable[[bytes], PreparedFrame] = preparer
    else:
        if not yoloe.installed():
            return None, "yoloe: the optional 'ultralytics' package is not installed (docs/perception.md)"
        if not args.detector_weights:
            return None, "yoloe: no --detector-weights given"
        weights = Path(args.detector_weights).expanduser()
        if not weights.is_file():
            return None, f"yoloe: weights not found: {weights}"
        yoloe.safe_environment()
        info = yoloe.default_info(weights, dev)
        target = "cuda:0" if device.type == "cuda" else "cpu"

        def yolo() -> yoloe.YoloeDetector:
            return yoloe.YoloeDetector.load(weights, target)

        factory = yolo
        prepare = yoloe.prepare
    LOG.info("detector %s: %s @ %s, %s", info.id, info.model_id, info.revision or "-", info.dtype)
    return (
        DetectorService(
            factory=factory,
            info=info,
            prepare=prepare,
            executor=service.model_executor,
            idle_unload_seconds=args.idle_unload_seconds,
            max_batch_frames=args.detector_max_batch,
        ),
        None,
    )


def build_sam3(
    args: argparse.Namespace, device: torch.device, service: PerceptionService
) -> tuple[DetectorService | None, str | None]:
    """The SAM 3 detector (on the service's model thread, loaded on demand) or (None, why)."""
    if not args.sam3_dir:
        return None, "sam3: no --sam3-dir given"
    try:
        snap = read_snapshot(args.sam3_dir)
        dtype = resolve_dtype(args.sam3_dtype, device)
        preparer = sam3.Sam3Preparer.load(snap, args.sam3_size)
    except (OSError, ValueError, SnapshotError) as exc:
        return None, (
            f"sam3: {exc} (facebook/sam3 is a gated repo: accept Meta's terms on Hugging Face, then "
            "then `hf download` it as docs/perception.md says)"
        )
    info = sam3.default_info(snap, device_name(device), str(dtype).removeprefix("torch."), args.sam3_size)
    cache, size = args.detector_text_cache_size, args.sam3_size

    def load() -> sam3.Sam3Detector:
        return sam3.Sam3Detector.load(snap, device, dtype, image_size=size, text_cache_size=cache)

    LOG.info("detector sam3: %s @ %s, %s, %d px", info.model_id, info.revision, info.dtype, size)
    return (
        DetectorService(
            factory=load,
            info=info,
            prepare=preparer,
            executor=service.model_executor,
            idle_unload_seconds=args.idle_unload_seconds,
            max_batch_frames=args.detector_max_batch,
        ),
        None,
    )


if __name__ == "__main__":
    sys.exit(main())
