"""Phase 3 persistence: store inventory + audit cross-check (T8-T9).

T8 add a new store -> it appears in inventory automatically.
T9 audit write-event exists, store empty -> DATA_LOSS_INCIDENT raised,
   never "not found" / "never persisted".
Plus: inventory file written + read back, integrity check reports
health/index freshness, and recover() surfaces the incident.
"""

import json

from ora_dot import audit, persistence
from ora_dot.database import Database

LIST_REPLY = (
    "Phone link list:\n"
    "- dot.auremcto.com kholo\n"
    "- pairing code PC se lo\n"
    "- phone par code dalo\n"
)


def _db(tmp_path):
    return Database(tmp_path / "test.sqlite3")


def test_t8_new_store_auto_registered_in_inventory(tmp_path):
    db = _db(tmp_path)
    before = {s["name"] for s in persistence.store_inventory(db)}
    assert {"notes", "documents", "chats"} <= before
    persistence.register_store(
        "exports", path=str(tmp_path / "exports"),
        scan=lambda q: [{"store": "exports", "id": 1,
                         "title": "x", "snippet": q}])
    try:
        inventory = persistence.store_inventory(db)
        entry = next(s for s in inventory if s["name"] == "exports")
        assert entry["path"] == str(tmp_path / "exports")
        assert entry["health"] in ("healthy", "partial")
        assert "last_index_update" in entry
        # registered store is searched by recover too (no hidden store)
        result = persistence.recover(db, "pairing")
        assert "exports" in result["stores"]
        assert "exports" in result["scanned"]
    finally:
        persistence.unregister_store("exports")


def test_t9_audit_event_store_empty_data_loss_incident(tmp_path):
    db = _db(tmp_path)
    audit.log_event(
        db, actor="owner", kind="persistence", action="write_through",
        target="conv-9", detail="list note 42 index 43 phone link list",
        status="ok")
    result = persistence.recover(db, "phone link list")
    assert result["status"] == "DATA_LOSS_INCIDENT"
    assert result["confidence"] == "DATA_LOSS_INCIDENT"
    assert result["confidence"] != "LIKELY_NEVER_PERSISTED"
    assert result["incident"]["audit_write_events"]
    assert "DATA_LOSS" in result["incident"]["alert"]
    # escalation is audited, never silent
    rows = db.query(
        "SELECT action, status FROM audit_events"
        " WHERE action = 'data_loss_incident'")
    assert rows, "incident must be escalated into the audit log"


def test_inventory_file_written_and_read_back(tmp_path):
    db = _db(tmp_path)
    persistence.write_through(db, LIST_REPLY, conversation_id="conv-1")
    path = tmp_path / "store-inventory.json"
    result = persistence.write_inventory_file(db, path)
    assert result["ok"] is True
    data = json.loads(path.read_text(encoding="utf-8"))
    names = {s["name"] for s in data["stores"]}
    assert {"notes", "documents", "chats"} <= names
    notes_entry = next(s for s in data["stores"] if s["name"] == "notes")
    assert notes_entry["health"] == "healthy"
    assert notes_entry["last_index_update"]  # index note exists


def test_integrity_check_reports_health_and_index(tmp_path):
    db = _db(tmp_path)
    persistence.write_through(db, LIST_REPLY, conversation_id="conv-1")
    report = persistence.integrity_check(db)
    assert report["ok"] is True
    assert report["index_fresh"] is True
    assert report["writes_reflected"] is True
    assert all(s["health"] == "healthy" for s in report["stores"]
               if s["name"] in ("notes", "documents", "chats"))


def test_tools_store_inventory_wiring(tmp_path):
    from ora_dot import tools
    from ora_dot.config import Settings
    db = _db(tmp_path)
    settings = Settings(data_dir=tmp_path)
    result = tools._store_inventory(db, settings, {})
    assert result["ok"] is True
    assert {s["name"] for s in result["stores"]} >= {
        "notes", "documents", "chats"}
