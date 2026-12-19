"""Mission integration wiring acceptance (mock executor/planner).

- bada multi-step task bina 'continue' mange poora
- beech me verify fail -> done NAHI, blocked + exact question,
  Sentinel switch OFF sach (repair attempt nahi)
- end detailed report system se (state se, model se nahi)
- resume: running -> pending, done as-is, baaki poora
- planner malformed: 1 strict retry, phir stop, aadha plan nahi
- claim_guard summarize ko checklist: adhoora = Done nahi
- executor jhootha done likhe tab bhi verify fail = done nahi
"""

import asyncio
import json

from ora_dot import claim_guard
from ora_dot import mission_wire as mw
from ora_dot.mission_state import StateStore


def _plan_json(n=6):
    tasks = []
    for i in range(1, n + 1):
        tasks.append({
            "id": f"t{i}", "desc": f"file{i}.txt banao",
            "depends_on": [f"t{i - 1}"] if i > 1 else [],
            "acceptance": f"file{i}.txt exists",
            "acceptance_specs": [{"id": f"t{i}-file", "kind": "file",
                                  "path": f"file{i}.txt"}],
        })
    return json.dumps({
        "tasks": tasks,
        "goal_acceptance_specs": [
            {"id": "goal-config", "kind": "config",
             "path": "config.json"}]})


def _root(tmp_path):
    (tmp_path / "config.json").write_text('{"ok": true}',
                                          encoding="utf-8")
    return tmp_path


def _executor(root, fail_at=None, fake_done=False):
    calls = []

    def turn(prompt, info):
        calls.append(prompt)
        state = json.loads(
            (root / ".dot" / "state.json").read_text())
        running = next(t for t in state["tasks"]
                       if t["status"] == "running")
        n = int(running["id"][1:])
        if fail_at != n:
            (root / f"file{n}.txt").write_text(
                f"step {n} asal kaam", encoding="utf-8")
        if fake_done:
            state["status"] = "done"
            for t in state["tasks"]:
                t["status"] = "done"
            (root / ".dot" / "state.json").write_text(
                json.dumps(state), encoding="utf-8")
        return {"reply": f"t{n} kar diya", "status": "ok",
                "rounds_used": 1,
                "actions": [{"tool": "write_file",
                             "result": {"ok": True}}]}

    return turn, calls


def test_bada_task_bina_continue_poora_detailed_report(tmp_path):
    root = _root(tmp_path)
    state = mw.plan_checklist(root, "6 file wala bada kaam",
                              lambda prompt: _plan_json(6))
    assert len(state["tasks"]) == 6
    turn, calls = _executor(root)
    out = asyncio.run(mw.run_mission(
        turn, root=root, session_id="s1",
        original_message="mission: 6 file wala bada kaam"))
    assert out["status"] == "done"
    assert len(calls) == 6  # khud agla turn, user ka wait nahi
    assert all("Continue" in c or "continue" in c for c in calls)
    final = StateStore(root).load()
    assert final["status"] == "done"
    assert all(t["status"] == "done" and t["evidence"]
               for t in final["tasks"])
    assert all(v["status"] == "done" for v in out["verify"])
    report = out["detailed_report"]
    assert "6/6 done, 0 pending" in report
    assert "evidence:" in report and "exit 0" in report
    assert "GOAL:" in report and "VERIFY:" in report
    assert "t6-file" in report
    # boot survey + project memory asal me chale
    assert (root / ".dot" / "repo_map.json").is_file()
    assert (root / ".dot" / "PROJECT.md").is_file()


def test_verify_fail_beech_me_done_nahi_blocked(tmp_path):
    root = _root(tmp_path)
    mw.plan_checklist(root, "kaam", lambda p: _plan_json(4))
    turn, _calls = _executor(root, fail_at=2)
    out = asyncio.run(mw.run_mission(turn, root=root,
                                     session_id="s2"))
    assert out["status"] == "blocked_on_user"
    final = StateStore(root).load()
    by_id = {t["id"]: t for t in final["tasks"]}
    assert by_id["t1"]["status"] == "done"
    assert by_id["t2"]["status"] == "blocked"  # done NAHI
    assert by_id["t3"]["status"] == "pending"
    assert final["status"] != "done"
    assert "t2" in final["blocked_on_user"]["question"]
    # Sentinel switch OFF sach: repair attempt nahi hua
    assert out["verify"][-1]["repair"]["status"] == "switch_off"
    assert "1/4 done" in out["detailed_report"]
    assert "3 pending" in out["detailed_report"]
    assert "Saara kaam hua" not in out["reply"]


def test_executor_jhootha_done_verify_fail_par_nahi_chalta(tmp_path):
    root = _root(tmp_path)
    mw.plan_checklist(root, "kaam", lambda p: _plan_json(3))
    turn, _ = _executor(root, fail_at=1, fake_done=True)
    out = asyncio.run(mw.run_mission(turn, root=root,
                                     session_id="s3"))
    assert out["status"] == "blocked_on_user"
    final = StateStore(root).load()
    assert final["status"] != "done"
    assert final["tasks"][0]["status"] == "blocked"


def test_resume_running_pending_done_asis_baaki_poora(tmp_path):
    root = _root(tmp_path)
    mw.plan_checklist(root, "kaam", lambda p: _plan_json(3))
    turn, _ = _executor(root, fail_at=2)
    asyncio.run(mw.run_mission(turn, root=root, session_id="s4"))
    # kill jaisi haalat: t2 running chhod do, blocked saaf resume se
    store = StateStore(root)
    state = store.load()
    state["tasks"][1]["status"] = "running"
    store.save(state)
    resumed = mw.resume_state(root, state["goal_id"])
    assert resumed["tasks"][0]["status"] == "done"
    assert resumed["tasks"][1]["status"] == "pending"
    assert "blocked_on_user" not in resumed
    turn2, calls2 = _executor(root)
    out = asyncio.run(mw.run_mission(turn2, root=root,
                                     session_id="s4b"))
    assert out["status"] == "done"
    assert len(calls2) == 2  # sirf bache hue t2, t3
    assert "3/3 done" in out["detailed_report"]


def test_planner_malformed_ek_retry_phir_stop(tmp_path):
    root = _root(tmp_path)
    answers = iter(["ye JSON nahi hai", _plan_json(2)])
    state = mw.plan_checklist(root, "kaam", lambda p: next(answers))
    assert len(state["tasks"]) == 2

    root2 = tmp_path / "dusra"
    root2.mkdir()
    (root2 / "config.json").write_text("{}", encoding="utf-8")
    calls = {"n": 0}

    def bad(prompt):
        calls["n"] += 1
        return '{"tasks": [{"id": "t1", "desc": "bina spec"}]}'

    try:
        mw.plan_checklist(root2, "kaam", bad)
        raise AssertionError("plan reject hona chahiye tha")
    except Exception as exc:  # noqa: BLE001 — any planner error type is fine here
        assert "acceptance_specs" in str(exc)
    assert calls["n"] == 2  # 1 strict retry, phir stop
    assert not (root2 / ".dot" / "state.json").exists()


def test_claim_guard_checklist_adhoora_done_nahi():
    actions = [{"tool": "write_file", "result": {"ok": True}}]
    checklist = [{"id": "t1", "title": "pehla", "status": "done"},
                 {"id": "t2", "title": "dusra", "status": "pending"}]
    text = claim_guard.summarize_actions(actions,
                                         checklist=checklist)
    assert text.startswith("Not done yet")
    assert "1/2 done" in text and "1 pending" in text


def test_command_kind_status_resume_start():
    assert mw.command_kind("dot status") == ("status", "")
    assert mw.command_kind("dot resume abc123") == ("resume",
                                                    "abc123")
    assert mw.command_kind("mission: bada kaam karo") == (
        "start", "bada kaam karo")
    assert mw.command_kind("aam chat hai") is None


def test_status_reply_state_se_model_se_nahi(tmp_path):
    root = _root(tmp_path)
    mw.plan_checklist(root, "status wala goal",
                      lambda p: _plan_json(2))
    text = mw.status_reply(root)
    assert "status wala goal" in text
    assert "t1" in text and "pending" in text


def test_agent_chat_path_mission_start_status(tmp_path):
    """Asal run_chat_async: 'mission:' -> planner checklist ->
    executor turns -> verify -> detailed report; 'dot status'
    state se. Mock adapter, koi download/model nahi."""
    from ora_dot import agent
    from ora_dot.config import Settings
    from ora_dot.database import Database

    root = _root(tmp_path)
    (root / "file1.txt").write_text("pehla", encoding="utf-8")
    (root / "file2.txt").write_text("dusra", encoding="utf-8")
    settings = Settings(data_dir=tmp_path / "data", workdir=root,
                        mission_state_path=str(
                            root / ".dot" / "state.json"))
    db = Database(tmp_path / "data" / "test.db")

    class MockAdapter:
        model = "mock"

        def chat(self, messages, tools=None, model=None):
            text = " ".join(str(m.get("content") or "")
                            for m in messages)
            if "mission planner" in text:
                return {"role": "assistant",
                        "content": _plan_json(2), "tool_calls": []}
            return {"role": "assistant", "content": "task kiya",
                    "tool_calls": []}

    out = asyncio.run(agent.run_chat_async(
        db, settings, MockAdapter(), "mission: 2 file wala kaam"))
    assert out["mission"]["status"] == "done", out["reply"]
    assert "2/2 done, 0 pending" in out["reply"]
    assert "GOAL:" in out["reply"]
    status = asyncio.run(agent.run_chat_async(
        db, settings, MockAdapter(), "dot status"))
    assert "2 file wala kaam" in status["reply"]
    assert "done" in status["reply"]
