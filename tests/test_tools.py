"""Tests for tools: shell, read/write file, list dir — each call audited."""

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


def test_shell_echo(tmp_path):
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "shell", {"command": "echo hello-ora-dot"})
    assert r["ok"] is True
    assert "hello-ora-dot" in r["output"]
    assert audit.count_events(db) == 1


def test_shell_failure_audited(tmp_path):
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "shell", {"command": "exit 3"})
    assert r["ok"] is False
    ev = audit.list_events(db)[0]
    assert ev["status"] == "failed"


def test_write_then_read_file(tmp_path):
    db, settings = _setup(tmp_path)
    w = run_tool(db, settings, "write_file",
                 {"path": "sub/note.txt", "content": "ora dot was here"})
    assert w["ok"] is True
    r = run_tool(db, settings, "read_file", {"path": "sub/note.txt"})
    assert r["ok"] is True
    assert r["content"] == "ora dot was here"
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
