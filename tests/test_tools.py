"""Tests for tools: read/write file, list dir — each call audited.
The shell tool is disabled (P0 fix): its tests assert refusal, not use."""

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


def test_shell_is_disabled_no_process_spawns(tmp_path):
    """P0 fix: the shell tool is disabled. A call is refused, audited,
    and no process ever spawns — a command that would create a file
    must leave nothing behind."""
    db, settings = _setup(tmp_path)
    canary = tmp_path / "shell-canary.txt"
    r = run_tool(db, settings, "shell",
                 {"command": f"echo pwned > {canary}"})
    assert r["ok"] is False
    assert "disabled" in r["error"]
    assert not canary.exists()
    ev = audit.list_events(db)[0]
    assert ev["action"] == "shell"
    assert ev["status"] == "failed"
    assert "pwned" not in ev["target"]


def test_shell_disabled_by_name_only(tmp_path):
    """Even a harmless command is refused: the tool is gone, not
    restricted to a safe list."""
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "shell", {"command": "echo hello-ora-dot"})
    assert r["ok"] is False
    assert "disabled" in r["error"]
    assert audit.count_events(db) == 1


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
