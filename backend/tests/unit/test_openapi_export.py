import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "export_openapi.py"


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("export_openapi", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_export_is_deterministic_and_check_detects_drift(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    mod = load()
    out = tmp_path / "openapi.json"
    assert mod.main(["--check", "--output", str(out)]) == 1  # missing file is drift
    assert mod.main(["--output", str(out)]) == 0
    first = out.read_text()
    assert mod.render() == first
    assert mod.main(["--check", "--output", str(out)]) == 0
    out.write_text(first.replace('"Open-Span-03"', '"Changed"'))
    assert mod.main(["--check", "--output", str(out)]) == 1
    assert "out of date" in capsys.readouterr().err


def test_schema_documents_auth_routes() -> None:
    paths = load().schema()["paths"]
    for path in ("/api/v1/auth/setup", "/api/v1/auth/login", "/api/v1/auth/me", "/api/v1/tokens", "/readyz"):
        assert path in paths
