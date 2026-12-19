"""Mission atka-resume regression (21:16 wala asal fail).

Sach jo hua tha: checklist bani, pehla task 'running' me gaya,
connection/model beech me mara, offline-resume aaya — par
ready_tasks sirf pending deta hai, isliye koi task ready nahi,
executor 0 baar chala, loop 3 khali round ghoom kar
escalated_no_progress par mar gaya aur wahi lambi checklist
report baar-baar chipki. 0/8, 10.9 minute barbaad.

Fix ka chain proof:
- crash ke baad running atka task resume par pending hokar
  asal me chalta hai aur mission poora hota hai
- model sirf prose de (tool call nahi) to ek sakht retry, phir
  bhi na chale to blocked + saaf wajah, khali rounds nahi
- report chhoti: lambi desc poori baar-baar nahi chipakti
"""

import asyncio
import json

from ora_dot import mission_wire as mw
from ora_dot.mission_state import StateStore

LONG = "x" * 300


def _plan_json(n=3):
    tasks = [{
        "id": f"t{i}", "desc": f"file{i}.txt banao {LONG}",
        "depends_on": [f"t{i - 1}"] if i > 1 else [],
        "acceptance": f"file{i}.txt exists",
        "acceptance_specs": [{"id": f"t{i}-file", "kind": "file",
                              "path": f"file{i}.txt"}],
    } for i in range(1, n + 1)]
    return json.dumps({
        "tasks": tasks,
        "goal_acceptance_specs": [
            {"id": "goal-config", "kind": "config",
             "path": "config.json"}]})


def _root(tmp_path):
    (tmp_path / "config.json").write_text('{"ok": true}',
                                          encoding="utf-8")
    mw.plan_checklist(tmp_path, "bada kaam",
                      lambda prompt: _plan_json(3))
    return tmp_path


def _working_executor(root, calls):
    def turn(prompt, info):
        calls.append(prompt)
        state = json.loads(
            (root / ".dot" / "state.json").read_text())
        running = next(t for t in state["tasks"]
                       if t["status"] == "running")
        n = running["id"][1:]
        (root / f"file{n}.txt").write_text("asal kaam",
                                           encoding="utf-8")
        return {"reply": f"t{n} ho gaya", "status": "ok",
                "rounds_used": 1,
                "actions": [{"tool": "write_file",
                             "result": {"ok": True}}]}
    return turn


def test_crash_running_atka_task_resume_par_chalta_hai(tmp_path):
    root = _root(tmp_path)
    store = StateStore(root)
    state = store.load()
    state["tasks"][0]["status"] = "running"  # crash beech me mara
    state["tasks"][0]["attempts"] = 1
    store.save(state)
    calls = []
    out = asyncio.run(mw.run_mission(
        _working_executor(root, calls), root=root,
        session_id="s1", original_message="offline resume"))
    assert out["status"] == "done"
    assert len(calls) == 3  # pehla step asal me chala, khali nahi
    assert all(t["status"] == "done"
               for t in store.load()["tasks"])


def test_prose_only_par_sakht_retry_phir_kaam(tmp_path):
    root = _root(tmp_path)
    calls = []
    work = _working_executor(root, calls)

    def turn(prompt, info):
        if not calls:
            calls.append(prompt)
            return {"reply": "checklist ye hai, plan ye hai",
                    "status": "ok", "rounds_used": 1,
                    "actions": []}
        return work(prompt, info)

    out = asyncio.run(mw.run_mission(
        turn, root=root, session_id="s1",
        original_message="bada kaam"))
    assert out["status"] == "done"
    assert "Pehla tool call ABHI" in calls[1]


def test_tool_call_kabhi_na_aaye_to_blocked_saaf_wajah(tmp_path):
    root = _root(tmp_path)
    calls = []

    def turn(prompt, info):
        calls.append(prompt)
        return {"reply": "sirf report chipka raha hoon",
                "status": "ok", "rounds_used": 1, "actions": []}

    out = asyncio.run(mw.run_mission(
        turn, root=root, session_id="s1",
        original_message="bada kaam"))
    assert out["status"] != "escalated_no_progress"
    assert len(calls) == 2  # ek asal + ek retry, khali loop nahi
    state = StateStore(root).load()
    assert state["tasks"][0]["status"] == "blocked"
    assert "tool call nahi kiya" in \
        state["blocked_on_user"]["question"]


def test_report_chhoti_lambi_desc_dump_nahi(tmp_path):
    root = _root(tmp_path)
    store = StateStore(root)
    state = store.load()
    state["tasks"][0]["status"] = "running"
    store.save(state)
    calls = []
    out = asyncio.run(mw.run_mission(
        _working_executor(root, calls), root=root,
        session_id="s1", original_message="offline resume"))
    assert LONG not in out["reply"]
    assert len(out["reply"]) < 2500
