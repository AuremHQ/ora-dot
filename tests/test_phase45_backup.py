"""Phase 5 encrypted daily backup: retention, restore test, delete
semantics (tombstone re-apply), tamper/traversal refusal."""
import io
import json
import os
import sys
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.admin45 import backup45  # noqa: E402
from ora_dot.admin45.backup45 import Backup45Error  # noqa: E402
from ora_dot.admin45.service import AdminService  # noqa: E402
from ora_dot.admin45.store import Admin45Store  # noqa: E402

PASS = "correct horse battery"


@pytest.fixture()
def env(tmp_path):
    db = tmp_path / "admin45.sqlite3"
    store = Admin45Store(db)
    owner = store.create_user("owner@x.com", "owner", "owner-pass-123")
    member = store.create_user("member@x.com", "member", "member-pass-1")
    store.add_chat(member.user_id, "user", "hello backup")
    return tmp_path, db, store, owner, member


def test_encrypted_roundtrip_and_restore_test(env):
    _tmp, db, _store, _owner, _member = env
    data = backup45.build_backup(db, {}, PASS)
    assert b"hello backup" not in data               # really encrypted
    assert b"member@x.com" not in data
    out = backup45.restore_test(data, PASS)
    assert out["ok"] and out["tables"]["admin45_users"] == 2
    assert out["tables"]["admin45_chat"] == 1
    with pytest.raises(Backup45Error):               # wrong passphrase
        backup45.restore_test(data, "wrong passphrase!!")
    with pytest.raises(Backup45Error):               # no/short passphrase
        backup45.build_backup(db, {}, "short")


def test_tamper_and_traversal_refused(env, tmp_path):
    _tmp, db, _store, _owner, _member = env
    data = bytearray(backup45.build_backup(db, {}, PASS))
    data[-5] ^= 0xFF
    with pytest.raises(Backup45Error):
        backup45.restore_test(bytes(data), PASS)
    # Crafted zip with a traversal member, correctly encrypted:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("../evil.txt", "x")
        z.writestr("manifest.json", json.dumps(
            {"format": 1, "files": {"../evil.txt": "0" * 64}}))
    evil = backup45._encrypt(buf.getvalue(), PASS)
    with pytest.raises(Exception):
        backup45.restore_to(evil, PASS, tmp_path / "dest")
    assert not (tmp_path / "evil.txt").exists()


def test_daily_idempotent_retention_30d(env):
    tmp, db, _store, _owner, _member = env
    bdir = tmp / "backups"
    now = datetime(2026, 12, 16, tzinfo=UTC)
    first = backup45.run_daily_if_due(db, bdir, PASS, now=now)
    assert first["ran"] and first["restore_test"]["ok"]
    second = backup45.run_daily_if_due(db, bdir, PASS, now=now)
    assert second == {"ran": False, "reason": "today's backup exists",
                      "file": first["file"]}
    # 31-day-old backup pruned, 29-day-old kept
    for age in (31, 29):
        f = bdir / f"admin45-old{age}.dotbackup"
        f.write_bytes(b"x")
        t = (now - timedelta(days=age)).timestamp()
        os.utime(f, (t, t))
    removed = backup45.prune_old(bdir, now=now)
    assert removed == ["admin45-old31.dotbackup"]
    assert (bdir / "admin45-old29.dotbackup").exists()


def test_restore_does_not_resurrect_deleted_user(env, tmp_path):
    _tmp, db, store, owner, member = env
    svc = AdminService(store)
    data = backup45.build_backup(db, {}, PASS)       # member alive here
    svc.export_user(owner.user_id, member.user_id)
    svc.delete_user(owner.user_id, member.user_id, confirm=True)
    tomb = store.tombstones()
    out = backup45.restore_to(data, PASS, tmp_path / "restored",
                              tombstones=tomb)
    assert out["tombstones_reapplied"] == 1
    restored = Admin45Store(tmp_path / "restored/db/admin45.sqlite3")
    assert restored.get_user(member.user_id).status == "deleted"
    assert restored.read_chat(member.user_id) == []
    assert restored.get_user(owner.user_id).status == "active"
