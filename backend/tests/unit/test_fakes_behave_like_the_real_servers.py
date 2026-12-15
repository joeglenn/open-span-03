"""The fakes of the test stack must behave like the real servers where a real server once
caught the app out. Each test names the real behaviour and the defect it hid."""

from __future__ import annotations

import re

from tests.contract.fake_llama import REAL_MODEL_ID, FakeLlama
from tests.truth_server import MODEL as TRUTH_SERVER_MODEL


def test_the_fake_llama_server_reports_a_file_path_as_its_model_id_like_a_real_one() -> None:
    """A real llama-server started with `-m file.gguf` reports the file's path as its id. A fake
    that reported a tidy name hid a memory defect: with the real path the embedder's name was
    refused and no note was ever written."""
    assert FakeLlama().model == REAL_MODEL_ID
    assert re.match(r"^/.+\.gguf$", REAL_MODEL_ID)


def test_the_truth_server_reports_a_file_path_too() -> None:
    assert TRUTH_SERVER_MODEL.startswith("/")
