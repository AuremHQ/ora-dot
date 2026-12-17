"""Phase 2 persistence: recovery protocol (T5-T7).

T5 item exists in store -> FOUND with location.
T6 item absent everywhere, no audit write-event -> LIKELY_NEVER_PERSISTED.
T7 one store scan failed -> INCONCLUSIVE, never CONFIRMED_ABSENT.
Plus: audit write-event but store empty is never "never persisted",
and the one targeted question is always asked when not found.
"""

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


def test_t5_item_in_store_found_with_location(tmp_path):
    db = _db(tmp_path)
    persistence.write_through(db, LIST_REPLY, conversation_id="conv-1")
    result = persistence.recover(db, "pairing code")
    assert result["status"] == "FOUND"
    assert result["confidence"] == "FOUND"
    assert result["matches"][0]["store"] == "notes"
    assert result["matches"][0]["id"] is not None
    assert result["stores"] == ["notes", "documents", "chats"]
    assert result["scanned"] == ["notes", "documents", "chats"]
    assert result["question"] is None


def test_t6_absent_no_audit_event_likely_never_persisted(tmp_path):
    db = _db(tmp_path)
    result = persistence.recover(db, "phone link list xyz")
    assert result["status"] == "NOT_FOUND_COMPLETE"
    assert result["confidence"] == "LIKELY_NEVER_PERSISTED"
    assert result["confidence"] != "CONFIRMED_ABSENT"
    assert result["audit_write_events"] == []
    assert result["scanned"] == ["notes", "documents", "chats"]
    # exactly one targeted question: which app + around which date
    assert result["question"]
    assert "app" in result["question"].lower()
    assert "date" in result["question"].lower()


def test_t7_failed_scan_inconclusive_never_confirmed_absent(tmp_path):
    db = _db(tmp_path)

    def broken_store(query):
        raise RuntimeError("documents folder locked")

    result = persistence.recover(
        db, "phone link",
        stores={"notes": lambda q: [], "documents": broken_store,
                "chats": lambda q: []},
    )
    assert result["status"] == "SEARCH_INCOMPLETE"
    assert result["confidence"] == "INCONCLUSIVE"
    assert result["confidence"] != "CONFIRMED_ABSENT"
    assert result["reliable"] is False
    assert result["failed"][0]["store"] == "documents"
    assert "locked" in result["failed"][0]["error"]
    assert result["question"]


def test_audit_write_event_but_store_empty_not_never_persisted(tmp_path):
    db = _db(tmp_path)
    audit.log_event(
        db, actor="owner", kind="persistence", action="write_through",
        target="conv-7", detail="list note 42 index 43 phone link list",
        status="ok")
    result = persistence.recover(db, "phone link list")
    # Phase 3 supersedes: audit write + empty store = incident
    assert result["status"] == "DATA_LOSS_INCIDENT"
    assert result["confidence"] != "LIKELY_NEVER_PERSISTED"
    assert result["confidence"] == "DATA_LOSS_INCIDENT"
    assert result["audit_write_events"], "audit write-event must be reported"
    assert result["question"]


def test_tools_recover_saved_item_wiring(tmp_path):
    from ora_dot import tools
    from ora_dot.config import Settings
    db = _db(tmp_path)
    settings = Settings(data_dir=tmp_path)
    missing = tools._recover_saved_item(db, settings, {"query": "phone link"})
    assert missing["confidence"] == "LIKELY_NEVER_PERSISTED"
    persistence.write_through(db, LIST_REPLY, conversation_id="conv-1")
    found = tools._recover_saved_item(db, settings, {"query": "pairing code"})
    assert found["status"] == "FOUND"
    assert found["matches"]
