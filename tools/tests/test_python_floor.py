"""Every Python tool under tools/ runs on the oldest Python it promises.

Each tool says in its docstring which Python it needs ("Python 3.11+", "Python 3.9 or newer").
Python 3.14 allows `except A, B:` without parentheses; before 3.14 it is a syntax error, and the
formatter of the 3.14 toolchain strips the parentheses, so it happened once (tools/acceptance, found
on a stock Ubuntu with Python 3.12). Three checks:

1. the file compiles under the interpreter running the test; `./x node-test` runs this test in a
   Python 3.11 container, so there it is a real compile on the promised grammar;
2. the file parses with `ast.parse(feature_version=(3, N))`. Limits: feature_version rejects only
   some newer grammar (on 3.14 it does reject paren-less `except`; it does not catch a newer
   library function or a newer standard-library module);
3. no `except A, B:` without parentheses in the text (a grep, because 1 and 2 pass on a new
   enough interpreter that accepts it).
"""

from __future__ import annotations

import ast
import re
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent
PROMISE = re.compile(r"Python 3\.(\d+)")
BARE_MULTI_EXCEPT = re.compile(r"^\s*except\s+(?![\(\*])[^:#\n]*,[^:\n]*:", re.MULTILINE)


def python_tools() -> list[Path]:
    out = []
    for path in sorted(TOOLS.iterdir()):
        if path.is_file():
            with path.open("rb") as fh:
                first = fh.readline()
            if first.startswith(b"#!") and b"python" in first:
                out.append(path)
    return out


class PythonFloor(unittest.TestCase):
    def test_there_are_tools_to_check(self) -> None:
        names = {p.name for p in python_tools()}
        self.assertTrue({"acceptance", "check-docs"} <= names, names)

    def test_every_tool_states_its_python_and_runs_on_it(self) -> None:
        for path in python_tools():
            with self.subTest(tool=path.name):
                source = path.read_text(encoding="utf-8")
                tree = ast.parse(source, filename=str(path))
                doc = ast.get_docstring(tree) or ""
                promise = PROMISE.search(doc)
                self.assertIsNotNone(promise, f"{path.name}: the docstring does not say which Python it needs")
                assert promise is not None
                floor = int(promise.group(1))
                compile(source, str(path), "exec")
                ast.parse(source, filename=str(path), feature_version=(3, floor))
                self.assertIsNone(
                    BARE_MULTI_EXCEPT.search(source),
                    f"{path.name}: `except A, B:` without parentheses is a syntax error before Python 3.14",
                )

    def test_the_grep_finds_the_spelling_it_is_after(self) -> None:
        self.assertTrue(BARE_MULTI_EXCEPT.search("try:\n    pass\nexcept ValueError, zlib.error:\n    pass\n"))
        self.assertIsNone(BARE_MULTI_EXCEPT.search("try:\n    pass\nexcept (ValueError, zlib.error):\n    pass\n"))
        self.assertIsNone(BARE_MULTI_EXCEPT.search("try:\n    pass\nexcept ValueError as err:\n    pass\n"))
        self.assertIsNone(BARE_MULTI_EXCEPT.search("try:\n    pass\nexcept* ValueError:\n    pass\n"))


if __name__ == "__main__":
    unittest.main()
