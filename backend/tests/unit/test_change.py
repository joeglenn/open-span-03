import time

import cv2
import numpy as np
import pytest

from openspan03.domain.change import ChangeConfig, ChangeGate, decode_gray, dhash, thumbnail

SIZE = 448


def scene(square_at: tuple[int, int] = (100, 100), brightness: float = 0.0) -> np.ndarray:
    """A textured 448x448 grey frame with a dark square: a stand-in for a camera view."""
    y, x = np.mgrid[0:SIZE, 0:SIZE]
    img = 90.0 + 60.0 * np.sin(x / 37.0) * np.cos(y / 53.0) + 0.1 * x
    sx, sy = square_at
    img[sy : sy + 60, sx : sx + 60] = 10.0
    out: np.ndarray = np.clip(img + brightness, 0, 255).astype(np.uint8)
    return out


def test_first_frame_is_changed() -> None:
    gate = ChangeGate()
    assert gate.compare(scene()).changed


def test_identical_frames_are_unchanged() -> None:
    gate = ChangeGate()
    gate.mark_evaluated(scene())
    result = gate.compare(scene())
    assert not result.changed
    assert result.mad == 0.0
    assert result.hamming == 0


def test_moved_square_is_changed() -> None:
    gate = ChangeGate()
    gate.mark_evaluated(scene((100, 100)))
    result = gate.compare(scene((220, 260)))
    assert result.changed
    assert result.mad >= gate.config.mad_threshold


def test_sensor_noise_below_threshold_is_unchanged() -> None:
    rng = np.random.default_rng(7)
    gate = ChangeGate()
    base = scene()
    gate.mark_evaluated(base)
    for _ in range(20):
        noisy = np.clip(base + rng.normal(0, 4.0, base.shape), 0, 255).astype(np.uint8)
        assert not gate.compare(noisy).changed


def test_noise_on_a_flat_frame_does_not_flip_the_hash() -> None:
    rng = np.random.default_rng(3)
    flat = np.full((SIZE, SIZE), 128, np.uint8)
    gate = ChangeGate()
    gate.mark_evaluated(flat)
    noisy = np.clip(flat + rng.normal(0, 4.0, flat.shape), 0, 255).astype(np.uint8)
    assert gate.compare(noisy).hamming == 0


def test_slow_drift_is_eventually_changed() -> None:
    gate = ChangeGate()
    frames = [scene(brightness=0.6 * i) for i in range(40)]
    gate.mark_evaluated(frames[0])
    fired = None
    for i, frame in enumerate(frames[1:], start=1):
        # Each step alone is far below the threshold...
        assert ChangeGate.pair(frames[i - 1], frame).mad < gate.config.mad_threshold
        if gate.compare(frame).changed:
            fired = i
            break
    # ...but against the last evaluated frame the drift adds up.
    assert fired is not None
    assert fired * 0.6 >= gate.config.mad_threshold - 1.0


def test_observe_updates_the_reference_only_when_changed() -> None:
    gate = ChangeGate()
    assert gate.observe(scene()).changed
    assert not gate.observe(scene(brightness=0.5)).changed
    assert not gate.observe(scene(brightness=1.0)).changed
    assert gate.observe(scene((300, 300))).changed
    assert not gate.observe(scene((300, 300))).changed
    gate.reset()
    assert gate.observe(scene((300, 300))).changed


def test_hash_threshold_alone_fires() -> None:
    # A huge MAD threshold leaves only the hash: a moved square flips many hash bits.
    gate = ChangeGate(ChangeConfig(mad_threshold=255.0, hash_threshold=2))
    gate.mark_evaluated(scene((20, 20)))
    assert gate.compare(scene((360, 360))).changed


def test_colour_and_grey_inputs_agree() -> None:
    grey = scene()
    colour: np.ndarray = cv2.cvtColor(grey, cv2.COLOR_GRAY2BGR)
    assert np.array_equal(thumbnail(grey, 32), thumbnail(colour, 32))
    assert dhash(grey) == dhash(colour)


def test_bad_inputs() -> None:
    with pytest.raises(ValueError, match="image"):
        thumbnail(np.zeros((4, 4, 2), np.uint8), 32)
    with pytest.raises(ValueError, match="threshold"):
        ChangeConfig(mad_threshold=-1)
    with pytest.raises(ValueError, match="hash_threshold"):
        ChangeConfig(hash_threshold=65)
    with pytest.raises(ValueError, match="thumb_size"):
        ChangeConfig(thumb_size=4)


def test_decode_gray_from_jpeg() -> None:
    ok, buf = cv2.imencode(".jpg", scene())
    assert ok
    gray = decode_gray(buf.tobytes())
    assert gray.ndim == 2
    assert gray.shape == (SIZE // 2, SIZE // 2)
    with pytest.raises(ValueError, match="JPEG"):
        decode_gray(b"not a jpeg")


def test_gate_is_fast_on_448_px_frames() -> None:
    gate = ChangeGate()
    a, b = scene((100, 100)), scene((110, 100))
    ok, buf = cv2.imencode(".jpg", cv2.cvtColor(b, cv2.COLOR_GRAY2BGR))
    assert ok
    jpeg = buf.tobytes()
    gate.mark_evaluated(a)
    gate_ms, decode_ms = [], []
    for _ in range(200):
        t0 = time.perf_counter()
        gate.compare(b)
        t1 = time.perf_counter()
        decode_gray(jpeg)
        t2 = time.perf_counter()
        gate_ms.append((t1 - t0) * 1000)
        decode_ms.append((t2 - t1) * 1000)
    gate_median, decode_median = float(np.median(gate_ms)), float(np.median(decode_ms))
    print(f"change gate on 448x448: median {gate_median:.3f} ms; JPEG decode to grey: {decode_median:.3f} ms")
    assert gate_median < 2.0


def test_an_exposure_step_changes_the_gate_but_not_the_scene() -> None:
    """Seen on a real still night camera: its brightness stepped by 4 to 6 grey levels for seconds
    at a time (auto exposure), the gate's MAD read 4.2 to 4.4 with no structural change (0 to 1 dHash
    bits), and three such beats in a row wrote a 'scene_change' note 46 s into a still scene. The gate
    still re-asks the model (the picture did change); the scene measure removes the brightness shift."""
    gate = ChangeGate()
    gate.mark_evaluated(scene())
    result = gate.compare(scene(brightness=5.0))
    assert result.changed  # the model is asked again: unchanged behaviour
    assert result.mad == pytest.approx(5.0, abs=0.2)
    assert result.mad_scene is not None
    assert result.mad_scene < 0.5  # a flat shift is not a scene change
    gate.mark_evaluated(scene())
    darker = gate.compare(scene(brightness=-5.0)).mad_scene
    assert darker is not None
    assert darker < 0.5  # either direction


def test_a_large_brightness_change_is_still_a_scene_change() -> None:
    """Lights switched on or a fade: beyond the exposure band the excess counts."""
    gate = ChangeGate()
    gate.mark_evaluated(scene())
    result = gate.compare(scene(brightness=40.0))
    assert result.mad_scene is not None
    assert result.mad_scene >= 2 * gate.config.mad_threshold + 1  # a note-worthy distance (2.0 x the gate's)


def test_a_moved_object_is_a_scene_change_whatever_the_brightness() -> None:
    gate = ChangeGate()
    gate.mark_evaluated(scene((100, 100)))
    plain = gate.compare(scene((220, 260)))
    shifted = gate.compare(scene((220, 260), brightness=6.0))
    assert plain.mad_scene is not None
    assert plain.mad_scene >= gate.config.mad_threshold
    assert shifted.mad_scene is not None
    assert shifted.mad_scene == pytest.approx(plain.mad_scene, abs=0.4)


def test_the_first_frame_has_no_scene_measure_to_trust() -> None:
    result = ChangeGate().compare(scene())
    assert result.mad_scene == float("inf")
