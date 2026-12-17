"""Phase 4 persistence: prevention metric (T10).

Monthly count of artifact-worthy outputs that stayed chat-only
(classified artifact, but no saved note with their hash). Target
zero. Month 1 is record-only: the number is written to the audit
log, no alert/escalation. From month 2 the metric enforces: any
count above zero is over target.

T10 one chat-only artifact in the test month -> metric reports 1.
"""

from ora_dot import persistence
from ora_dot.database import Database

LIST_REPLY = (
    "Phone link list:\n"
    "- dot.auremcto.com kholo\n"
    "- pairing code PC se lo\n"
    "- phone par code dalo\n"
)
OTHER_LIST = (
    "Grocery list:\n"
    "- doodh\n"
    "- ande\n"
    "- bread\n"
)


def _db(tmp_path):
    return Database(tmp_path / "test.sqlite3")


def _chat(db, conv, role, content, created_at):
    db.execute(
        "INSERT OR IGNORE INTO conversations"
        " (id, title, created_at, updated_at) VALUES (?, '', ?, ?)",
        (conv, created_at, created_at))
    db.execute(
        "INSERT INTO messages (conversation_id, role, content, created_at)"
        " VALUES (?, ?, ?, ?)", (conv, role, content, created_at))


def test_t10_one_chat_only_artifact_reports_one(tmp_path):
    db = _db(tmp_path)
    _chat(db, "conv-1", "assistant", LIST_REPLY, "2026-12-10T10:00:00+00:00")
    metric = persistence.prevention_metric(db, month="2026-12")
    assert metric["month"] == "2026-12"
    assert metric["chat_only_count"] == 1
    assert metric["artifact_total"] == 1
    assert metric["saved_count"] == 0
    assert metric["target"] == 0
    assert metric["mode"] == "record_only"  # month 1: record, no alert
    assert metric["over_target"] is False
    assert metric["chat_only"][0]["artifact_type"] == "list"
    assert metric["chat_only"][0]["conversation_id"] == "conv-1"


def test_saved_artifact_is_not_chat_only(tmp_path):
    db = _db(tmp_path)
    _chat(db, "conv-1", "assistant", LIST_REPLY, "2026-12-10T10:00:00+00:00")
    saved = persistence.write_through(db, LIST_REPLY, conversation_id="conv-1")
    assert saved["status"] == "saved"
    metric = persistence.prevention_metric(db, month="2026-12")
    assert metric["chat_only_count"] == 0
    assert metric["saved_count"] == 1
    assert metric["artifact_total"] == 1


def test_ephemeral_user_and_other_month_not_counted(tmp_path):
    db = _db(tmp_path)
    _chat(db, "c1", "assistant", "theek hai, samajh gaya",
          "2026-12-10T10:00:00+00:00")  # ephemeral
    _chat(db, "c1", "user", LIST_REPLY, "2026-12-10T10:01:00+00:00")
    _chat(db, "c2", "assistant", OTHER_LIST, "2026-11-10T10:00:00+00:00")
    metric = persistence.prevention_metric(db, month="2026-12")
    assert metric["chat_only_count"] == 0
    assert metric["artifact_total"] == 0
    november = persistence.prevention_metric(db, month="2026-11")
    assert november["chat_only_count"] == 1


def test_month1_record_only_then_month2_enforces(tmp_path):
    db = _db(tmp_path)
    _chat(db, "c1", "assistant", LIST_REPLY, "2026-12-10T10:00:00+00:00")
    first = persistence.record_prevention_metric(db, month="2026-12")
    assert first["mode"] == "record_only"
    assert first["chat_only_count"] == 1
    assert first["recorded"] is True
    # recording the same month twice never double-writes the audit row
    again = persistence.record_prevention_metric(db, month="2026-12")
    assert again["recorded"] is False
    rows = db.query(
        "SELECT COUNT(*) AS n FROM audit_events"
        " WHERE action = 'prevention_metric' AND target = '2026-12'")
    assert rows[0]["n"] == 1
    # month 2: target zero is enforced, one chat-only = over target
    _chat(db, "c2", "assistant", OTHER_LIST, "2027-01-05T10:00:00+00:00")
    second = persistence.prevention_metric(db, month="2027-01")
    assert second["mode"] == "enforce"
    assert second["chat_only_count"] == 1
    assert second["over_target"] is True


def test_tools_persistence_metric_wiring(tmp_path):
    from ora_dot import tools
    from ora_dot.config import Settings
    db = _db(tmp_path)
    _chat(db, "c1", "assistant", LIST_REPLY, "2026-12-10T10:00:00+00:00")
    result = tools._persistence_metric(
        db, Settings(data_dir=tmp_path), {"month": "2026-12"})
    assert result["ok"] is True
    assert result["chat_only_count"] == 1
    assert result["target"] == 0
