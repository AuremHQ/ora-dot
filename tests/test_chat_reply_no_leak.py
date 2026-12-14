"""L3 (Dec 13): the user-visible chat reply must be clean natural
text — never internal reasoning, tool JSON, or the structured-output
envelope the skill prompt asks the model for.

Video evidence: Dot showed the user
  "{I searched the web but could not verify... What actually ran:
   web_search"
Root cause: skills.structured_instruction asks for ONE JSON object,
and agent.run_chat_async saved/returned that raw model text as the
reply (sync_reply_to_structured even rewrites the JSON back in), with
no sanitizer at the final-reply boundary. Tool details belong in
`structured` / `actions` / audit / cards — not in the reply text.
The honesty content (could-not-verify, approval waiting) must survive
in clean words.
"""

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent
from ora_dot.config import Settings
from ora_dot.database import Database

COULD_NOT_VERIFY = (
    "I searched the web but could not verify that from the results "
    "I got, so I am leaving it out rather than guessing."
)

LEAK_MARKERS = (
    "What actually ran",
    "actions_taken",
    '"tool"',
    "<think",
    "</think",
    "Reasoning:",
)


def _assert_clean(reply):
    assert isinstance(reply, str) and reply.strip(), repr(reply)
    assert not reply.lstrip().startswith("{"), reply
    for marker in LEAK_MARKERS:
        assert marker not in reply, (marker, reply)


class Adapter:
    def __init__(self, reply):
        self.reply = reply

    def chat(self, messages, tools=None, model=None):
        return {"role": "assistant", "content": self.reply}


def _run(tmp_path, reply, message="search the web for spg hospitality"):
    db = Database(tmp_path / "t.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    result = asyncio.run(agent.run_chat_async(
        db, settings, Adapter(reply), message,
        skill_name="general-assistant"))
    history = agent.get_history(db, result["conversation_id"])
    return result, history


# ---- pipeline: leaked shapes through the real chat turn --------------------

def test_video_shape_malformed_brace_and_what_actually_ran(tmp_path):
    leaked = ("{" + COULD_NOT_VERIFY +
              " What actually ran: web_search}")
    result, history = _run(tmp_path, leaked)
    _assert_clean(result["reply"])
    assert "could not verify" in result["reply"]
    assert "web_search" not in result["reply"]
    # Saved history is the same clean text (no leak on reload).
    assert history[-1]["content"] == result["reply"]


def test_structured_json_envelope_rendered_as_prose(tmp_path):
    leaked = json.dumps({
        "answer": COULD_NOT_VERIFY,
        "actions_taken": ["web_search: searched for spg hospitality"],
    }, indent=2)
    result, _history = _run(tmp_path, leaked)
    _assert_clean(result["reply"])
    assert "could not verify" in result["reply"]
    assert "web_search" not in result["reply"]
    # Tool detail stays available as metadata, not reply text.
    assert result["structured"] is not None
    assert "answer" in result["structured"]


def test_truncated_json_envelope_salvages_answer(tmp_path):
    leaked = ('{"answer": "' + COULD_NOT_VERIFY +
              '", "actions_taken": ["web_search')
    result, _history = _run(tmp_path, leaked)
    _assert_clean(result["reply"])
    assert "could not verify" in result["reply"]
    assert "web_search" not in result["reply"]


def test_think_block_and_tool_json_stripped(tmp_path):
    leaked = (
        "<think>The user wants spg hospitality. I should call "
        "web_search and then summarise.</think>\n"
        + COULD_NOT_VERIFY + "\n"
        '{"tool": "web_search", "args": {"query": "spg hospitality"}, '
        '"result": {"ok": true, "results": []}}'
    )
    result, _history = _run(tmp_path, leaked)
    _assert_clean(result["reply"])
    assert "could not verify" in result["reply"]
    assert "I should call" not in result["reply"]


def test_what_actually_ran_section_dropped_prose_kept(tmp_path):
    leaked = (
        "Here is what I found about SPG Hospitality.\n\n"
        "What actually ran: web_search, browser_open\n"
        "- web_search returned 5 results\n\n"
        "Tell me if you want the booking page opened."
    )
    result, _history = _run(tmp_path, leaked)
    _assert_clean(result["reply"])
    assert "Here is what I found" in result["reply"]
    assert "booking page" in result["reply"]


def test_approval_waiting_text_preserved(tmp_path):
    reply = json.dumps({
        "answer": ("I have not changed anything yet — the step is "
                   "waiting for your approval on its card."),
        "actions_taken": [],
    })
    result, _history = _run(tmp_path, reply, message="delete the old file")
    _assert_clean(result["reply"])
    assert "waiting for your approval" in result["reply"]


def test_plain_prose_reply_unchanged(tmp_path):
    result, _history = _run(tmp_path, "Hello from the fake model.",
                            message="hi")
    assert result["reply"] == "Hello from the fake model."


def test_capability_prose_naming_tools_unchanged(tmp_path):
    # Naming a tool in a capability answer is user-facing content,
    # not a leak (existing truthfulness tests rely on it).
    text = "Yes — I can write the code with write_file and run it with shell."
    result, _history = _run(tmp_path, text, message="can you code?")
    assert result["reply"] == text


# ---- unit: the sanitizer itself ---------------------------------------------

def _sanitize(text, structured=None):
    fn = getattr(agent, "sanitize_user_reply", None)
    assert fn is not None, "agent.sanitize_user_reply missing"
    return fn(text, structured)


def test_sanitizer_reasoning_markers():
    out = _sanitize(
        "Reasoning: first I check the tool result, then answer.\n\n"
        "The shop opens at 9am.")
    _assert_clean(out)
    assert "The shop opens at 9am." in out
    assert "first I check" not in out


def test_sanitizer_fenced_json_envelope():
    out = _sanitize("```json\n" + json.dumps(
        {"summary": "Done. The page is ready.",
         "actions_taken": ["browser_open"]}) + "\n```")
    _assert_clean(out)
    assert "The page is ready." in out
    assert "browser_open" not in out


def test_sanitizer_keeps_sources_and_unverified_honesty():
    out = _sanitize(json.dumps({
        "summary": "SPG Hospitality runs hotels in Delhi.",
        "sources": ["https://example.com/spg"],
        "unverified": ["Room prices could not be verified."],
        "actions_taken": ["web_search"],
    }))
    _assert_clean(out)
    assert "https://example.com/spg" in out
    assert "could not be verified" in out
    assert "web_search" not in out


def test_sanitizer_non_skill_json_answer_untouched():
    # A JSON object the user asked for (no skill/internal keys) is
    # content, not a leak.
    text = '{"name": "spg", "rooms": 12}'
    assert _sanitize(text) == text


def test_sanitizer_all_internal_falls_back_honestly():
    out = _sanitize("<think>only reasoning, no answer</think>")
    _assert_clean(out)


def test_cancel_note_sanitizes_partial():
    note = agent.cancel_note(
        "{" + COULD_NOT_VERIFY + " What actually ran: web_search")
    assert "What actually ran" not in note
    assert "could not verify" in note
    assert not note.lstrip().startswith("{")


def test_sanitizer_approval_meaning_survives_section_drop():
    out = _sanitize(
        "Wait — nothing has changed yet.\n\n"
        "Actions taken: none, waiting for your approval on the card.")
    _assert_clean(out)
    assert "waiting for your approval" in out
