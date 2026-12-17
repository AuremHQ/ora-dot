"""Sentinel S1 core — claim -> diagnose -> sandbox patch -> draft.

No GitHub, no merge, no shell, original tree never touched.
Draft only: a human/Teji lane decides what happens next.
"""

import json
import sys
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.plugins_builtin.proofchain.verifier import read_ledger
from ora_dot.sentinel import SentinelStore
from ora_dot.sentinel_fix import Budget, SentinelFixer, diagnose_job, scan_secrets

BUG = {"kind": "error", "component": "calc", "title": "calc add wrong",
       "message": "ValueError: add(2,3) gave -1 in calc.py line 2"}
TEST_CMD = [sys.executable, "-c",
            "import calc; assert calc.add(2, 3) == 5, calc.add(2, 3)"]
FIX = {"edits": [{"path": "calc.py", "old": "return a - b",
                  "new": "return a + b"}]}


def _setup(tmp_path, event=BUG, confirmed=True):
    data = tmp_path / "data"
    store = SentinelStore(data)
    if confirmed:
        store.ingest(event, reproduced=True, confirmation_source="test")
    else:
        store.ingest(event)
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    (repo / "helper.py").write_text("VALUE = 1\n")
    return data, repo


def _state(data):
    return json.loads((data / "sentinel-state.json").read_text())


def _record(data):
    return next(iter(_state(data)["records"].values()))


# ---- claim: atomic, lease, attempts ------------------------------------

def test_claim_waiting_job_sets_lease_and_attempt(tmp_path):
    data, repo = _setup(tmp_path)
    job = SentinelFixer(data, repo).claim_next(worker_id="w1")
    assert job["status"] == "claimed" and job["attempts"] == 1
    assert job["lease_owner"] == "w1" and job["lease_expires_at"]
    assert job["fingerprint"] and job["title"] == BUG["title"]
    # second claim: nothing waiting
    assert SentinelFixer(data, repo).claim_next(worker_id="w2") is None
    rec = _record(data)
    assert rec["status"] == "claimed" and rec["attempts"] == 1


def test_claim_is_atomic_under_threads(tmp_path):
    data, repo = _setup(tmp_path)
    results = []
    threads = [threading.Thread(
        target=lambda i=i: results.append(
            SentinelFixer(data, repo).claim_next(worker_id=f"w{i}")))
        for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sum(1 for r in results if r) == 1
    assert _record(data)["attempts"] == 1


def test_no_claim_for_watchlist_or_paused(tmp_path):
    data, repo = _setup(tmp_path, confirmed=False)
    assert SentinelFixer(data, repo).claim_next() is None
    data2, repo2 = _setup(tmp_path / "b")
    SentinelStore(data2).pause()
    assert SentinelFixer(data2, repo2).claim_next() is None


def test_expired_lease_reclaims_then_max_attempts_escalates(tmp_path):
    data, repo = _setup(tmp_path)
    t0 = datetime(2026, 12, 16, tzinfo=UTC)
    clock = {"now": t0}
    fx = SentinelFixer(data, repo, budget=Budget(lease_seconds=60),
                       now_fn=lambda: clock["now"])
    assert fx.claim_next(worker_id="w1")["attempts"] == 1
    clock["now"] = t0 + timedelta(seconds=61)  # lease dead
    assert fx.claim_next(worker_id="w2")["attempts"] == 2
    clock["now"] = t0 + timedelta(seconds=200)
    assert fx.claim_next(worker_id="w3") is None  # max 2 attempts
    rec = _record(data)
    assert rec["status"] == "escalated" and rec["attempts"] == 2


# ---- diagnose -----------------------------------------------------------

def test_diagnose_is_structured(tmp_path):
    data, repo = _setup(tmp_path)
    job = SentinelFixer(data, repo).claim_next()
    d = diagnose_job(job)
    for key in ("job_id", "fingerprint", "title", "category",
                "error_class", "summary", "suspected_files",
                "confidence", "next_step"):
        assert key in d, key
    assert "calc.py" in d["suspected_files"]
    assert 0 <= d["confidence"] <= 1


# ---- happy path: RED -> patch in sandbox -> GREEN -> draft_ready -------

def test_run_once_edits_red_green_draft_original_untouched(tmp_path):
    data, repo = _setup(tmp_path)
    r = SentinelFixer(data, repo).run_once(
        patch=FIX, test_command=TEST_CMD, worker_id="w1")
    assert r["status"] == "draft_ready", r
    assert r["red"]["exit_code"] != 0 and r["green"]["exit_code"] == 0
    assert r["diff_lines"] <= 60 and r["modules"] == ["calc.py"]
    assert r["warnings"] == []
    assert (repo / "calc.py").read_text().count("a - b") == 1  # untouched
    sandbox = Path(r["sandbox"])
    assert "a + b" in (sandbox / "calc.py").read_text()
    assert r["diagnosis"]["suspected_files"] == ["calc.py"]
    assert r["artifact_id"].startswith("pc-")
    assert r["budget"]["attempts_used"] == 1
    assert r["budget"]["max_attempts"] == 2
    rec = _record(data)
    assert rec["status"] == "draft_ready"
    assert [h["to"] for h in rec["history"]] == [
        "claimed", "draft_ready"]
    rows = read_ledger(str(data / "proofchain" / "ledger.jsonl"))
    assert rows and rows[-1]["state"] == "WIRED"
    assert rows[-1]["proof"]["artifact_id"] == r["artifact_id"]
    assert "draft" in rows[-1]["claim"]


def test_run_once_unified_diff(tmp_path):
    data, repo = _setup(tmp_path)
    diff = ("--- a/calc.py\n+++ b/calc.py\n@@ -1,2 +1,2 @@\n"
            " def add(a, b):\n-    return a - b\n+    return a + b\n")
    r = SentinelFixer(data, repo).run_once(
        patch={"diff": diff}, test_command=TEST_CMD)
    assert r["status"] == "draft_ready", r
    assert r["diff_lines"] == 2


def test_no_waiting_job_run_once_is_noop(tmp_path):
    data, repo = _setup(tmp_path, confirmed=False)
    r = SentinelFixer(data, repo).run_once(
        patch=FIX, test_command=TEST_CMD)
    assert r["status"] == "no_job"


# ---- gates ---------------------------------------------------------------

def test_blacklist_patch_path_escalates_without_touching(tmp_path):
    data, repo = _setup(tmp_path)
    (repo / "auth.py").write_text("def login():\n    return False\n")
    r = SentinelFixer(data, repo).run_once(
        patch={"edits": [{"path": "auth.py", "old": "return False",
                          "new": "return True"}]},
        test_command=TEST_CMD)
    assert r["status"] == "escalated" and "blacklist" in r["reason"]
    assert "return False" in (repo / "auth.py").read_text()
    assert _record(data)["status"] == "escalated"


def test_blacklist_record_escalates_at_claim(tmp_path):
    data, repo = _setup(tmp_path)
    state = _state(data)
    rec = next(iter(state["records"].values()))
    rec["blacklist_area"] = "billing"
    (data / "sentinel-state.json").write_text(json.dumps(state))
    r = SentinelFixer(data, repo).run_once(
        patch=FIX, test_command=TEST_CMD)
    assert r["status"] == "escalated" and "blacklist" in r["reason"]


def test_red_not_reproduced_escalates(tmp_path):
    data, repo = _setup(tmp_path)
    (repo / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    r = SentinelFixer(data, repo).run_once(
        patch=FIX, test_command=TEST_CMD)
    assert r["status"] == "escalated" and "RED" in r["reason"]
    assert r["red"]["exit_code"] == 0


def test_green_failure_retries_once_then_escalates(tmp_path):
    data, repo = _setup(tmp_path)
    bad = {"edits": [{"path": "calc.py", "old": "return a - b",
                      "new": "return a * b"}]}
    fx = SentinelFixer(data, repo)
    r1 = fx.run_once(patch=bad, test_command=TEST_CMD)
    assert r1["status"] == "waiting" and r1["attempts"] == 1
    r2 = fx.run_once(patch=bad, test_command=TEST_CMD)
    assert r2["status"] == "escalated" and r2["attempts"] == 2
    assert fx.run_once(patch=FIX, test_command=TEST_CMD)["status"] == "no_job"


def test_diff_over_60_lines_escalates(tmp_path):
    data, repo = _setup(tmp_path)
    big = {"edits": [{"path": "calc.py", "old": "return a - b",
                      "new": "return a + b\n" + "\n".join(
                          f"# filler {i}" for i in range(70))}]}
    r = SentinelFixer(data, repo).run_once(
        patch=big, test_command=TEST_CMD)
    assert r["status"] == "escalated" and r["diff_lines"] > 60
    assert "60" in r["reason"]


def test_multi_module_warns_but_drafts(tmp_path):
    data, repo = _setup(tmp_path)
    patch = {"edits": [
        {"path": "calc.py", "old": "return a - b", "new": "return a + b"},
        {"path": "helper.py", "old": "VALUE = 1", "new": "VALUE = 2"}]}
    r = SentinelFixer(data, repo).run_once(
        patch=patch, test_command=TEST_CMD)
    assert r["status"] == "draft_ready", r
    assert sorted(r["modules"]) == ["calc.py", "helper.py"]
    assert any("module" in w for w in r["warnings"])


def test_secret_in_patch_escalates_and_never_persists(tmp_path):
    data, repo = _setup(tmp_path)
    fake = "sk-sentinelFAKE1234567890abcd"
    patch = {"edits": [{"path": "calc.py", "old": "return a - b",
                        "new": f"return a + b  # key {fake}"}]}
    r = SentinelFixer(data, repo).run_once(
        patch=patch, test_command=TEST_CMD)
    assert r["status"] == "escalated" and "secret" in r["reason"]
    assert fake not in json.dumps(r)
    for p in data.rglob("*"):
        if p.is_file():
            assert fake.encode() not in p.read_bytes(), p
    assert scan_secrets(f"token {fake}") and not scan_secrets("clean code")


def test_path_traversal_rejected(tmp_path):
    data, repo = _setup(tmp_path)
    r = SentinelFixer(data, repo).run_once(
        patch={"edits": [{"path": "../evil.py", "old": "", "new": "x=1"}]},
        test_command=TEST_CMD)
    assert r["status"] in ("escalated", "waiting")
    assert not (tmp_path / "evil.py").exists()
    assert not (data / "evil.py").exists()


def test_patch_old_text_missing_fails_safely(tmp_path):
    data, repo = _setup(tmp_path)
    r = SentinelFixer(data, repo).run_once(
        patch={"edits": [{"path": "calc.py", "old": "nope nope",
                          "new": "return a + b"}]},
        test_command=TEST_CMD)
    assert r["status"] == "waiting" and "patch" in r["reason"]
    assert "a - b" in (repo / "calc.py").read_text()


def test_shell_string_test_command_rejected(tmp_path):
    data, repo = _setup(tmp_path)
    with pytest.raises((TypeError, ValueError)):
        SentinelFixer(data, repo).run_once(
            patch=FIX, test_command="pytest -q; rm -rf /")


def test_test_timeout_counts_as_failure_within_budget(tmp_path):
    data, repo = _setup(tmp_path)
    fx = SentinelFixer(data, repo,
                       budget=Budget(test_timeout_seconds=1))
    r = fx.run_once(patch=FIX, test_command=[
        sys.executable, "-c", "import time; time.sleep(10)"])
    assert r["status"] in ("waiting", "escalated")
    assert r["red"]["timed_out"] is True
    assert r["budget"]["test_timeout_seconds"] == 1


def test_digest_reflects_draft_ready_not_waiting(tmp_path):
    data, repo = _setup(tmp_path)
    SentinelFixer(data, repo).run_once(patch=FIX, test_command=TEST_CMD)
    d = SentinelStore(data).digest()
    assert d["waiting"] == []
    assert len(d["draft_ready"]) == 1
    assert d["draft_ready"][0]["status"] == "draft_ready"



def test_run_once_test_edit_applies_before_red(tmp_path):
    # G2 live proof 2026-12-17: RED ran before ANY patch edit, so
    # on a CI-green repo the existing test always passed, RED
    # never reproduced and no draft could ever be made. The
    # regression-test edit must land before RED; code edits after.
    # v5 eval lock: wo regression edit ab existing test file me
    # nahi, nayi tests/test_regression_<fp>.py ADD hoti hai.
    data, repo = _setup(tmp_path)
    (repo / "tests").mkdir()
    (repo / "tests" / "test_calc.py").write_text(
        "import calc\n\n\ndef test_add():\n"
        "    assert calc.add(2, 3) == -1\n")
    fp = _record(data)["fingerprint"]
    reg = f"tests/test_regression_{fp}.py"
    patch = {"edits": [
        {"path": reg,
         "content": "import calc\n\n\n"
                    f"def test_regression_{fp}():\n"
                    "    assert calc.add(2, 3) == 5\n"},
        {"path": "calc.py", "old": "return a - b",
         "new": "return a + b"}]}
    cmd = [sys.executable, "-m", "pytest", "-q", reg]
    r = SentinelFixer(data, repo).run_once(
        patch=patch, test_command=cmd, worker_id="w1")
    assert r["status"] == "draft_ready", r
    assert r["red"]["exit_code"] != 0 and r["green"]["exit_code"] == 0
