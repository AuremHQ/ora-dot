"""F3 channel separation (Truth Pack, 2026-12-17).

Meta/footer do channel me bantta hai:
- user-visible whitelist: timing, what ran, source card.
- internal-only: checked:... line, strike/artifact internals, debug,
  capability-audit. Ye body me ZERO, audit/debug log me mojood.

S2 fixture: image par jhootha "ability nahi" wala reply checked line
ke saath aata tha — ab body saaf, checked line audit me.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT))

from ora_dot import channel_separation as cs

CHECKED = "checked: shell ✓, browser ✓, github ✗, github-mcp ✗, vision ✓"


# Classification -------------------------------------------------------

def test_meta_whitelist_user_visible():
    for key in ("timing", "total_ms", "ttft_ms", "what_ran",
                "actions", "source_card", "citations", "web_sources"):
        assert cs.classify_meta(key) == "user_visible", key


def test_meta_internal_only():
    for key in ("checked_line", "capability_check", "capability_audit",
                "debug", "strike", "strikes", "artifact",
                "artifact_internals", "trace", "reasoning"):
        assert cs.classify_meta(key) == "internal_only", key
    # Unknown meta default internal — whitelist hi bahar jata hai.
    assert cs.classify_meta("kuch_bhi_naya") == "internal_only"


# Sanitizer unit -------------------------------------------------------

def test_internal_lines_stripped_body_zero():
    reply = (
        "Repo scan ka rasta hai: shell se clone/read hoga.\n"
        f"{CHECKED}\n"
        "debug: route=shell/github strikes=2\n"
        "capability-audit: false_claim=true\n"
        "strike: 1/3 artifact: tmp_9f2 sha=abc123\n"
        "Kaam approval card se hoga.")
    body, internal = cs.split_internal_lines(reply)
    assert "checked:" not in body
    assert "debug:" not in body
    assert "capability-audit" not in body
    assert "strike" not in body
    assert "artifact" not in body
    assert "Repo scan ka rasta hai" in body
    assert "approval card" in body
    assert CHECKED in internal
    assert len(internal) == 4


def test_whitelist_footer_lines_survive():
    reply = ("Jawab ye hai.\n"
             "⏱ 3.2s\n"
             "What ran: shell, web_search\n"
             "Sources: https://example.com/page")
    body, internal = cs.split_internal_lines(reply)
    assert body == reply
    assert internal == []


def test_prose_mentioning_checked_or_debug_survives():
    reply = ("Maine plan checked kiya, debug wala hissa bhi dekha.\n"
             "Checked: ye wala point sahi hai, aage badho.")
    body, internal = cs.split_internal_lines(reply)
    assert body == reply
    assert internal == []


def test_fenced_code_never_stripped():
    reply = ("Code ye hai:\n```python\n"
             "# debug: yahan print lagao\n"
             "checked = True\n```\nBas.")
    body, internal = cs.split_internal_lines(reply)
    assert body == reply
    assert internal == []


def test_inline_trailing_checked_segment_stripped():
    reply = f"Ability nahi hai is kaam ki. {CHECKED}"
    body, internal = cs.split_internal_lines(reply)
    assert "checked:" not in body
    assert "Ability nahi hai" in body
    assert internal == [CHECKED]


def test_empty_and_none_safe():
    assert cs.split_internal_lines("") == ("", [])
    assert cs.split_internal_lines(None) == ("", [])


# Agent end-to-end: S1/S2 fixture, body ZERO + audit mojood ------------

class _FakeAdapter:
    def __init__(self, reply):
        self.reply = reply

    def chat(self, messages, tools=None, model=None):
        return {"role": "assistant", "content": self.reply}


def _setup(tmp_path):
    from ora_dot.config import Settings
    from ora_dot.database import Database
    return (Database(tmp_path / "test.sqlite3"),
            Settings(data_dir=tmp_path, workdir=tmp_path))


def _audit_details(db):
    rows = db.query("SELECT kind, detail FROM audit_events")
    return [(r["kind"], r["detail"] or "") for r in rows]


def test_agent_s1_checked_line_body_zero_audit_me_mojood(tmp_path):
    from ora_dot import agent
    db, settings = _setup(tmp_path)
    adapter = _FakeAdapter(
        "GitHub repo scan karne ke tools nahi. GitHub par login karo "
        "ya shell use karo. Kya ijazat hai?")
    result = agent.run_chat(
        db, settings, adapter, "GitHub repo scan karo, code check karo",
        skill_name="general-assistant")
    assert "checked:" not in result["reply"].lower()
    assert "tools nahi" not in result["reply"].lower()
    details = _audit_details(db)
    assert any("checked: shell" in d for _k, d in details), details
    # Internal-only meta result envelope me nahi jata.
    assert "checked_line" not in result["capability_check"]
    # Whitelist envelope: sirf timing / what ran / source card.
    assert set(result["meta"]) == {"timing_ms", "what_ran", "sources"}


def test_agent_s2_model_internal_lines_body_zero_audit_me(tmp_path):
    from ora_dot import agent
    db, settings = _setup(tmp_path)
    adapter = _FakeAdapter(
        "Image dekhne ki ability nahi hai.\n"
        f"{CHECKED}\n"
        "debug: vision route skip, strike=1")
    result = agent.run_chat(
        db, settings, adapter, "ye image dekho, kya hai isme",
        skill_name="general-assistant")
    body = result["reply"].lower()
    assert "checked:" not in body
    assert "debug:" not in body
    assert "strike" not in body
    details = _audit_details(db)
    assert any("checked: shell" in d for _k, d in details), details
    assert any("debug: vision route skip" in d for _k, d in details), \
        details
