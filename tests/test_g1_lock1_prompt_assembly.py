"""G1 Lock 1: member prompt me owner data kabhi nahi.

Member chat owner-scope agent ko jaati thi: approved memory, profile,
documents/notes list, custom instructions, machine context, connected
services aur owner tools prompt me ghus sakte the. Ye test Lock 1 ke
helper + wiring ko prove karta hai (agent.py partial tree me import
nahi hota, isliye uski wiring source-check se, baaki real objects se).
"""
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import multiuser  # noqa: E402
from ora_dot.agent_double_lock import (  # noqa: E402
    MEMBER_ALLOWED_TOOLS,
    filter_tools_for_ctx,
    member_system_block,
    tool_allowed_for_ctx,
)
from ora_dot.user_wall import UserContext  # noqa: E402

MEMBER = UserContext("7", "user")
OWNER = UserContext("1", "owner")
ROOT = Path(__file__).resolve().parents[1]


def test_member_block_only_own_items_owner_dropped():
    items = [
        {"user_id": "7", "content": "member note: mera secret plan"},
        {"user_id": "1", "content": "OWNER MEMORY: Teji ka ghar ka pata"},
        {"user_id": "9", "content": "dusre member ki chat"},
    ]
    block = member_system_block(MEMBER, items)
    assert "mera secret plan" in block
    assert "OWNER MEMORY" not in block
    assert "dusre member" not in block
    assert "user_id: 7" in block


def test_member_tools_only_allowlist():
    all_tools = ["web_search", "read_file", "list_dir", "search_chats",
                 "search_documents", "search_notes", "browser_open",
                 "shell_run", "forge_skill", "credential_get",
                 "mcp__gmail__send"]
    kept = filter_tools_for_ctx(MEMBER, all_tools)
    assert kept == ["web_search"]
    assert set(kept) <= MEMBER_ALLOWED_TOOLS
    assert filter_tools_for_ctx(OWNER, all_tools) == all_tools
    assert tool_allowed_for_ctx(MEMBER, "read_file") is False
    assert tool_allowed_for_ctx(MEMBER, "web_search") is True
    assert tool_allowed_for_ctx(OWNER, "read_file") is True


def test_member_prompt_items_own_notes_only(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    db_path = tmp_path / "ora.sqlite3"
    app = FastAPI()
    state = multiuser.install(app, db_path=db_path, data_dir=tmp_path,
                              secure_cookie=False)
    conn = sqlite3.connect(str(db_path))
    conn.executemany(
        "INSERT INTO mu_notes (user_id, title, body, created_at)"
        " VALUES (?,?,?,?)",
        [("7", "mera note", "member body", "2026-12-16"),
         ("1", "owner note", "OWNER BODY SECRET", "2026-12-16")])
    conn.commit(); conn.close()
    req = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(multiuser=state)),
        state=SimpleNamespace(user={"id": 7, "role": "member"}))
    items = multiuser.member_prompt_items(req)
    text = " ".join(i["content"] for i in items)
    assert "member body" in text
    assert "OWNER BODY SECRET" not in text
    assert all(i["user_id"] == "7" for i in items)
    # Owner / desktop: koi member scope nahi
    req.state.user = {"id": 1, "role": "owner"}
    assert multiuser.member_ctx_for_request(req) is None
    req.state.user = None
    assert multiuser.member_ctx_for_request(req) is None


def test_agent_and_api_wiring_source():
    agent = (ROOT / "backend/ora_dot/agent.py").read_text()
    api = (ROOT / "backend/ora_dot/api/__init__.py").read_text()
    # Member scope agent tak pahuncha, owner context sources band
    assert "member_ctx" in agent and "member_system_block" in agent
    assert "filter_tools_for_ctx" in agent
    assert "tool_allowed_for_ctx" in agent  # invented tool bhi band
    assert "mu_member_ctx" in api and "member_prompt_items" in api


def test_mu_notes_merge_path_idempotent(tmp_path):
    import pytest
    from ora_dot.user_wall import MigrationError, merge_mu_notes_into_notes
    conn = sqlite3.connect(str(tmp_path / "db.sqlite3"))
    conn.executescript(
        "CREATE TABLE notes (id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " title TEXT NOT NULL, body TEXT NOT NULL DEFAULT '',"
        " tags TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,"
        " updated_at TEXT NOT NULL);"
        "CREATE TABLE mu_notes (id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " user_id TEXT NOT NULL, title TEXT NOT NULL DEFAULT '',"
        " body TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);"
        "INSERT INTO mu_notes VALUES (1,'7','mera','body','2026-12-16');")
    # notes.user_id bina merge refuse
    with pytest.raises(MigrationError):
        merge_mu_notes_into_notes(conn, tmp_path / "b1.sqlite3")
    conn.execute("ALTER TABLE notes ADD COLUMN user_id TEXT")
    out = merge_mu_notes_into_notes(conn, tmp_path / "b2.sqlite3")
    assert out["merged"] == 1 and out["notes_after"] == 1
    row = conn.execute("SELECT title, user_id FROM notes").fetchone()
    assert row == ("mera", "7")
    # dobara = duplicate nahi
    out2 = merge_mu_notes_into_notes(conn, tmp_path / "b3.sqlite3")
    assert out2["merged"] == 0
    assert conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0] == 1
