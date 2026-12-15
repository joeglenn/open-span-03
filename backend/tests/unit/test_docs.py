"""The documentation matches the tree: links, commands in code blocks, docs/settings.md.

The checker is `tools/check-docs` (also `./x docs`); these tests run it inside the normal
unit-test run, so a rename of a setting or a moved heading fails here as well.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import re
from pathlib import Path
from types import ModuleType

import pytest

from openspan03.config import Settings

ROOT = Path(__file__).resolve().parents[3]
TOOL = ROOT / "tools" / "check-docs"

pytestmark = pytest.mark.skipif(not TOOL.is_file(), reason="tools/check-docs is not in this tree")


def _load() -> ModuleType:
    loader = importlib.machinery.SourceFileLoader("check_docs", str(TOOL))
    spec = importlib.machinery.ModuleSpec("check_docs", loader, origin=str(TOOL))
    module = importlib.util.module_from_spec(spec)
    module.__file__ = str(TOOL)
    loader.exec_module(module)
    return module


check_docs = _load()


def test_every_relative_link_and_anchor_resolves() -> None:
    assert check_docs.check_links() == []


def test_commands_in_code_blocks_exist() -> None:
    assert check_docs.check_commands() == []


def test_settings_page_lists_exactly_the_settings_with_their_defaults() -> None:
    assert check_docs.check_settings() == []


def test_every_environment_name_is_documented_and_exists() -> None:
    assert check_docs.check_env_names() == []


def test_the_generated_block_is_what_the_tool_would_write() -> None:
    """`--write-settings` leaves the page as it is: nothing in the block was edited by hand."""
    text = check_docs.SETTINGS_DOC.read_text(encoding="utf-8")
    block = check_docs.render_settings_block(check_docs.existing_descriptions(text))
    assert block in text


@pytest.mark.parametrize(
    ("heading", "anchor"),
    [
        ("Disk space", "disk-space"),
        ("HTTPS (recommended) and plain-HTTP LAN mode", "https-recommended-and-plain-http-lan-mode"),
        ("`POST /v1/detect`", "post-v1detect"),
        ('What "no information" does', "what-no-information-does"),
    ],
)
def test_anchor_rule_is_githubs(heading: str, anchor: str) -> None:
    assert check_docs.slug(heading) == anchor


def test_a_broken_link_is_caught(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The checks can fail: point the tool at a tree with two bad links."""
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("# A\n\n[x](b.md) [y](#nope) [z](a.md#a)\n", encoding="utf-8")
    monkeypatch.setattr(check_docs, "ROOT", tmp_path)
    monkeypatch.setattr(check_docs, "_tracked", lambda *p: [tmp_path / "docs" / "a.md"])
    problems = check_docs.check_links()
    assert len(problems) == 2
    assert any("missing file b.md" in p for p in problems)
    assert any("#nope" in p for p in problems)
    assert check_docs._covered("OPENSPAN03_E2E_DEEP_URL", {"OPENSPAN03_E2E_"})
    assert not check_docs._covered("OPENSPAN03_NEW_THING", {"OPENSPAN03_E2E_", "OPENSPAN03_FAST_URL"})


def _env_files_of_install_page() -> dict[str, dict[str, str]]:
    """The `cat > "$OSP"/<name>.env <<EOF` files of docs/install.md as {file: {NAME: value}}, with
    the shell variables and the placeholders filled in."""
    text = (ROOT / "docs" / "install.md").read_text(encoding="utf-8")
    files: dict[str, dict[str, str]] = {}
    for m in re.finditer(r'cat > "\$OSP"/(\S+\.env) <<EOF\n(.*?)\nEOF', text, re.S):
        values: dict[str, str] = {}
        for line in m.group(2).splitlines():
            name, _, value = line.partition("=")
            value = value.replace("$OSP", "/srv/osp").replace("$(id -u)", "1000").replace("$(id -g)", "1000")
            value = value.replace("$GATEWAY", "192.0.2.1").replace("<gpu machine address>", "192.0.2.10")
            values[name] = value
        files.setdefault(m.group(1), {}).update(values)
    return files


def test_the_settings_the_install_page_writes_are_real_settings_and_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = _env_files_of_install_page()
    assert "openspan03.env" in files, "install.md no longer writes the app's settings file"
    documented = set(check_docs._ENV.findall(check_docs.SETTINGS_DOC.read_text(encoding="utf-8")))
    for name, values in files.items():
        unknown = [k for k in values if k not in documented]
        assert not unknown, f"{name}: {unknown} are not in docs/settings.md"
    for key in [k for k in os.environ if k.startswith("OPENSPAN03_")]:
        monkeypatch.delenv(key)
    for k, v in files["openspan03.env"].items():
        monkeypatch.setenv(k, v)
    key_file = tmp_path / "key"
    key_file.write_text("k")
    monkeypatch.setenv("OPENSPAN03_INFERENCE_KEY_FILE", str(key_file))
    settings = Settings()  # raises when a name or a value does not fit
    assert settings.fast_url is None  # the install page sets no model address: Settings > Models does
