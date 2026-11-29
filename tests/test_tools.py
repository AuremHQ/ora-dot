"""Tests for tools: read/write file, list dir — each call audited.
Dot v2 (Permission Model v2): the shell is back behind the approval
gate. A shell call with no approval is refused and spawns nothing;
with an approval (direct API call = the user doing it directly) it
runs. The safety property is unchanged — nothing runs without the
user — only the mechanism changed (gate, not a ban)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import audit
from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.tools import TOOL_SCHEMAS, run_tool


def _setup(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    return db, settings


def test_shell_without_approval_spawns_nothing(tmp_path):
    """Dot v2 gate: the model asking for a shell command with no
    approval gets a refusal, audited, and no process ever spawns — a
    command that would create a file must leave nothing behind."""
    from ora_dot.gates import Gate

    db, settings = _setup(tmp_path)
    canary = tmp_path / "shell-canary.txt"
    r = run_tool(db, settings, "shell",
                 {"command": f"echo pwned > {canary}"},
                 gate=Gate.chat())
    assert r["ok"] is False
    assert "approval" in r["error"]
    assert r.get("approval_id")
    assert not canary.exists()
    ev = audit.list_events(db)[0]
    assert ev["action"] == "shell"
    assert ev["status"] == "pending"
    assert "pwned" not in ev["target"]


def test_shell_runs_with_direct_user_call(tmp_path):
    """A direct call is the user doing it directly (the /api/tools/run
    endpoint with the desktop token), so it runs — the gate is about
    Dot acting on its own, not about the user running their command."""
    db, settings = _setup(tmp_path)
    canary = tmp_path / "shell-ran.txt"
    r = run_tool(db, settings, "shell",
                 {"command": f"echo hello-ora-dot > {canary}"})
    assert r["ok"] is True
    assert r["returncode"] == 0
    assert canary.read_text().strip() == "hello-ora-dot"
    assert audit.count_events(db) == 1


def test_write_then_read_file(tmp_path):
    db, settings = _setup(tmp_path)
    w = run_tool(db, settings, "write_file",
                 {"path": "sub/note.txt", "content": "ora dot was here"})
    assert w["ok"] is True
    r = run_tool(db, settings, "read_file", {"path": "sub/note.txt"})
    assert r["ok"] is True
    # Trust & honesty (lane L): file content reaches the model wrapped
    # in UNTRUSTED markers — the text is still there, marked as data.
    assert "ora dot was here" in r["content"]
    assert r["content"].startswith("[UNTRUSTED CONTENT")
    assert r["untrusted"] is True
    assert audit.count_events(db) == 2


def test_list_dir(tmp_path):
    db, settings = _setup(tmp_path)
    (tmp_path / "a.txt").write_text("a")
    r = run_tool(db, settings, "list_dir", {"path": "."})
    assert r["ok"] is True
    assert "a.txt" in r["entries"]


def test_unknown_tool(tmp_path):
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "teleport", {})
    assert r["ok"] is False
    assert audit.count_events(db) == 1


def test_tool_schemas_cover_all_tools():
    # Every handler has a schema, and every schema has a handler —
    # the model must never be offered a tool that does not exist.
    from ora_dot.tools import _HANDLERS

    names = {t["function"]["name"] for t in TOOL_SCHEMAS}
    assert names == set(_HANDLERS)
    assert len(TOOL_SCHEMAS) == len(_HANDLERS)


def _stub_ddgs(monkeypatch, results=None, error=None):
    import ora_dot.tools as tools_mod

    def fake(query, max_results):
        if error is not None:
            raise error
        return results if results is not None else []

    monkeypatch.setattr(tools_mod, "_ddgs_text", fake)


def test_web_search_returns_top_results(tmp_path, monkeypatch):
    db, settings = _setup(tmp_path)
    _stub_ddgs(monkeypatch, results=[
        {"title": "Brampton weather", "href": "https://example.com/weather",
         "body": "Sunny, 12C. " * 100},
        {"title": "Bad link", "href": "ftp://example.com/x",
         "body": "skip me"},
        {"title": "Second", "href": "https://example.com/second",
         "body": "Cloudy."},
    ])
    r = run_tool(db, settings, "web_search",
                 {"query": "weather Brampton", "max_results": 5})
    assert r["ok"] is True
    assert len(r["results"]) == 2  # the ftp:// link is dropped
    assert r["results"][0]["url"] == "https://example.com/weather"
    assert len(r["results"][0]["snippet"]) <= 300
    assert r["results"][1]["url"] == "https://example.com/second"
    # Web snippets are outside content — marked untrusted, like
    # document snippets.
    assert r["untrusted"] is True
    assert r["untrusted_source"] == "web search"


def test_web_search_empty_query(tmp_path):
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "web_search", {"query": "   "})
    assert r["ok"] is False
    assert "query" in r["error"]


def test_web_search_backend_failure_is_plain(tmp_path, monkeypatch):
    db, settings = _setup(tmp_path)
    _stub_ddgs(monkeypatch, error=RuntimeError("all backends down"))
    r = run_tool(db, settings, "web_search", {"query": "weather"})
    assert r["ok"] is False
    assert "failed" in r["error"]


def test_web_search_runs_at_once_under_chat_gate(tmp_path, monkeypatch):
    """A read, not a change: under a chat gate it runs at once — no
    approval card, no refusal."""
    from ora_dot.gates import Gate

    db, settings = _setup(tmp_path)
    _stub_ddgs(monkeypatch, results=[
        {"title": "T", "href": "https://example.com/t", "body": "b"}])
    r = run_tool(db, settings, "web_search", {"query": "weather"},
                 gate=Gate.chat())
    assert r["ok"] is True
    assert "approval" not in r
