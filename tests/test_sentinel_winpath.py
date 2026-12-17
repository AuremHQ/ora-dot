"""Windows backslash path — modules hamesha posix (forward slash).

PC proof 2026-12-17: draft_ready + RED/GREEN sahi, par modules me
'tests\\test_regression_...' aaya (str(Path) Windows par backslash),
test forward-slash expect karta hai. Path andar jo bhi ho, bahar
dikhne wala naam posix hoga — har OS par ek jaisa.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.sentinel import SentinelStore
from ora_dot.sentinel_fix import PatchError, SentinelFixer, _safe_rel

BUG = {"kind": "error", "component": "calc", "title": "calc add wrong",
       "message": "ValueError: add(2,3) gave -1 in calc.py line 2"}


def test_safe_rel_normalizes_backslash():
    rel = _safe_rel(r"tests\test_regression_x.py")
    assert rel.as_posix() == "tests/test_regression_x.py"
    assert rel.parts == ("tests", "test_regression_x.py")


def test_safe_rel_rejects_backslash_traversal():
    import pytest
    for bad in (r"..\evil.py", r"tests\..\..\evil.py", r"C:\evil.py"):
        with pytest.raises(PatchError):
            _safe_rel(bad)


def test_modules_posix_with_backslash_patch_path(tmp_path):
    data = tmp_path / "data"
    SentinelStore(data).ingest(BUG, reproduced=True,
                               confirmation_source="test")
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    import json
    fp = next(iter(json.loads(
        (data / "sentinel-state.json").read_text())["records"]))
    reg = f"tests/test_regression_{fp}.py"
    patch = {"edits": [
        {"path": reg.replace("/", "\\"),
         "content": "import calc\n\n\n"
                    f"def test_regression_{fp}():\n"
                    "    assert calc.add(2, 3) == 5\n"},
        {"path": "calc.py", "old": "return a - b",
         "new": "return a + b"}]}
    r = SentinelFixer(data, repo).run_once(
        patch=patch,
        test_command=[sys.executable, "-m", "pytest", "-q", reg])
    assert r["status"] == "draft_ready", r
    assert reg in r["modules"], r["modules"]
    assert all("\\" not in m for m in r["modules"]), r["modules"]
