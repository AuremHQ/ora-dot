"""Mission Phase 2+3: deterministic verify registry + done-gate.

Regression core: a tool ran but verify failed -> NOT done; 4 tasks
with 1 done -> summary says 3 pending, never a bare Done.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ora_dot import claim_guard  # noqa: E402
from ora_dot.mission_done_gate import evaluate_done, summarize_checklist  # noqa: E402
from ora_dot.mission_verify import verify_acceptance, verify_one  # noqa: E402

PY = sys.executable


def _ok_action(tool="write_file"):
    return {"tool": tool, "result": {"ok": True}}


# --- Phase 3 regression: tool chala, verify fail -> done NAHI ---

def test_tool_ran_but_verify_failed_is_not_done(tmp_path):
    (tmp_path / "out.txt").write_text("")  # tool "ran", output empty
    acceptance = verify_acceptance(
        [{"id": "out", "kind": "file", "path": "out.txt",
          "claimed": True, "passed": True}],  # self-report: ignored
        cwd=tmp_path)
    assert acceptance["status"] == "failed"
    gate = evaluate_done(acceptance, goal_verify=acceptance)
    assert gate["status"] == "failed"
    assert "empty" in gate["reason"]
    summary = claim_guard.summarize_actions(
        [_ok_action()],
        checklist=[{"title": "out file", "status": "failed"}])
    assert not summary.startswith("Done")
    assert "1 pending" in summary


def test_four_tasks_one_done_says_three_pending():
    tasks = [{"title": "t1", "status": "done"},
             {"title": "t2", "status": "in_progress"},
             {"title": "t3", "status": "in_progress"},
             {"title": "t4", "status": "failed"}]
    line = summarize_checklist(tasks)
    assert "1/4" in line and "3 pending" in line
    assert "t2" in line and "t4" in line
    summary = claim_guard.summarize_actions([_ok_action()], checklist=tasks)
    assert not summary.startswith("Done")
    assert "3 pending" in summary


def test_done_only_with_evidence_and_goal_verify(tmp_path):
    (tmp_path / "a.txt").write_text("real")
    spec = [{"id": "a", "kind": "file", "path": "a.txt"}]
    acceptance = verify_acceptance(spec, cwd=tmp_path)
    assert acceptance["status"] == "passed"
    ev = acceptance["results"][0]["evidence"]
    assert ev["command"] and ev["exit_code"] == 0
    assert Path(ev["path"]).is_file()
    assert ".dot" in ev["path"] and "verify_log" in ev["path"]
    # goal-level verify not run yet -> in_progress, not done
    assert evaluate_done(acceptance)["status"] == "in_progress"
    goal = verify_acceptance(spec, cwd=tmp_path)
    assert evaluate_done(acceptance, goal)["status"] == "done"
    # evidence log deleted -> passed claim no longer counts
    Path(ev["path"]).unlink()
    assert evaluate_done(acceptance, goal)["status"] == "failed"


def test_no_acceptance_never_done(tmp_path):
    assert verify_acceptance([], cwd=tmp_path)["status"] == "failed"
    assert evaluate_done(None)["status"] == "in_progress"


# --- Phase 2 registry kinds ---

def test_file_schema_and_config(tmp_path):
    (tmp_path / "cfg.json").write_text(json.dumps({"port": 8080}))
    good = verify_one({"id": "c", "kind": "config", "path": "cfg.json",
                       "schema": {"required": ["port"],
                                  "types": {"port": "int"}}}, tmp_path)
    assert good["status"] == "passed"
    bad = verify_one({"id": "c2", "kind": "file", "path": "cfg.json",
                      "schema": {"required": ["host"]}}, tmp_path)
    assert bad["status"] == "failed" and "host" in bad["stderr"]
    (tmp_path / "broken.json").write_text("{nope")
    broken = verify_one({"id": "c3", "kind": "config",
                         "path": "broken.json"}, tmp_path)
    assert broken["status"] == "failed" and broken["stderr"]


def test_test_file_pytest_exit_code(tmp_path):
    (tmp_path / "test_ok.py").write_text("def test_x():\n    assert 1\n")
    (tmp_path / "test_bad.py").write_text(
        "def test_x():\n    assert False, 'boom-exact'\n")
    assert verify_one({"id": "t", "kind": "test_file",
                       "path": "test_ok.py"}, tmp_path)["status"] == "passed"
    bad = verify_one({"id": "t2", "kind": "test_file",
                      "path": "test_bad.py"}, tmp_path)
    assert bad["status"] == "failed" and bad["exit_code"] != 0
    log = Path(bad["evidence"]["path"]).read_text()
    assert "boom-exact" in log  # full output captured


def test_code_change_migration_ui_formatter(tmp_path):
    ok = [PY, "-c", "pass"]
    fail = [PY, "-c", "import sys; sys.stderr.write('lint-boom'); sys.exit(3)"]
    code = verify_one({"id": "cc", "kind": "code_change", "lint": ok,
                       "tests": ok}, tmp_path)
    assert code["status"] == "passed"
    code_bad = verify_one({"id": "cc2", "kind": "code_change",
                           "lint": fail, "tests": ok}, tmp_path)
    assert code_bad["status"] == "failed"
    assert code_bad["exit_code"] == 3
    assert code_bad["stderr"] == "lint-boom"  # exact stderr
    mig = verify_one({"id": "m", "kind": "migration", "forward": ok,
                      "rollback": ok}, tmp_path)
    assert mig["status"] == "passed"
    mig_no_rb = verify_one({"id": "m2", "kind": "migration",
                            "forward": ok}, tmp_path)
    assert mig_no_rb["status"] == "failed"
    ui = verify_one({"id": "u", "kind": "ui_formatter", "formatter": ok,
                     "diff": [PY, "-c", "print('diff line')"]}, tmp_path)
    assert ui["status"] == "failed" and "not clean" in ui["stderr"]
    ui_ok = verify_one({"id": "u2", "kind": "ui_formatter",
                        "formatter": ok, "diff": ok}, tmp_path)
    assert ui_ok["status"] == "passed"


def test_model_cannot_write_checker(tmp_path):
    unknown = verify_one({"id": "x", "kind": "model_made_this_up"},
                         tmp_path)
    assert unknown["status"] == "failed"
    shell = verify_one({"id": "y", "kind": "code_change",
                        "lint": "echo hi; rm -rf .", "tests": [PY, "-c", "pass"]},
                       tmp_path)
    assert shell["status"] == "failed" and "argv" in shell["stderr"]


def test_summarize_actions_done_only_when_clean():
    assert claim_guard.summarize_actions([_ok_action()]).startswith("Done")
    mixed = claim_guard.summarize_actions(
        [_ok_action(), {"tool": "run", "result": {"ok": False,
                                                  "error": "no"}}])
    assert not mixed.startswith("Done") and "Not done" in mixed
    full = claim_guard.summarize_actions(
        [_ok_action()], checklist=[{"title": "t", "status": "done"}])
    assert full.startswith("Done")
