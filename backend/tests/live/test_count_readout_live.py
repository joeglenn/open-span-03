"""What does the product's count readout say about a crowd, and at which picture size?

Seen on a real install: a count ask answered "3" at 0.83 confidence on a crowded crossing. This
probe runs the product's own readout (`LlamaDecisionBackend`, the compiled count ask of "How many
people are visible?") on one real crowd picture at several sizes and prints the probability of
every option, on the fast server and, when `OPENSPAN03_FAST_HD_URL` is set, on the High detail
server. It asserts only what would be a plain bug (the probabilities form a distribution over
the listed options). Picture: `OPENSPAN03_LIVE_IMAGE` (a frame of a crowd, any size; `./x test-live`
mounts it). Run it with the GPU lock held and a handful of requests; nothing is timed.

    OPENSPAN03_FAST_URL=... OPENSPAN03_FAST_HD_URL=... OPENSPAN03_INFERENCE_KEY_FILE=... \\
    OPENSPAN03_LIVE_IMAGE=crowd.jpg ./x test-live tests/live/test_count_readout_live.py -s
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest

from openspan03.adapters.inference.endpoints import EndpointClient
from openspan03.adapters.inference.llama_chat import LOGIT_BIAS, LlamaDecisionBackend
from openspan03.adapters.inference.prompts import profile_for
from openspan03.adapters.perception.client import PerceptionHttpClient
from openspan03.domain.asks import AskOption, AskSpec
from openspan03.domain.tracker import Reading, count_key, readout_overrides_detector
from openspan03.ports.inference import DecisionRequest
from openspan03.ports.perception import DetectTarget

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        not (os.environ.get("OPENSPAN03_FAST_URL") and os.environ.get("OPENSPAN03_LIVE_IMAGE")),
        reason="OPENSPAN03_FAST_URL and OPENSPAN03_LIVE_IMAGE (a crowd) are needed",
    ),
]

KEYS = [*(str(n) for n in range(11)), "11_plus", "abstain"]
LONG_SIDES = (448, 672, 896, 1344)


def count_spec(*, reverse: bool = False) -> AskSpec:
    """The spec `POST /asks/compile` gives for "How many people are visible?" (letters A..M)."""
    descriptions = {"0": "None.", "11_plus": "More than 10.", "abstain": "Not enough to tell."}
    keys = [*reversed(KEYS[:-1]), "abstain"] if reverse else KEYS
    options = [
        AskOption(label=chr(ord("A") + i), key=k, description=descriptions.get(k, f"{k}."))
        for i, k in enumerate(keys)
    ]
    probe = "How many people are visible in this frame?"
    return AskSpec(kind="count", probe=probe, options=options, target="people")


def key() -> str | None:
    path = os.environ.get("OPENSPAN03_INFERENCE_KEY_FILE")
    return Path(path).read_text(encoding="utf-8").strip() if path else None


def decode(jpeg: bytes) -> np.ndarray[Any, np.dtype[np.uint8]]:
    img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    assert img is not None, "the picture does not decode"
    return np.asarray(img, dtype=np.uint8)


def resized(jpeg: bytes, long_side: int) -> bytes:
    img = decode(jpeg)
    h, w = img.shape[:2]
    scale = long_side / max(h, w)
    small = cv2.resize(img, (round(w * scale), round(h * scale)), interpolation=cv2.INTER_AREA)
    ok, out = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 85])
    assert ok
    return bytes(out)


async def read(url: str, jpeg: bytes, spec: AskSpec) -> dict[str, float]:
    client = EndpointClient("fast", url, key=key(), timeout_s=120.0)
    models = await client.get_json("/v1/models")
    name = models["data"][0]["id"]
    backend = LlamaDecisionBackend(client, model=name, profile=profile_for(name), route=LOGIT_BIAS)
    result = await backend.decide(DecisionRequest(images=[jpeg], asks=[spec]))
    readout = result.readouts[0]
    total = sum(readout.probs.values())
    assert total == pytest.approx(1.0, abs=1e-6), readout
    assert set(readout.probs) == set(spec.labels())
    by_key = {o.key: readout.probs[o.label] for o in spec.options}
    return by_key


def show(title: str, probs: dict[str, float]) -> None:
    row = "  ".join(f"{k}:{probs[k]:.2f}" for k in KEYS if k in probs)
    top = max(probs, key=lambda k: probs[k])
    print(f"{title:34} top={top:8} {row}")


async def test_the_count_readout_on_a_crowd_at_several_sizes() -> None:
    jpeg = Path(os.environ["OPENSPAN03_LIVE_IMAGE"]).read_bytes()
    img = decode(jpeg)
    print(f"\nthe picture: {img.shape[1]}x{img.shape[0]}")
    fast = os.environ["OPENSPAN03_FAST_URL"]
    for side in LONG_SIDES:
        if side > max(img.shape[:2]):
            continue
        show(f"fast, long side {side}", await read(fast, resized(jpeg, side), count_spec()))
    # the same picture with the options in the opposite order: is the answer the letter's or the number's?
    show("fast, 448, options reversed", await read(fast, resized(jpeg, 448), count_spec(reverse=True)))
    hd = os.environ.get("OPENSPAN03_FAST_HD_URL")
    if hd:
        for side in (448, 896):
            if side <= max(img.shape[:2]):
                show(f"high detail, long side {side}", await read(hd, resized(jpeg, side), count_spec()))


async def test_the_detector_count_on_the_same_crowd() -> None:
    """The count ask's state can come from the detector instead of the language model's readout
    (docs/perception.md): what do the detectors count on the same picture, at what size?"""
    url = os.environ.get("OPENSPAN03_PERCEPTION_URL")
    if not url:
        pytest.skip("OPENSPAN03_PERCEPTION_URL not set")
    jpeg = Path(os.environ["OPENSPAN03_LIVE_IMAGE"]).read_bytes()
    endpoint = EndpointClient("perception", url, key=key(), timeout_s=120.0)
    health = await PerceptionHttpClient(endpoint).health()
    print(f"\ndetectors offered: {[(d.id, d.box_threshold, d.count_threshold) for d in health.detectors]}")
    for side in (448, 896, 1344):
        client = PerceptionHttpClient(endpoint, detect_max_side=side)
        for detector in [d.id for d in health.detectors]:
            batch = await client.detect(jpeg, [DetectTarget(id="p", target="people")], detector=detector)
            r = batch.results[0]
            print(
                f"detector {detector:6} long side {side:5}  count={r.count:3}  boxes={len(r.boxes):3}  "
                f"max score={r.max_score:.2f}  thresholds box {r.box_threshold:g} / count "
                f"{r.count_threshold:g}"
            )


async def test_on_the_crowd_the_readout_overrides_the_detectors_low_count() -> None:
    """The product's rule (readout_overrides_detector) on the real crowd frame: the real fast server
    reads "11_plus" with a high probability; SAM 3's count at the app's picture size (448 px) is
    lower, so the readout must win. Needs OPENSPAN03_PERCEPTION_URL for the detector."""
    url = os.environ.get("OPENSPAN03_PERCEPTION_URL")
    if not url:
        pytest.skip("OPENSPAN03_PERCEPTION_URL not set")
    jpeg = resized(Path(os.environ["OPENSPAN03_LIVE_IMAGE"]).read_bytes(), 448)
    spec = count_spec()
    probs = await read(os.environ["OPENSPAN03_FAST_URL"], jpeg, spec)
    top = max(probs, key=lambda k: probs[k])
    readout = Reading(answer=top, confidence=probs[top], probs=probs)
    endpoint = EndpointClient("perception", url, key=key(), timeout_s=120.0)
    batch = await PerceptionHttpClient(endpoint).detect(
        jpeg, [DetectTarget(id="p", target="person")], detector="sam3"
    )
    n = batch.results[0].count
    detector = Reading(answer=count_key(n), confidence=1.0, probs={count_key(n): 1.0})
    print(f"\nreadout {top} p={probs[top]:.2f}; detector counted {n}")
    assert top == "11_plus"
    assert n < 11
    assert readout_overrides_detector(spec, readout, detector)
