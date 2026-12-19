"""Mission Phase 4: budget + self-continue acceptance tests.

Numbers Teji asked for:
- 20-step task bina rukne complete (mock model)
- budget khatam -> clean report + resume point
- 3 baar same failure / progress 0 -> escalate, loop nahi
Plus: blocked_on_user exact question, done verified stop,
rounds_max default 60 config me, time budget.
"""

import asyncio
import json

from ora_dot import mission_budget as mb
from ora_dot.config import Settings


def _write_state(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state), encoding="utf-8")


def _state(n_tasks=20, **kw):
    st = {
        "status": "running",
        "goal": "20 step wala kaam",
        "tasks": [{"id": f"t{i+1}", "title": f"step {i+1}",
                   "status": "pending"} for i in range(n_tasks)],
        "budget": {"rounds_max": 60, "time_max_seconds": 3600},
        "evidence": [],
    }
    st.update(kw)
    return st


def test_config_default_rounds_60_and_time_budget():
    s = Settings()
    assert s.mission_rounds_max == 60
    assert s.mission_time_budget_seconds >= 1800  # Qwen slow hai
    assert not hasattr(s, "max_tool_rounds")  # 5 wala hard cap gaya


def test_20_step_task_completes_without_stopping(tmp_path):
    path = tmp_path / ".dot" / "state.json"
    _write_state(path, _state(20))
    prompts = []

    def mock_model(prompt, info):
        prompts.append(prompt)
        st = json.loads(path.read_text())
        nxt = next(t for t in st["tasks"] if t["status"] != "done")
        nxt["status"] = "done"
        st["evidence"].append(f"{nxt['id']} proof")
        if all(t["status"] == "done" for t in st["tasks"]):
            st["status"] = "done"
        _write_state(path, st)
        return {"reply": f"{nxt['id']} done", "status": "ok",
                "rounds_used": 1}

    report = asyncio.run(mb.run_self_continue(
        mock_model, state_path=path, original_message="20 step karo"))
    assert report["status"] == "done"
    assert report["verified"] is True
    assert report["rounds_used"] == 20
    assert len(prompts) == 20  # khud naya turn, user ka wait nahi
    # har continue fresh prompt: state + next pending + last result
    assert "step 2" in prompts[1]
    assert "t1 done" in prompts[1]


def test_budget_exhausted_clean_report_and_resume(tmp_path):
    path = tmp_path / ".dot" / "state.json"
    st = _state(20)
    st["budget"] = {"rounds_max": 3, "time_max_seconds": 3600}
    _write_state(path, st)

    def mock_model(prompt, info):
        cur = json.loads(path.read_text())
        nxt = next(t for t in cur["tasks"] if t["status"] != "done")
        nxt["status"] = "done"
        cur["evidence"].append(nxt["id"])
        _write_state(path, cur)
        return {"reply": "ek step", "status": "ok", "rounds_used": 1}

    report = asyncio.run(mb.run_self_continue(
        mock_model, state_path=path, original_message="kaam karo"))
    assert report["status"] == "budget_exhausted"
    assert report["rounds_used"] == 3
    assert report["resume_point"]["next_task"]["id"] == "t4"
    assert "budget" in report["reply"].lower()
    assert "continue" not in report["reply"].lower().split("resume")[0] \
        or "say continue" not in report["reply"].lower()
    saved = json.loads(path.read_text())
    assert saved["resume"]["next_task"]["id"] == "t4"
    assert saved["budget"]["rounds_used"] == 3
    # asal tasks/evidence waisi hi, sirf resume/budget counters jude
    assert [t["status"] for t in saved["tasks"][:3]] == ["done"] * 3


def test_time_budget_exhausted(tmp_path):
    path = tmp_path / ".dot" / "state.json"
    st = _state(5)
    st["budget"] = {"rounds_max": 60, "time_max_seconds": 10}
    _write_state(path, st)
    clock = {"t": 0.0}

    def mock_model(prompt, info):
        clock["t"] += 6  # slow model
        cur = json.loads(path.read_text())
        nxt = next(t for t in cur["tasks"] if t["status"] != "done")
        nxt["status"] = "done"
        _write_state(path, cur)
        return {"reply": "slow step", "status": "ok", "rounds_used": 1}

    report = asyncio.run(mb.run_self_continue(
        mock_model, state_path=path, original_message="slow kaam",
        clock=lambda: clock["t"]))
    assert report["status"] == "budget_exhausted"
    assert report["budget_reason"] == "time"
    assert report["rounds_used"] == 2


def test_three_same_failures_escalate_not_loop(tmp_path):
    path = tmp_path / ".dot" / "state.json"
    _write_state(path, _state(5))
    calls = {"n": 0}

    def mock_model(prompt, info):
        calls["n"] += 1
        return {"reply": "fail", "status": "failed",
                "error": "same boom", "rounds_used": 1}

    report = asyncio.run(mb.run_self_continue(
        mock_model, state_path=path, original_message="kaam"))
    assert report["status"] == "escalated_no_progress"
    assert calls["n"] == 3
    assert "same boom" in report["reply"]


def test_progress_zero_three_times_escalates_even_if_ok_reply(tmp_path):
    path = tmp_path / ".dot" / "state.json"
    _write_state(path, _state(5))
    calls = {"n": 0}

    def mock_model(prompt, info):
        calls["n"] += 1  # baatein, state.json me kuch nahi badla
        return {"reply": "kar raha hoon, bahut tokens", "status": "ok",
                "rounds_used": 1}

    report = asyncio.run(mb.run_self_continue(
        mock_model, state_path=path, original_message="kaam"))
    assert report["status"] == "escalated_no_progress"
    assert calls["n"] == 3


def test_blocked_on_user_stops_with_exact_question(tmp_path):
    path = tmp_path / ".dot" / "state.json"
    st = _state(5)
    _write_state(path, st)

    def mock_model(prompt, info):
        cur = json.loads(path.read_text())
        cur["status"] = "blocked_on_user"
        cur["blocked_on_user"] = {
            "question": "Kaunsi branch par push karoon: main ya feat/x?"}
        _write_state(path, cur)
        return {"reply": "ruk gaya", "status": "ok", "rounds_used": 1}

    report = asyncio.run(mb.run_self_continue(
        mock_model, state_path=path, original_message="kaam"))
    assert report["status"] == "blocked_on_user"
    assert report["question"] == \
        "Kaunsi branch par push karoon: main ya feat/x?"
    assert report["rounds_used"] == 1


def test_done_state_stops_verified_without_model_call(tmp_path):
    path = tmp_path / ".dot" / "state.json"
    st = _state(2)
    for t in st["tasks"]:
        t["status"] = "done"
    st["status"] = "done"
    st["evidence"] = ["test 5/5 pass"]
    _write_state(path, st)

    def mock_model(prompt, info):  # kabhi call nahi hona chahiye
        raise AssertionError("done state par model call hua")

    report = asyncio.run(mb.run_self_continue(
        mock_model, state_path=path, original_message="kaam"))
    assert report["status"] == "done"
    assert report["verified"] is True
    assert report["rounds_used"] == 0


def test_chat_path_20_tool_rounds_no_5_cap(tmp_path):
    """Mock model, asal chat path: 20 tool rounds ek turn me, purana
    5-cap hota to 5 par ruk jata."""
    from ora_dot import agent
    from ora_dot.database import Database

    settings = Settings(data_dir=tmp_path / "data", workdir=tmp_path)
    db = Database(tmp_path / "t.sqlite3")
    calls = {"n": 0}

    class MockModel:
        model = "mock"

        def chat(self, messages, tools=None, model=None):
            calls["n"] += 1
            if calls["n"] <= 20:
                return {"role": "assistant", "content": "",
                        "tool_calls": [{"function": {
                            "name": "list_dir",
                            "arguments": {"path": str(tmp_path)}}}]}
            return {"role": "assistant",
                    "content": "20 steps done, folder dekha.",
                    "tool_calls": []}

    out = agent.run_chat(db, settings, MockModel(),
                         "folder ke 20 hisse ek ek karke dekho")
    assert out["status"] == "ok"
    assert len(out["actions"]) == 20
    assert out["mission"]["rounds_used"] == 20
    assert out["mission"]["budget_exhausted"] is None


def test_chat_path_mission_self_continue(tmp_path):
    """State active ho to chat khud naya turn chalata hai — user ko
    continue nahi kehna padta. Mock model har turn ek task done
    karke state.json update karta hai (write_file tool se nahi, seedha
    file se — model ka kaam simulate hai, loop asal hai)."""
    from ora_dot import agent
    from ora_dot.database import Database

    path = tmp_path / ".dot" / "state.json"
    _write_state(path, _state(3))
    settings = Settings(data_dir=tmp_path / "data", workdir=tmp_path)
    db = Database(tmp_path / "t.sqlite3")
    turns = {"n": 0}

    class MockModel:
        model = "mock"

        def chat(self, messages, tools=None, model=None):
            turns["n"] += 1
            st = json.loads(path.read_text())
            nxt = next((t for t in st["tasks"]
                        if t["status"] != "done"), None)
            if nxt:
                nxt["status"] = "done"
                st["evidence"].append(nxt["id"] + " proof")
                if all(t["status"] == "done" for t in st["tasks"]):
                    st["status"] = "done"
                _write_state(path, st)
            return {"role": "assistant",
                    "content": f"step {turns['n']} ho gaya",
                    "tool_calls": []}

    out = agent.run_chat(db, settings, MockModel(), "mission chalao")
    assert out["mission"]["status"] == "done"
    assert out["mission"]["verified"] is True
    assert turns["n"] == 3
    assert "Mission done" in out["reply"]
