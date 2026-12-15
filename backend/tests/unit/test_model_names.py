"""One rule turns the model id a server reports into a name the app accepts (real shapes)."""

from __future__ import annotations

import pytest

from openspan03.domain.memory import EmbedderId
from openspan03.domain.model_names import safe_model_name

CASES = [
    # (what the server reports, the name the app uses)
    ("qwen3-embedding-0.6b", "qwen3-embedding-0.6b"),  # an alias: unchanged
    ("decision-4b-hd", "decision-4b-hd"),
    ("Qwen3.5-2B-Q4_K_M.gguf", "Qwen3.5-2B-Q4_K_M.gguf"),
    ("org/model:tag", "org/model:tag"),  # an Ollama or hub style id is a valid name
    ("google/tipsv2-b14", "google/tipsv2-b14"),
    ("/home/user/models/open-span-03/node/embed.gguf", "embed.gguf"),  # llama-server without --alias
    ("/models/embed.gguf", "embed.gguf"),  # the same in a container
    ("C:\\Users\\me\\models\\Qwen3-Embedding-0.6B-Q8_0.gguf", "Qwen3-Embedding-0.6B-Q8_0.gguf"),
    ("D:/models/embed.gguf", "embed.gguf"),
    ("\\\\nas\\share\\embed.gguf", "embed.gguf"),
    ("./models/embed.gguf", "embed.gguf"),
    ("/models/embed.gguf/", "embed.gguf"),
    ("  padded  ", "padded"),
    ("my embedding model v2", "my-embedding-model-v2"),  # spaces
    ("/models/My Model (Q8).gguf", "My-Model-Q8-.gguf"),
    ("-leading-dash", "leading-dash"),
    ("a" * 300, "a" * 200),  # too long
]


@pytest.mark.parametrize(("reported", "expected"), CASES)
def test_real_world_shapes(reported: str, expected: str) -> None:
    name = safe_model_name(reported)
    assert name == expected
    EmbedderId(name, 8)  # and the domain rule takes it


def test_nothing_reported_stays_nothing() -> None:
    for empty in (None, "", "   ", "/", "\\"):
        assert safe_model_name(empty) is None


def test_a_name_with_no_usable_character_gets_a_stable_hash_name() -> None:
    first = safe_model_name("модель-встраивания")
    assert first is not None
    assert first.startswith("model-")
    EmbedderId(first, 8)
    assert safe_model_name("модель-встраивания") == first  # stable
    assert safe_model_name("другая-модель") != first  # and different models do not collide


def test_the_result_is_always_accepted_and_stable() -> None:
    for reported, _ in CASES:
        once = safe_model_name(reported)
        assert once is not None
        assert safe_model_name(once) == once  # idempotent
