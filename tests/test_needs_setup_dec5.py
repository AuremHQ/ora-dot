"""A task that needs a service that is not connected must say so in the
chat result (a structured needs_setup entry the UI turns into a button),
not only in prose that sends the user hunting through the sidebar."""

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent
from ora_dot.config import Settings
from ora_dot.database import Database


def _ctx(tmp_path):
    return (Database(tmp_path / "t.sqlite3"),
            Settings(data_dir=tmp_path, workdir=tmp_path))


class ToolThenText:
    def __init__(self, tool, args, text="done"):
        self.n = 0
        self.tool, self.args, self.text = tool, args, text

    def chat(self, messages, tools=None, model=None):
        self.n += 1
        if self.n == 1:
            return {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": self.tool, "arguments": self.args}}]}
        return {"role": "assistant", "content": json.dumps(
            {"answer": self.text, "actions_taken": []})}


def _run(tmp_path, adapter, msg, skill):
    db, settings = _ctx(tmp_path)
    return asyncio.run(agent.run_chat_async(
        db, settings, adapter, msg, skill_name=skill))


def test_gmail_not_connected_yields_needs_setup(tmp_path):
    r = _run(tmp_path, ToolThenText("gmail_search", {"query": "is:unread"}),
             "check my gmail inbox", "email-assistant")
    ns = r["needs_setup"]
    assert [e["service"] for e in ns] == ["gmail"]
    assert ns[0]["section"] == "connectors"
    assert ns[0]["label"]


def test_needs_setup_is_deduplicated(tmp_path):
    class Twice(ToolThenText):
        def chat(self, messages, tools=None, model=None):
            self.n += 1
            if self.n <= 2:
                return {"role": "assistant", "content": "", "tool_calls": [
                    {"function": {"name": "gmail_search",
                                  "arguments": {"query": "x"}}}]}
            return {"role": "assistant", "content": "ok"}
    r = _run(tmp_path, Twice("", {}), "check my gmail", "email-assistant")
    assert len(r["needs_setup"]) == 1


def test_no_needs_setup_for_an_ordinary_turn(tmp_path):
    class Plain:
        def chat(self, messages, tools=None, model=None):
            return {"role": "assistant", "content": "hello"}
    r = _run(tmp_path, Plain(), "what is 2+2", "general-assistant")
    assert r["needs_setup"] == []


def test_failed_tool_for_other_reasons_is_not_a_setup_card(tmp_path):
    r = _run(tmp_path, ToolThenText("read_file", {"path": "/no/such/file"}),
             "read a file", "general-assistant")
    assert r["needs_setup"] == []


def test_helper_ignores_garbage_and_untrusted_text():
    assert agent.needs_setup_from_actions(None) == []
    assert agent.needs_setup_from_actions([None, 5, {"result": None},
                                           {"result": {"error": None}}]) == []
    # Text the page/model controls cannot mint a card for another service.
    acts = [{"tool": "browser_read",
             "result": {"ok": False, "error": "gmail not connected", "text": "x"}}]
    assert agent.needs_setup_from_actions(acts) == []
    acts = [{"tool": "gmail_search",
             "result": {"ok": False, "error": "gmail not connected — connect"}}]
    assert agent.needs_setup_from_actions(acts)[0]["service"] == "gmail"
