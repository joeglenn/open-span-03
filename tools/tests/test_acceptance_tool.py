"""Tests for tools/acceptance itself (it is run against a real install, so its own logic must be
right before it is trusted with one): it imports, its feed serves MJPEG and can be cut, the
signature rule matches the documented one, and a run in which a whole check did not happen says
NOT COMPLETE and exits non-zero."""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import http.server
import importlib.machinery
import importlib.util
import io
import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import ModuleType
from typing import Any

TOOL = Path(__file__).resolve().parent.parent / "acceptance"


def load() -> ModuleType:
    loader = importlib.machinery.SourceFileLoader("acceptance_tool", str(TOOL))
    spec = importlib.util.spec_from_loader("acceptance_tool", loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["acceptance_tool"] = module  # dataclasses look their module up here
    loader.exec_module(module)
    return module


acc: Any = load()  # an undefined name at module level (a missing import) fails here, at once


class FakeApp(http.server.BaseHTTPRequestHandler):
    """Just enough of the app for the start of a run: no streams, no webhooks, a clock."""

    def do_GET(self) -> None:
        body = {
            "/api/v1/streams": [],
            "/api/v1/webhooks": [],
            "/api/v1/system/status": {"server_time": "2026-12-11T06:00:00Z"},
        }.get(self.path)
        data = json.dumps(body).encode()
        self.send_response(200 if body is not None else 404)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args: object) -> None:
        pass


class Basics(unittest.TestCase):
    def test_signature_rule_is_the_documented_one(self) -> None:
        body = b'{"type":"alert"}'
        t = int(time.time())
        mac = hmac.new(b"secret", f"{t}.".encode() + body, hashlib.sha256).hexdigest()
        self.assertTrue(acc.verify_signature("secret", f"t={t},v1={mac}", body))
        self.assertFalse(acc.verify_signature("other", f"t={t},v1={mac}", body))
        self.assertFalse(acc.verify_signature("secret", "garbage", body))
        self.assertFalse(acc.verify_signature("secret", f"t={t - 10_000},v1={mac}", body))

    def test_paths_are_not_names(self) -> None:
        self.assertTrue(acc.looks_like_path("/srv/models/x/Qwen3.5-2B-Q4_K_M.gguf"))
        self.assertTrue(acc.looks_like_path("C:\\models\\x.gguf"))
        self.assertTrue(acc.looks_like_path("model.gguf"))
        self.assertFalse(acc.looks_like_path("decision-4b"))
        self.assertFalse(acc.looks_like_path("google/tipsv2-b14"))

    def test_overlap(self) -> None:
        self.assertAlmostEqual(acc.iou([0, 0, 1, 1], [0, 0, 1, 1]), 1.0)
        self.assertEqual(acc.iou([0, 0, 0.4, 0.4], [0.5, 0.5, 1, 1]), 0.0)

    def test_since_has_a_zone(self) -> None:
        self.assertEqual(acc.parse_since("2026-12-11T06:00:00Z").utcoffset().total_seconds(), 0)
        self.assertEqual(acc.parse_since("2026-12-11T06:00:00").utcoffset().total_seconds(), 0)


class Feed(unittest.TestCase):
    def test_the_own_camera_serves_mjpeg_and_can_be_cut(self) -> None:
        feed = acc.SelfFeed("127.0.0.1")
        feed.start()
        try:
            with urllib.request.urlopen(feed.url, timeout=5) as resp:  # noqa: S310
                self.assertIn("multipart/x-mixed-replace", resp.headers["Content-Type"])
                chunk = resp.read(4096)
                self.assertTrue(chunk.startswith(b"--frame"))
                self.assertIn(b"\xff\xd8", chunk)
            feed.cut()
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(feed.url, timeout=5)  # noqa: S310
            self.assertEqual(caught.exception.code, 503)
            caught.exception.close()
            feed.restore()
            with urllib.request.urlopen(feed.url, timeout=5) as resp:  # noqa: S310
                self.assertEqual(resp.status, 200)
        finally:
            feed.stop()

    def test_the_photos_are_whole_jpegs(self) -> None:
        feed = acc.SelfFeed("127.0.0.1")
        try:
            self.assertEqual(len(feed.photos), 5)
            for photo in feed.photos:
                self.assertTrue(photo.startswith(b"\xff\xd8") and photo.endswith(b"\xff\xd9"))
        finally:
            feed.server.server_close()


class Summary(unittest.TestCase):
    def run_main(self, checks: list[tuple[str, str, object]], *flags: str) -> tuple[int, str]:
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeApp)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        saved = acc.CHECKS
        acc.CHECKS = checks
        try:
            with tempfile.TemporaryDirectory() as tmp:
                token = Path(tmp, "token")
                token.write_text("t\n")
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = acc.main(
                        ["--url", f"http://127.0.0.1:{server.server_address[1]}", "--token-file", str(token), *flags]
                    )
            return code, out.getvalue()
        finally:
            acc.CHECKS = saved
            server.shutdown()
            server.server_close()

    @staticmethod
    def passes(ctx: object) -> None:
        ctx.expect(True, "did a thing", "it works", "it worked")  # type: ignore[attr-defined]

    @staticmethod
    def skips(ctx: object) -> None:
        ctx.skip("did nothing", "no option")  # type: ignore[attr-defined]

    @staticmethod
    def fails(ctx: object) -> None:
        ctx.expect(False, "did a thing", "it works", "it broke")  # type: ignore[attr-defined]

    def test_all_checks_passed_is_exit_0(self) -> None:
        code, out = self.run_main([("a", "A", self.passes), ("b", "B", self.passes)])
        self.assertEqual(code, 0, out)
        self.assertNotIn("NOT COMPLETE", out)

    def test_a_whole_check_skipped_is_not_complete(self) -> None:
        code, out = self.run_main([("a", "A", self.passes), ("b", "B", self.skips)])
        self.assertEqual(code, 1, out)
        self.assertIn("NOT COMPLETE", out)
        self.assertIn("B", out.split("NOT COMPLETE")[1])

    def test_allow_skips_accepts_it_and_says_so(self) -> None:
        code, out = self.run_main([("a", "A", self.passes), ("b", "B", self.skips)], "--allow-skips")
        self.assertEqual(code, 0, out)
        self.assertNotIn("NOT COMPLETE", out)
        self.assertIn("accepted by --allow-skips", out)

    @staticmethod
    def warns(ctx: object) -> None:
        ctx.warn(False, "id is a name", "a name", "'/m/x.gguf'", "use --alias")  # type: ignore[attr-defined]

    def test_a_warning_does_not_fail_the_run_and_carries_its_advice(self) -> None:
        code, out = self.run_main([("a", "A", self.warns)])
        self.assertEqual(code, 0, out)
        self.assertIn("[WARN]", out)
        self.assertIn("advice:   use --alias", out)
        self.assertIn("1 WARNING(s)", out)

    def test_a_failure_is_exit_1(self) -> None:
        code, out = self.run_main([("a", "A", self.fails)])
        self.assertEqual(code, 1, out)

    def test_a_subset_is_called_a_partial_run(self) -> None:
        code, out = self.run_main([("a", "A", self.passes), ("b", "B", self.fails)], "--only", "a")
        self.assertEqual(code, 0, out)
        self.assertIn("PARTIAL RUN", out)


class GridRows(unittest.TestCase):
    """The service shows an all-zero grid for a target that is not there (the max probability is under
    its dark threshold). The hottest cell of such a grid is cell 0, the top left corner: it is not a
    peak, and counting it as one made a heron photo shown dark look like a heatmap on the wrong place."""

    @staticmethod
    def pack(cells: list[int]) -> str:
        import base64
        import zlib

        return base64.b64encode(zlib.compress(bytes(cells))).decode()

    def test_a_dark_grid_has_no_peak(self) -> None:
        item = {"w": 4, "h": 3}
        self.assertEqual(acc._grid_rows(self.pack([0] * 12), item), (3, 4, None))

    def test_a_lit_grid_peaks_at_its_hottest_cell(self) -> None:
        cells = [0] * 12
        cells[2 * 4 + 3] = 200  # row 2, column 3
        cells[1] = 90
        self.assertEqual(acc._grid_rows(self.pack(cells), {"w": 4, "h": 3}), (3, 4, (2, 3)))

    def test_a_grid_of_the_wrong_size_is_not_read(self) -> None:
        self.assertIsNone(acc._grid_rows(self.pack([1] * 11), {"w": 4, "h": 3}))


class HeatmapPerPhoto(unittest.TestCase):
    """The file run's heatmap check judges photos, not rows: which photos get a localization row
    depends on timing (the localizer keeps the newest frame while it works), and a photo that reads
    at the dark cutoff is shown dark whatever the timing. Rows at media times 0 and 4000 of each
    5 s loop (photos 0 and 4 only) put the old check, half of the rows lit, on its threshold."""

    class Ctx:
        verbose = False

        def __init__(self, rows: list[dict[str, Any]]) -> None:
            self.rows = rows
            self.results: dict[str, bool] = {}

        def api(self, method: str, path: str) -> dict[str, Any]:
            return {"items": self.rows}

        def say(self, text: str) -> None:
            pass

        def expect(self, ok: bool, what: str, expected: str, saw: str) -> bool:
            self.results[what.split(",", maxsplit=1)[0][:48]] = bool(ok)
            return bool(ok)

    @staticmethod
    def row(t_ms: int, lit: bool) -> dict[str, Any]:
        import base64
        import zlib

        cells = [0] * 16
        if lit:
            truth_box = acc.load_truth()["frames"][(t_ms % 5000) // 1000]["box"]
            cells[int(((truth_box[1] + truth_box[3]) / 2) * 4) * 4 + int(((truth_box[0] + truth_box[2]) / 2) * 4)] = 250
        grid = base64.b64encode(zlib.compress(bytes(cells))).decode()
        return {"t_ms": t_ms, "w": 4, "h": 4, "grid": grid, "boxes": [], "tracks": []}

    def run_check(self, rows: list[dict[str, Any]]) -> dict[str, bool]:
        ctx = self.Ctx(rows)
        acc.check_boxes(ctx, "run", "ask", acc.load_truth(), "yes/no question")
        return ctx.results

    def lit_ok(self, results: dict[str, bool]) -> bool:
        return next(v for k, v in results.items() if k.startswith("the heatmap is lit"))

    def covered(self, results: dict[str, bool]) -> bool:
        return next(v for k, v in results.items() if k.startswith("localization rows exist"))

    def test_dark_photos_that_read_at_the_cutoff_do_not_fail_the_check_however_often_they_are_sampled(self) -> None:
        # photo 0 lit, photos 1 and 4 dark (they read under 0.99 for 'bird'), six times round
        rows = [self.row(t + 5000 * n, lit) for n in range(6) for t, lit in ((0, True), (1600, False), (4000, False))]
        results = self.run_check(rows)
        self.assertTrue(self.lit_ok(results))
        self.assertTrue(self.covered(results))

    def test_a_photo_that_reads_clearly_over_the_cutoff_must_be_lit(self) -> None:
        rows = [self.row(0, True), self.row(2200, False), self.row(4000, False)]  # photo 2 dark
        self.assertFalse(self.lit_ok(self.run_check(rows)))

    def test_every_heatmap_dark_fails(self) -> None:
        rows = [self.row(t, False) for t in (0, 1600, 2200, 4000)]
        self.assertFalse(self.lit_ok(self.run_check(rows)))

    def test_rows_for_two_photos_only_fail_the_coverage_check(self) -> None:
        """The defect: only the photos that met a free worker got rows (0 and 4)."""
        rows = [self.row(t + 5000 * n, True) for n in range(6) for t in (0, 4000)]
        results = self.run_check(rows)
        self.assertFalse(self.covered(results))


if __name__ == "__main__":
    unittest.main()
