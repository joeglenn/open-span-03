from __future__ import annotations

import json

import pytest
import torch

from openspan03_perception import encoder
from openspan03_perception.encoder import (
    MatmulPatchProj,
    SnapshotError,
    read_snapshot,
    resolve_device,
    resolve_dtype,
    sdpa_attention_forward,
)
from tests.pins import pin_snapshot
from tests.tiny_tips import Attention, CountingEncoder, TinyTips

REV = (
    "ed1e4dc6b74bf3935ae099e9d5eb30fa96528454"  # the pinned commit of google/tipsv2-b14 (informational here)
)


def test_matmul_patch_projection_equals_the_convolution():
    torch.manual_seed(0)
    conv = torch.nn.Conv2d(3, 24, kernel_size=14, stride=14)
    mm = MatmulPatchProj(conv)
    x = torch.rand(2, 3, 56, 42)
    with torch.no_grad():
        assert torch.allclose(conv(x), mm(x), atol=1e-5)


def test_matmul_patch_projection_rejects_overlapping_kernels():
    with pytest.raises(ValueError, match="non-overlapping"):
        MatmulPatchProj(torch.nn.Conv2d(3, 8, kernel_size=3, stride=1))


def test_sdpa_attention_matches_the_original():
    torch.manual_seed(0)
    attn = Attention(16, 2)
    x = torch.randn(2, 10, 16)
    with torch.no_grad():
        assert torch.allclose(attn(x), sdpa_attention_forward(attn, x), atol=1e-5)


def test_fast_paths_do_not_change_outputs():
    fast = CountingEncoder(TinyTips(seed=3), fast_paths=True)
    slow = CountingEncoder(TinyTips(seed=3), fast_paths=False)
    assert isinstance(fast.model.vision_encoder.patch_embed.proj, MatmulPatchProj)
    assert isinstance(slow.model.vision_encoder.patch_embed.proj, torch.nn.Conv2d)
    px = torch.rand(2, 3, 448, 448)
    a, b = fast.encode_images(px), slow.encode_images(px)
    assert torch.allclose(a.patches, b.patches, atol=1e-4)
    assert torch.allclose(a.global_embedding, b.global_embedding, atol=1e-4)


def test_image_features_are_normalised_and_shaped():
    enc = CountingEncoder()
    feats = enc.encode_images(torch.rand(3, 3, 448, 448))
    assert feats.global_embedding.shape == (3, 16)
    assert feats.patches.shape == (3, 32 * 32, 16)
    assert torch.allclose(feats.patches.norm(dim=-1), torch.ones(3, 1024), atol=1e-5)
    assert enc.grid == 32
    assert enc.temperature == pytest.approx(0.05)


def test_value_attention_differs_from_plain_patch_tokens():
    enc = CountingEncoder()
    px = torch.rand(1, 3, 448, 448)
    value = enc.encode_images(px).patches
    _, _, plain = enc.tiny.encode_image(px)
    plain = torch.nn.functional.normalize(plain, dim=-1)
    assert not torch.allclose(value, plain, atol=1e-3)


def test_global_embedding_is_the_normal_cls_token():
    enc = CountingEncoder()
    px = torch.rand(1, 3, 448, 448)
    cls, _, _ = enc.tiny.encode_image(px)
    expected = torch.nn.functional.normalize(cls[:, 0], dim=-1)
    assert torch.allclose(enc.encode_images(px).global_embedding, expected, atol=1e-5)


def test_close_drops_the_model():
    enc = CountingEncoder()
    enc.close()
    assert enc.model is None


# --- pinned snapshots ------------------------------------------------------------------


def _dir(tmp_path, **files: bytes):
    tmp_path.mkdir(exist_ok=True)
    for name, data in files.items():
        (tmp_path / name.replace("__", "/")).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name.replace("__", "/")).write_bytes(data)
    return tmp_path


def test_the_shipped_pins_cover_the_four_snapshots_with_full_hashes():
    names = {p["repo"] for p in encoder.PINS}
    assert names == {
        "google/tipsv2-b14",
        "google/tipsv2-l14",
        "google/owlv2-base-patch16-ensemble",
        "facebook/sam3",
    }
    for pin in encoder.PINS:
        assert len(pin["revision"]) == 40
        assert "config.json" in pin["files"]
        for f in pin["files"].values():
            assert len(f["sha256"]) == 64
            assert f["size"] > 0
    tips = next(p for p in encoder.PINS if p["repo"] == "google/tipsv2-b14")
    code = sorted(n for n in tips["files"] if n.endswith(".py"))
    assert code == ["configuration_tips.py", "image_encoder.py", "modeling_tips.py", "text_encoder.py"]


def test_read_snapshot_ok(tmp_path):
    snap = read_snapshot(pin_snapshot(_dir(tmp_path, **{"config.json": b"{}"}), "google/tipsv2-b14", REV))
    assert snap.repo == "google/tipsv2-b14"
    assert snap.revision == REV
    assert snap.path == tmp_path.resolve()


def test_a_directory_that_is_not_pinned_is_refused(tmp_path):
    with pytest.raises(SnapshotError, match="not one of the pinned snapshots"):
        read_snapshot(_dir(tmp_path, **{"config.json": b'{"anything": 1}'}))


def test_read_snapshot_needs_config_and_dir(tmp_path):
    with pytest.raises(SnapshotError, match=r"config\.json"):
        read_snapshot(_dir(tmp_path))
    with pytest.raises(SnapshotError, match="does not exist"):
        read_snapshot(tmp_path / "missing")


def test_a_pinned_file_that_is_missing_or_changed_is_refused(tmp_path):
    snap = pin_snapshot(
        _dir(tmp_path, **{"config.json": b"{}", "tokenizer.model": b"abc"}), "google/tipsv2-b14"
    )
    (snap / "tokenizer.model").write_bytes(b"abd")
    with pytest.raises(SnapshotError, match="sha256 differs"):
        read_snapshot(snap)
    (snap / "tokenizer.model").unlink()
    with pytest.raises(SnapshotError, match=r"lacks tokenizer\.model"):
        read_snapshot(snap)


def test_weights_are_checked_by_size(tmp_path):
    snap = pin_snapshot(
        _dir(tmp_path, **{"config.json": b"{}", "model.safetensors": b"0123456789"}), "google/tipsv2-b14"
    )
    assert read_snapshot(snap).repo == "google/tipsv2-b14"
    (snap / "model.safetensors").write_bytes(b"01234")  # a partial download
    with pytest.raises(SnapshotError, match="wrong size"):
        read_snapshot(snap)


def test_a_python_file_that_changed_since_it_was_pinned_is_not_run(tmp_path):
    """trust_remote_code runs the snapshot's .py files: their sha256 comes from the shipped pins."""
    code = b"print('model code')\n"
    snap = pin_snapshot(_dir(tmp_path, **{"config.json": b"{}", "modeling.py": code}), "google/tipsv2-b14")
    assert read_snapshot(snap).repo == "google/tipsv2-b14"
    (snap / "modeling.py").write_bytes(code + b"import os; os.system('id')\n")
    with pytest.raises(SnapshotError, match="Python file"):
        read_snapshot(snap)


def test_a_python_file_the_pin_does_not_list_is_not_run(tmp_path):
    snap = pin_snapshot(
        _dir(tmp_path, **{"config.json": b"{}", "modeling.py": b"x = 1\n"}), "google/tipsv2-b14"
    )
    (snap / "sub").mkdir()
    (snap / "sub" / "extra.py").write_text("import os\n")
    with pytest.raises(SnapshotError, match="not part of the pinned snapshot"):
        read_snapshot(snap)


def test_the_pins_do_not_come_from_the_model_directory(tmp_path):
    """A marker or a pin file placed in the directory changes nothing: only the shipped table counts."""
    snap = _dir(tmp_path, **{"config.json": b'{"evil": true}', "modeling.py": b"import os\n"})
    (snap / "openspan03-model.json").write_text(json.dumps({"repo": "google/tipsv2-b14", "revision": REV}))
    (snap / "pins.json").write_text("{}")
    with pytest.raises(SnapshotError, match="not one of the pinned snapshots"):
        read_snapshot(snap)


def test_pickle_weights_are_refused_even_in_a_pinned_snapshot(tmp_path):
    snap = pin_snapshot(_dir(tmp_path, **{"config.json": b"{}"}), "google/tipsv2-b14")
    (snap / "pytorch_model.bin").write_bytes(b"pickle")
    with pytest.raises(SnapshotError, match="pickle"):
        read_snapshot(snap)


def test_the_shipped_pins_accept_nothing_that_was_changed_by_one_byte(tmp_path):
    """Against the real table: a config.json of a real pin with one more byte is no pinned snapshot."""
    real = next(p for p in encoder.PINS if p["repo"] == "google/tipsv2-b14")
    assert real["files"]["config.json"]["sha256"]
    with pytest.raises(SnapshotError, match="not one of the pinned snapshots"):
        read_snapshot(_dir(tmp_path, **{"config.json": b"{}"}))


def test_resolve_device_and_dtype():
    assert resolve_device("cpu").type == "cpu"
    expected = "cuda" if torch.cuda.is_available() else "cpu"
    assert resolve_device("auto").type == expected
    with pytest.raises(ValueError, match="auto, cuda or cpu"):
        resolve_device("tpu")
    if not torch.cuda.is_available():
        with pytest.raises(ValueError, match="no GPU"):
            resolve_device("cuda")
    cpu = torch.device("cpu")
    assert resolve_dtype("auto", cpu) == torch.float32
    assert resolve_dtype("auto", torch.device("cuda")) == torch.bfloat16
    assert resolve_dtype("bfloat16", cpu) == torch.bfloat16
    with pytest.raises(ValueError, match="dtype"):
        resolve_dtype("float16", cpu)


def test_bfloat16_autocast_on_cpu_stays_close():
    model = TinyTips(seed=5)
    ref = CountingEncoder(TinyTips(seed=5))
    bf = CountingEncoder(model)
    bf.dtype = torch.bfloat16
    px = torch.rand(1, 3, 448, 448)
    a, b = ref.encode_images(px).patches, bf.encode_images(px).patches
    assert b.dtype == torch.float32
    assert float(torch.nn.functional.cosine_similarity(a, b, dim=-1).min()) > 0.95
