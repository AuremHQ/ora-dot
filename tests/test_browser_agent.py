"""Tests for the browser agent (Dot v2 item 6): the multi-step loop,
the approval gate on every sensitive step, the Done summary, and the
rule that a credential value never reaches the database or the audit
log. No real browser, no Ollama — a fake driver and a scripted model.
"""

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import audit, browser, browser_agent, gates
from ora_dot.config import Settings
from ora_dot.database import Database

DEMO_URL = "http://127.0.0.1:8898/demo/invoices"
SECRET = "s3cret-pw-123"

FINAL_JSON = json.dumps({
    "summary": "Signed in, listed 3 unpaid invoices ($27,615.50), "
               "downloaded INV-2047.pdf, moved its payment to 28 Nov 2026.",
    "confirmation": "PD-58213",
    "downloads": ["INV-2047.pdf"],
    "outstanding": [],
})


def _setup(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path,
                        browser_driver="browser-use")
    return db, settings


class FakeDriver:
    """Stands in for BrowserUseDriver: records calls, returns canned
    pages. A '<secret:name>' fill resolves from self.secrets, like the
    real driver — and fails when the secret was never given."""

    def __init__(self):
        self.calls = []
        self.secrets = {}
        self.running = True

    def open(self, url):
        self.calls.append(("open", url))
        return {"ok": True, "title": "Sign in - Ashgrove Billing (Demo)",
                "url": url,
                "text": "Sign in to your billing account"}

    def read(self):
        self.calls.append(("read",))
        return {"ok": True, "title": "Invoices - Ashgrove Billing (Demo)",
                "url": DEMO_URL + "/list",
                "text": "3 unpaid invoices, $27,615.50 in total. "
                        "INV-2047 $12,400.00 Unpaid. "
                        "Confirmation PD-58213."}

    def click(self, selector):
        self.calls.append(("click", selector))
        return {"ok": True, "url": DEMO_URL + "/list",
                "title": "Invoices - Ashgrove Billing (Demo)"}

    def fill(self, selector, value, allow_credentials):
        if selector == "#password" and not allow_credentials:
            return {"ok": False,
                    "error": "this field looks like a login field"}
        from ora_dot.browser_use_driver import is_secret_placeholder
        name = is_secret_placeholder(value)
        if name is not None:
            if name not in self.secrets:
                return {"ok": False,
                        "error": f"no secret named '{name}' was provided"}
            value = self.secrets[name]
        self.calls.append(("fill", selector, value, allow_credentials))
        return {"ok": True, "url": DEMO_URL + "/list"}

    def download(self, url, downloads_dir):
        self.calls.append(("download", url))
        target = Path(downloads_dir) / "INV-2047.pdf"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"%PDF-1.4 fake invoice")
        return {"ok": True, "path": str(target), "filename": "INV-2047.pdf",
                "bytes": 21}

    def close(self):
        self.running = False
        return {"ok": True}

    def status(self):
        return {"ok": True, "running": self.running, "url": DEMO_URL}


class ScriptedAdapter:
    """A model that returns a fixed script of replies, in order."""

    def __init__(self, messages):
        self.messages = list(messages)
        self.calls = 0

    async def achat(self, messages, tools=None, model=None):
        self.calls += 1
        idx = min(self.calls - 1, len(self.messages) - 1)
        return self.messages[idx]


def _tool(name, args):
    return {"role": "assistant", "content": "",
            "tool_calls": [{"function": {"name": name, "arguments": args}}]}


def _text(content):
    return {"role": "assistant", "content": content}


def _install_fake(monkeypatch):
    fake = FakeDriver()
    monkeypatch.setattr(browser, "get_driver", lambda settings, bot_id=None: fake)
    return fake


def _approve(db, settings, approval_id, credential_authorized=False):
    """Approve exactly like the /api/approvals endpoint does: the
    executor runs the approved tool call with the gate satisfied.
    P0: credential_authorized is the user's checkbox on the card —
    the test passes True when the user approves the login step
    (that approval IS the credential authorisation), False otherwise.
    """
    def executor(tool, args):
        from ora_dot import tools
        return tools.run_tool(db, settings, tool, args, actor="user",
                              gate=gates.Gate(origin="approved"))
    return gates.approve(db, settings, approval_id, executor=executor,
                         credential_authorized=credential_authorized)


# --- Schema ----------------------------------------------------------------

def test_schema_version_8_has_browser_agent_runs(tmp_path):
    # P0 behaviour change (was version 6): the schema is v8 — v7 is
    # taken three ways by PRs #17/#18/#22, and v8 adds the approvals
    # outcome columns (result_ok / result_json / credential_authorized).
    db, _ = _setup(tmp_path)
    assert db.query_one(
        "SELECT version FROM schema_migrations")["version"] == 8
    cols = [r["name"] for r in db.query(
        "PRAGMA table_info(browser_agent_runs)")]
    for col in ("task", "status", "driver", "pending_approval_id",
                "steps_json", "summary_json", "conversation_id",
                "created_at", "finished_at"):
        assert col in cols


def test_create_get_list_runs(tmp_path):
    db, _ = _setup(tmp_path)
    row = browser_agent.create_run(db, "do the demo", driver="browser-use")
    assert row["status"] == "running"
    assert row["driver"] == "browser-use"
    assert browser_agent.get_run(db, row["id"])["task"] == "do the demo"
    assert browser_agent.get_run(db, 999999) is None
    assert len(browser_agent.list_runs(db)) == 1


def test_extract_domains(tmp_path):
    _, settings = _setup(tmp_path)
    domains = browser_agent.extract_domains(
        f"Open {DEMO_URL} and https://example.com/invoices", settings)
    assert "127.0.0.1" in domains
    assert "example.com" in domains


# --- The gated loop ----------------------------------------------------------

def test_sensitive_step_pauses_for_approval_then_resumes(
        tmp_path, monkeypatch):
    """The full demo, scripted: open (read, free) -> fill the password
    (sensitive, pauses) -> user gives the secret + approves -> the
    fill runs once, the run resumes, downloads the PDF, and ends with
    the Done card. The password never reaches the DB or the audit log.
    """
    db, settings = _setup(tmp_path)
    fake = _install_fake(monkeypatch)
    task = (f"Open {DEMO_URL} and sign in as demo@harborline.example "
            f"with password <secret:password>. List the unpaid invoices, "
            f"download INV-2047.pdf, move its payment to 28 Nov 2026.")
    run = browser_agent.create_run(db, task, driver="browser-use")
    adapter = ScriptedAdapter([
        _tool("browser_open", {"url": DEMO_URL}),
        _tool("browser_fill", {"selector": "#password",
                               "value": "<secret:password>",
                               "allow_credentials": True}),
        _text("The login step needs your approval. I am waiting."),
        _tool("browser_fill", {"selector": "#password",
                               "value": "<secret:password>",
                               "allow_credentials": True}),
        _tool("browser_read", {}),
        _tool("browser_download", {"url": DEMO_URL + "/INV-2047.pdf"}),
        _text(FINAL_JSON),
        # After the download is approved, the model re-calls it (the
        # gate answers "already approved and executed") and then
        # finishes with the summary.
        _tool("browser_download", {"url": DEMO_URL + "/INV-2047.pdf"}),
        _text(FINAL_JSON),
        _text(FINAL_JSON),
    ])

    out = asyncio.run(browser_agent.drive_run(
        db, settings, adapter, run["id"], task))
    assert out["status"] == "awaiting_approval"
    approval_id = out["pending_approval_id"]
    assert approval_id
    approval = gates.get_approval(db, approval_id)
    assert approval["tool"] == "browser_fill"
    assert "password" in approval["what"] or "#password" in approval["what"]
    # The fill never ran — the driver has no fill call yet.
    assert [c for c in fake.calls if c[0] == "fill"] == []
    # The approval stores the placeholder, never a real value.
    assert "<secret:password>" in approval["args"].get("value", "")

    # The user types the password at the approval card (in memory only).
    browser_agent.set_run_secret(run["id"], "password", SECRET)
    fake.secrets["password"] = SECRET
    # P0: approving this login step IS the credential authorisation —
    # the user ticked the checkbox on the card, so credential_authorized
    # is True. The model's own allow_credentials=true no longer
    # authorises anything on its own.
    approved = _approve(db, settings, approval_id, credential_authorized=True)
    assert approved["ok"] is True
    assert approved["result"]["ok"] is True
    fills = [c for c in fake.calls if c[0] == "fill"]
    assert len(fills) == 1
    assert fills[0][2] == SECRET  # the real value reached the field once

    out = asyncio.run(browser_agent.drive_run(
        db, settings, adapter, run["id"],
        "The user approved the login step. Continue the task."))
    # The download is a sensitive step too — it pauses for its own
    # approval, exactly like the login did.
    assert out["status"] == "awaiting_approval"
    download_approval_id = out["pending_approval_id"]
    assert download_approval_id
    assert gates.get_approval(
        db, download_approval_id)["tool"] == "browser_download"
    approved = _approve(db, settings, download_approval_id)
    assert approved["ok"] is True
    assert approved["result"]["ok"] is True
    assert [c for c in fake.calls if c[0] == "download"] != []

    out = asyncio.run(browser_agent.drive_run(
        db, settings, adapter, run["id"],
        "The user approved the download. Continue the task."))
    assert out["status"] == "done"
    # Nov 2026 truthfulness fix (A-11): the demo's "PD-58213" comes
    # only from the model's summary JSON — no step record shows it —
    # so the Done card no longer presents it as the site's
    # confirmation. The model's text is kept in the run's summary
    # record under "model said".
    assert out["confirmation"] == ""
    assert out["model_said"] == {"confirmation": "PD-58213"}
    assert out["downloads"] == ["INV-2047.pdf"]
    assert out["approvals_granted"] == 2
    assert out["approvals_denied"] == 0
    assert len(out["steps"]) >= 4
    # A credential step records the selector only — never the value.
    fill_steps = [s for s in out["steps"] if s["tool"] == "browser_fill"]
    assert fill_steps
    assert fill_steps[0]["args"] == {"selector": "#password",
                                     "credential": True}
    assert SECRET not in json.dumps(out["steps"])
    # The secret is gone from memory once the run is done.
    assert browser_agent.run_secrets(run["id"]) == {}
    # And it never reached the audit log or the approvals table.
    for ev in audit.list_events(db, limit=100):
        assert SECRET not in (ev.get("detail") or "")
        assert SECRET not in (ev.get("target") or "")
    assert SECRET not in json.dumps(
        [a["args_json"] for a in db.query("SELECT args_json FROM approvals")])


def test_denied_step_stops_cleanly(tmp_path, monkeypatch):
    """A rejected login stops the run with a plain message — nothing
    runs after the rejection, and the card does not linger."""
    db, settings = _setup(tmp_path)
    _install_fake(monkeypatch)
    run = browser_agent.create_run(db, "do the demo", driver="browser-use")
    adapter = ScriptedAdapter([
        _tool("browser_open", {"url": DEMO_URL}),
        _tool("browser_fill", {"selector": "#password",
                               "value": "<secret:password>",
                               "allow_credentials": True}),
        _text("Waiting for approval."),
    ])
    out = asyncio.run(browser_agent.drive_run(
        db, settings, adapter, run["id"], "do the demo"))
    assert out["status"] == "awaiting_approval"
    rejected = gates.reject(db, out["pending_approval_id"])
    assert rejected["ok"] is True
    out = asyncio.run(browser_agent.drive_run(
        db, settings, adapter, run["id"], "resume"))
    assert out["status"] == "stopped"
    assert "rejected" in (out["detail"] or "").lower()
    assert gates.get_approval(
        db, rejected["approval"]["id"])["status"] == "rejected"


def test_read_only_task_needs_no_approval(tmp_path, monkeypatch):
    """Opening and reading pages runs at once — no card, no pause."""
    db, settings = _setup(tmp_path)
    _install_fake(monkeypatch)
    run = browser_agent.create_run(db, "list the invoices",
                                   driver="browser-use")
    adapter = ScriptedAdapter([
        _tool("browser_open", {"url": DEMO_URL}),
        _text(FINAL_JSON),
        _text(FINAL_JSON),
    ])
    out = asyncio.run(browser_agent.drive_run(
        db, settings, adapter, run["id"], "list the invoices"))
    assert out["status"] == "done"
    assert out["approvals_granted"] == 0
    assert db.query("SELECT * FROM approvals") == []


def test_stop_is_idempotent_and_missing_run_is_none(tmp_path):
    db, _ = _setup(tmp_path)
    run = browser_agent.create_run(db, "do the demo", driver="browser-use")
    first = browser_agent.stop_run(db, run["id"])
    assert first["status"] == "stopped"
    second = browser_agent.stop_run(db, run["id"])
    assert second["status"] == "stopped"
    assert browser_agent.stop_run(db, 999999) is None


def test_turns_exhausted_fails_plainly(tmp_path, monkeypatch):
    """A model that never finishes fails after the turn budget — it
    does not loop forever, and it says so plainly."""
    db, settings = _setup(tmp_path)
    settings.browser_agent_max_turns = 2
    _install_fake(monkeypatch)
    run = browser_agent.create_run(db, "keep reading", driver="browser-use")
    adapter = ScriptedAdapter([_tool("browser_read", {})])
    out = asyncio.run(browser_agent.drive_run(
        db, settings, adapter, run["id"], "keep reading"))
    assert out["status"] == "failed"
    assert "turns" in (out["detail"] or "").lower()
    # Two drive turns ran (the budget), each making its own model calls.
    assert len(out["steps"]) == 2 * (settings.max_tool_rounds + 1)


def test_build_summary_counts_from_records(tmp_path):
    """The Done card is built from the run's own records: steps,
    approvals, downloads — nothing invented."""
    db, _ = _setup(tmp_path)
    run = browser_agent.create_run(db, "do the demo", driver="browser-use")
    browser_agent._append_steps(db, run["id"], [
        {"tool": "browser_open", "args": {"url": DEMO_URL},
         "result": {"ok": True, "url": DEMO_URL}},
        {"tool": "browser_download",
         "args": {"url": DEMO_URL + "/INV-2047.pdf"},
         "result": {"ok": True, "filename": "INV-2047.pdf"}},
    ])
    summary = browser_agent.build_summary(
        db, run["id"],
        {"summary": "done", "confirmation": "PD-58213",
         "downloads": [], "outstanding": []},
        "done", run["created_at"])
    assert summary["steps"] == 2
    assert summary["downloads"] == ["INV-2047.pdf"]
    # Nov 2026 truthfulness fix (A-11): the model-supplied
    # confirmation "PD-58213" appears nowhere in the run's own
    # records (no step shows it), so it is NOT presented as the
    # site's confirmation — it is kept under "model said" instead.
    assert summary["confirmation"] == ""
    assert summary["model_said"] == {"confirmation": "PD-58213"}
    assert summary["seconds"] >= 0


def test_schema_version_26_has_vault_logins_notifications_drafts_watched_folders_bots_triggers_calendar_reminders_and_bot_voice(tmp_path):
    # v24 (Phase 6 voices, Dec 2026): bots.voice on top of
    # v23 (Phase 4 calendar, Dec 2026): calendar_reminders
    # seen-set table on top of v22 (Phase 2 triggers, Dec 2026):
    # scheduled_tasks trigger
    # columns + trigger_events table on top of v21 (Phase 1 bot
    # roster, Dec 2026): bots table +
    # conversations.bot_id on top of v20 (lane K, Dot v2,
    # renumbered at rebase time because lanes A–C, I, F, G, H,
    # L, N and J merged first and kept v12–v19):
    # watched_folders on top of v19 (lane J:
    # scheduled_drafts + scheduled_tasks.task_type) on top of
    # v18 (lane H: notifications + model_downloads) on top of
    # v11 (Vault pane, Lane A, PR #22): saved logins,
    # ciphertext only. The v11 assertions below (table +
    # columns + index) are unchanged, and the v22
    # highest-version check is superseded by the v23 one.
    # Renumbered from the branch's v7 — P0 took v8, #17 took
    # v9, #18 took v10. The vault table lives in _migrate_v11,
    # the notification/download tables in _migrate_v18, the
    # drafts table in _migrate_v19, the watched-folders table
    # in _migrate_v20, the bots table in _migrate_v21, the
    # trigger columns + trigger_events table in _migrate_v22,
    # the calendar_reminders table in _migrate_v23,
    # not _SCHEMA.
    db, _ = _setup(tmp_path)
    assert db.query_one(
        "SELECT version FROM schema_migrations ORDER BY version DESC"
    )["version"] == 26  # v25 custom skills, v26 credential_skip
    assert db.query_one(
        "SELECT name FROM sqlite_master WHERE type='table' AND "
        "name='calendar_reminders'") is not None
    dcols = [r["name"] for r in db.query("PRAGMA table_info(scheduled_drafts)")]
    for col in ("task_id", "title", "content", "status"):
        assert col in dcols
    tcols = [r["name"] for r in db.query("PRAGMA table_info(scheduled_tasks)")]
    for col in ("trigger_kind", "bot_id", "event_match_json",
                "webhook_secret_hash"):
        assert col in tcols
    assert db.query_one(
        "SELECT name FROM sqlite_master WHERE type='table' AND "
        "name='trigger_events'") is not None
    vcols = [r["name"] for r in db.query("PRAGMA table_info(vault_logins)")]
    for col in ("site", "username", "password_enc",
                "created_at", "updated_at"):
        assert col in vcols
    assert db.query_one(
        "SELECT name FROM sqlite_master WHERE type='index' AND "
        "name='idx_vault_site'") is not None
    wcols = [r["name"] for r in db.query(
        "PRAGMA table_info(watched_folders)")]
    for col in ("folder", "enabled", "created_at", "updated_at"):
        assert col in wcols
    assert db.query_one(
        "SELECT name FROM sqlite_master WHERE type='index' AND "
        "name='idx_watched_folders_enabled'") is not None
    ncols = [r["name"] for r in db.query("PRAGMA table_info(notifications)")]
    for col in ("thread_id", "os_eligible", "blocker", "job_key",
                "job_state", "long_task"):
        assert col in ncols
    # v21 (Phase 1 bot roster): the bots table and the
    # conversations.bot_id column + index.
    bcols = [r["name"] for r in db.query("PRAGMA table_info(bots)")]
    for col in ("id", "name", "job", "instructions", "model",
                "skills_json", "created_at", "updated_at"):
        assert col in bcols
    ccols = [r["name"] for r in db.query("PRAGMA table_info(conversations)")]
    assert "bot_id" in ccols
    assert db.query_one(
        "SELECT name FROM sqlite_master WHERE type='index' AND "
        "name='idx_conversations_bot'") is not None
