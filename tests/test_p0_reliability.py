"""P0 reliability patch — new tests (added, never weakening existing ones).

(a) casual "Hi dot" -> casual-chat, 0 tools, missing_evidence=False.
(b) document query miss -> missing_evidence=True.
(c) a FAILED browser approval is NOT replayed by find_executed
    (a succeeded one IS, with its stored result).
(d) create_app() route-count guard — a dropped router fails CI.

Plus: v8 migration on a pre-existing v6 database, browser_close no
longer gated, DOM-enriched approval descriptions, the credential
checkbox flag (model allow_credentials never authorises a fill),
scheduler default True with ORA_DOT_SCHEDULER=0 off, local.env.
"""

import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, browser, citations, gates, skills, tools
from ora_dot.config import Settings
from ora_dot.database import Database

# --- helpers ---------------------------------------------------------------

class _PlainAdapter:
    """Fake model: one plain reply, records the tools it was offered."""

    def __init__(self, reply="Hello! How can I help?"):
        self.reply = reply
        self.seen_tools = None
        self.system_prompt = ""

    def chat(self, messages, tools=None, model=None):
        self.seen_tools = {t["function"]["name"] for t in (tools or [])}
        self.system_prompt = (messages or [{}])[0].get("content", "")
        return {"role": "assistant", "content": self.reply}


class _FakeDriver:
    """Stands in for the browser driver: describes one element, never
    launches a browser."""

    def __init__(self):
        self.described = []

    def describe(self, selector):
        self.described.append(selector)
        return {"ok": True,
                "element": {"tag": "BUTTON", "text": "Sign in",
                            "aria_label": "", "href": ""},
                "url": "https://example.com/login",
                "title": "Sign in - Example"}

    def status(self):
        return {"ok": True, "running": True,
                "url": "https://example.com/login", "title": "Sign in"}


def _setup(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    return db, settings


# --- (a) casual chat -------------------------------------------------------

def test_casual_hi_dot_zero_tools_no_missing_evidence(tmp_path):
    registry = skills.load_skills()
    assert skills.match_skill("Hi dot", registry).name == "casual-chat"
    assert registry["casual-chat"].tools == []
    db, settings = _setup(tmp_path)
    adapter = _PlainAdapter()
    result = agent.run_chat(db, settings, adapter, "Hi dot",
                            skill_registry=registry)
    assert result["skill"] == "casual-chat"
    assert adapter.seen_tools == set()
    assert result["missing_evidence"] is False
    # No citation instruction, no document list on a casual turn.
    assert "cite the passage IDs" not in adapter.system_prompt
    assert "Documents in the store" not in adapter.system_prompt


def test_casual_skill_allows_empty_tools_rejects_none(tmp_path):
    good = {
        "name": "casual-chat", "description": "ok", "keywords": [],
        "tools": [], "system_prompt": "chat",
        "output_fields": [{"name": "answer", "type": "string",
                           "description": "x"}],
    }
    skill = skills.parse_skill(dict(good), "casual-chat.json")
    assert skill.tools == []
    import pytest
    with pytest.raises(skills.SkillError):
        skills.parse_skill(dict(good, tools=None), "casual-chat.json")
    with pytest.raises(skills.SkillError):
        skills.parse_skill(dict(good, tools="read_file"), "casual-chat.json")


def test_general_assistant_tools_include_gated_user_tools():
    """general-assistant is the FALLBACK for arbitrary plain-chat
    requests, so (G32, v2, 2026-11-26) it carries the user-facing
    tools as well as the eight core ones: shell, delete_file, and
    the six GUI tools. Those reach the approval gate — change on
    ask, delete = confirm twice — instead of being refused outright,
    which would make plain-chat shell/delete/GUI impossible. The
    gate, not the allowlist, decides them. (Was
    test_general_assistant_has_eight_core_tools; the eight core
    tools are unchanged and still first in the list.)"""
    registry = skills.load_skills()
    assert registry["general-assistant"].tools == [
        "read_file", "write_file", "list_dir", "remember",
        # Spec change (Teji, 2026-12-16): Dot may ask for a token / PAT
        # / API key through a chat card. The tool holds no secret.
        "request_credential",
        # Spec change (Teji, 2026-12-16, AR-4): read tool that tells the
        # model what happened to an approval card.
        "approval_status",
        "search_documents", "search_notes",
        # Phase 10 (spec change): cross-chat memory option (b) — the
        # model may SEARCH past chats by calling this tool; nothing
        # is loaded automatically.
        "search_chats",
        "browser_open", "browser_read",
        "web_search",
        "shell", "delete_file",
        "gui_move", "gui_click", "gui_double_click",
        "gui_scroll", "gui_type", "gui_key",
        "github_list_repos", "github_get_repo",
        # Spec change (2026-12-16): batch repo scan tool.
        "github_scan_repo",
        "github_set_repo_visibility",
        # Phase 5 (spec change): chat gets the browser hands.
        "browser_snapshot", "browser_wait", "browser_click", "browser_fill",
        "browser_download", "browser_screenshot", "browser_close",
        # Spec change (2026-12-16): attached images via OCR/VLM.
        "vision_read_image",
    ]


# --- (b) document miss -----------------------------------------------------

def test_document_query_miss_is_missing_evidence(tmp_path):
    db, settings = _setup(tmp_path)
    adapter = _PlainAdapter(
        reply=json.dumps({
            "summary": "Selected documents mein nahi mila",
            "key_points": [], "open_questions": [],
        }))
    # document-summarize with no search at all: the answer itself
    # says the evidence is missing.
    result = agent.run_chat(
        db, settings, adapter, "summarize this document",
        skill_name="document-summarize",
        skill_registry=skills.load_skills())
    assert result["skill"] == "document-summarize"
    assert result["missing_evidence"] is True


def test_missing_evidence_needs_rag_mode():
    # Same words, no RAG mode: a casual turn never raises the flag.
    assert citations.is_missing_evidence(
        "Selected documents mein nahi mila", "casual-chat", set(),
        rag_mode=False) is False
    assert citations.is_missing_evidence(
        "Selected documents mein nahi mila", "document-summarize",
        set(), rag_mode=True) is True
    # Document skill, no passages, no citations: the miss branch.
    assert citations.is_missing_evidence(
        "I found nothing.", "document-summarize", set(),
        rag_mode=True) is True
    # ...but not when the reply cites something (even invalidly).
    assert citations.is_missing_evidence(
        "See [d99-p0].", "document-summarize", set(),
        rag_mode=True) is False


# --- (c) failed approval is not replayed -----------------------------------

def _make_approval(db, tool, args, run_id="run-1"):
    what, why, files, kind = gates.describe_tool_call(tool, args)
    return gates.create_approval(
        db, tool=tool, args=args, what=what, why=why, files=files,
        kind=kind, source="chat", run_id=run_id)


def test_failed_browser_approval_is_not_replayed(tmp_path):
    db, settings = _setup(tmp_path)
    args = {"selector": "#nope"}
    approval = _make_approval(db, "browser_click", args)
    out = gates.approve(db, settings, approval["id"],
                        executor=lambda t, a: {
                            "ok": False,
                            "error": "no element matches '#nope'"})
    assert out["ok"] is True
    # It ran, so the status is 'executed' — but the recorded outcome
    # is a failure, so find_executed must not replay it.
    assert out["approval"]["status"] == "executed"
    assert out["approval"]["result_ok"] is False
    assert gates.find_executed(db, "run-1", "browser_click", args) is None


def test_succeeded_browser_approval_is_replayed_with_result(tmp_path, monkeypatch):
    db, settings = _setup(tmp_path)
    fake = _FakeDriver()
    monkeypatch.setattr(browser, "get_driver", lambda s, bot_id=None: fake)
    args = {"selector": "#signin"}
    # First call: the gate opens a pending approval.
    first = tools.run_tool(db, settings, "browser_click", args,
                           gate=gates.Gate.chat(run_id="run-9"))
    assert first["ok"] is False
    assert "approval" in first
    approval_id = first["approval_id"]
    stored = {"ok": True, "url": "https://example.com/home",
              "title": "Home - Example"}
    out = gates.approve(db, settings, approval_id,
                        executor=lambda t, a: dict(stored))
    assert out["approval"]["result_ok"] is True
    # The model re-calls the same tool: the stored result comes back,
    # not a synthetic note, and the executor is not run again.
    second = tools.run_tool(db, settings, "browser_click", args,
                            gate=gates.Gate.chat(run_id="run-9"))
    assert second["ok"] is True
    assert second["url"] == "https://example.com/home"
    assert second["title"] == "Home - Example"
    assert second["approval_id"] == approval_id


def test_failed_browser_approval_gets_no_fresh_card_on_retry(tmp_path, monkeypatch):
    # Spec change (Teji, 2026-12-17, log #87-102 clone loop): wahi
    # exact failed action dobara card nahi kholta — stored error
    # wapas aata hai. Pehle fresh approval khulta tha, usi se ek
    # scan par 16 card bane the. find_executed ab bhi fail ko
    # success replay nahi karta (upar wala test).
    db, settings = _setup(tmp_path)
    fake = _FakeDriver()
    monkeypatch.setattr(browser, "get_driver", lambda s, bot_id=None: fake)
    args = {"selector": "#nope"}
    first = tools.run_tool(db, settings, "browser_click", args,
                           gate=gates.Gate.chat(
                               run_id="run-7", conversation_id="conv-7"))
    gates.approve(db, settings, first["approval_id"],
                  executor=lambda t, a: {"ok": False,
                                         "error": "no element matches"})
    second = tools.run_tool(db, settings, "browser_click", args,
                            gate=gates.Gate.chat(
                                run_id="run-7-resume",
                                conversation_id="conv-7"))
    assert second["ok"] is False
    assert "approval" not in second
    assert second["approval_id"] == first["approval_id"]
    assert "no element matches" in second["error"]


def test_browser_close_no_longer_needs_approval(tmp_path):
    db, settings = _setup(tmp_path)
    result = tools.run_tool(db, settings, "browser_close", {},
                            gate=gates.Gate.chat(run_id="run-1"))
    assert result["ok"] is True
    assert "approval" not in result
    assert "browser_close" not in gates.MUTATING_TOOLS


# --- approval descriptions + credential flag -------------------------------

def test_describe_browser_click_uses_dom_not_selector():
    dom = {"tag": "BUTTON", "text": "Sign in", "aria_label": "",
           "url": "https://example.com/login",
           "title": "Sign in - Example"}
    what, _, _, _ = gates.describe_tool_call(
        "browser_click", {"selector": "#btn-login"}, dom=dom)
    assert "Sign in" in what
    assert "example.com" in what
    assert "#btn-login" not in what
    # No DOM observed: the selector is shown, labelled unverified.
    what2, _, _, _ = gates.describe_tool_call(
        "browser_click", {"selector": "#btn-login"})
    assert "#btn-login" in what2
    assert "unverified" in what2
    # A fill never shows the value being typed.
    what3, _, _, _ = gates.describe_tool_call(
        "browser_fill", {"selector": "#pw", "value": "hunter2"}, dom=dom)
    assert "hunter2" not in what3


def test_credential_flag_comes_from_user_not_model(tmp_path):
    db, settings = _setup(tmp_path)
    args = {"selector": "#password", "value": "<secret:password>",
            "allow_credentials": True}
    approval = _make_approval(db, "browser_fill", args)
    seen = {}

    def executor(tool, a):
        seen.update(a)
        return {"ok": True, "url": "https://example.com/home"}

    # Model said allow_credentials=true, user did NOT tick the box:
    # the executor must receive False.
    gates.approve(db, settings, approval["id"], executor=executor,
                  credential_authorized=False)
    assert seen["allow_credentials"] is False
    row = db.query_one("SELECT credential_authorized FROM approvals "
                       "WHERE id = ?", (approval["id"],))
    assert row["credential_authorized"] == 0
    # User ticks the box on a second approval: True reaches the driver.
    approval2 = _make_approval(db, "browser_fill", args)
    gates.approve(db, settings, approval2["id"], executor=executor,
                  credential_authorized=True)
    assert seen["allow_credentials"] is True
    row2 = db.query_one("SELECT credential_authorized FROM approvals "
                        "WHERE id = ?", (approval2["id"],))
    assert row2["credential_authorized"] == 1


# --- v8 migration ----------------------------------------------------------

def test_v8_migration_adds_columns_to_old_database(tmp_path):
    """A database created by the old schema (v6, no outcome columns)
    gains result_ok / result_json / credential_authorized when opened
    — the migration is idempotent, and opening twice is a no-op."""
    path = tmp_path / "old.sqlite3"
    conn = sqlite3.connect(str(path))
    conn.execute(
        "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY)")
    conn.execute("INSERT INTO schema_migrations VALUES (6)")
    conn.execute(
        "CREATE TABLE approvals (id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " kind TEXT NOT NULL, tool TEXT NOT NULL,"
        " args_json TEXT NOT NULL DEFAULT '{}',"
        " what TEXT NOT NULL DEFAULT '', why TEXT NOT NULL DEFAULT '',"
        " files_json TEXT NOT NULL DEFAULT '[]',"
        " status TEXT NOT NULL DEFAULT 'pending',"
        " confirmations INTEGER NOT NULL DEFAULT 0,"
        " confirmations_required INTEGER NOT NULL DEFAULT 1,"
        " source TEXT NOT NULL DEFAULT 'chat', run_id TEXT,"
        " conversation_id TEXT, undo_data_json TEXT,"
        " created_at TEXT NOT NULL, decided_at TEXT,"
        " executed_at TEXT, undo_until TEXT)")
    conn.commit()
    conn.close()
    db = Database(path)
    cols = {r[1] for r in sqlite3.connect(str(path)).execute(
        "PRAGMA table_info(approvals)")}
    assert {"result_ok", "result_json", "credential_authorized"} <= cols
    versions = [r[0] for r in db.query(
        "SELECT version FROM schema_migrations")]
    assert 8 in versions
    Database(path)  # second open: no error, no duplicate columns
    cols2 = {r[1] for r in sqlite3.connect(str(path)).execute(
        "PRAGMA table_info(approvals)")}
    assert cols2 == cols


# --- scheduler default + local.env ------------------------------------------

def test_scheduler_default_true_env_zero_off(monkeypatch):
    monkeypatch.delenv("ORA_DOT_SCHEDULER", raising=False)
    assert Settings.from_env().scheduler_enabled is True
    monkeypatch.setenv("ORA_DOT_SCHEDULER", "0")
    assert Settings.from_env().scheduler_enabled is False
    monkeypatch.setenv("ORA_DOT_SCHEDULER", "1")
    assert Settings.from_env().scheduler_enabled is True


def test_local_env_survives_defaults_env_wins(tmp_path, monkeypatch):
    (tmp_path / "local.env").write_text(
        "ORA_DOT_HOST=0.0.0.0\n"
        "ORA_DOT_PUBLIC_URL=https://example.test\n",
        encoding="utf-8")
    monkeypatch.setenv("ORA_DOT_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("ORA_DOT_SCHEDULER", raising=False)
    s = Settings.from_env()
    assert s.host == "0.0.0.0"
    assert s.public_url == "https://example.test"
    # A real environment variable wins over local.env.
    monkeypatch.setenv("ORA_DOT_HOST", "127.0.0.1")
    assert Settings.from_env().host == "127.0.0.1"


# --- (d) route-count guard --------------------------------------------------

def test_create_app_keeps_all_routers():
    """A dropped router must fail CI: all 20 routers restored by
    PR #23 must be present, each with at least one route. Checked
    through the OpenAPI paths (this FastAPI version keeps included
    routers as _IncludedRouter wrappers in app.routes, so the raw
    route list does not show their paths)."""
    from ora_dot.main import create_app

    app = create_app()
    paths = set(app.openapi()["paths"])
    expected_prefixes = [
        "/api/health", "/api/chat", "/api/citations", "/api/tools",
        "/api/audit", "/api/skills", "/api/memory", "/api/documents",
        "/api/notes", "/api/browser", "/api/setup", "/api/pairing",
        "/api/autopilot", "/api/approvals", "/api/tasks",
        "/api/extension", "/api/browser-agent", "/api/media",
        "/api/plugins", "/demo",
    ]
    assert len(expected_prefixes) == 20
    missing = [p for p in expected_prefixes
               if not any(x == p or x.startswith(p + "/")
                          for x in paths)]
    assert missing == [], f"routers missing from app: {missing}"
