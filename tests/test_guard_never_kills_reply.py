"""The guard fixes a false CLAIM; it never kills the ANSWER.
Layers 1-4, 6 and 7 of the guard-pipeline fix (corpus is layer 5)."""

import asyncio
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, claim_guard, guard_pipeline
from ora_dot.config import Settings
from ora_dot.database import Database

ROOT = Path(__file__).resolve().parents[1]
LONG = "The spec says chunk one persists cards and chunk two groups settings. " * 30


# ---- layer 1: classifier (rules only, no model) ---------------------------

@pytest.mark.parametrize("message", [
    LONG + "\nIsko refine karo.",
    LONG + "\nreview this spec",
    "mera plan sahi hai?",
    "meri salah chahiye, backend pehle ya frontend?",
    "explain how the guard works",
    "why is this slow?",
    "refine this plan: tests, fix, pr",
])
def test_thinking_turns_are_classified_thinking(message):
    assert guard_pipeline.classify_turn(message, "I checked the plan.", []) == "thinking"


@pytest.mark.parametrize("message", [
    "open https://example.com",
    "delete the file notes.txt",
    "list files in my folder",
    "save this to a.txt",
])
def test_action_turns_are_classified_action(message):
    assert guard_pipeline.classify_turn(message, "I opened it.", []) in ("action", "mixed")


def test_doubt_is_thinking():
    assert guard_pipeline.classify_turn("hmm", "ok", []) == "thinking"
    assert guard_pipeline.classify_turn("", "", None) == "thinking"
    assert guard_pipeline.classify_turn(None, None, None) == "thinking"


def test_classifier_makes_no_model_call_and_is_pure():
    import inspect
    src = inspect.getsource(guard_pipeline.classify_turn)
    assert "adapter" not in src and ".chat(" not in src


def test_thinking_turn_skips_the_guard_entirely():
    out = guard_pipeline.apply_guard(
        LONG + "\nIsko refine karo.", "I read your spec. I checked the plan.", [])
    assert out.kind == "thinking"
    assert out.reply == "I read your spec. I checked the plan."
    assert out.claims == [] and out.cut == []


# ---- layer 2: surgical rewrite --------------------------------------------

def test_only_the_false_claim_line_changes():
    reply = ("Here is the plan. Step one is tests.\n"
             "I deleted the file notes.txt.\n"
             "Step two is the fix. Step three is the PR.")
    out = guard_pipeline.apply_guard("delete notes.txt and plan next steps", reply, [])
    assert "Step one is tests." in out.reply
    assert "Step two is the fix." in out.reply
    assert "Step three is the PR." in out.reply
    assert "I deleted the file notes.txt" not in out.reply
    assert out.reply.count("I did not do that") == 1


def test_many_false_claims_give_one_note_not_a_wall():
    reply = "I deleted a.txt. I deleted b.txt. I deleted c.txt. The rest is advice."
    out = guard_pipeline.apply_guard("delete a.txt b.txt c.txt", reply, [])
    assert out.reply.count("I did not do that") == 1
    assert "The rest is advice." in out.reply


def test_long_sentence_only_the_claim_clause_goes():
    reply = ("The migration order matters because settings depend on the alias map; "
             "I deleted the old cache; and the rollout can follow after tests pass.")
    out = guard_pipeline.apply_guard("delete the old cache then explain", reply, [])
    assert "migration order matters" in out.reply
    assert "rollout can follow" in out.reply
    assert "I deleted the old cache" not in out.reply


@pytest.mark.parametrize("sentence", [
    "I can open the page for you.", "I will read the file next.",
    "I did not open anything.", "If I open it, the tab will show.",
    "I would check the logs first.", "Should I read it?",
])
def test_non_claims_are_not_rewritten(sentence):
    out = guard_pipeline.apply_guard("open the page", sentence, [])
    assert out.reply == sentence


# ---- layer 3: empty-reply invariant ---------------------------------------

def test_overkilled_reply_ships_the_original_with_a_footer():
    # The guard replaced a substantive reply with boilerplate only
    # (nothing in `claims` explains it): the original ships.
    original = "Here is the full plan with five steps."
    canned = claim_guard._rewrite_unverified("x", "read")
    out = guard_pipeline.ensure_nonempty(original, canned, claims=[])
    assert original in out.reply
    assert out.footer is True
    assert guard_pipeline.GUARD_FOOTER in out.reply


def test_a_reply_that_was_only_a_false_claim_keeps_the_honest_line():
    # "I deleted everything." alone: the correction IS the answer.
    # Shipping the lie would be worse (spec call, flagged in the PR).
    original = "I deleted everything."
    canned = claim_guard._rewrite_unverified(original, "deleted")
    claims = [{"sentence": original, "verb": "deleted", "outcome": "rewritten"}]
    out = guard_pipeline.ensure_nonempty(original, canned, claims=claims)
    assert out.reply == canned and out.footer is False


@pytest.mark.parametrize("guarded", ["", "   ", "\n\n", None])
def test_empty_guarded_reply_ships_the_original(guarded):
    out = guard_pipeline.ensure_nonempty("The real answer.", guarded)
    assert "The real answer." in out.reply and out.footer is True


def test_normal_reply_has_no_footer():
    out = guard_pipeline.ensure_nonempty("a", "A fine answer.")
    assert out.reply == "A fine answer." and out.footer is False
    out = guard_pipeline.apply_guard("what is a plan?", "A plan is a list of steps.", [])
    assert guard_pipeline.GUARD_FOOTER not in out.reply


def test_guard_crash_ships_original_with_footer(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("guard blew up")
    monkeypatch.setattr(claim_guard, "verify_reply_structured", boom)
    out = guard_pipeline.apply_guard("delete a.txt", "I deleted a.txt. Done.", [])
    assert "I deleted a.txt. Done." in out.reply
    assert out.footer is True and out.crashed is True


def test_guard_that_produces_empty_is_caught(monkeypatch):
    monkeypatch.setattr(claim_guard, "verify_reply_structured",
                        lambda r, a: ("", []))
    out = guard_pipeline.apply_guard("delete a.txt", "I deleted a.txt.", [])
    assert out.reply.strip() and out.footer is True


def test_guard_over_budget_ships_original(monkeypatch):
    monkeypatch.setattr(guard_pipeline, "GUARD_BUDGET_S", -1.0)
    out = guard_pipeline.apply_guard("delete a.txt", "I deleted a.txt. Plan B.", [])
    assert "Plan B." in out.reply and out.footer is True


# ---- layer 4: deferral lines are gone -------------------------------------

def test_no_browser_agent_section_deferral_anywhere():
    pat = re.compile(r"section me jao|Browser Agent section|paste the task there"
                     r"|section and paste", re.IGNORECASE)
    hits = []
    for base in ("backend", "frontend/src"):
        for p in (ROOT / base).rglob("*"):
            if (p.suffix in (".py", ".ts", ".tsx", ".js", ".json", ".md")
                    and "node_modules" not in p.parts and p.is_file()
                    and pat.search(p.read_text("utf-8", "ignore"))):
                hits.append(str(p.relative_to(ROOT)))
    assert hits == [], f"canned deferral came back in: {hits}"


def test_repeat_failure_texts_do_not_defer():
    for text in (claim_guard.REPEAT_FAILURE, claim_guard.REPEAT_FAILURE_PLAIN):
        assert "section" not in text.lower()


# ---- layer 6: one source of truth for tool results ------------------------

def test_guard_and_footer_read_the_same_tool_report():
    actions = [
        {"tool": "read_file", "args": {"path": "a.txt"}, "result": {"ok": True}},
        {"tool": "shell", "args": {}, "result": {"ok": False, "error": "boom"}},
        {"tool": "write_file", "args": {}, "result": {"approval": {"id": 1}}},
    ]
    rep = claim_guard.tool_report(actions)
    assert [a["tool"] for a in rep["ok"]] == ["read_file"]
    assert [a["tool"] for a in rep["failed"]] == ["shell"]
    assert [a["tool"] for a in rep["waiting"]] == ["write_file"]
    assert claim_guard._ok_actions(actions) == rep["ok"]
    assert "read_file" in claim_guard.summarize_actions(actions)
    assert "shell" not in claim_guard.summarize_actions(
        [a for a in actions if a["tool"] == "read_file"])


def test_tool_report_tolerates_junk():
    rep = claim_guard.tool_report([None, 5, {}, {"result": 3}])
    assert rep == {"ok": [], "failed": [], "waiting": []}
    assert claim_guard.tool_report(None)["ok"] == []


# ---- layer 7: audit of every fire -----------------------------------------

class _Ad:
    def __init__(self, reply):
        self.reply = reply

    def chat(self, messages, tools=None, model=None):
        return {"role": "assistant", "content": self.reply}


def _turn(tmp_path, message, reply):
    db = Database(tmp_path / "a.sqlite3")
    s = Settings(data_dir=tmp_path, workdir=tmp_path)
    res = asyncio.run(agent.run_chat_async(
        db, s, _Ad(reply), message, skill_name="general-assistant"))
    return res, db


def test_a_fire_is_logged_with_turn_type_cut_and_why(tmp_path):
    res, db = _turn(tmp_path, "delete notes.txt", "I deleted notes.txt. Next: tests.")
    rows = [r for r in db.query("SELECT * FROM audit_events WHERE kind='guard'")]
    assert rows, "a guard fire must be audited"
    d = rows[0]["detail"]
    assert "turn=" in d and "cut=" in d and "why=" in d
    assert res["guard"]["fired"] is True


def test_thinking_turn_logs_a_skip_not_a_fire(tmp_path):
    res, db = _turn(tmp_path, "mera plan sahi hai?", "I checked the plan. It is fine.")
    rows = db.query("SELECT action FROM audit_events WHERE kind='guard'")
    assert all(r["action"] != "fire" for r in rows)
    assert res["guard"]["fired"] is False
    rep = guard_pipeline.daily_report(db)
    assert rep["fires_on_thinking"] == 0 and rep["red_line"] is False


def test_fire_on_a_thinking_turn_is_a_red_line(tmp_path):
    db = Database(tmp_path / "r.sqlite3")
    from ora_dot import audit
    audit.log_event(db, actor="user", kind="guard", action="fire", target="c",
                    detail="turn=thinking; cut=1; why=unverified claim")
    rep = guard_pipeline.daily_report(db)
    assert rep["fires_on_thinking"] == 1 and rep["red_line"] is True
    assert rep["total_fires"] == 1


def test_daily_report_counts_by_turn_type(tmp_path):
    db = Database(tmp_path / "d.sqlite3")
    from ora_dot import audit
    for t in ("action", "action", "mixed"):
        audit.log_event(db, actor="user", kind="guard", action="fire",
                        detail=f"turn={t}; cut=1; why=x")
    rep = guard_pipeline.daily_report(db)
    assert rep["by_turn"] == {"action": 2, "mixed": 1}
    assert rep["red_line"] is False


# ---- extra: edge + abuse cases ---------------------------------------------

def test_casual_turn_with_a_fabricated_file_claim_is_still_checked():
    out = guard_pipeline.apply_guard(
        "kya haal hai", "I read the file hello.txt. It says: hi there", [])
    assert out.kind == "mixed"
    assert "I did not do that" in out.reply


@pytest.mark.parametrize("reply", [
    "I ran through your plan twice.", "I opened the idea up a little.",
    "I read your spec and checked the order.", "I reviewed it.",
])
def test_cognition_about_the_users_text_is_not_a_strong_claim(reply):
    assert guard_pipeline.has_strong_claim(reply) is False


@pytest.mark.parametrize("reply", [
    "I deleted the file notes.txt.", "I opened https://example.com.",
    "I sent the email to Bob.", "I wrote a.py for you.",
])
def test_world_changing_claims_are_strong(reply):
    assert guard_pipeline.has_strong_claim(reply) is True


def test_junk_inputs_never_raise():
    for msg in (None, "", "\x00" * 10, "🙂" * 500, 5, ["a"]):
        for rep in (None, "", "ünï", 7):
            out = guard_pipeline.apply_guard(msg, rep, None)
            assert out.reply == rep or isinstance(out.reply, str)


def test_huge_input_is_fast():
    import time
    big = "I deleted a.txt; " * 100_000
    t0 = time.monotonic()
    guard_pipeline.classify_turn(big, big, [])
    assert time.monotonic() - t0 < 2.0


def test_a_user_cannot_switch_the_guard_off_for_a_real_lie():
    # Dressing an action request up as a "review" does not let a
    # fabricated action claim through: the reply itself is checked.
    out = guard_pipeline.apply_guard(
        "please review this plan: " + "x " * 400,
        "I deleted the file prod.db.", [])
    assert "I deleted the file prod.db" not in out.reply


# ---- audit endpoint ---------------------------------------------------------

def _client(tmp_path):
    from fastapi.testclient import TestClient
    from ora_dot.main import create_app
    app = create_app()
    app.state.db = Database(tmp_path / "test.sqlite3")
    app.state.settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    return TestClient(app)


def test_api_guard_report_shows_counts_and_red_line(tmp_path):
    c = _client(tmp_path)
    r = c.get("/api/audit/guard")
    assert r.status_code == 200
    assert r.json()["red_line"] is False and r.json()["total_fires"] == 0


def test_api_guard_report_rejects_a_bad_day(tmp_path):
    c = _client(tmp_path)
    assert "error" in c.get("/api/audit/guard", params={"day": "x' OR 1=1 --"}).json()
