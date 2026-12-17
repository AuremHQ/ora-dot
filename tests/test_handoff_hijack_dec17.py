"""Dec 17 11:07 screenshot: a NEW long task after a Browser Agent
offer must never be read as 'yes, start it' for the OLD task.

Live chain (PC audit): prev assistant weather reply ended with the
offer marker; Teji's next message was a reverse-engineering question
containing the words 'open source'. is_handoff_confirmation matched
the substring 'open', so _handoff_task resurrected 'Weather show kro'
as Browser run #35 and the new task never reached the model.
"""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load_claim_guard():
    spec = importlib.util.spec_from_file_location(
        "claim_guard", ROOT / "backend/ora_dot/claim_guard.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


NEW_TASK = (
    "Reverse engineering anything ke name se github pe open source "
    "repo hain. Tum unha dekh k best use krna ka trika btao. Ager "
    "kisi project ko REA krna ho to kya task dena hoga kisi llm "
    "model ko."
)


def test_open_source_new_task_is_not_handoff_confirmation():
    cg = load_claim_guard()
    prev = "Brampton weather ... " + cg.BROWSER_AGENT_OFFER_MARKER
    assert not cg.is_handoff_confirmation(NEW_TASK, prev)


def test_long_new_task_with_start_word_is_not_confirmation():
    cg = load_claim_guard()
    prev = cg.BROWSER_AGENT_OFFER_MARKER
    msg = ("Yes start krne se pehle ye btao ke github par best open "
           "source reverse engineering repo konsa hai aur usko use "
           "krna ka trika kya hoga detail me samjhao")
    assert not cg.is_handoff_confirmation(msg, prev)


def test_long_new_task_with_browser_word_is_not_confirmation():
    cg = load_claim_guard()
    prev = cg.BROWSER_AGENT_OFFER_MARKER
    msg = ("Browser me login page ka design kaisa hona chahiye, "
           "mere project ke liye best practice btao aur example do")
    assert not cg.is_handoff_confirmation(msg, prev)


def test_real_short_confirmations_still_work():
    cg = load_claim_guard()
    prev = cg.BROWSER_AGENT_OFFER_MARKER
    assert cg.is_handoff_confirmation("yes, start it", prev)
    assert cg.is_handoff_confirmation("tum browser kholo main signin krdumga", prev)
    assert cg.is_handoff_confirmation("browser kholo", prev)
    assert cg.is_handoff_confirmation("haan kar do", prev)
    assert not cg.is_handoff_confirmation("nahi, rehne do", prev)
    assert not cg.is_handoff_confirmation("yes, start it", "no offer here")


def test_new_task_after_offer_reaches_model_no_browser_run(tmp_path):
    """Full chain: weather offer in prev reply + new RE task ->
    no browser run created, model answers the NEW task."""
    import sys
    sys.path.insert(0, str(ROOT / "backend"))
    from ora_dot import agent, claim_guard, skills
    from ora_dot.config import Settings
    from ora_dot.database import Database

    class Adapter:
        def chat(self, messages, tools=None, model=None):
            return {"role": "assistant",
                    "content": "RE repos ka jawab ye hai."}

    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    registry = skills.load_skills()
    cid = agent.ensure_conversation(db, None, "Weather show kro")
    agent.save_message(db, cid, "user", "Weather show kro")
    agent.save_message(
        db, cid, "assistant",
        "Brampton weather -2C cloudy.\n\n"
        + claim_guard.BROWSER_AGENT_OFFER_MARKER)
    result = agent.run_chat(
        db, settings, Adapter(), NEW_TASK,
        conversation_id=cid, skill_registry=registry)
    assert result["browser_agent_run_id"] is None
    assert "Started the Browser Agent" not in result["reply"]
    runs = db.query_one(
        "SELECT COUNT(*) AS n FROM browser_agent_runs")
    assert runs["n"] == 0
