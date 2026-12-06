"""Tests for the agent loop with a fake model adapter (no Ollama needed).

The fake model first asks the agent to read a file, then answers.
We check: the tool ran, the reply came back, and the audit log has both
the tool call and the chat reply.

(The first version of this test used the shell tool; the P0 security
fix disabled shell, so the loop is now proven with read_file. The
shell-refusal path is covered in test_p0_security.py. Dot v2 put the
shell back behind the approval gate — see test_v2_gates.py.)
"""

import contextlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, audit
from ora_dot.config import Settings
from ora_dot.database import Database


class FakeAdapter:
    def __init__(self, filename):
        self.calls = 0
        self.filename = filename

    def chat(self, messages, tools=None, model=None):
        self.calls += 1
        if self.calls == 1:
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"function": {"name": "read_file",
                                  "arguments": {"path": self.filename}}}
                ],
            }
        return {"role": "assistant", "content": "The file says tool-ran-ok."}


class SilentAdapter:
    def chat(self, messages, tools=None, model=None):
        return {"role": "assistant", "content": "Hello from the fake model."}


def test_agent_runs_tool_then_answers(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    (tmp_path / "note.txt").write_text("tool-ran-ok", encoding="utf-8")
    result = agent.run_chat(db, settings, FakeAdapter("note.txt"),
                            "read the note and tell me")
    assert "tool-ran-ok" in result["reply"]
    assert len(result["actions"]) == 1
    assert result["actions"][0]["tool"] == "read_file"
    assert result["actions"][0]["result"]["ok"] is True
    kinds = [e["kind"] for e in audit.list_events(db, limit=10)]
    assert "tool" in kinds and "chat" in kinds


def test_agent_plain_chat_no_tools(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    result = agent.run_chat(db, settings, SilentAdapter(), "hi")
    assert result["reply"] == "Hello from the fake model."
    assert result["actions"] == []
    # Conversation + messages survive in the DB.
    history = agent.get_history(db, result["conversation_id"])
    assert [m["role"] for m in history] == ["user", "assistant"]


def test_agent_model_down_fails_plainly(tmp_path):
    from ora_dot.models import OllamaError

    class DownAdapter:
        def chat(self, messages, tools=None, model=None):
            raise OllamaError("cannot reach Ollama")

    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    result = agent.run_chat(db, settings, DownAdapter(), "hi")
    assert "could not reach the local model" in result["reply"].lower()
    assert audit.list_events(db)[0]["status"] == "failed"


class RefusingThenSearchingAdapter:
    """First refuses the live question; after the backend searches
    once, answers from the search results with the link."""

    def __init__(self):
        self.calls = 0

    def chat(self, messages, tools=None, model=None):
        self.calls += 1
        if self.calls == 1:
            return {"role": "assistant",
                    "content": "I can't check the weather outside, but "
                               "you can use a weather app or website!"}
        # Second call: the search results arrived as a tool message.
        url = ""
        for m in reversed(messages):
            if m.get("role") == "tool":
                _missing = object()
                data = _missing
                with contextlib.suppress(ValueError):
                    data = json.loads(m.get("content", "") or "{}")
                if data is _missing:
                    continue
                results = data.get("results") or []
                if results:
                    url = results[0].get("url", "")
                break
        return {"role": "assistant",
                "content": f"It is sunny in Brampton today. Source: {url}"}


def test_agent_refusal_triggers_web_search_retry(tmp_path, monkeypatch):
    """The no-refusal lane, end to end: a refusal with no search in
    the turn triggers one backend search, and the retried answer
    carries the real source link — never "I can't check"."""
    import ora_dot.tools as tools_mod

    monkeypatch.setattr(tools_mod, "_ddgs_text", lambda q, m: [
        {"title": "Brampton weather",
         "href": "https://example.com/weather-brampton",
         "body": "Sunny, 12C."}])
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    result = agent.run_chat(db, settings, RefusingThenSearchingAdapter(),
                            "hows the weather outside")
    assert "can't check" not in result["reply"].lower()
    assert "https://example.com/weather-brampton" in result["reply"]
    assert any(a["tool"] == "web_search" for a in result["actions"])
    assert result["web_sources"] == ["https://example.com/weather-brampton"]
    assert result["web_sources_invalid"] == []
