"""Mission auto-detect acceptance (mock planner/executor).

- bada task bina "mission:" likhe: checklist khud + bina continue
  poora + detailed report (asal run_chat_async path)
- chhota sawaal / ek file padhna: normal chat, planner call nahi
- "no mission" / rok: bada task bhi normal, active mission par bhi
  us turn mission nahi chalta, state as-is
- "mission:" explicit: chhota kaam bhi hamesha mission
- detect_mission table: deterministic heuristic, model call nahi
"""

import asyncio
import json

import pytest

from ora_dot import mission_wire as mw
from ora_dot.mission_state import StateStore


def _plan_json(n=2):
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


class MockAdapter:
    """Planner prompt par plan JSON, baaki par aam jawab. Calls
    ginata hai taaki planner chala ya nahi sach prove ho."""

    model = "mock"

    def __init__(self):
        self.planner_calls = 0
        self.chat_calls = 0

    def chat(self, messages, tools=None, model=None):
        text = " ".join(str(m.get("content") or "")
                        for m in messages)
        if "mission planner" in text:
            self.planner_calls += 1
            return {"role": "assistant", "content": _plan_json(2),
                    "tool_calls": []}
        self.chat_calls += 1
        return {"role": "assistant", "content": "aam jawab",
                "tool_calls": []}


def _setup(tmp_path):
    from ora_dot.config import Settings
    from ora_dot.database import Database

    root = tmp_path
    (root / "config.json").write_text('{"ok": true}',
                                      encoding="utf-8")
    (root / "file1.txt").write_text("pehla", encoding="utf-8")
    (root / "file2.txt").write_text("dusra", encoding="utf-8")
    settings = Settings(data_dir=tmp_path / "data", workdir=root,
                        mission_state_path=str(
                            root / ".dot" / "state.json"))
    db = Database(tmp_path / "data" / "test.db")
    return root, settings, db


BADA_TASK = ("Poori website banao login, dashboard aur payment ke "
             "saath, saare test fix karo aur end tak rukna mat")


def test_bada_task_bina_mission_likhe_checklist_continue_report(
        tmp_path):
    """Asal chat path: bada task, 'mission:' nahi likha — checklist
    khud bani, bina continue poora, detailed report system se."""
    from ora_dot import agent

    root, settings, db = _setup(tmp_path)
    adapter = MockAdapter()
    out = asyncio.run(agent.run_chat_async(
        db, settings, adapter, BADA_TASK))
    assert out["mission"]["status"] == "done", out["reply"]
    assert out["mission"]["auto_detect"]["source"] == "auto"
    assert adapter.planner_calls == 1  # checklist khud bani
    assert adapter.chat_calls >= 2  # har task khud agla turn
    state = StateStore(root).load()
    assert len(state["tasks"]) == 2
    assert all(t["status"] == "done" and t["evidence"]
               for t in state["tasks"])
    assert "Mission auto-detect" in out["reply"]
    assert "2/2 done, 0 pending" in out["reply"]
    assert "GOAL:" in out["reply"]


def test_chhota_sawaal_normal_planner_nahi(tmp_path):
    from ora_dot import agent

    root, settings, db = _setup(tmp_path)
    adapter = MockAdapter()
    out = asyncio.run(agent.run_chat_async(
        db, settings, adapter, "Python me list kya hoti hai?"))
    assert adapter.planner_calls == 0
    # normal chat: mission key sirf budget sach hai, mission
    # loop wala status/auto_detect nahi
    assert "status" not in out["mission"]
    assert "auto_detect" not in out["mission"]
    assert not (root / ".dot" / "state.json").exists()


def test_ek_file_padhna_normal_planner_nahi(tmp_path):
    from ora_dot import agent

    root, settings, db = _setup(tmp_path)
    adapter = MockAdapter()
    out = asyncio.run(agent.run_chat_async(
        db, settings, adapter,
        "README.md padh kar batao isme kya hai"))
    assert adapter.planner_calls == 0
    # normal chat: mission key sirf budget sach hai, mission
    # loop wala status/auto_detect nahi
    assert "status" not in out["mission"]
    assert "auto_detect" not in out["mission"]
    assert not (root / ".dot" / "state.json").exists()


def test_no_mission_rok_wala_bada_task_bhi_normal(tmp_path):
    from ora_dot import agent

    root, settings, db = _setup(tmp_path)
    adapter = MockAdapter()
    out = asyncio.run(agent.run_chat_async(
        db, settings, adapter, "No mission, " + BADA_TASK))
    assert adapter.planner_calls == 0
    # normal chat: mission key sirf budget sach hai, mission
    # loop wala status/auto_detect nahi
    assert "status" not in out["mission"]
    assert "auto_detect" not in out["mission"]
    assert not (root / ".dot" / "state.json").exists()


def test_rok_active_mission_par_bhi_normal_state_asis(tmp_path):
    """Active mission ho tab bhi rok = us turn mission nahi chalta,
    state as-is (resume se baad me chal sakta hai)."""
    from ora_dot import agent

    root, settings, db = _setup(tmp_path)
    mw.plan_checklist(root, "pehle wala goal",
                      lambda p: _plan_json(2))
    adapter = MockAdapter()
    out = asyncio.run(agent.run_chat_async(
        db, settings, adapter,
        "rok do, sirf jawab do: haal kaisa hai?"))
    assert adapter.planner_calls == 0
    # normal chat: mission key sirf budget sach hai, mission
    # loop wala status/auto_detect nahi
    assert "status" not in out["mission"]
    assert "auto_detect" not in out["mission"]
    state = StateStore(root).load()
    assert all(t["status"] == "pending" for t in state["tasks"])


def test_auto_detect_active_mission_overwrite_nahi_wahi_chalta(
        tmp_path):
    """Mission active hai aur bada message aaya: naya plan uspar
    overwrite nahi, wahi mission end tak chalta hai."""
    from ora_dot import agent

    root, settings, db = _setup(tmp_path)
    mw.plan_checklist(root, "pehle wala goal",
                      lambda p: _plan_json(2))
    adapter = MockAdapter()
    out = asyncio.run(agent.run_chat_async(
        db, settings, adapter, BADA_TASK))
    assert adapter.planner_calls == 0  # naya planner nahi chala
    assert out["mission"]["status"] == "done", out["reply"]
    state = StateStore(root).load()
    assert state["goal"] == "pehle wala goal"
    assert "2/2 done, 0 pending" in out["reply"]


@pytest.mark.parametrize("message,decision,source", [
    # Bade task — mission khud
    ("Poori website banao login ke saath, end tak rukna mat",
     "start", "auto"),
    ("Saare bugs fix karo aur test karke report do",
     "start", "auto"),
    ("App banao", "start", "auto"),
    ("saare test fail hain, sab fix karo jab tak green na ho jaye",
     "start", "auto"),
    (("Build a complete website with login, cart and payments, "
     "don't stop until it's done"), "start", "auto"),
    (("Fix all the failing tests in the whole repo and keep going "
     "until everything passes"), "start", "auto"),
    ("1. login banao\n2. dashboard banao\n3. test karo",
     "start", "auto"),
    ("poora code refactor karo aur test karke report do",
     "start", "auto"),
    ("delete mat karo, saare bug fix karo", "start", "auto"),
    ("stop button banao dashboard me", "start", "auto"),
    # Explicit — hamesha
    ("mission: chhota kaam", "start", "explicit"),
    ("goal: fitness", "start", "explicit"),
    ("mission shuru karo, dashboard banao", "start", "explicit"),
    # Rok / no mission — kabhi nahi
    ("no mission, poori website banao end tak rukna mat",
     "normal", "opt_out"),
    ("rok do, website banao", "normal", "opt_out"),
    ("mission mat chalao, sirf jawab do", "normal", "opt_out"),
    ("bina mission ke saare bug fix karo", "normal", "opt_out"),
    # Chhoti chat / sawaal / padhna — normal
    ("Python me list kya hoti hai?", "normal", "question"),
    ("README.md padh kar batao isme kya hai",
     "normal", "question"),
    ("saari files padh kar summary do", "normal", "question"),
    ("website kaise banao?", "normal", "question"),
    ("Mission planner kya hai, kaise kaam karta hai?",
     "normal", "question"),
    ("mission kaise shuru karu?", "normal", "question"),
    ("poora project samjhao detail me", "normal", "question"),
    ("hi, kaise ho?", "normal", "question"),
    ("Login page banao", "normal", "small"),
    ("ek chhoti si website banao sirf hello likha ho",
     "normal", "small"),
    ("is error ko fix karo", "normal", "small"),
    ("ek file banao hello.txt", "normal", "small"),
    ("continue karo", "normal", "small"),
    ("database migrate karo", "normal", "small"),
    # Commands as-is
    ("dot status", "status", "command"),
    ("dot resume abc123", "resume", "command"),
])
def test_detect_mission_table(message, decision, source):
    result = mw.detect_mission(message)
    assert result["decision"] == decision, result
    assert result["source"] == source, result
    if decision == "start" and source == "auto":
        assert result["score"] >= 3 and result["signals"]
        assert result["goal"] == message
