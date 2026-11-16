"""Tests for the agent loop with a fake model adapter (no Ollama needed).

The fake model first asks the agent to run a shell command, then answers.
We check: the tool ran, the reply came back, and the audit log has both
the tool call and the chat reply.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, audit
from ora_dot.config import Settings
from ora_dot.database import Database


class FakeAdapter:
    def __init__(self):
        self.calls = 0

    def chat(self, messages, tools=None, model=None):
        self.calls += 1
        if self.calls == 1:
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"function": {"name": "shell",
                                  "arguments": {"command": "echo tool-ran-ok"}}}
                ],
            }
        return {"role": "assistant", "content": "The command printed tool-ran-ok."}


class SilentAdapter:
    def chat(self, messages, tools=None, model=None):
        return {"role": "assistant", "content": "Hello from the fake model."}


def test_agent_runs_tool_then_answers(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    result = agent.run_chat(db, settings, FakeAdapter(), "run echo and tell me")
    assert "tool-ran-ok" in result["reply"]
    assert len(result["actions"]) == 1
    assert result["actions"][0]["tool"] == "shell"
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
