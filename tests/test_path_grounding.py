"""Path/tool grounding: model must not invent foreign paths or tools.

Regression for 2026-12-15 screenshot: Dot tried /home/michal/...,
C:\\Users\\msand and an unknown "Bash" tool. Root cause: the system
prompt never told the model this machine's real home/workdir or the
exact tool names, and tool errors gave no way back.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent
from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.tools import run_tool


def _setup(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    return db, settings


def test_machine_context_names_real_paths_and_tools(tmp_path):
    _, settings = _setup(tmp_path)
    text = agent.machine_context_text(settings, ["shell", "read_file", "list_dir"])
    assert str(tmp_path) in text
    assert "shell" in text and "read_file" in text and "list_dir" in text
    assert "Never invent" in text
    assert "list_dir" in text  # unsure -> list first


def test_unknown_tool_error_suggests_real_tool(tmp_path):
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "Bash", {"command": "echo hi"})
    assert r["ok"] is False
    assert "shell" in r["error"]


def test_missing_path_error_suggests_listing_workdir(tmp_path):
    db, settings = _setup(tmp_path)
    r = run_tool(db, settings, "read_file",
                 {"path": "/home/someoneelse/loop/agents/x.py"})
    assert r["ok"] is False
    assert "list_dir" in r["error"]
    assert str(tmp_path) in r["error"]
