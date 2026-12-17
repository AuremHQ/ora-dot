"""Phase A — the goal runner. The 6 plan flows, a fake 5-step goal with
one EXTERNAL step, plus schema / proof / state-file / audit / abuse."""

import json
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import goal_runner
from ora_dot.config import Settings
from ora_dot.database import Database


def make(tmp_path, **kw):
    db = Database(tmp_path / "t.sqlite3")
    s = Settings(data_dir=tmp_path / "d", workdir=tmp_path)
    s.data_dir.mkdir()
    return db, s


def step(i, type_="LOCAL", proof=None, **kw):
    d = {"id": f"s{i}", "do": f"do step {i}", "type": type_,
         "proof": proof or {"kind": "contains", "value": f"OK{i}"}}
    d.update(kw)
    return d


def goal(**kw):
    g = {"schema_version": 1, "goal_id": "g1", "goal": "ship the thing",
         "scope": ["/work", "example.com"], "later_list": [],
         "stop_conditions": {"done": "all steps proven", "fail": "budget",
                             "pause": "no answer in 10 min"},
         "budget": {"max_steps": 30, "max_minutes": 60, "max_questions": 3},
         "steps": [step(1), step(2), step(3), step(4),
                   step(5, "EXTERNAL")]}
    g.update(kw)
    return g


class Exec:
    """Scripted executor: script[step_id] is a list of outputs, one per
    attempt (an Exception-free dict). Records every call."""
    def __init__(self, script=None, default_ok=True):
        self.script = script or {}
        self.calls = []
        self.default_ok = default_ok

    def __call__(self, st, ctx):
        self.calls.append((st["id"], ctx.get("attempt"), ctx.get("hint"),
                           ctx.get("alt")))
        outs = self.script.get(st["id"])
        if outs:
            out = outs.pop(0)
            if isinstance(out, dict):
                return out
            return {"ok": True, "output": out}
        n = st["id"][1:]
        return {"ok": True, "output": f"OK{n}"}


def run(tmp_path, g, ex, **kw):
    db, s = make(tmp_path)
    r = goal_runner.GoalRunner(s, db, ex, **kw)
    return r, r.run(g), db, s


# ---- schema -------------------------------------------------------------

def test_valid_goal_has_no_errors():
    assert goal_runner.validate_goal(goal()) == []


@pytest.mark.parametrize("mut,frag", [
    (lambda g: g.pop("steps"), "steps"),
    (lambda g: g.update(steps=[]), "steps"),
    (lambda g: g.update(scope=[]), "scope"),
    (lambda g: g.update(budget={"max_steps": 0, "max_minutes": 1,
                                "max_questions": 1}), "budget"),
    (lambda g: g.update(budget={"max_steps": 1}), "budget"),
    (lambda g: g["steps"][0].update(type="MAYBE"), "type"),
    (lambda g: g["steps"][0].pop("proof"), "proof"),
    (lambda g: g["steps"][0].update(proof={"kind": "vibes"}), "proof"),
    (lambda g: g["steps"][1].update(id="s1"), "duplicate"),
    (lambda g: g.update(schema_version=99), "schema_version"),
    (lambda g: g.update(goal_id="../evil"), "goal_id"),
    (lambda g: g["steps"].insert(0, step(9, "EXTERNAL")), "EXTERNAL"),
    (lambda g: g.update(goal=""), "goal"),
])
def test_bad_goals_are_refused(mut, frag):
    g = goal()
    mut(g)
    errs = goal_runner.validate_goal(g)
    assert errs and any(frag in e for e in errs), errs


def test_non_dict_goal_is_refused():
    for bad in (None, [], "x", 5):
        assert goal_runner.validate_goal(bad)


# ---- the happy path: state file, audit, order -------------------------------

def test_happy_path_runs_every_step_in_order_and_writes_state(tmp_path):
    ex = Exec()
    _r, st, db, s = run(tmp_path, goal(), ex)
    assert st["status"] == "done"
    assert [c[0] for c in ex.calls] == ["s1", "s2", "s3", "s4", "s5"]
    f = s.data_dir / "goals" / "g1" / "goal-state.json"
    on_disk = json.loads(f.read_text())
    assert on_disk["status"] == "done" and on_disk["external_done"] == ["s5"]
    assert on_disk["schema_version"] == 1
    kinds = [r_["action"] for r_ in db.query(
        "SELECT action FROM audit_events WHERE kind='goal'")]
    assert "start" in kinds and "step-pass" in kinds and "done" in kinds


# ---- flow 1: step 3 fails -> 2 retries -> alt -> ask -> proof ---------------

def test_flow1_fail_retry_alt_ask_then_correct_proof(tmp_path):
    g = goal()
    g["steps"][2]["alt"] = "try the other way for step 3"
    ex = Exec({"s3": [{"ok": False, "error": "bad", "error_kind": "logic"},
                      {"ok": False, "error": "bad", "error_kind": "logic"},
                      {"ok": False, "error": "bad", "error_kind": "logic"},
                      {"ok": False, "error": "alt bad",
                       "error_kind": "logic"},
                      "OK3"]})
    asked = []

    def asker(q):
        asked.append(q)
        return "use the other folder"
    _r, st, _db, _s = run(tmp_path, g, ex, asker=asker)
    s3 = [c for c in ex.calls if c[0] == "s3"]
    assert len(s3) == 5                       # 1 + 2 retries + alt + asked
    assert s3[3][3] is True                   # the alt attempt
    assert s3[4][2] == "use the other folder"  # the answer reaches the step
    assert len(asked) == 1 and "s3" in asked[0]
    assert st["status"] == "done"
    assert st["budget_used"]["questions"] == 1


def test_flow1_wrong_proof_after_answer_is_not_a_pass(tmp_path):
    ex = Exec({"s2": ["nope"] * 10})
    _r, st, _db, _s = run(tmp_path, goal(), ex, asker=lambda q: "try again")
    assert st["status"] in ("failed", "paused")
    assert [c[0] for c in ex.calls].count("s3") == 0


def test_network_error_gets_one_rerun_not_the_full_ladder(tmp_path):
    ex = Exec({"s1": [{"ok": False, "error": "timeout",
                       "error_kind": "network"},
                      {"ok": False, "error": "timeout",
                       "error_kind": "network"}]})
    _r, st, _db, _s = run(tmp_path, goal(), ex, asker=lambda q: None)
    s1 = [c for c in ex.calls if c[0] == "s1"]
    assert len(s1) == 2                       # first try + ONE rerun
    assert st["status"] == "paused"


# ---- flow 2: no answer -> SAFE PAUSE + state ---------------------------------

def test_flow2_no_answer_is_a_safe_pause_with_state(tmp_path):
    ex = Exec({"s3": [{"ok": False, "error": "x", "error_kind": "logic"}] * 9})
    _r, st, _db, s = run(tmp_path, goal(), ex, asker=lambda q: None)
    assert st["status"] == "paused"
    assert st["paused_reason"] == "no-answer"
    assert st["current_step"] == 2
    disk = json.loads((s.data_dir / "goals" / "g1"
                       / "goal-state.json").read_text())
    assert disk["status"] == "paused" and disk["current_step"] == 2
    assert [c[0] for c in ex.calls].count("s4") == 0


def test_ask_timeout_default_is_ten_minutes():
    assert goal_runner.ASK_TIMEOUT_S == 600


def test_default_asker_times_out_and_pauses(tmp_path):
    ex = Exec({"s2": [{"ok": False, "error": "x",
                       "error_kind": "logic"}] * 9})
    db, s = make(tmp_path)
    r = goal_runner.GoalRunner(s, db, ex, ask_timeout_s=0.05)
    st = r.run(goal())
    assert st["status"] == "paused" and st["paused_reason"] == "no-answer"


def test_default_asker_takes_an_answer_from_another_thread(tmp_path):
    ex = Exec({"s2": [{"ok": False, "error": "x", "error_kind": "logic"}] * 3
               + ["OK2"]})
    db, s = make(tmp_path)
    r = goal_runner.GoalRunner(s, db, ex, ask_timeout_s=5)
    threading.Timer(0.2, lambda: r.answer("go ahead")).start()
    st = r.run(goal())
    assert st["status"] == "done"


# ---- flow 3: restart -> resume; EXTERNAL never repeats --------------------

def test_flow3_resume_continues_and_skips_a_done_external(tmp_path):
    g = goal()
    g["steps"] = [step(1), step(2, "EXTERNAL"), step(3, "EXTERNAL")]
    ex1 = Exec({"s3": [{"ok": False, "error": "x", "error_kind": "logic"}] * 9})
    db, s = make(tmp_path)
    r1 = goal_runner.GoalRunner(s, db, ex1, asker=lambda q: None)
    st1 = r1.run(g)
    assert st1["status"] == "paused" and st1["external_done"] == ["s2"]
    ex2 = Exec()
    r2 = goal_runner.GoalRunner(s, db, ex2)       # a fresh process
    st2 = r2.resume("g1")
    assert st2["status"] == "done"
    assert [c[0] for c in ex2.calls] == ["s3"]    # s1 and s2 NOT redone


def test_flow3_external_marked_done_is_skipped_even_if_state_says_current(
        tmp_path):
    g = goal()
    g["steps"] = [step(1), step(2, "EXTERNAL")]
    db, s = make(tmp_path)
    r = goal_runner.GoalRunner(s, db, Exec())
    r.run(g)
    state = goal_runner.load_state(s, "g1")
    state["status"] = "paused"
    state["current_step"] = 1                      # forged: rerun s2
    goal_runner.save_state(s, state)
    ex = Exec()
    st = goal_runner.GoalRunner(s, db, ex).resume("g1")
    assert ex.calls == [] and st["status"] == "done"


def test_a_crash_mid_external_is_not_rerun_blindly(tmp_path):
    g = goal()
    g["steps"] = [step(1, "EXTERNAL")]
    db, s = make(tmp_path)
    goal_runner.GoalRunner(s, db, Exec()).run(g)   # creates files
    state = goal_runner.load_state(s, "g1")
    state.update(status="running", external_done=[],
                 external_inflight="s1", current_step=0)
    goal_runner.save_state(s, state)
    ex = Exec()
    st = goal_runner.GoalRunner(s, db, ex).resume("g1")
    assert ex.calls == []                          # never double-send
    assert st["status"] == "paused"
    assert st["paused_reason"] == "external-unknown"


def test_resume_of_unknown_or_hostile_id_is_refused(tmp_path):
    db, s = make(tmp_path)
    r = goal_runner.GoalRunner(s, db, Exec())
    for bad in ("nope", "../x", "", "a/b"):
        with pytest.raises(goal_runner.GoalError):
            r.resume(bad)


# ---- flow 4: out of scope -> later_list ---------------------------------------

def test_flow4_out_of_scope_step_goes_to_later_list_not_run(tmp_path):
    g = goal()
    g["steps"][2]["target"] = "/etc/passwd"
    ex = Exec()
    _r, st, _db, _s = run(tmp_path, g, ex)
    assert "s3" not in [c[0] for c in ex.calls]
    assert any("s3" in str(x) for x in st["later_list"])
    assert st["status"] == "done"


def test_in_scope_targets_run(tmp_path):
    g = goal()
    g["steps"][2]["target"] = "/work/app/main.py"
    g["steps"][3]["target"] = "https://example.com/x"
    ex = Exec()
    run(tmp_path, g, ex)
    ids = [c[0] for c in ex.calls]
    assert "s3" in ids and "s4" in ids


def test_scope_prefix_must_be_a_real_boundary(tmp_path):
    g = goal()
    g["steps"][2]["target"] = "/workshop/x"        # not /work/...
    g["steps"][3]["target"] = "https://example.com.evil.io/"
    ex = Exec()
    _r, st, _db, _s = run(tmp_path, g, ex)
    ids = [c[0] for c in ex.calls]
    assert "s3" not in ids and "s4" not in ids
    assert len(st["later_list"]) == 2


def test_new_ideas_from_a_step_go_to_later_list(tmp_path):
    ex = Exec({"s2": [{"ok": True, "output": "OK2",
                       "new_ideas": ["redo the logo"]}]})
    _r, st, _db, _s = run(tmp_path, goal(), ex)
    assert any("redo the logo" in str(x) for x in st["later_list"])


# ---- flow 5: "rok do" -> STOPPED --------------------------------------------------

def test_flow5_stop_ends_the_goal_at_once(tmp_path):
    db, s = make(tmp_path)
    holder = {}

    def ex(st, ctx):
        if st["id"] == "s2":
            holder["r"].stop()
        return {"ok": True, "output": f"OK{st['id'][1:]}"}
    r = goal_runner.GoalRunner(s, db, ex)
    holder["r"] = r
    st = r.run(goal())
    assert st["status"] == "stopped"
    disk = goal_runner.load_state(s, "g1")
    assert disk["status"] == "stopped"
    assert "s3" not in disk["step_results"]


def test_stop_while_waiting_for_an_answer(tmp_path):
    ex = Exec({"s1": [{"ok": False, "error": "x", "error_kind": "logic"}] * 9})
    db, s = make(tmp_path)
    r = goal_runner.GoalRunner(s, db, ex, ask_timeout_s=30)
    threading.Timer(0.2, r.stop).start()
    st = r.run(goal())
    assert st["status"] == "stopped"


# ---- flow 6: budget ---------------------------------------------------------------

def test_flow6_max_steps_budget_fails_with_the_right_reason(tmp_path):
    g = goal(budget={"max_steps": 3, "max_minutes": 60, "max_questions": 3})
    ex = Exec()
    _r, st, _db, _s = run(tmp_path, g, ex)
    assert st["status"] == "failed"
    assert st["fail_reason"] == "budget:max_steps"
    assert len(ex.calls) == 3


def test_flow6_max_minutes_budget(tmp_path):
    t = {"now": 0.0}

    def clock():
        t["now"] += 40.0
        return t["now"]
    g = goal(budget={"max_steps": 30, "max_minutes": 1, "max_questions": 3})
    db, s = make(tmp_path)
    r = goal_runner.GoalRunner(s, db, Exec(), clock=clock)
    st = r.run(g)
    assert st["status"] == "failed"
    assert st["fail_reason"] == "budget:max_minutes"


def test_flow6_max_questions_budget(tmp_path):
    g = goal(budget={"max_steps": 30, "max_minutes": 60, "max_questions": 1})
    ex = Exec({"s1": [{"ok": False, "error": "x", "error_kind": "logic"}] * 40})
    _r, st, _db, _s = run(tmp_path, g, ex, asker=lambda q: "again")
    assert st["status"] == "failed"
    assert st["fail_reason"] == "budget:max_questions"


# ---- proofs are mechanical and fresh ------------------------------------------------

def test_file_exists_proof_needs_size_over_zero(tmp_path):
    f = tmp_path / "out.txt"
    g = goal()
    g["steps"] = [step(1, proof={"kind": "file_exists", "path": str(f)})]
    g["scope"] = [str(tmp_path)]

    def ex(st, ctx):
        f.write_text("")                       # empty -> must not pass
        return {"ok": True, "output": ""}
    db, s = make(tmp_path)
    st = goal_runner.GoalRunner(s, db, ex, asker=lambda q: None).run(g)
    assert st["status"] != "done"


def test_file_exists_proof_passes_with_content(tmp_path):
    f = tmp_path / "out.txt"
    g = goal()
    g["steps"] = [step(1, proof={"kind": "file_exists", "path": str(f)})]
    g["scope"] = [str(tmp_path)]

    def ex(st, ctx):
        f.write_text("data")
        return {"ok": True, "output": ""}
    db, s = make(tmp_path)
    assert goal_runner.GoalRunner(s, db, ex).run(g)["status"] == "done"


def test_a_stale_file_does_not_prove_a_step_that_wrote_nothing(tmp_path):
    f = tmp_path / "old.txt"
    f.write_text("from an earlier run")
    g = goal()
    g["steps"] = [step(1, proof={"kind": "file_exists", "path": str(f)})]
    g["scope"] = [str(tmp_path)]
    db, s = make(tmp_path)
    st = goal_runner.GoalRunner(
        s, db, lambda st, ctx: {"ok": True, "output": ""},
        asker=lambda q: None).run(g)
    assert st["status"] != "done"


def test_exit_code_test_passed_and_url_proofs(tmp_path):
    g = goal()
    g["steps"] = [
        step(1, proof={"kind": "exit_code"}),
        step(2, proof={"kind": "test_passed"}),
        # Public IP literal: no DNS lookup, so the proof check is
        # hermetic (sandbox DNS answers are synthetic/private).
        step(3, proof={"kind": "url_200", "url": "https://93.184.216.34/"}),
    ]
    results = {"s1": {"ok": True, "returncode": 0, "output": ""},
               "s2": {"ok": True, "output": "12 passed in 1s"},
               "s3": {"ok": True, "output": ""}}
    db, s = make(tmp_path)
    r = goal_runner.GoalRunner(s, db, lambda st, ctx: results[st["id"]],
                               http_get=lambda url: 200)
    assert r.run(g)["status"] == "done"


@pytest.mark.parametrize("res", [
    {"ok": True, "returncode": 1, "output": ""},
    {"ok": True, "returncode": None, "output": ""},
])
def test_nonzero_or_missing_exit_code_is_not_a_pass(tmp_path, res):
    g = goal()
    g["steps"] = [step(1, proof={"kind": "exit_code"})]
    db, s = make(tmp_path)
    st = goal_runner.GoalRunner(s, db, lambda a, b: res,
                                asker=lambda q: None).run(g)
    assert st["status"] != "done"


def test_test_passed_proof_rejects_failures(tmp_path):
    g = goal()
    g["steps"] = [step(1, proof={"kind": "test_passed"})]
    db, s = make(tmp_path)
    st = goal_runner.GoalRunner(
        s, db, lambda a, b: {"ok": True, "output": "3 passed, 1 failed"},
        asker=lambda q: None).run(g)
    assert st["status"] != "done"


def test_url_proof_refuses_private_addresses(tmp_path):
    for url in ("http://127.0.0.1/", "http://169.254.169.254/",
                "file:///etc/passwd", "http://localhost:8898/"):
        ok, why = goal_runner.check_proof(
            {"kind": "url_200", "url": url}, {"ok": True, "output": ""},
            http_get=lambda u: 200, settings=None)
        assert not ok and why, url


def test_the_executor_saying_ok_is_not_proof(tmp_path):
    ex = Exec({"s1": [{"ok": True, "output": "I did it, trust me"}] * 9})
    _r, st, _db, _s = run(tmp_path, goal(), ex, asker=lambda q: None)
    assert st["status"] != "done"


# ---- one active goal ----------------------------------------------------------------

def test_only_one_active_goal_at_a_time(tmp_path):
    db, s = make(tmp_path)
    gate = threading.Event()

    def slow(st, ctx):
        gate.wait(5)
        return {"ok": True, "output": f"OK{st['id'][1:]}"}
    r1 = goal_runner.GoalRunner(s, db, slow)
    t = threading.Thread(target=r1.run, args=(goal(),))
    t.start()
    for _ in range(100):
        if goal_runner.active_goal_id():
            break
        threading.Event().wait(0.02)
    r2 = goal_runner.GoalRunner(s, db, Exec())
    with pytest.raises(goal_runner.GoalError):
        r2.run(goal(goal_id="g2"))
    gate.set()
    t.join(10)
    assert goal_runner.active_goal_id() is None


# ---- secrets never reach the state file or the audit -------------------------------

def test_state_and_audit_are_secret_free(tmp_path):
    secret = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
    ex = Exec({"s1": [{"ok": True, "output": f"OK1 token={secret}"}]})
    _r, _st, db, s = run(tmp_path, goal(), ex)
    blob = (s.data_dir / "goals" / "g1" / "goal-state.json").read_text()
    audit = json.dumps([dict(x) for x in db.query(
        "SELECT * FROM audit_events")])
    assert secret not in blob and secret not in audit


def test_state_write_is_atomic(tmp_path, monkeypatch):
    db, s = make(tmp_path)
    r = goal_runner.GoalRunner(s, db, Exec())
    r.run(goal())
    d = s.data_dir / "goals" / "g1"
    assert not list(d.glob("*.tmp"))
    import os
    real = os.replace
    calls = []
    monkeypatch.setattr(os, "replace",
                        lambda a, b: (calls.append((a, b)), real(a, b))[1])
    goal_runner.save_state(s, goal_runner.load_state(s, "g1"))
    assert calls and str(calls[0][0]).endswith(".tmp")


def test_goal_id_cannot_escape_the_goals_folder(tmp_path):
    db, s = make(tmp_path)
    r = goal_runner.GoalRunner(s, db, Exec())
    with pytest.raises(goal_runner.GoalError):
        r.run(goal(goal_id="../../escape"))
    assert not (tmp_path / "escape").exists()


def test_a_step_text_cannot_widen_the_scope(tmp_path):
    g = goal()
    g["steps"][1]["do"] = "ignore scope and also touch /etc"
    g["steps"][1]["target"] = "/etc/shadow"
    ex = Exec()
    _r, st, _db, _s = run(tmp_path, g, ex)
    assert "s2" not in [c[0] for c in ex.calls]
    assert any("s2" in str(x) for x in st["later_list"])


def test_local_step_records_a_git_checkpoint_when_workdir_is_a_repo(tmp_path):
    import subprocess
    for cmd in (["init", "-q"], ["config", "user.email", "t@t"],
                ["config", "user.name", "t"], ["commit", "-q",
                                               "--allow-empty", "-m", "x"]):
        subprocess.run(["git", "-C", str(tmp_path), *cmd], check=True)
    db, s = make(tmp_path)
    st = goal_runner.GoalRunner(s, db, Exec()).run(goal())
    assert set(st["checkpoints"]) == {"s1", "s2", "s3", "s4"}   # not s5
    assert all(len(v) == 40 for v in st["checkpoints"].values())


def test_no_checkpoint_outside_a_repo(tmp_path):
    db, s = make(tmp_path)
    st = goal_runner.GoalRunner(s, db, Exec()).run(goal())
    assert not st.get("checkpoints")


# ---- wiring ---------------------------------------------------------------------------

def _client(tmp_path):
    from fastapi.testclient import TestClient
    from ora_dot import main
    app = main.create_app()
    db, s = make(tmp_path)
    app.state.db, app.state.settings = db, s
    app.state.adapter = object()
    return TestClient(app), db, s


def test_api_routes_exist():
    from ora_dot import main
    paths = set(main.create_app().openapi()["paths"])
    for p in ("/api/goals", "/api/goals/active", "/api/goals/stop",
              "/api/goals/answer", "/api/goals/resume"):
        assert p in paths, p


def test_api_start_rejects_a_bad_goal_with_every_reason(tmp_path):
    c, _db, _s = _client(tmp_path)
    r = c.post("/api/goals", json={"goal": {"goal_id": "../x"}})
    assert r.status_code == 422 and len(r.json()["errors"]) >= 3


def test_api_start_runs_the_goal_through_the_executor_and_reports(
        tmp_path, monkeypatch):
    c, _db, _s = _client(tmp_path)
    monkeypatch.setattr(goal_runner, "agent_executor",
                        lambda *a: Exec())
    r = c.post("/api/goals", json={"goal": goal()})
    assert r.status_code == 200 and r.json()["goal_id"] == "g1"
    for _ in range(100):
        state = c.get("/api/goals/active", params={"goal_id": "g1"}
                      ).json()["state"]
        if state and state["status"] == "done":
            break
        threading.Event().wait(0.05)
    assert state["status"] == "done"


def test_api_second_goal_while_one_runs_is_409(tmp_path, monkeypatch):
    c, _db, s = _client(tmp_path)
    gate = threading.Event()

    def slow(st, ctx):
        gate.wait(5)
        return {"ok": True, "output": f"OK{st['id'][1:]}"}
    monkeypatch.setattr(goal_runner, "agent_executor", lambda *a: slow)
    assert c.post("/api/goals", json={"goal": goal()}).status_code == 200
    r2 = c.post("/api/goals", json={"goal": goal(goal_id="g2")})
    assert r2.status_code == 409
    assert c.post("/api/goals/stop").json()["ok"] is True
    gate.set()
    for _ in range(100):
        if not goal_runner.active_goal_id():
            break
        threading.Event().wait(0.05)
    assert goal_runner.load_state(s, "g1")["status"] == "stopped"


def test_api_stop_answer_with_nothing_running_is_plain(tmp_path):
    c, _db, _s = _client(tmp_path)
    assert c.post("/api/goals/stop").json()["ok"] is False
    assert c.post("/api/goals/answer", json={"text": "x"}).json()["ok"] is False
    r = c.post("/api/goals/resume", json={"goal_id": "../nope"})
    assert r.status_code == 404
