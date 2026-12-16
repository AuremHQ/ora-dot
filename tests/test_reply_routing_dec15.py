"""Reply/routing fix (Dec 15 live turn 20:17-20:21 EST).

A pasted spec asked to be reviewed took 209s to first visible token:
the model searched past chats + the web (empty results), generated
5,615 tokens for a 113-char reply, and the web-fact guard rewrote 7
sentences. These tests pin: pasted-text review gets no search tools,
the guard skips pasted reviews and dedupes its replacement, chat
shows no ran/timing/steps blocks, TTFT stamps on a tool-call chunk,
and the context meter limit is the model window (reserve separate).
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, citations, context, intent_rules
from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.runs import Run

ROOT = Path(__file__).resolve().parents[1]

PASTE = (
    "Review this spec and tell me if it is correct:\n\n"
    + ("Phase 4 ships the widget with 42 seats and a Zorblax gateway. "
       "The rollout covers 7 regions in 2027. " * 30)
)


def test_pasted_text_review_detected():
    assert len(PASTE) > 1000
    assert intent_rules.pasted_text_review(PASTE) is True
    # Ask in the tail instead of the head.
    tail = ("Some pasted plan text with numbers 123 and Names. " * 40
            + "\n\nExplain this to me, sahi hai kya?")
    assert intent_rules.pasted_text_review(tail) is True


def test_pasted_text_review_negatives():
    # Short message: never a paste, whatever the verb.
    assert intent_rules.pasted_text_review("review this") is False
    assert intent_rules.pasted_text_review("") is False
    assert intent_rules.pasted_text_review(None) is False
    # Long text with no review ask in head/tail.
    assert intent_rules.pasted_text_review("word " * 600) is False
    # Explicit web ask wins: search turns stay search turns.
    web = ("Search the web and check this claim online:\n\n"
           + "Some claim text here. " * 80)
    assert intent_rules.pasted_text_review(web) is False


class CapturingAdapter:
    def __init__(self):
        self.tools_seen = None
        self.system_seen = ""

    def chat(self, messages, tools=None, model=None):
        self.tools_seen = [t["function"]["name"] for t in (tools or [])]
        self.system_seen = messages[0]["content"] if messages else ""
        return {"role": "assistant",
                "content": "The spec looks correct: 42 seats, 7 regions."}


def test_pasted_review_turn_has_no_search_tools(tmp_path):
    db = Database(tmp_path / "t.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    adapter = CapturingAdapter()
    result = agent.run_chat(db, settings, adapter, PASTE)
    assert "web_search" not in adapter.tools_seen
    assert "search_chats" not in adapter.tools_seen
    assert "pasted text" in adapter.system_seen.lower()
    assert result["actions"] == []
    assert result["facts_mismatched"] == 0
    assert "42 seats" in result["reply"]


def _web_actions():
    return [{"tool": "web_search", "args": {}, "result": {
        "ok": True, "results": [
            {"title": "Weather", "snippet": "Sunny in Brampton",
             "url": "https://example.com/w"}]}}]


def test_verify_web_facts_skips_pasted_review():
    reply = "Zorblax ships 42 seats in 2027. It covers 7 regions."
    out, facts = citations.verify_web_facts(
        reply, _web_actions(), user_message=PASTE,
        pasted_text_review=True)
    assert out == reply
    assert facts == []


def test_verify_web_facts_dedupes_consecutive_replacements():
    reply = ("Zorblax ships 42 seats. Quuxly covers 7 regions. "
             "Wobble has 99 users.")
    out, facts = citations.verify_web_facts(
        reply, _web_actions(), user_message="latest news?")
    assert out.count(citations.COULD_NOT_VERIFY_TEXT) == 1
    assert len(facts) == 3  # audit count keeps every rewritten claim


def test_verify_web_facts_still_fail_closed_for_current_facts():
    reply = "Zorblax stock is 42 dollars today."
    out, facts = citations.verify_web_facts(
        reply, _web_actions(), user_message="stock price today?")
    assert citations.COULD_NOT_VERIFY_TEXT in out
    assert len(facts) == 1


def test_chat_dom_has_no_ran_timing_steps_blocks():
    app = (ROOT / "frontend" / "src" / "App.tsx").read_text(
        encoding="utf-8")
    assert "What actually ran" not in app
    assert "Steps taken" not in app
    assert 'className="ran-note"' not in app
    assert 'className="reply-timing"' not in app
    assert 'className="trace-receipt"' not in app


def test_ttft_stamps_on_tool_call_chunk(tmp_path):
    db = Database(tmp_path / "t.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)

    seen = {}

    class ToolFirstAdapter:
        def __init__(self):
            self.calls = 0

        async def achat_stream(self, messages, tools=None, model=None):
            self.calls += 1
            if self.calls > 1:
                yield {"role": "assistant", "content": "Done listing.",
                       "tool_calls": []}
                return
            yield {"role": "assistant", "content": "",
                   "tool_calls": [{"function": {
                       "name": "list_dir",
                       "arguments": {"path": str(tmp_path)}}}]}
            # Resumed only after the agent consumed the tool-call
            # chunk: TTFT must already be stamped, before any prose.
            seen.setdefault("ttft_at_tool_chunk", run.ttft_ms)
            yield {"role": "assistant", "content": "Done listing.",
                   "tool_calls": []}

    import asyncio
    run = Run("list the folder", None, None, "ora-dot")
    result = asyncio.run(agent.run_chat_async(
        db, settings, ToolFirstAdapter(), "list the folder", run=run))
    assert seen["ttft_at_tool_chunk"] is not None
    assert run.ttft_ms is not None
    assert result["ttft_ms"] is not None


def test_context_meter_limit_is_model_window_reserve_separate():
    settings = Settings()
    assert settings.num_ctx_for("qwen3:8b") == 16384
    assert settings.num_ctx_for(
        "orcarouter/Qwen4-35B-A3B-abliterated:mix-31g") == 32768
    _, usage, _ = context.build_prompt_messages(
        "system", [{"role": "user", "content": "hi"}], "",
        num_ctx=32768, reserve_tokens=4096)
    assert usage["limit_tokens"] == 32768
    assert usage["reserve_tokens"] == 4096
