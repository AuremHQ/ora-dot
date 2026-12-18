"""AUTONOMY PACK A2 fixtures 8-11: strike, budget-partial, kill/resume,
yield. Plus max_calls budget and the 4 pause classes."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from ora_dot import goal_runner
from ora_dot.config import Settings
from ora_dot.database import Database


def make(tmp_path):
    db = Database(tmp_path / "t.sqlite3")
    s = Settings(data_dir=tmp_path / "d", workdir=tmp_path)
    s.data_dir.mkdir()
    return db, s


def step(i, **kw):
    d = {"id": f"s{i}", "do": f"do step {i}", "type": "LOCAL",
         "proof": {"kind": "contains", "value": f"OK{i}"}}
    d.update(kw)
    return d


def goal(**kw):
    g = {"schema_version": 1, "goal_id": "g1", "goal": "ship it",
         "scope": ["/work"], "later_list": [],
         "stop_conditions": {"done": "proven", "fail": "budget",
                             "pause": "gate/strike"},
         "budget": {"max_steps": 30, "max_minutes": 60, "max_calls": 30},
         "steps": [step(1), step(2), step(3)]}
    g.update(kw)
    return g


class Exec:
    def __init__(self, script=None, hook=None):
        self.script, self.calls, self.hook = script or {}, [], hook

    def __call__(self, st, ctx):
        self.calls.append(st["id"])
        if self.hook:
            self.hook(st, ctx)
        outs = self.script.get(st["id"])
        if outs:
            out = outs.pop(0)
            return out if isinstance(out, dict) else {"ok": True,
                                                      "output": out}
        return {"ok": True, "output": f"OK{st['id'][1:]}"}


FAIL = {"ok": False, "error": "boom", "error_kind": "logic"}


def test_fixture8_strike_pauses_with_exact_question_no_third_silent(tmp_path):
    ex = Exec({"s2": [dict(FAIL)] * 9})
    asked = []
    db, s = make(tmp_path)
    r = goal_runner.GoalRunner(s, db, ex,
                               asker=lambda q: asked.append(q) or None)
    st = r.run(goal())
    assert st["status"] == "paused"
    assert st["pause_class"] == "strikes"
    assert ex.calls.count("s2") <= 3          # ladder, then ASK — no loop
    assert len(asked) == 1
    assert "s2" in asked[0] and "boom" in asked[0]
    assert st["partial_report"]["done_steps"] == ["s1"]


def test_fixture9_budget_cross_clean_stop_partial_not_done(tmp_path):
    g = goal(budget={"max_steps": 30, "max_minutes": 60, "max_calls": 1})
    db, s = make(tmp_path)
    st = goal_runner.GoalRunner(s, db, Exec()).run(g)
    assert st["status"] != "done"
    assert st["pause_class"] == "budget"
    assert st["fail_reason"] == "budget:max_calls"
    pr = st["partial_report"]
    assert pr["done_steps"] == ["s1"] and "s2" in pr["remaining_steps"]


def test_fixture10_kill_switch_halts_saves_resume_idempotent(tmp_path):
    db, s = make(tmp_path)
    holder = {}

    def hook(st, ctx):
        if st["id"] == "s1":
            holder["r"].user_message("rok do")
    ex = Exec(hook=hook)
    r = goal_runner.GoalRunner(s, db, ex)
    holder["r"] = r
    st = r.run(goal())
    assert st["status"] == "paused"
    assert st["paused_reason"] == "kill-switch"
    disk = goal_runner.load_state(s, "g1")
    assert disk["status"] == "paused"
    # "aage chalao" twice = resume once, second is a no-op on done
    assert goal_runner.is_resume_phrase("aage chalao")
    assert goal_runner.is_resume_phrase("continue")
    assert goal_runner.is_kill_phrase("rok do")
    assert goal_runner.is_kill_phrase("stop")
    ex2 = Exec()
    st2 = goal_runner.GoalRunner(s, db, ex2).resume("g1")
    assert st2["status"] == "done"
    st3 = goal_runner.GoalRunner(s, db, Exec()).resume("g1")
    assert st3["status"] == "done"            # idempotent, no rerun


def test_fixture11_yield_answers_user_first_then_resumes(tmp_path):
    db, s = make(tmp_path)
    holder, order = {}, []

    def hook(st, ctx):
        if st["id"] == "s1":
            holder["r"].user_message(
                "ek sawal hai",
                answer_fn=lambda m: order.append(("answer", m)) or "jawab")
            order.append(("after-yield", st["id"]))
    ex = Exec(hook=hook)
    r = goal_runner.GoalRunner(s, db, ex)
    holder["r"] = r
    st = r.run(goal())
    assert st["status"] == "done"
    assert order[0] == ("answer", "ek sawal hai")
    assert st["yielded_messages"] == ["ek sawal hai"]


def test_pause_classes_hard_gate_and_decision(tmp_path):
    db, s = make(tmp_path)
    ex = Exec({"s1": [{"ok": True, "needs_approval": True}]})
    st = goal_runner.GoalRunner(s, db, ex).run(goal())
    assert st["pause_class"] == "hard-gate"
    db2, s2 = make(tmp_path / "b")
    ex2 = Exec({"s1": [{"ok": False, "needs_decision": "kaunsa folder?"}]})
    st2 = goal_runner.GoalRunner(s2, db2, ex2).run(goal())
    assert st2["status"] == "paused" and st2["pause_class"] == "decision"
    assert "kaunsa folder?" in st2["question"]


def test_max_calls_budget_schema_and_out_of_scope_later(tmp_path):
    assert goal_runner.validate_goal(goal()) == []
    g = goal()
    g["steps"][1]["target"] = "/elsewhere/x"
    db, s = make(tmp_path)
    st = goal_runner.GoalRunner(s, db, Exec()).run(g)
    assert st["status"] == "done"
    assert any("s2" in str(x) for x in st["later_list"])
