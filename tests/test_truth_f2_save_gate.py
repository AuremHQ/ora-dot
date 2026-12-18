"""F2 SAVE-GATE (Truth Pack): persistence = approval card HAMESHA.

save_note / save_document / remember-proposal / list-save mutation
class hai — koi autonomy mode, standing grant, schedule ya flag card
skip nahi kar sakta. List/plan/summary mangne se auto-save nahi;
reply me 'save karun?' offer, 'save ho gaya' nahi. Persistence
write-through (Phase 1-4) gate se haarta hai: offer/card, silent
write nahi. Search honesty (FOUND/NOT_FOUND/SEARCH_INCOMPLETE)
tootni nahi chahiye.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, gates, house_rules, persistence, tools
from ora_dot.config import Settings
from ora_dot.database import Database

LIST_REPLY = (
    "Grocery list:\n- doodh\n- anda\n- aata\n- chini\n- chai patti"
)
PERSISTENCE = ("save_note", "save_document", "remember")


@pytest.fixture()
def env(tmp_path):
    db = Database(tmp_path / "ora.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    return db, settings


def _audit_persistence(db):
    rows = db.query(
        "SELECT action, status FROM audit_events "
        "WHERE action IN ('save_note', 'save_document', 'remember',"
        " 'write_through')")
    return [dict(r) for r in rows]


def _notes(db):
    return db.query("SELECT id, title FROM notes")


def _docs(db):
    return db.query("SELECT id, title FROM documents")


class FakeAdapter:
    model = "fake"

    def __init__(self, reply):
        self.reply = reply
        self.system_prompts = []

    def chat(self, messages, tools=None, model=None):
        for m in messages:
            if m.get("role") == "system":
                self.system_prompts.append(m.get("content", ""))
        return {"role": "assistant", "content": self.reply,
                "tool_calls": []}


# (a) bina save-shabd list fixture -> ZERO persistence, offer line
def test_list_without_save_word_zero_persistence_offer(env):
    db, settings = env
    adapter = FakeAdapter(LIST_REPLY)
    out = agent.run_chat(db, settings, adapter,
                         "mujhe grocery list banao")
    assert _audit_persistence(db) == []
    assert _notes(db) == [] and _docs(db) == []
    assert out["pending_approvals"] == []
    reply = out["reply"].lower()
    assert "save karun" in reply
    assert "save ho gaya" not in reply and "saved" not in reply


def test_write_through_never_writes_only_offers(env):
    db, _settings = env
    out = persistence.write_through(db, LIST_REPLY, conversation_id="c1")
    assert out["status"] in ("offer", "ambiguous")
    assert "save karun" in out["save_prompt"].lower() or \
        "save karna" in out["save_prompt"].lower()
    assert _notes(db) == []
    assert _audit_persistence(db) == []


# (b) explicit save karo -> card -> approve -> save + audit
@pytest.mark.parametrize("tool,args", [
    ("save_note", {"title": "Grocery", "body": "- doodh\n- anda"}),
    ("save_document", {"title": "Grocery", "content": "- doodh"}),
    ("remember", {"key": "chai", "kind": "preference",
                  "content": "chai bina chini"}),
])
def test_explicit_save_card_then_approve_saves(env, tool, args):
    db, settings = env
    gate = gates.Gate.chat(run_id="r1", conversation_id="c1",
                           user_message="ye save karo")
    result = tools.run_tool(db, settings, tool, args, gate=gate)
    assert result["ok"] is False
    assert "needs approval" in result["error"]
    assert _notes(db) == [] and _docs(db) == []
    approval_id = result["approval_id"]

    def executor(t, a):
        return tools.run_tool(
            db, settings, t, a,
            gate=gates.Gate(origin="approved"))

    approved = gates.approve(db, settings, approval_id,
                             executor=executor)
    assert approved["ok"] is True, approved
    assert approved["result"]["ok"] is True
    rows = [r for r in _audit_persistence(db)
            if r["action"] == tool and r["status"] == "ok"]
    assert rows, _audit_persistence(db)


# koi mode/flag/grant/schedule exception nahi
@pytest.mark.parametrize("mode", ["auto-review", "run-everything"])
@pytest.mark.parametrize("tool,args", [
    ("save_note", {"title": "X", "body": "y"}),
    ("save_document", {"title": "X", "content": "y"}),
    ("remember", {"key": "k", "kind": "fact", "content": "v"}),
])
def test_autonomy_mode_never_skips_save_card(env, mode, tool, args):
    db, settings = env
    gates.set_autonomy_mode(db, mode)
    assert gates.auto_run_allowed(db, tool, args) is False
    gate = gates.Gate.chat(run_id="r1", conversation_id="c1",
                           user_message="save karo")
    result = tools.run_tool(db, settings, tool, args, gate=gate)
    assert "needs approval" in result["error"]
    assert _notes(db) == [] and _docs(db) == []


def test_standing_grant_never_covers_persistence(env):
    db, settings = env
    for tool in PERSISTENCE:
        assert tool not in gates.GRANTABLE_TOOLS
        assert tool in gates.NEVER_AUTO_RUN
        assert tool in gates.MUTATING_TOOLS
        assert tool not in gates.AUTO_REVIEW_TOOLS
    # purana grant DB me pada ho tab bhi card khulega
    gates._write_grants(db, [
        {"tool": "save_note", "target": "note:1", "label": "x",
         "created_at": "2026-01-01"}])
    gate = gates.Gate.chat(run_id="r1", conversation_id="c1",
                           user_message="save karo")
    result = tools.run_tool(db, settings, "save_note",
                            {"id": 1, "title": "X", "body": "y"},
                            gate=gate)
    assert "needs approval" in result["error"]


def test_schedule_save_still_opens_card(env):
    db, settings = env
    gate = gates.Gate.schedule(task_id=1)
    result = tools.run_tool(db, settings, "save_note",
                            {"title": "X", "body": "y"}, gate=gate)
    assert "needs approval" in result["error"]
    assert _notes(db) == []


# chat-only operating rule har bot prompt me embed
def test_save_gate_rule_in_house_rules_and_every_bot(env):
    assert "save karun" in house_rules.HOUSE_RULES.lower()
    db, settings = env
    for bot in (None, {"id": "bot-2", "name": "Helper",
                       "job": "madad", "instructions": ""}):
        adapter = FakeAdapter("theek hai")
        agent.run_chat(db, settings, adapter, "hello", bot=bot)
        assert adapter.system_prompts
        assert "save karun" in adapter.system_prompts[0].lower()


# search honesty regression: failed scan != not found
def test_search_honesty_unchanged(env):
    db, _settings = env

    def boom(_q):
        raise RuntimeError("store down")

    out = persistence.search_all(db, "grocery",
                                 stores={"notes": boom})
    assert out["status"] == "SEARCH_INCOMPLETE"
    out = persistence.search_all(db, "grocery",
                                 stores={"notes": lambda q: []})
    assert out["status"] == "NOT_FOUND_COMPLETE"
