"""Second security review: an id an agent passes to a tool is one path segment, nothing more.

A model that reads hostile text can be talked into calling a tool with an id such as
`x/../../tokens`. Read-only mode (and a read-scoped token) rely on the tools only ever
reaching the routes they were written for.
"""

import pytest

from tests.unit.conftest import rig_for
from tests.unit.fake_api import STREAM, FakeApi

HOSTILE = ["x/../../tokens", "..%2f..%2ftokens", "../tokens", "x?admin=1", "x#y", "a b", "x\r\nHost: evil"]
TOOLS = [
    ("get_frame", "frame_id"),
    ("get_frame", "stream_id"),
    ("list_asks", "stream_id"),
    ("get_answers", "stream_id"),
]


@pytest.mark.parametrize("bad", HOSTILE)
@pytest.mark.parametrize(("tool", "arg"), TOOLS)
async def test_a_hostile_id_never_reaches_another_route(tool: str, arg: str, bad: str) -> None:
    fake = FakeApi()
    async with rig_for(fake, read_only=True) as r:
        before = len(fake.calls)
        await r.call(tool, **{arg: bad})
        for method, path, query in fake.calls[before:]:
            assert method == "GET"
            assert ".." not in path and "tokens" not in path, (path, query)
            assert "admin" not in str(query), query
            assert not any(seg in ("", ".", "..") for seg in path.strip("/").split("/")), path
    assert STREAM  # the fixture module is the one the other tests use
