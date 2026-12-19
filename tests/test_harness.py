"""Mission Phase 7+8 — detailed report + harness meta-tests (Dec 18).

Ye unit tests ka duplicate nahi hai (#392 verify/done-gate, #393
grounding/state, #394 budget apni jagah hain). Yahan POORI chain ek
saath chalti hai fake executor se: plan -> execute -> verify (Phase 2)
-> done-gate (Phase 3) -> state checkpoint (Phase 1) -> citation gate
(Phase 0) -> detailed report (Phase 7, system-generated).

Meta scenarios: anti-fake-done, citation-less blocked, mid-goal kill
resume, 20-step bina poke, repeated failure loop nahi, fresh session
resume, malformed clean failure. Budget module (#394, abhi draft) yahan
import nahi hota — rounds/strikes state store se ginne jaate hain taaki
ye file main par akele chal sake.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.grounding import SessionGrounding
from ora_dot.mission_done_gate import evaluate_done
from ora_dot.mission_report import (
    baseline_tag_plan,
    build_report,
    detailed_report,
    final_report_hook,
    record_baseline,
    resume_hook,
)
from ora_dot.mission_report import (
    main as report_main,
)
from ora_dot.mission_state import (
    MissionStateError,
    PlannerParseError,
    StateStore,
    complete_task,
    consume_round,
    fail_task,
    parse_planner_json,
    plan_with_retry,
    ready_tasks,
    start_task,
)
from ora_dot.mission_verify import verify_acceptance


def _planned(root, n=2, goal="harness goal", chain=True):
    store = StateStore(root)
    state, resumed = store.load_or_create(goal)
    assert resumed is False
    state["tasks"] = parse_planner_json(json.dumps({"tasks": [
        {"id": f"t{i + 1}", "desc": f"step {i + 1}",
         "depends_on": [f"t{i}"] if chain and i else [],
         "acceptance": f"out{i + 1}.txt non-empty"}
        for i in range(n)]}))
    store.checkpoint(state, "planned", f"{n} tasks")
    return store, state


def _execute_task(root, store, state, task, grounding, content="ok\n"):
    """Fake executor + asal verify + done-gate + evidence checkpoint."""
    start_task(store, state, task["id"])
    out = Path(root) / f"out{task['id'][1:]}.txt"
    out.write_text(content, encoding="utf-8")
    spec = [{"id": task["id"], "kind": "file", "path": out.name,
             "claimed": True, "passed": True}]  # self-report: ignore hoga
    acceptance = verify_acceptance(spec, cwd=root)
    goal_verify = verify_acceptance(spec, cwd=root)
    gate = evaluate_done(acceptance, goal_verify=goal_verify)
    if gate["status"] == "done":
        citation = grounding.cite(
            "filesystem", str(out), f"verify:file {out.name}", 0)
        complete_task(store, state, task["id"], [citation.to_dict()],
                      artifacts=[out.name])
    return gate, acceptance


def _run_all(root, store, state, grounding):
    """Bina user poke: ready tasks khud uthao jab tak khatam na hon."""
    gates = []
    while True:
        ready = ready_tasks(state)
        if not ready:
            return gates
        gate, _ = _execute_task(root, store, state, ready[0], grounding)
        gates.append(gate)
        stop = consume_round(store, state,
                             progressed=gate["status"] == "done")
        assert stop is None or not ready_tasks(state), stop


# --- Phase 7: detailed report ----------------------------------------------

def test_report_detailed_block_format_done_goal(tmp_path):
    store, state = _planned(tmp_path, n=2)
    grounding = SessionGrounding()
    _run_all(tmp_path, store, state, grounding)
    state["status"] = "done"
    store.save(state)
    verify = verify_acceptance(
        [{"id": "goal", "kind": "file", "path": "out2.txt"}], cwd=tmp_path)
    text = detailed_report(state, verify, root=tmp_path)
    assert text.splitlines()[0].startswith(
        f"GOAL: harness goal ({state['goal_id']}) | STATUS: done")
    assert "✅ t1: step 1 [done, attempts 1]" in text
    assert "✅ t2: step 2 [done, attempts 1] (deps: t1)" in text
    assert "VERIFY:" in text and "goal [file]: passed exit 0" in text
    assert "evidence:" in text and "verify_log" in text
    assert "FAILURES: koi nahi" in text
    assert "out1.txt [✅ exists, task t1]" in text
    assert "PENDING: koi nahi" in text
    assert "TIME: used" in text and "no-progress strikes: 0" in text
    assert "ROUNDS 2/60 | NEXT: koi nahi" in text
    assert "FAKE-DONE" not in text


def test_report_fake_done_blocked_pending_and_no_evidence(tmp_path):
    store, state = _planned(tmp_path, n=2)
    state["tasks"][0]["status"] = "done"  # bina evidence ke daava
    state["status"] = "done"              # model/state ka jhootha Done
    store.save(state)
    report = build_report(state, root=tmp_path)
    assert report["status"] == "in_progress"
    assert report["verified_done"] is False
    assert any("evidence" in r for r in report["fake_done_reasons"])
    assert any("t2 pending" in r for r in report["fake_done_reasons"])
    text = detailed_report(state, root=tmp_path)
    assert "| STATUS: in_progress" in text
    assert "FAKE-DONE BLOCKED" in text
    assert "- t2: step 2 [pending]" in text
    assert f"RESUME: dot resume {state['goal_id']}" in text


def test_report_verify_failed_not_done_even_if_tasks_done(tmp_path):
    store, state = _planned(tmp_path, n=1)
    _run_all(tmp_path, store, state, SessionGrounding())
    state["status"] = "done"
    store.save(state)
    (tmp_path / "out1.txt").write_text("")  # baad me bigad gaya
    verify = verify_acceptance(
        [{"id": "goal", "kind": "file", "path": "out1.txt"}], cwd=tmp_path)
    report = build_report(state, verify, root=tmp_path)
    assert report["status"] != "done"
    assert any("verify goal failed" in r
               for r in report["fake_done_reasons"])
    assert "stderr: file is empty: out1.txt" in detailed_report(
        state, verify, root=tmp_path)


def test_report_blocked_exact_question_and_budget(tmp_path):
    store, state = _planned(tmp_path, n=2)
    state["tasks"][0]["status"] = "blocked"
    state["tasks"][0]["blocked_reason"] = "payment card chahiye: ₹500?"
    state["budget"]["rounds_used"] = 60
    state["status"] = "stopped"
    store.save(state)
    text = detailed_report(state, root=tmp_path)
    assert "| STATUS: blocked" in text
    assert "BLOCKED (exact):" in text
    assert "payment card chahiye: ₹500?" in text
    assert "- t2: step 2 [pending] — deps wait: t1" in text
    assert "ROUNDS 60/60 | NEXT: user jawab chahiye" in text
    assert f"RESUME: dot resume {state['goal_id']}" in text


def test_report_artifacts_missing_and_failures_listed(tmp_path):
    store, state = _planned(tmp_path, n=1)
    fail_task(store, state, "t1", "pytest exit 1: assert gaya")
    state["tasks"][0]["artifacts"] = ["gayab.txt"]
    store.save(state)
    text = detailed_report(state, root=tmp_path)
    assert "| STATUS: failed" in text
    assert "- t1: pytest exit 1: assert gaya" in text
    assert "gayab.txt [❌ missing, task t1]" in text


def test_baseline_tag_plan_local_only_push_hard_gate_no_execution(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    store, state = _planned(tmp_path, n=1)
    plan = baseline_tag_plan(state, root=tmp_path, head_sha="abc123")
    assert plan["tag"] == f"dot-goal-{state['goal_id']}-baseline"
    assert plan["local_tag_requires_hard_gate"] is False
    assert plan["push_requires_hard_gate"] is True
    assert plan["executed"] is False and plan["pushed"] is False
    record_baseline(store, state, root=tmp_path)
    tags = subprocess.run(["git", "-C", str(tmp_path), "tag", "-l"],
                          capture_output=True, text=True, check=True)
    assert tags.stdout.strip() == ""  # plan bana, tag/push kuch nahi hua
    assert StateStore(tmp_path).load()["baseline"]["pushed"] is False
    assert report_main(["baseline-plan", str(tmp_path)]) == 0


# --- Phase 8: harness meta-tests (poori chain) ------------------------------

def test_harness_anti_fake_done_e2e(tmp_path):
    store, state = _planned(tmp_path, n=1)
    gate, acceptance = _execute_task(
        tmp_path, store, state, state["tasks"][0], SessionGrounding(),
        content="")  # tool chala, output khali — executor bola claimed
    assert acceptance["status"] == "failed"
    assert gate["status"] == "failed"
    state["status"] = "done"  # phir bhi Done bol diya
    store.save(state)
    text = final_report_hook(tmp_path, acceptance)
    assert "| STATUS: done" not in text
    assert "FAKE-DONE BLOCKED" in text
    assert "⚪ t1" in text or "🟡 t1" in text  # done tick nahi


def test_harness_citationless_claim_blocked_e2e(tmp_path):
    store, state = _planned(tmp_path, n=1)
    grounding = SessionGrounding()
    start_task(store, state, "t1")
    with pytest.raises(MissionStateError, match="evidence"):
        complete_task(store, state, "t1", [])  # bina citation done nahi
    reply, blocked = grounding.gate_reply(
        "out1.txt save ho gaya. Sab test pass ho gaye.")
    assert len(blocked) == 2
    assert "verify nahi hua" in reply
    # State sach as-is: task done nahi hua, report bhi wahi bole
    assert StateStore(tmp_path).load()["tasks"][0]["status"] == "running"
    assert "| STATUS: in_progress" in final_report_hook(tmp_path)


def test_harness_mid_goal_kill_resume_report(tmp_path):
    store, state = _planned(tmp_path, n=4)
    grounding = SessionGrounding()
    for _ in range(2):
        _execute_task(tmp_path, store, state, ready_tasks(state)[0],
                      grounding)
        consume_round(store, state, progressed=True)
    start_task(store, state, "t3")  # aadha chala, phir kill
    del store, state, grounding     # process gaya, sirf disk sach bacha

    wrong = resume_hook("dot resume galat-id", tmp_path)
    assert "match nahi karta" in wrong
    goal_id = StateStore(tmp_path).load()["goal_id"]
    text = resume_hook(f"dot resume {goal_id}", tmp_path)
    assert "✅ t1" in text and "✅ t2" in text
    assert "⚪ t3: step 3 [pending, attempts 1]" in text  # running->pending
    assert "ROUNDS 2/60" in text

    store2 = StateStore(tmp_path)
    state2 = store2.load()
    _run_all(tmp_path, store2, state2, SessionGrounding())
    state2["status"] = "done"
    store2.save(state2)
    final = final_report_hook(tmp_path)
    assert "| STATUS: done" in final
    assert "ROUNDS 4/60 | NEXT: koi nahi" in final


def test_harness_20_step_without_poke(tmp_path):
    store, state = _planned(tmp_path, n=20)
    gates = _run_all(tmp_path, store, state, SessionGrounding())
    assert len(gates) == 20
    assert all(g["status"] == "done" for g in gates)
    state["status"] = "done"
    store.save(state)
    report = build_report(StateStore(tmp_path).load(), root=tmp_path)
    assert report["status"] == "done"
    assert report["rounds_used"] == 20 and report["rounds_max"] == 60
    assert report["pending"] == [] and report["blocked"] == []
    assert len(report["artifacts"]) == 20
    assert all(a["exists"] for a in report["artifacts"])


def test_harness_repeated_failure_no_loop(tmp_path):
    store, state = _planned(tmp_path, n=1)
    grounding = SessionGrounding()
    attempts, stop = 0, None
    while stop is None and attempts < 10:  # executor retry karta rahe to?
        attempts += 1
        gate, _ = _execute_task(tmp_path, store, state,
                                state["tasks"][0], grounding, content="")
        assert gate["status"] == "failed"
        state["tasks"][0]["status"] = "pending"  # retry ke liye wapas
        stop = consume_round(store, state, progressed=False)
    assert attempts == 3  # 3 strikes par ruk gaya, loop nahi bana
    assert "progress nahi ho raha: 3 strikes" in stop
    fail_task(store, state, "t1", stop)
    text = final_report_hook(tmp_path)
    assert "| STATUS: failed" in text
    assert "no-progress strikes: 3" in text
    assert "ROUNDS 3/60" in text


def test_harness_fresh_session_resume(tmp_path):
    store, state = _planned(tmp_path, n=2)
    old = SessionGrounding()
    _execute_task(tmp_path, store, state, state["tasks"][0], old)
    consume_round(store, state, progressed=True)
    del store, state, old  # nayi chat, nayi session, yaad khali

    fresh = SessionGrounding()
    _reply, blocked = fresh.gate_reply("out1.txt save ho gaya.")
    assert blocked  # purani session ka citation nayi me nahi chalta
    text = final_report_hook(tmp_path)  # report disk se, yaad se nahi
    assert "✅ t1: step 1 [done" in text
    assert "- t2: step 2 [pending]" in text
    assert "ROUNDS 1/60 | NEXT: t2: step 2" in text


def test_harness_malformed_clean_failure(tmp_path):
    calls = []

    def bad_planner(prompt):
        calls.append(prompt)
        return "ye JSON nahi hai {aadha"

    with pytest.raises(PlannerParseError, match="malformed"):
        plan_with_retry(bad_planner, "goal")
    assert len(calls) == 2  # 1 strict retry, phir stop — loop nahi

    _store, _state = _planned(tmp_path, n=1)
    state_path = tmp_path / ".dot" / "state.json"
    state_path.write_text("{corrupt", encoding="utf-8")
    text = final_report_hook(tmp_path)  # clean sach, traceback nahi
    assert "Detailed report nahi bana" in text
    assert "Traceback" not in text
    assert state_path.read_text(encoding="utf-8") == "{corrupt"  # as-is
    assert "Resume nahi hua" in resume_hook("dot resume x", tmp_path)
    assert resume_hook("normal chat message", tmp_path) is None
    assert report_main(["report", str(tmp_path)]) == 0
