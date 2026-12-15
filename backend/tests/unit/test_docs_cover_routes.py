"""docs/api.md names every route of the API (`tools/check-docs` checks links, commands and settings,
not routes, so a whole router once went undocumented). The route list is the app's own OpenAPI
schema; a route is covered when its path appears in the page, with `{...}` parts matched loosely.
A route that is meant to stay undocumented is named in UNDOCUMENTED with the reason."""

from __future__ import annotations

import re
from pathlib import Path

from openspan03.adapters.persistence.fake import InMemoryStore
from tests.unit.api_support import make_api

DOC = Path(__file__).resolve().parents[3] / "docs" / "api.md"
UNDOCUMENTED: dict[str, str] = {"/metrics": "Prometheus text for a scraper: documented in operations.md"}


def _covered(path: str, text: str) -> bool:
    api_path = path.removeprefix("/api/v1")
    shapes = {api_path, re.sub(r"\{[^}]+\}", "{id}", api_path)}
    pattern = re.escape(api_path)
    pattern = re.sub(r"\\\{[^}]*?\\\}", r"\\{[^}`]*\\}", pattern)
    return any(s in text for s in shapes) or re.search(pattern, text) is not None


def test_every_route_of_the_schema_is_in_the_api_page(tmp_path: Path) -> None:
    client, _ = make_api(tmp_path, InMemoryStore())
    with client:
        paths = sorted(client.app.openapi()["paths"])  # type: ignore[attr-defined]
    assert len(paths) > 50  # the schema was really read
    text = DOC.read_text(encoding="utf-8")
    missing = [p for p in paths if p not in UNDOCUMENTED and not _covered(p, text)]
    assert not missing, (
        f"routes with no mention in docs/api.md (document them, or list them with a reason): {missing}"
    )
    stale = [p for p in UNDOCUMENTED if p not in paths]
    assert not stale, f"UNDOCUMENTED names routes that no longer exist: {stale}"
