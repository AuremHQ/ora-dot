"""Mission Phase 5+6 acceptance tests (Teji ke numbers).

Phase 5 repair ladder:
- broken test par repair attempt (mock switch ON)
- same signature 3 baar -> ladder aage, loop/repeat nahi
- switch default OFF sach (purana faisla, khud ON nahi)
- kill-switch + per-step circuit breaker, hard gate har mode me

Phase 6 project memory:
- session A 2 task, session B (naya instance/chat) resume sahi
- PROJECT.md stale commands refresh, decisions nahi udte
- .dot/log/*.jsonl episodic + state.json live, unknown keys safe
"""

import json

from ora_dot.project_memory import ProjectMemory, discover_commands
from ora_dot.repair_ladder import (LADDER, RepairLadder,
                                   failure_signature,
                                   sentinel_autofix_enabled)


# ---------------- Phase 5 ----------------

def test_switch_default_off_sach(monkeypatch):
    monkeypatch.delenv("ORA_DOT_SENTINEL_AUTOFIX", raising=False)
    assert sentinel_autofix_enabled() is False
    assert sentinel_autofix_enabled(settings=object()) is False
    calls = []
    ladder = RepairLadder()  # default: env sach = OFF
    r = ladder.attempt("t1", "AssertionError", "test fail",
                       actions={"retry": lambda: calls.append(1) or True})
    assert r["status"] == "switch_off"
    assert r["repaired"] is False
    assert calls == []  # repair attempt hua hi nahi
    assert "OFF" in r["report"] and r["question"]


def test_broken_test_par_repair_attempt_mock_switch_on():
    calls = []

    def retry():
        calls.append("retry")
        return True  # test dobara chala, pass

    ladder = RepairLadder(switch=True)  # mock ON, asal default OFF hi
    r = ladder.attempt("run-tests", "AssertionError",
                       "test_login fail: assert 200 == 401",
                       actions={"retry": retry})
    assert calls == ["retry"]
    assert r["status"] == "repaired" and r["repaired"] is True
    assert r["rung"] == "retry"


def test_same_signature_3_baar_ladder_aage_loop_nahi():
    tried = []

    def fail(name):
        def _run():
            tried.append(name)
            return False
        return _run

    actions = {name: fail(name) for name in LADDER}
    ladder = RepairLadder(switch=True)
    reports = [ladder.attempt("t1", "ValueError", "bad  value\nx",
                              actions=actions) for _ in range(3)]
    # whitespace alag, signature wahi; rungs order me, koi repeat nahi
    assert len({r["signature"] for r in reports}) == 1
    assert tried == ["retry", "different_approach", "replan_subtask"]
    assert len(set(tried)) == 3
    assert all(r["repaired"] is False for r in reports)


def test_ladder_khatam_blocked_exact_question_circuit_breaker():
    actions = {name: (lambda: False) for name in LADDER}
    ladder = RepairLadder(switch=True)
    reports = [ladder.attempt("t9", "OSError", "disk full",
                              actions=actions) for _ in range(5)]
    assert [r["rung"] for r in reports] == list(LADDER)
    assert reports[-1]["status"] == "blocked"
    assert "t9" in reports[-1]["question"]
    assert "disk full" in reports[-1]["question"]
    # breaker open: 6th baar koi rung nahi chalta
    r6 = ladder.attempt("t9", "OSError", "disk full", actions=actions)
    assert r6["status"] == "circuit_open" and r6["rung"] is None
    # doosra step band nahi hota (per-step breaker)
    r_other = ladder.attempt("t10", "OSError", "disk full",
                             actions={"retry": lambda: True})
    assert r_other["status"] == "repaired"


def test_kill_switch_aur_hard_gate_switch_on_par_bhi():
    calls = []
    act = {"retry": lambda: calls.append(1) or True}
    killed = RepairLadder(switch=True, kill_switch=True)
    r = killed.attempt("t1", "ValueError", "x", actions=act)
    assert r["status"] == "kill_switch" and calls == []
    ladder = RepairLadder(switch=True)
    for kind in ("delete", "save-note", "save-document", "remember",
                 "credential", "public", "payment"):
        r = ladder.attempt("t1", "ValueError", "x", actions=act,
                           gate_kind=kind)
        assert r["status"] == "hard_gate", kind
    assert calls == []  # hard gate par auto-repair kabhi nahi


def test_signature_step_aur_message_se_badalta_hai():
    a = failure_signature("t1", "ValueError", "bad value")
    assert a == failure_signature("t1", "ValueError", "bad   value")
    assert a != failure_signature("t2", "ValueError", "bad value")
    assert a != failure_signature("t1", "ValueError", "other value")


# ---------------- Phase 6 ----------------

def _project(tmp_path):
    (tmp_path / "backend").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "package.json").write_text(json.dumps(
        {"scripts": {"build": "vite build", "test": "vitest",
                     "lint": "eslint ."}}), encoding="utf-8")
    return tmp_path


def test_session_a_2_task_session_b_resume_sahi(tmp_path):
    root = _project(tmp_path)
    a = ProjectMemory(root)
    a.record_verified_step("t1", "login fix",
                           evidence="pytest tests/test_login.py exit 0")
    a.record_verified_step("t2", "signup fix",
                           evidence="pytest tests/test_signup.py exit 0")
    state = a.load_state()
    state["tasks"].append({"id": "t3", "desc": "profile page",
                           "status": "pending", "evidence": []})
    state["goal_id"] = "phase01-key"  # Phase 0/1 schema key, safe rahe
    a.save_state(state)
    a.set_pending_proposal("t3 ke baad deploy proposal Teji ko dikhao")

    b = ProjectMemory(root)  # naya chat/session, sirf files se
    boot = b.boot_resume()
    assert boot["done"] == ["t1", "t2"]
    assert boot["resume_point"]["id"] == "t3"
    assert "deploy proposal" in boot["pending_proposal"]
    assert "t3" in boot["summary"]
    assert b.load_state()["goal_id"] == "phase01-key"
    log = b.read_log()
    assert [e["step_id"] for e in log
            if e["kind"] == "verified_step"] == ["t1", "t2"]
    assert list((root / ".dot" / "log").glob("*.jsonl"))


def test_project_md_structure_commands_decisions(tmp_path):
    root = _project(tmp_path)
    pm = ProjectMemory(root)
    pm.record_verified_step("t1", "setup", evidence="npm run build exit 0",
                            decision="Qwen4 default as-is",
                            gotcha="PC sleep ho to Dot offline")
    text = (root / ".dot" / "PROJECT.md").read_text(encoding="utf-8")
    for section in ("## Structure", "## Conventions", "## Commands",
                    "## Decisions", "## Gotchas"):
        assert section in text
    assert "- test: `npm run test`" in text
    assert "- build: `npm run build`" in text
    assert "Qwen4 default as-is" in text
    assert "PC sleep" in text
    assert discover_commands(root)["lint"] == "npm run lint"


def test_project_md_stale_commands_refresh_decisions_safe(tmp_path):
    root = _project(tmp_path)
    pm = ProjectMemory(root)
    pm.record_verified_step("t1", "setup", evidence="ok",
                            decision="colours untouched")
    assert pm.refresh_if_stale()["stale"] is False
    # project badal gaya: test script gaya, Makefile aaya -> stale
    (root / "package.json").write_text(json.dumps(
        {"scripts": {"build": "vite build"}}), encoding="utf-8")
    (root / "Makefile").write_text("test:\n\tpytest -q\nlint:\n\truff check .\n",
                                   encoding="utf-8")
    r = pm.refresh_if_stale()
    assert r["stale"] is True
    assert r["old_commands"]["test"] == "npm run test"
    assert r["commands"]["test"] == "make test"
    text = (root / ".dot" / "PROJECT.md").read_text(encoding="utf-8")
    assert "- test: `make test`" in text
    assert "npm run test" not in text
    assert "colours untouched" in text  # decision refresh me nahi uda
    assert pm.refresh_if_stale()["stale"] is False  # ab fresh hai


def test_bina_evidence_verified_daava_nahi(tmp_path):
    pm = ProjectMemory(_project(tmp_path))
    r = pm.record_verified_step("t1", "shayad ho gaya")
    assert r["status"] == "reported"
    boot = ProjectMemory(tmp_path).boot_resume()
    assert boot["done"] == []
    assert boot["resume_point"]["id"] == "t1"
