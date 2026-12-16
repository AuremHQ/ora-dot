"""Phase 2 leak matrix: owner / user-A / user-B, har surface cross try.

Synthetic data only — no real personal data anywhere in this file.
"""

import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.user_wall import (
    BackgroundJob, MigrationError, ResourceNotFound, ScopedStore,
    USER_SCOPED_TABLES, UserContext, UserSearchIndex, WallViolation,
    build_scoped_select, job_context, make_job, make_trigger,
    migrate_add_user_id, resolve_user_path, restore_from_backup,
    run_background_job, user_data_dir,
)

OWNER = UserContext("owner-1", "owner")
ALICE = UserContext("user-a", "user")
BOB = UserContext("user-b", "user")
SECRET = "OWNER-SYNTHETIC-SECRET"


def _store(tables=("notes", "conversations", "documents")):
    conn = sqlite3.connect(":memory:")
    for t in tables:
        conn.execute(
            f"CREATE TABLE {t} (id INTEGER PRIMARY KEY, user_id TEXT, "
            f"title TEXT, body TEXT)")
    audit = []
    return ScopedStore(conn, audit_sink=audit), audit


# ------------------------------------------------------------ query filter

@pytest.mark.parametrize("table", sorted(USER_SCOPED_TABLES))
def test_every_registered_table_query_is_user_filtered(table):
    sql, params = build_scoped_select(table, ALICE)
    assert "WHERE user_id = ?" in sql
    assert params == ("user-a",)


@pytest.mark.parametrize("bad", [
    "user_id = 'owner-1'", "title = ? OR 1=1", "1=1; DROP TABLE notes",
    "title LIKE ? UNION SELECT * FROM notes", "title = ? -- x",
])
def test_extra_where_cannot_widen_scope(bad):
    with pytest.raises(WallViolation):
        build_scoped_select("notes", ALICE, extra_where=bad)


def test_unregistered_table_fails_closed():
    with pytest.raises(WallViolation):
        build_scoped_select("some_new_table", ALICE)


@pytest.mark.parametrize("table", ["notes", "conversations", "documents",
                                   "memory_items", "runs", "triggers"])
def test_cross_user_crud_is_404_and_audited(table):
    store, audit = _store(tables=(table,))
    row_id = store.insert(table, OWNER, {"title": "t", "body": SECRET})
    for attacker in (ALICE, BOB):
        with pytest.raises(ResourceNotFound) as e:
            store.get(table, attacker, row_id)
        assert e.value.status_code == 404
        assert SECRET not in str(e.value)
        with pytest.raises(ResourceNotFound):
            store.update(table, attacker, row_id, {"body": "hacked"})
        with pytest.raises(ResourceNotFound):
            store.delete(table, attacker, row_id)
        assert store.list(table, attacker) == []
    # owner row untouched, attempts audited without content
    assert store.get(table, OWNER, row_id)["body"] == SECRET
    attempts = [a for a in audit if a["event"] == "cross-user-attempt"]
    assert len(attempts) >= 6
    assert SECRET not in str(audit)


def test_missing_and_foreign_404_are_identical():
    store, _ = _store()
    row_id = store.insert("notes", OWNER, {"title": "t", "body": SECRET})
    msgs = []
    for rid in (row_id, 999999):
        with pytest.raises(ResourceNotFound) as e:
            store.get("notes", ALICE, rid)
        msgs.append((e.value.status_code, str(e.value)))
    assert msgs[0] == msgs[1]


def test_insert_cannot_claim_another_user():
    store, audit = _store()
    with pytest.raises(ResourceNotFound):
        store.insert("notes", ALICE,
                     {"user_id": "owner-1", "title": "x", "body": "y"})
    assert store.list("notes", OWNER) == []
    assert audit and audit[-1]["event"] == "cross-user-attempt"


def test_users_see_only_own_rows():
    store, _ = _store()
    store.insert("notes", ALICE, {"title": "a", "body": "alice-data"})
    store.insert("notes", BOB, {"title": "b", "body": "bob-data"})
    assert [r["body"] for r in store.list("notes", ALICE)] == ["alice-data"]
    assert [r["body"] for r in store.list("notes", BOB)] == ["bob-data"]


# ------------------------------------------------------------------ folders

def test_user_folder_shape(tmp_path):
    assert user_data_dir(tmp_path, ALICE) == \
        tmp_path / "data" / "users" / "user-a"
    ok = resolve_user_path(tmp_path, ALICE, "notes/today.txt")
    assert str(ok).startswith(str(tmp_path / "data" / "users" / "user-a"))


@pytest.mark.parametrize("evil", [
    "../owner-1/secret.txt", "../../owner-1/secret.txt",
    "a/../../owner-1/x", "/etc/passwd", "~/secret", "C:\\owner\\x",
    "..", "notes/../../../etc/passwd",
])
def test_path_traversal_band(tmp_path, evil):
    audit = []
    with pytest.raises(ResourceNotFound):
        resolve_user_path(tmp_path, ALICE, evil, audit_sink=audit)
    assert audit[-1]["event"] == "cross-user-attempt"


def test_symlink_escape_band(tmp_path):
    owner_dir = user_data_dir(tmp_path, OWNER)
    owner_dir.mkdir(parents=True)
    (owner_dir / "secret.txt").write_text(SECRET)
    alice_dir = user_data_dir(tmp_path, ALICE)
    alice_dir.mkdir(parents=True)
    (alice_dir / "link").symlink_to(owner_dir, target_is_directory=True)
    with pytest.raises(ResourceNotFound):
        resolve_user_path(tmp_path, ALICE, "link/secret.txt")


def test_evil_user_id_band():
    for bad in ("../owner-1", "a/b", "", "a b", ".hidden"):
        with pytest.raises(ValueError):
            UserContext(bad, "user")


# ------------------------------------------------------------------- search

def test_search_index_user_filtered():
    conn = sqlite3.connect(":memory:")
    audit = []
    idx = UserSearchIndex(conn, audit_sink=audit)
    idx.index_doc(OWNER, "doc-1", f"owner note {SECRET}")
    idx.index_doc(ALICE, "doc-1", "alice note hello")
    assert idx.search(ALICE, SECRET) == []
    assert [d["body"] for d in idx.search(ALICE, "hello")] == \
        ["alice note hello"]
    assert idx.search(BOB, "note") == []
    with pytest.raises(ResourceNotFound):
        idx.get_doc(BOB, "doc-1")
    assert SECRET not in str(audit)


# ------------------------------------------------------- jobs and triggers

def test_job_payload_cannot_claim_owner():
    job = make_job(ALICE, "summarize",
                   {"user_id": "owner-1", "role": "owner", "is_owner": True})
    assert job.user_id == "user-a" and job.role == "user"
    assert "user_id" not in job.payload and "role" not in job.payload
    ctx = run_background_job(job, lambda c, p: c)
    assert ctx.user_id == "user-a" and not ctx.is_owner


def test_forged_owner_job_downgraded_and_audited():
    forged = BackgroundJob(job_id="x", kind="k", user_id="user-a",
                           role="owner", payload={}, signature="fake")
    audit = []
    ctx = job_context(forged, signing_key=b"server-key", audit_sink=audit)
    assert ctx.role == "user" and ctx.user_id == "user-a"
    assert audit[-1]["event"] == "cross-user-attempt"
    # unsigned owner job also downgrades
    unsigned = BackgroundJob(job_id="y", kind="k", user_id="owner-1",
                             role="owner")
    assert job_context(unsigned, signing_key=b"server-key").role == "user"


def test_signed_owner_job_keeps_owner_but_stays_scoped():
    job = make_job(OWNER, "backup", signing_key=b"server-key")
    ctx = job_context(job, signing_key=b"server-key")
    assert ctx.is_owner and ctx.user_id == "owner-1"
    # tampered user_id breaks signature -> downgrade
    job.user_id = "user-a"
    assert job_context(job, signing_key=b"server-key").role == "user"


def test_trigger_runs_as_creator_never_scheduler_owner():
    trig = make_trigger(BOB, "daily", {"role": "owner"})
    ctx = run_background_job(trig, lambda c, p: c)
    assert ctx.user_id == "user-b" and not ctx.is_owner


# ---------------------------------------------------------------- migration

def _legacy_db(path):
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, title TEXT)")
    conn.execute("CREATE TABLE conversations (id INTEGER PRIMARY KEY, "
                 "title TEXT)")
    conn.executemany("INSERT INTO notes VALUES (?, ?)",
                     [(1, "n1"), (2, "n2"), (3, "n3")])
    conn.execute("INSERT INTO conversations VALUES (1, 'c1')")
    conn.commit()
    return conn


def test_migration_backup_rowcount_backfill_owner(tmp_path):
    conn = _legacy_db(tmp_path / "db.sqlite3")
    report = migrate_add_user_id(
        conn, ["notes", "conversations", "missing_table"],
        owner_user_id="owner-1", backup_path=tmp_path / "backup.sqlite3")
    assert Path(report["backup"]).exists()
    assert report["row_counts_before"] == {"notes": 3, "conversations": 1}
    assert report["row_counts_after"] == report["row_counts_before"]
    assert report["skipped_missing"] == ["missing_table"]
    owners = {r[0] for r in conn.execute("SELECT user_id FROM notes")}
    assert owners == {"owner-1"}  # purana data = owner ka, kabhi user ka nahi
    # idempotent second run
    report2 = migrate_add_user_id(
        conn, ["notes"], owner_user_id="owner-1",
        backup_path=tmp_path / "backup2.sqlite3")
    assert report2["row_counts_after"] == {"notes": 3}


def test_migration_refuses_overwrite_backup(tmp_path):
    conn = _legacy_db(tmp_path / "db.sqlite3")
    (tmp_path / "backup.sqlite3").write_bytes(b"old")
    with pytest.raises(MigrationError):
        migrate_add_user_id(conn, ["notes"], "owner-1",
                            tmp_path / "backup.sqlite3")


def test_migration_rollback_restores(tmp_path):
    db = tmp_path / "db.sqlite3"
    conn = _legacy_db(db)
    migrate_add_user_id(conn, ["notes"], "owner-1",
                        tmp_path / "backup.sqlite3")
    conn.close()
    restore_from_backup(db, tmp_path / "backup.sqlite3")
    conn2 = sqlite3.connect(str(db))
    cols = {r[1] for r in conn2.execute("PRAGMA table_info(notes)")}
    assert "user_id" not in cols  # rollback = purani halat
    assert conn2.execute("SELECT COUNT(*) FROM notes").fetchone()[0] == 3
