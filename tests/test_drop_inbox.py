"""Tests for the Drop Inbox pilot (one user-chosen local folder, read-only).

No Ollama needed: drafts use a fake adapter. The folder under test is a
tmp_path dir — never a real path on Teji's PC, and never swept for one.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import audit, drop_inbox
from ora_dot.config import Settings
from ora_dot.database import Database


def _setup(tmp_path):
    # Drafts/exports live in module memory: clear between tests so an
    # item id from one test's DB can never reuse another's draft.
    drop_inbox._DRAFTS.clear()
    drop_inbox._PENDING_EXPORTS.clear()
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    folder = tmp_path / "drop"
    folder.mkdir()
    return db, settings, folder


def _enable(db, folder):
    assert drop_inbox.configure_folder(db, str(folder))["ok"] is True
    assert drop_inbox.set_intake_enabled(db, True)["ok"] is True


def _write(folder, name, text):
    p = folder / name
    p.write_text(text, encoding="utf-8")
    return p


class DraftAdapter:
    """Fake model: returns a cited JSON draft for the first passage."""

    def __init__(self, draft_text="Hi — noted, I will send the revised quote.",
                 claims=None):
        self.draft_text = draft_text
        self.claims = claims if claims is not None else [
            {"text": "the quote is 45000", "passage": "p1"}]

    def chat(self, messages, tools=None, model=None):
        payload = {"draft": self.draft_text, "claims": self.claims,
                   "missing": [], "conflicts": []}
        return {"role": "assistant", "content": json.dumps(payload)}


# --- configuration --------------------------------------------------------

def test_folder_starts_unset_and_scan_refuses(tmp_path):
    db, settings, _ = _setup(tmp_path)
    assert drop_inbox.get_config(db) == {"folder": "", "enabled": False}
    assert drop_inbox.scan_folder(db, settings)["ok"] is False


def test_configure_rejects_missing_and_symlink(tmp_path):
    db, _, folder = _setup(tmp_path)
    assert drop_inbox.configure_folder(db, str(tmp_path / "nope"))["ok"] is False
    assert drop_inbox.configure_folder(db, "")["ok"] is False
    link = tmp_path / "link"
    link.symlink_to(folder, target_is_directory=True)
    assert drop_inbox.configure_folder(db, str(link))["ok"] is False


def test_configure_then_enable_then_pause(tmp_path):
    db, settings, folder = _setup(tmp_path)
    assert drop_inbox.configure_folder(db, str(folder))["ok"] is True
    # Intake is paused until explicitly enabled.
    assert drop_inbox.scan_folder(db, settings) == {
        "ok": True, "paused": True, "new": 0, "items": []}
    assert drop_inbox.set_intake_enabled(db, True)["ok"] is True
    assert drop_inbox.set_intake_enabled(db, False)["ok"] is True


def test_intake_needs_a_folder_first(tmp_path):
    db, _, _ = _setup(tmp_path)
    assert drop_inbox.set_intake_enabled(db, True)["ok"] is False


# --- intake: detection -----------------------------------------------------

def test_scan_detects_txt_and_md_only(tmp_path):
    db, settings, folder = _setup(tmp_path)
    _enable(db, folder)
    _write(folder, "note.txt", "hello")
    _write(folder, "memo.md", "# memo")
    _write(folder, "deck.pdf", "%PDF fake")
    _write(folder, "temp.tmp", "partial")
    _write(folder, "~$locked.docx", "lock")
    sub = folder / "sub"
    sub.mkdir()
    _write(sub, "nested.txt", "nested file must be ignored")
    r = drop_inbox.scan_folder(db, settings)
    assert r["ok"] is True and r["new"] == 2
    names = sorted(i["filename"] for i in r["items"])
    assert names == ["memo.md", "note.txt"]
    assert drop_inbox.new_count(db) == 2


def test_scan_dedupes_same_item_version(tmp_path):
    db, settings, folder = _setup(tmp_path)
    _enable(db, folder)
    _write(folder, "note.txt", "hello")
    assert drop_inbox.scan_folder(db, settings)["new"] == 1
    assert drop_inbox.scan_folder(db, settings)["new"] == 0
    assert drop_inbox.new_count(db) == 1


def test_scan_new_version_is_a_new_item(tmp_path):
    db, settings, folder = _setup(tmp_path)
    _enable(db, folder)
    _write(folder, "note.txt", "v1")
    assert drop_inbox.scan_folder(db, settings)["new"] == 1
    _write(folder, "note.txt", "v2 — changed")
    r = drop_inbox.scan_folder(db, settings)
    assert r["new"] == 1
    assert len(drop_inbox.list_items(db)) == 2


def test_scan_same_content_two_files_is_two_items(tmp_path):
    db, settings, folder = _setup(tmp_path)
    _enable(db, folder)
    _write(folder, "a.txt", "same content")
    _write(folder, "b.txt", "same content")
    assert drop_inbox.scan_folder(db, settings)["new"] == 2


def test_paused_intake_accepts_nothing(tmp_path):
    db, settings, folder = _setup(tmp_path)
    _enable(db, folder)
    drop_inbox.set_intake_enabled(db, False)
    _write(folder, "note.txt", "hello")
    r = drop_inbox.scan_folder(db, settings)
    assert r == {"ok": True, "paused": True, "new": 0, "items": []}
    assert drop_inbox.list_items(db) == []


# --- read-only enforcement -------------------------------------------------

def test_folder_never_written_by_scan_read_draft(tmp_path):
    db, settings, folder = _setup(tmp_path)
    _enable(db, folder)
    p = _write(folder, "note.txt", "the quote is 45000.\n\nPlease confirm.")
    before = (p.read_bytes(), p.stat().st_mtime_ns)
    items = drop_inbox.scan_folder(db, settings)["items"]
    item_id = items[0]["id"]
    r = drop_inbox.read_item(db, item_id)
    assert r["ok"] is True
    drop_inbox.generate_draft(db, settings, DraftAdapter(), item_id,
                              "draft a reply")
    after = (p.read_bytes(), p.stat().st_mtime_ns)
    assert before == after
    assert sorted(x.name for x in folder.iterdir()) == ["note.txt"]


def test_read_rechecks_version(tmp_path):
    db, settings, folder = _setup(tmp_path)
    _enable(db, folder)
    _write(folder, "note.txt", "v1")
    item_id = drop_inbox.scan_folder(db, settings)["items"][0]["id"]
    _write(folder, "note.txt", "v1 — edited after intake")
    assert drop_inbox.read_item(db, item_id)["ok"] is False
    assert "changed" in drop_inbox.read_item(db, item_id)["error"]


# --- read + draft ----------------------------------------------------------

def test_read_returns_numbered_passages(tmp_path):
    db, settings, folder = _setup(tmp_path)
    _enable(db, folder)
    _write(folder, "note.txt", "first para.\n\nsecond para.")
    item_id = drop_inbox.scan_folder(db, settings)["items"][0]["id"]
    r = drop_inbox.read_item(db, item_id)
    assert r["ok"] is True
    assert [p["id"] for p in r["passages"]] == ["p1", "p2"]
    assert r["item"]["state"] == "read"


def test_draft_is_source_backed_and_scored(tmp_path):
    db, settings, folder = _setup(tmp_path)
    _enable(db, folder)
    _write(folder, "note.txt", "the quote is 45000.\n\nPlease confirm by Friday.")
    item_id = drop_inbox.scan_folder(db, settings)["items"][0]["id"]
    r = drop_inbox.generate_draft(db, settings, DraftAdapter(), item_id,
                                  "draft a reply confirming the quote")
    assert r["ok"] is True
    assert r["draft"]["claims"][0]["passage"] == "p1"
    assert r["draft"]["source_filename"] == "note.txt"
    score = r["score"]
    assert score["blocked"] is False
    assert score["failed"] == 0
    assert score["pending"] == 2  # instruction-followed + export match
    assert score["passed"] == 3  # claims + numbers + missing/conflicts


def test_draft_never_persisted_to_db_or_audit(tmp_path):
    db, settings, folder = _setup(tmp_path)
    _enable(db, folder)
    _write(folder, "note.txt", "the quote is 45000.")
    item_id = drop_inbox.scan_folder(db, settings)["items"][0]["id"]
    marker = "SECRET-DRAFT-MARKER-9182"
    r = drop_inbox.generate_draft(
        db, settings, DraftAdapter(draft_text=f"reply with {marker}"),
        item_id, "draft a reply")
    assert r["ok"] is True
    # The draft text must appear nowhere durable: no table, no audit row.
    for table in ("drop_inbox_items", "drop_inbox_config", "audit_events",
                  "messages", "memory_items", "documents"):
        rows = db.query(f"SELECT * FROM {table}")
        assert not any(marker in str(dict(row)) for row in rows), table


def test_score_blocks_unsupported_claim(tmp_path):
    db, settings, folder = _setup(tmp_path)
    _enable(db, folder)
    _write(folder, "note.txt", "the quote is 45000.")
    item_id = drop_inbox.scan_folder(db, settings)["items"][0]["id"]
    adapter = DraftAdapter(claims=[{"text": "price is 99999", "passage": "p9"}])
    r = drop_inbox.generate_draft(db, settings, adapter, item_id, "draft a reply")
    assert r["ok"] is True
    assert r["score"]["blocked"] is True
    assert r["score"]["failed"] >= 1
    assert "p9" in r["score"]["checks"][1]["reason"]


def test_score_fails_invented_number(tmp_path):
    db, settings, folder = _setup(tmp_path)
    _enable(db, folder)
    _write(folder, "note.txt", "the quote is 45000.")
    item_id = drop_inbox.scan_folder(db, settings)["items"][0]["id"]
    adapter = DraftAdapter(draft_text="Confirmed: the quote is 77777.")
    r = drop_inbox.generate_draft(db, settings, adapter, item_id, "draft a reply")
    assert r["score"]["failed"] == 1
    assert "77777" in r["score"]["checks"][2]["reason"]


def test_draft_fails_plainly_when_model_unreachable(tmp_path):
    db, settings, folder = _setup(tmp_path)
    _enable(db, folder)
    _write(folder, "note.txt", "the quote is 45000.")
    item_id = drop_inbox.scan_folder(db, settings)["items"][0]["id"]

    class DownAdapter:
        def chat(self, messages, tools=None, model=None):
            from ora_dot.models import OllamaError
            raise OllamaError("cannot reach Ollama")

    assert drop_inbox.generate_draft(db, settings, DownAdapter(), item_id,
                                     "draft a reply")["ok"] is False


def test_draft_needs_an_instruction(tmp_path):
    db, settings, folder = _setup(tmp_path)
    _enable(db, folder)
    _write(folder, "note.txt", "hello")
    item_id = drop_inbox.scan_folder(db, settings)["items"][0]["id"]
    assert drop_inbox.generate_draft(db, settings, DraftAdapter(), item_id,
                                     "  ")["ok"] is False


# --- approval, reversal, export --------------------------------------------

def _approved(db, settings, folder):
    _enable(db, folder)
    _write(folder, "note.txt", "the quote is 45000.")
    scanned = drop_inbox.scan_folder(db, settings)
    items = scanned["items"] or drop_inbox.list_items(db)
    item_id = items[0]["id"]
    r = drop_inbox.generate_draft(db, settings, DraftAdapter(), item_id,
                                  "draft a reply")
    assert r["ok"] is True
    ap = drop_inbox.approve_draft(db, item_id)
    assert ap["ok"] is True
    return item_id, ap


def test_approve_opens_reversal_window(tmp_path):
    db, settings, folder = _setup(tmp_path)
    item_id, ap = _approved(db, settings, folder)
    assert ap["status"] == "approved"
    assert "reversal_closes_at" in ap
    # Approval without a draft is an error.
    assert drop_inbox.approve_draft(db, 9999)["ok"] is False


def test_approval_goes_stale_when_source_changes(tmp_path):
    db, settings, folder = _setup(tmp_path)
    item_id, _ = _approved(db, settings, folder)
    _write(folder, "note.txt", "the quote is now 46000.")
    assert drop_inbox.approve_draft(db, item_id)["ok"] is False


def test_export_commits_only_after_reversal_window(tmp_path):
    db, settings, folder = _setup(tmp_path)
    item_id, _ = _approved(db, settings, folder)
    staged = drop_inbox.request_export(db, settings, item_id, "reply.md")
    assert staged["ok"] is True
    # Inside the window: commit refuses, nothing is written.
    early = drop_inbox.commit_export(db, staged["export_id"])
    assert early["ok"] is False
    assert "reversal window" in early["error"]
    assert not (settings.data_dir / "exports" / "reply.md").exists()
    # After the window (moved forward in the in-memory record): commits
    # and the bytes on disk match the approved draft exactly.
    from datetime import datetime, timedelta, timezone
    past = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    drop_inbox._PENDING_EXPORTS[staged["export_id"]]["commit_after"] = past
    done = drop_inbox.commit_export(db, staged["export_id"])
    assert done["ok"] is True and done["status"] == "exported"
    dest = Path(done["destination"])
    assert dest.read_text(encoding="utf-8") == "Hi — noted, I will send the revised quote."
    assert drop_inbox.get_item(db, item_id)["state"] == "exported"


def test_export_cancel_writes_nothing(tmp_path):
    db, settings, folder = _setup(tmp_path)
    item_id, _ = _approved(db, settings, folder)
    staged = drop_inbox.request_export(db, settings, item_id, "reply.md")
    assert staged["ok"] is True
    cancelled = drop_inbox.cancel_export(db, staged["export_id"])
    assert cancelled["ok"] is True and cancelled["status"] == "cancelled"
    assert not (settings.data_dir / "exports" / "reply.md").exists()
    assert drop_inbox.commit_export(db, staged["export_id"])["ok"] is False


def test_export_needs_approval_and_unique_name(tmp_path):
    db, settings, folder = _setup(tmp_path)
    _enable(db, folder)
    _write(folder, "note.txt", "the quote is 45000.")
    item_id = drop_inbox.scan_folder(db, settings)["items"][0]["id"]
    assert drop_inbox.request_export(db, settings, item_id, "x.md")["ok"] is False
    _, _ = _approved(db, settings, folder)  # second item, same folder
    staged = drop_inbox.request_export(db, settings, item_id, "reply.md")
    assert staged["ok"] is True
    # Same name twice is refused.
    assert drop_inbox.request_export(db, settings, item_id, "reply.md")["ok"] is False


def test_export_cannot_target_the_drop_folder(tmp_path):
    db, settings, folder = _setup(tmp_path)
    item_id, _ = _approved(db, settings, folder)
    # Path tricks in the filename are flattened into the exports dir.
    staged = drop_inbox.request_export(db, settings, item_id, "../drop/evil.md")
    assert staged["ok"] is True
    assert Path(staged["destination"]).parent == (
        settings.data_dir / "exports").resolve()
    assert not (folder / "evil.md").exists()


def test_dismiss_removes_queue_row_not_source(tmp_path):
    db, settings, folder = _setup(tmp_path)
    _enable(db, folder)
    p = _write(folder, "note.txt", "hello")
    item_id = drop_inbox.scan_folder(db, settings)["items"][0]["id"]
    assert drop_inbox.dismiss_item(db, item_id)["ok"] is True
    assert drop_inbox.get_item(db, item_id) is None
    assert p.exists()  # source file untouched


# --- API -------------------------------------------------------------------

def _client(tmp_path, folder):
    from fastapi.testclient import TestClient
    from ora_dot import skills
    from ora_dot.main import create_app

    app = create_app()
    app.state.db = Database(tmp_path / "test.sqlite3")
    app.state.settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    app.state.skills = skills.load_skills()
    app.state.adapter = DraftAdapter()
    _enable(app.state.db, folder)
    return TestClient(app)


def test_api_status_items_and_badge(tmp_path):
    db, settings, folder = _setup(tmp_path)
    client = _client(tmp_path, folder)
    _write(folder, "note.txt", "the quote is 45000.")
    s = client.get("/api/drop-inbox/status")
    assert s.status_code == 200
    assert s.json()["configured"] is True
    assert s.json()["new_count"] == 0
    assert client.post("/api/drop-inbox/scan").json()["new"] == 1
    assert client.get("/api/drop-inbox/status").json()["new_count"] == 1
    items = client.get("/api/drop-inbox/items").json()["items"]
    assert len(items) == 1 and items[0]["state"] == "new"
    # Item metadata carries no file content.
    assert "quote" not in json.dumps(items[0])


def test_api_full_flow_draft_approve_export(tmp_path):
    db, settings, folder = _setup(tmp_path)
    client = _client(tmp_path, folder)
    _write(folder, "note.txt", "the quote is 45000.")
    item_id = client.post("/api/drop-inbox/scan").json()["items"][0]["id"]
    read = client.post(f"/api/drop-inbox/items/{item_id}/read").json()
    assert read["ok"] is True and read["passages"][0]["id"] == "p1"
    draft = client.post(f"/api/drop-inbox/items/{item_id}/draft",
                        json={"instruction": "draft a reply"}).json()
    assert draft["ok"] is True
    assert draft["score"]["blocked"] is False
    ap = client.post(f"/api/drop-inbox/items/{item_id}/approve",
                     json={}).json()
    assert ap["ok"] is True
    staged = client.post("/api/drop-inbox/export",
                         json={"item_id": item_id, "filename": "reply.md"}).json()
    assert staged["ok"] is True
    # Audit log has the flow, with no draft text or instruction in it.
    events = audit.list_events(db, limit=20)
    kinds = [(e["kind"], e["action"]) for e in events]
    assert ("drop-inbox", "draft") in kinds
    assert ("drop-inbox", "approve") in kinds
    assert not any("revised quote" in e["detail"] for e in events)
    assert not any("draft a reply" in e["detail"] for e in events)


def test_api_configure_is_desktop_only(tmp_path):
    db, settings, folder = _setup(tmp_path)
    client = _client(tmp_path, folder)
    # TestClient sends Host: testserver, which counts as local; a
    # non-local host without a paired token never reaches the route —
    # the host gate answers 403 first (not 401: the pairing gate only
    # runs for allowed hosts).
    r = client.post("/api/drop-inbox/configure", json={"folder": str(folder)},
                    headers={"Host": "192.168.1.50:8898"})
    assert r.status_code == 403
