"""Mission Phase 0+1 acceptance (2026-12-18).

Chain walk: citation-less claim blocked -> fresh session repo report
-> kill-restart resume -> malformed planner JSON -> dot status render
state.json se. Plus dependency order, evidence gate, budget strikes.
"""

import json
import subprocess
import sys

import pytest
from ora_dot import mission_hooks
from ora_dot.grounding import SessionGrounding, render_repo_report, survey_repo
from ora_dot.mission_state import (
    MissionStateError,
    PlannerParseError,
    StateStore,
    complete_task,
    consume_round,
    parse_planner_json,
    plan_with_retry,
    ready_tasks,
    render_status,
    resume,
    start_task,
)


def _repo(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        "[tool.pytest.ini_options]\n[tool.ruff]\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("# x\n", encoding="utf-8")
    (tmp_path / "main.py").write_text("x = 1\n", encoding="utf-8")
    return tmp_path


def _planned_store(tmp_path):
    store = StateStore(tmp_path)
    state, resumed = store.load_or_create("mission goal")
    assert resumed is False
    state["tasks"] = parse_planner_json(json.dumps({"tasks": [
        {"id": "t1", "desc": "pehla", "depends_on": [],
         "acceptance": "file hai"},
        {"id": "t2", "desc": "dusra", "depends_on": ["t1"],
         "acceptance": "test pass"},
    ]}))
    store.checkpoint(state, "planned", "2 tasks")
    return store, state


# --- Phase 0: citation gate -------------------------------------------------

def test_citationless_claims_blocked():
    g = SessionGrounding()
    reply = ("comparator.py save ho gaya. "
             "Sab test pass ho gaye, 42 passed. Build pass ho gaya.")
    out, blocked = g.gate_reply(reply)
    assert len(blocked) == 3
    assert {b["kind"] for b in blocked} == {"filesystem", "test", "build"}
    assert "save ho gaya" not in out
    assert "verify nahi hua" in out


def test_cited_claim_passes_and_wrong_session_blocks():
    g = SessionGrounding()
    g.cite("test", "backend/tests", "python -m pytest -q", 0,
           detail="42 passed")
    out, blocked = g.gate_reply("Tests passed, 42 passed.")
    assert blocked == [] and out == "Tests passed, 42 passed."

    other = SessionGrounding()  # naya session: purana citation nahi chalta
    _out, blocked = other.gate_reply("Tests passed, 42 passed.")
    assert len(blocked) == 1


def test_citation_path_must_match_claim_path():
    g = SessionGrounding()
    g.cite("filesystem", "sim/legacy/billing.py",
           "write_file billing.py", 0)
    _, blocked = g.gate_reply("comparator.py save ho gaya.")
    assert len(blocked) == 1
    _out, blocked = g.gate_reply("billing.py save ho gaya.")
    assert blocked == []


def test_plan_and_negation_not_blocked():
    g = SessionGrounding()
    reply = "comparator.py banana padega, abhi save nahi hua."
    out, blocked = g.gate_reply(reply)
    assert out == reply and blocked == []


# --- Phase 0: fresh session repo survey ------------------------------------

def test_fresh_session_repo_report(tmp_path):
    _repo(tmp_path)
    g = SessionGrounding()
    repo_map = survey_repo(tmp_path, g)
    assert repo_map["ok"] is True
    assert "main.py" in repo_map["root_listing"]
    assert "pyproject.toml" in repo_map["key_configs"]
    assert repo_map["commands"]["test"] == "python -m pytest"
    assert repo_map["commands"]["lint"] == "ruff check ."
    saved = json.loads(
        (tmp_path / ".dot" / "repo_map.json").read_text(encoding="utf-8"))
    assert saved["session_id"] == g.session_id
    report = render_repo_report(repo_map)
    assert "main.py" in report and "khali" not in report


def test_survey_failure_exact_stderr_never_empty_claim(tmp_path):
    missing = tmp_path / "nahi-hai"
    repo_map = survey_repo(missing, SessionGrounding(), write_map=False)
    assert repo_map["ok"] is False
    assert repo_map["root_listing"] is None
    assert "FileNotFoundError" in repo_map["error"]
    report = render_repo_report(repo_map)
    assert "FileNotFoundError" in report
    assert "khali" not in report and "empty" not in report.lower()


def test_boot_hook_once_per_session(tmp_path):
    _repo(tmp_path)
    g = SessionGrounding()
    first = mission_hooks.boot_hook(tmp_path, g)
    assert first and "main.py" in first
    assert mission_hooks.boot_hook(tmp_path, g) is None


# --- Phase 1: state store, resume, planner, status --------------------------

def test_kill_restart_resume(tmp_path):
    store, state = _planned_store(tmp_path)
    start_task(store, state, "t1")
    g = SessionGrounding()
    citation = g.cite("filesystem", "main.py", "ls main.py", 0)
    complete_task(store, state, "t1", [citation.to_dict()])
    start_task(store, state, "t2")  # aadha chala, phir "kill"
    del store, state

    store2 = StateStore(tmp_path)  # naya process jaisa
    state2 = resume(store2)
    by_id = {t["id"]: t for t in state2["tasks"]}
    assert by_id["t1"]["status"] == "done"       # done, done raha
    assert by_id["t1"]["evidence"][0]["command"] == "ls main.py"
    assert by_id["t2"]["status"] == "pending"    # running reset
    assert [t["id"] for t in ready_tasks(state2)] == ["t2"]
    assert state2["budget"]["rounds_max"] == 60
    assert not (tmp_path / ".dot" / "state.json.tmp").exists()


def test_dependency_order_and_evidence_gate(tmp_path):
    store, state = _planned_store(tmp_path)
    with pytest.raises(MissionStateError, match="pehle ye done"):
        start_task(store, state, "t2")
    start_task(store, state, "t1")
    with pytest.raises(MissionStateError, match="evidence"):
        complete_task(store, state, "t1", [])
    with pytest.raises(MissionStateError, match="citation galat"):
        complete_task(store, state, "t1",
                      [{"kind": "test", "path": "", "command": "",
                        "exit_code": "0", "session_id": "s"}])


def test_malformed_planner_json_clean_error_and_one_retry():
    with pytest.raises(PlannerParseError, match="malformed"):
        parse_planner_json("ye json nahi hai {")
    with pytest.raises(PlannerParseError, match="dependency"):
        parse_planner_json('{"tasks":[{"id":"t1","desc":"x",'
                           '"depends_on":["ghost"]}]}')
    with pytest.raises(PlannerParseError, match="cycle"):
        parse_planner_json('{"tasks":[{"id":"a","desc":"x",'
                           '"depends_on":["b"]},{"id":"b","desc":"y",'
                           '"depends_on":["a"]}]}')

    calls = []

    def flaky(prompt):
        calls.append(prompt)
        if len(calls) == 1:
            return "sorry, plan ye hai: ..."
        return '{"tasks":[{"id":"t1","desc":"kaam","depends_on":[]}]}'

    tasks = plan_with_retry(flaky, "goal")
    assert [t["id"] for t in tasks] == ["t1"] and len(calls) == 2
    assert "Sirf valid JSON" in calls[1]  # strict retry prompt

    calls.clear()

    def always_bad(prompt):
        calls.append(prompt)
        return "nope"

    with pytest.raises(PlannerParseError):
        plan_with_retry(always_bad, "goal")
    assert len(calls) == 2  # 1 retry, phir stop — teesri call nahi


def test_status_render_from_state_not_model(tmp_path):
    store, state = _planned_store(tmp_path)
    text = mission_hooks.status_hook("dot status", tmp_path)
    assert "mission goal" in text
    assert "rounds 0/60" in text
    assert "t1: pehla" in text and "Agla ready task: t1" in text
    assert mission_hooks.status_hook("hello dot", tmp_path) is None
    # state file badlo, render wahi dikhaye — model ka koi role nahi
    state["tasks"][0]["status"] = "done"
    store.save(state)
    assert "tasks done: 1/2" in render_status(StateStore(tmp_path).load())


def test_status_missing_state_sach(tmp_path):
    text = mission_hooks.status_hook("dot status", tmp_path)
    assert "state.json missing" in text


def test_budget_rounds_and_no_progress_strikes(tmp_path):
    store, state = _planned_store(tmp_path)
    assert consume_round(store, state, progressed=False) is None
    assert consume_round(store, state, progressed=False) is None
    reason = consume_round(store, state, progressed=False)
    assert "progress nahi" in reason
    assert StateStore(tmp_path).load()["budget"]["rounds_used"] == 3


def test_corrupt_state_clean_error_not_overwritten(tmp_path):
    dot = tmp_path / ".dot"
    dot.mkdir()
    (dot / "state.json").write_text("{toota hua", encoding="utf-8")
    with pytest.raises(MissionStateError, match="padh nahi paya"):
        StateStore(tmp_path).load()
    assert (dot / "state.json").read_text(encoding="utf-8") == "{toota hua"


def test_cli_status_and_survey(tmp_path):
    _repo(tmp_path)
    _planned_store(tmp_path)
    env = {"PYTHONPATH": "backend", "PATH": "/usr/bin:/bin"}
    import os
    env.update({k: v for k, v in os.environ.items()
                if k not in env})
    root = str(tmp_path)
    for argv, needle in ((["status", root], "mission goal"),
                         (["survey", root], "main.py")):
        proc = subprocess.run(
            [sys.executable, "-m", "ora_dot.mission_hooks", *argv],
            capture_output=True, text=True, env=env, check=False,
            cwd=str(_repo_root()))
        assert proc.returncode == 0, proc.stderr
        assert needle in proc.stdout


def _repo_root():
    from pathlib import Path
    return Path(__file__).resolve().parents[2]
