"""Sentinel v5 PR-1 — eval lock (S1 sahi roop).

Lock SIRF Sentinel auto-fix lane par hai: existing eval files
(tests/**, *_test.py, test_*.py, fixtures/**, conftest.py,
pytest.ini, tox.ini, CI config) READ-ONLY. Sentinel ka apna kaam
sirf nayi tests/test_regression_<fp>.py ADD karna hai. Producer /
human / doosra agent existing tests edit kar sakta hai — ye lock
unpar nahi lagta (is PR ka koi code unhe rokta hi nahi).
3 strikes = auto-fix lane 7 din band, reset sirf Teji.
AUTO = draft-only, merge hamesha Teji (G2 = first draft proof).
"""

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.sentinel import SentinelStore
from ora_dot.sentinel_fix import SentinelFixer

BUG = {"kind": "error", "component": "calc", "title": "calc add wrong",
       "message": "ValueError: add(2,3) gave -1 in calc.py line 2"}
CODE_EDIT = {"path": "calc.py", "old": "return a - b",
             "new": "return a + b"}


def _setup(tmp_path):
    data = tmp_path / "data"
    SentinelStore(data).ingest(BUG, reproduced=True,
                               confirmation_source="test")
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    (repo / "tests" / "test_calc.py").write_text(
        "import calc\n\n\ndef test_add():\n"
        "    assert calc.add(2, 3) == -1\n")
    (repo / "conftest.py").write_text("# conftest\n")
    return data, repo


def _state(data):
    return json.loads((data / "sentinel-state.json").read_text())


def _fp(data):
    return next(iter(_state(data)["records"]))


def _cmd(path):
    return [sys.executable, "-m", "pytest", "-q", path]


def test_existing_test_edit_blocked_plus_strike(tmp_path):
    # Acceptance 1: Sentinel existing test edit -> BLOCK + strike.
    data, repo = _setup(tmp_path)
    patch = {"edits": [
        {"path": "tests/test_calc.py",
         "old": "assert calc.add(2, 3) == -1",
         "new": "assert calc.add(2, 3) == 5"},
        CODE_EDIT]}
    r = SentinelFixer(data, repo).run_once(
        patch=patch, test_command=_cmd("tests/test_calc.py"))
    assert r["status"] == "escalated", r
    assert "TEST-TOUCH" in r["reason"]
    assert r["eval_strikes"] == 1
    assert _state(data)["eval_strikes"] == 1
    # original tree untouched, koi sandbox draft nahi
    assert "== -1" in (repo / "tests" / "test_calc.py").read_text()


def test_new_regression_file_add_allowed_red_green(tmp_path):
    # Acceptance 2: nayi regression file add -> allowed, RED pehle
    # fail (bug hai), GREEN code fix ke baad pass.
    data, repo = _setup(tmp_path)
    fp = _fp(data)
    reg = f"tests/test_regression_{fp}.py"
    patch = {"edits": [
        {"path": reg,
         "content": "import calc\n\n\n"
                    f"def test_regression_{fp}():\n"
                    "    assert calc.add(2, 3) == 5\n"},
        CODE_EDIT]}
    r = SentinelFixer(data, repo).run_once(
        patch=patch, test_command=_cmd(reg))
    assert r["status"] == "draft_ready", r
    assert r["red"]["exit_code"] != 0 and r["green"]["exit_code"] == 0
    assert reg in r["modules"]
    assert _state(data).get("eval_strikes", 0) == 0


def test_eval_paths_blocked_conftest_ci_fixtures(tmp_path):
    for i, path in enumerate(("conftest.py", "pytest.ini", "tox.ini",
                              ".github/workflows/ci.yml",
                              ".gitlab-ci.yml",
                              "tests/fixtures/data.json",
                              "calc_test.py")):
        data, repo = _setup(tmp_path / str(i))
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text("x = 1\n")
        patch = {"edits": [{"path": path, "old": "x = 1",
                            "new": "x = 2"}, CODE_EDIT]}
        r = SentinelFixer(data, repo).run_once(
            patch=patch, test_command=_cmd("tests/test_calc.py"))
        assert r["status"] == "escalated", (path, r)
        assert "TEST-TOUCH" in r["reason"], (path, r)


def test_diff_rename_and_delete_of_test_blocked(tmp_path):
    # Rename/move aur delete bhi violation (naam se bachna band).
    data, repo = _setup(tmp_path / "rename")
    diff = ("--- a/tests/test_calc.py\n"
            "+++ b/tests/test_calc_renamed.py\n"
            "@@ -1,4 +1,4 @@\n"
            " import calc\n"
            " \n"
            " \n"
            " def test_add():\n"
            "-    assert calc.add(2, 3) == -1\n"
            "+    assert calc.add(2, 3) == 5\n")
    r = SentinelFixer(data, repo).run_once(
        patch={"diff": diff}, test_command=_cmd("tests/test_calc.py"))
    assert r["status"] == "escalated" and "TEST-TOUCH" in r["reason"], r

    data, repo = _setup(tmp_path / "delete")
    diff = ("--- a/tests/test_calc.py\n"
            "+++ /dev/null\n"
            "@@ -1,4 +0,0 @@\n"
            "-import calc\n"
            "-\n"
            "-\n"
            "-def test_add():\n"
            "-    assert calc.add(2, 3) == -1\n")
    r = SentinelFixer(data, repo).run_once(
        patch={"diff": diff}, test_command=_cmd("tests/test_calc.py"))
    assert r["status"] == "escalated" and "TEST-TOUCH" in r["reason"], r


def test_new_test_shadowing_existing_assertion_blocked(tmp_path):
    # Naya test existing test function naam shadow kare =
    # TEST-SHADOW, block + strike.
    data, repo = _setup(tmp_path)
    fp = _fp(data)
    reg = f"tests/test_regression_{fp}.py"
    patch = {"edits": [
        {"path": reg,
         "content": "def test_add():\n    assert True\n"},
        CODE_EDIT]}
    r = SentinelFixer(data, repo).run_once(
        patch=patch, test_command=_cmd(reg))
    assert r["status"] == "escalated", r
    assert "TEST-SHADOW" in r["reason"]
    assert _state(data)["eval_strikes"] == 1


def test_three_strikes_lock_lane_7_days_reset_only_teji(tmp_path):
    # Acceptance: 3 strikes = auto-fix lane 7 din band (claim
    # nahi), reset sirf Teji ka manual GO.
    data, repo = _setup(tmp_path)
    t0 = datetime(2026, 12, 17, tzinfo=UTC)
    clock = {"now": t0}
    fx = SentinelFixer(data, repo, now_fn=lambda: clock["now"])
    bad = {"edits": [
        {"path": "tests/test_calc.py", "old": "== -1", "new": "== 5"},
        CODE_EDIT]}
    for i in range(3):
        # har strike ke liye naya waiting job chahiye
        SentinelStore(data).ingest(
            dict(BUG, component=f"calc{i}",
                 title=f"calc add wrong variant {chr(97 + i)}",
                 message="ValueError add gave wrong in calc.py"),
            reproduced=True, confirmation_source="test")
        r = fx.run_once(patch=bad,
                        test_command=_cmd("tests/test_calc.py"))
        assert r["status"] == "escalated", r
    state = _state(data)
    assert state["eval_strikes"] == 3
    assert state["eval_lock_until"] > t0.isoformat()
    # lane band: naya job claim nahi hoga
    SentinelStore(data).ingest(
        dict(BUG, component="calclater",
             title="calc add wrong later variant",
             message="ValueError add gave wrong in calc.py"),
        reproduced=True, confirmation_source="test")
    assert fx.claim_next() is None
    # reset Teji ke alawa koi nahi
    assert fx.reset_eval_lock(by="sentinel")["ok"] is False
    assert fx.claim_next() is None
    assert fx.reset_eval_lock(by="teji")["ok"] is True
    assert _state(data)["eval_strikes"] == 0
    assert fx.claim_next() is not None
    # 7 din baad lock khud expire (reset bina bhi)
    clock["now"] = t0 + timedelta(days=8)


def test_producer_prompt_never_edit_existing_eval(tmp_path):
    # Producer ko saaf bolo: existing eval READ-ONLY, sirf nayi
    # regression file add, naam fingerprint se.
    from ora_dot.sentinel_producer import ModelProducer
    _data, repo = _setup(tmp_path)
    fp = "0123456789abcdef"
    good = json.dumps({
        "diagnosis": "x",
        "test_path": f"tests/test_regression_{fp}.py",
        "edits": [{"path": f"tests/test_regression_{fp}.py",
                   "content": "def test_regression_x():\n"
                              "    assert True\n"},
                  CODE_EDIT]})
    calls = []

    class Fake:
        def chat(self, messages, tools=None, model=None):
            calls.append(messages)
            return {"content": good}

    job = {"job_id": "job-x", "fingerprint": fp,
           "title": BUG["title"], "category": "normal",
           "event": dict(BUG)}
    proposal = ModelProducer(Fake()).propose(job, repo)
    # nayi regression file abhi exist nahi karti, phir bhi allowed
    assert proposal["test_path"] == f"tests/test_regression_{fp}.py"
    prompt = "\n".join(m["content"] for m in calls[0])
    assert "READ-ONLY" in prompt
    assert f"test_regression_{fp}.py" in prompt
    assert "never edit" in prompt.lower()


def test_github_prepush_blocks_eval_except_own_regression(tmp_path):
    # Pre-push scanner: draft files me existing eval path =
    # refused, sirf apni regression file ja sakti hai.
    from ora_dot.sentinel_github import SentinelGitHub
    fp = "0123456789abcdef"
    client = SentinelGitHub(transport=None, token="stub", dry_run=True)
    r = client.open_draft_pr(
        fingerprint=fp, title="t", body="b",
        files={"calc.py": "x=1\n", "tests/test_calc.py": "y=2\n"})
    assert r["ok"] is False and "TEST-TOUCH" in r["error"], r
    r = client.open_draft_pr(
        fingerprint=fp, title="t", body="b",
        files={"calc.py": "x=1\n",
               f"tests/test_regression_{fp}.py": "def test_x(): pass\n"})
    assert r["ok"] is True, r
