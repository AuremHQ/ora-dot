"""Tests for the audit log: append-only, listing, secret redaction."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import audit
from ora_dot.database import Database


def _db(tmp_path):
    return Database(tmp_path / "test.sqlite3")


def test_log_and_list(tmp_path):
    db = _db(tmp_path)
    eid = audit.log_event(db, actor="ora-dot", kind="tool", action="shell",
                          target="echo hi", detail="hi", status="ok")
    assert eid == 1
    events = audit.list_events(db)
    assert len(events) == 1
    assert events[0]["action"] == "shell"
    assert events[0]["status"] == "ok"
    assert audit.count_events(db) == 1


def test_secret_redaction(tmp_path):
    db = _db(tmp_path)
    audit.log_event(db, actor="x", kind="tool", action="shell",
                    target="curl -H 'Authorization: Bearer abc123'",
                    detail="api_key=supersecret123 and token=zzz",
                    status="ok")
    ev = audit.list_events(db)[0]
    assert "abc123" not in ev["target"]
    assert "supersecret123" not in ev["detail"]
    assert "[REDACTED]" in ev["detail"]


def test_audit_is_append_only(tmp_path):
    # No update/delete helpers exist on the audit module.
    assert not hasattr(audit, "update_event")
    assert not hasattr(audit, "delete_event")
