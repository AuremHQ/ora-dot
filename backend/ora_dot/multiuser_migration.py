"""G2 — real-data migration: user_id on the real tables + mu_notes merge.

This is the script that runs ONCE on Teji's PC data, only on his GO,
with Dot stopped. It never runs by itself: default mode is a dry-run
plan that writes nothing.

    # 1. Dekho kya hoga (kuch likha nahi jata):
    python -m ora_dot.multiuser_migration --db <data_dir>/ora.sqlite3 plan

    # 2. Asal migration (backup pehle, phir sab, phir verify):
    python -m ora_dot.multiuser_migration --db <data_dir>/ora.sqlite3 apply \
        --backup-dir <data_dir>/backups-g2 --confirm-owner-id <id>

    # 3. Baad me kabhi bhi verify:
    python -m ora_dot.multiuser_migration --db <data_dir>/ora.sqlite3 verify

    # Rollback (migration se pehle wali copy wapas; pehle current ki
    # bhi backup banti hai, Dot band hona chahiye):
    python -m ora_dot.multiuser_migration --db <data_dir>/ora.sqlite3 rollback \
        --backup <backup-file> --confirm ROLLBACK

Safety order (roadmap §3, teeno lazmi):
1. Preflight: DB hai, integrity ok, auth_v2 owner hai (G6 bootstrap
   pehle), koi dusra writer lock nahi pakde hue (BEGIN IMMEDIATE probe).
2. Backup: SQLite online-backup API se nayi file (overwrite kabhi
   nahi), backup ki integrity + row counts pre-migration se match,
   sha256 manifest JSON saath me. Backup fail = migration shuru nahi.
3. Migrate: user_wall.migrate_add_user_id (ek transaction, purani
   rows owner ke naam — pre-multi-user data owner ka hai), phir
   user_wall.merge_mu_notes_into_notes (marker se idempotent,
   mu_notes delete nahi hote).
4. Verify: har table ki ginti pehle=baad (notes sirf merged jitni
   badhi), koi NULL user_id nahi, integrity + foreign keys ok.
   Kuch bhi mismatch = error, backup ka path print hota hai rollback
   ke liye. Aadha migration "success" kabhi report nahi hota.

Owner-only tables (vault, credentials, connector tokens, pairing,
devices, preferences, permissions) par user_id NAHI lagta — wo member
ke liye exist hi nahi karte (middleware 404 deta hai); unhe scope
karna ulta leak ka raasta kholta. List neeche OWNER_ONLY_TABLES me
saaf likhi hai aur plan output me dikhti hai.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path

from .user_wall import (
    MigrationError,
    backup_database,
    merge_mu_notes_into_notes,
    migrate_add_user_id,
    restore_from_backup,
    row_counts,
)

# Real per-user data tables (database.py schema). Existing rows are
# the owner's; member rows arrive later with their own user_id.
REAL_USER_TABLES = (
    "conversations", "messages", "message_cards", "message_bots",
    "memory_items", "documents", "notes", "citations",
    "approvals", "scheduled_tasks", "scheduled_drafts",
    "browser_agent_runs", "projects", "saved_prompts",
    "notifications", "bots", "trigger_events", "calendar_reminders",
    "audit_events", "drop_inbox_items", "recall_snapshots",
    "voice_latency_turns",
)

# Never scoped, never member-visible. Listed so the plan shows the
# decision instead of silently skipping them.
OWNER_ONLY_TABLES = (
    "owner", "pairing_codes", "devices", "device_sessions",
    "claim_attempts", "auth_attempts", "preferences",
    "tool_permissions", "site_permissions", "credential_status",
    "credential_meta", "vault_logins", "vault_totp", "vault_notes",
    "credential_skip", "connector_tokens", "local_webhooks",
    "drop_inbox_config", "voice_settings", "watched_folders",
    "model_downloads", "schema_migrations",
    "auth_v2_users", "auth_v2_invites", "auth_v2_sessions",
    "auth_v2_reset_tokens", "auth_v2_rate_limits",
    "auth_v2_audit_events", "sqlite_sequence",
    # messages_fts* owner chat ka full-text index hai — member
    # search isse kabhi unscoped query nahi karega (search_index
    # user_id-filtered hi member ka raasta hai).
    "messages_fts", "messages_fts_config", "messages_fts_content",
    "messages_fts_data", "messages_fts_docsize", "messages_fts_idx",
    "mu_user_meta", "mu_admin_audit", "mu_admin_exports",
    "mu_recovery_codes", "mu_tombstones", "mu_notes",
    "mu_notes_merged", "search_index", "usage_quota",
)


def _connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def _tables(conn) -> set[str]:
    return {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}


def _columns(conn, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _owner(conn) -> dict | None:
    if "auth_v2_users" not in _tables(conn):
        return None
    row = conn.execute(
        "SELECT id, name, status FROM auth_v2_users"
        " WHERE role='owner' ORDER BY id LIMIT 1").fetchone()
    return dict(row) if row else None


def _integrity(conn) -> str:
    return conn.execute("PRAGMA integrity_check").fetchone()[0]


def _fk_violations(conn) -> int:
    return len(conn.execute("PRAGMA foreign_key_check").fetchall())


def preflight(db_path) -> dict:
    """Read-only. Raises MigrationError on anything unsafe."""
    db_path = Path(db_path)
    if not db_path.exists():
        raise MigrationError(f"database nahi mili: {db_path}")
    conn = _connect(db_path)
    try:
        integrity = _integrity(conn)
        if integrity != "ok":
            raise MigrationError(f"integrity_check fail: {integrity}")
        owner = _owner(conn)
        if owner is None:
            raise MigrationError(
                "auth_v2 owner nahi hai — pehle G6 bootstrap chalao: "
                "python -m ora_dot.auth_v2.cli --db <db> bootstrap-owner")
        if owner["status"] != "active":
            raise MigrationError("owner suspended hai — pehle theek karo")
        existing = _tables(conn)
        present = [t for t in REAL_USER_TABLES if t in existing]
        missing = [t for t in REAL_USER_TABLES if t not in existing]
        already = [t for t in present if "user_id" in _columns(conn, t)]
        todo = [t for t in present if t not in already]
        unknown = sorted(existing - set(REAL_USER_TABLES)
                         - set(OWNER_ONLY_TABLES))
        return {
            "db": str(db_path), "owner": owner,
            "tables_present": present, "tables_missing": missing,
            "already_migrated": already, "to_migrate": todo,
            "owner_only_present": [t for t in OWNER_ONLY_TABLES
                                   if t in existing],
            "unknown_tables": unknown,
            "row_counts": row_counts(conn, present),
            "mu_notes_rows": (conn.execute(
                "SELECT COUNT(*) FROM mu_notes").fetchone()[0]
                if "mu_notes" in existing else 0),
            "integrity": integrity,
            "fk_violations": _fk_violations(conn),
        }
    finally:
        conn.close()


def _probe_no_writer(conn) -> None:
    """Dot band hai ya nahi — dusra writer lock pakda ho to ruk jao."""
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("ROLLBACK")
    except sqlite3.OperationalError as e:
        raise MigrationError(
            "database locked hai — Dot band karke phir chalao "
            f"({e})") from e


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def apply_migration(db_path, backup_dir, confirm_owner_id) -> dict:
    db_path, backup_dir = Path(db_path), Path(backup_dir)
    plan = preflight(db_path)
    owner_id = str(plan["owner"]["id"])
    if str(confirm_owner_id) != owner_id:
        raise MigrationError(
            f"--confirm-owner-id {owner_id} hona chahiye "
            f"(plan me owner dekho), mila: {confirm_owner_id!r}")
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    master_backup = backup_dir / f"g2-pre-migration-{stamp}.sqlite3"

    conn = _connect(db_path)
    try:
        _probe_no_writer(conn)
        # 1) Master backup + verify it before touching anything.
        backup_database(conn, master_backup)
        bconn = _connect(master_backup)
        try:
            if _integrity(bconn) != "ok":
                raise MigrationError("backup integrity fail — ruk gaye")
            backup_counts = row_counts(bconn, plan["tables_present"])
        finally:
            bconn.close()
        if backup_counts != plan["row_counts"]:
            raise MigrationError(
                f"backup row counts mismatch: {backup_counts} vs "
                f"{plan['row_counts']} — migration shuru nahi hua")
        manifest = {
            "kind": "g2-pre-migration-backup", "created_at": stamp,
            "db": str(db_path), "backup": str(master_backup),
            "sha256": _sha256(master_backup), "owner_id": owner_id,
            "row_counts": plan["row_counts"],
            "to_migrate": plan["to_migrate"],
            "mu_notes_rows": plan["mu_notes_rows"],
        }
        manifest_path = master_backup.with_suffix(".manifest.json")
        manifest_path.write_text(json.dumps(manifest, indent=2),
                                 encoding="utf-8")

        # 2) user_id migration (own backup inside, transaction).
        mig = migrate_add_user_id(
            conn, list(REAL_USER_TABLES), owner_id,
            backup_dir / f"g2-migrate-step-{stamp}.sqlite3")
        # 3) mu_notes -> notes merge (own backup, idempotent).
        merge = merge_mu_notes_into_notes(
            conn, backup_dir / f"g2-mu-notes-step-{stamp}.sqlite3")
    finally:
        conn.close()

    # 4) Verify on a fresh connection; mismatch is a loud failure.
    check = verify(db_path)
    problems = check["problems"]
    notes_before = plan["row_counts"].get("notes", 0)
    notes_after = check["row_counts"].get("notes", 0)
    if notes_after != notes_before + merge.get("merged", 0):
        problems.append(
            f"notes count {notes_before} -> {notes_after}, "
            f"merged {merge.get('merged', 0)}")
    for table, count in plan["row_counts"].items():
        if table == "notes":
            continue
        if check["row_counts"].get(table) != count:
            problems.append(
                f"{table} count {count} -> "
                f"{check['row_counts'].get(table)}")
    report = {
        "ok": not problems, "owner_id": owner_id,
        "backup": str(master_backup), "manifest": str(manifest_path),
        "migration": mig, "mu_notes_merge": merge,
        "verify": check, "problems": problems,
    }
    if problems:
        raise MigrationError(
            "migration verify FAIL: " + "; ".join(problems)
            + f" — rollback: python -m ora_dot.multiuser_migration "
              f"--db {db_path} rollback --backup {master_backup} "
              f"--confirm ROLLBACK")
    return report


def verify(db_path) -> dict:
    db_path = Path(db_path)
    conn = _connect(db_path)
    try:
        existing = _tables(conn)
        present = [t for t in REAL_USER_TABLES if t in existing]
        problems = []
        if _integrity(conn) != "ok":
            problems.append("integrity_check fail")
        fk = _fk_violations(conn)
        if fk:
            problems.append(f"foreign_key_check: {fk} violations")
        nulls = {}
        for table in present:
            if "user_id" not in _columns(conn, table):
                problems.append(f"{table}: user_id column nahi hai")
                continue
            n = conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE user_id IS NULL"
            ).fetchone()[0]
            if n:
                nulls[table] = n
                problems.append(f"{table}: {n} rows NULL user_id")
        owner = _owner(conn)
        return {
            "ok": not problems, "problems": problems,
            "owner": owner, "row_counts": row_counts(conn, present),
            "null_user_id": nulls,
            "mu_notes_rows": (conn.execute(
                "SELECT COUNT(*) FROM mu_notes").fetchone()[0]
                if "mu_notes" in existing else 0),
            "mu_notes_merged": (conn.execute(
                "SELECT COUNT(*) FROM mu_notes_merged").fetchone()[0]
                if "mu_notes_merged" in existing else 0),
        }
    finally:
        conn.close()


def rollback(db_path, backup_path, confirm) -> dict:
    if confirm != "ROLLBACK":
        raise MigrationError("--confirm ROLLBACK lazmi hai")
    db_path, backup_path = Path(db_path), Path(backup_path)
    if not backup_path.exists():
        raise MigrationError(f"backup nahi mili: {backup_path}")
    bconn = _connect(backup_path)
    try:
        if _integrity(bconn) != "ok":
            raise MigrationError("backup integrity fail — rollback nahi")
    finally:
        bconn.close()
    # Current state bhi bachao pehle (galti se rollback ho to wapas).
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    safety = backup_path.parent / f"g2-pre-rollback-{stamp}.sqlite3"
    conn = _connect(db_path)
    try:
        _probe_no_writer(conn)
        backup_database(conn, safety)
    finally:
        conn.close()
    restore_from_backup(db_path, backup_path)
    return {"ok": True, "restored_from": str(backup_path),
            "pre_rollback_backup": str(safety)}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="ora_dot.multiuser_migration")
    parser.add_argument("--db", required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("plan", help="dry-run, kuch likha nahi jata")
    ap = sub.add_parser("apply", help="backup + migrate + merge + verify")
    ap.add_argument("--backup-dir", required=True)
    ap.add_argument("--confirm-owner-id", required=True)
    sub.add_parser("verify")
    rb = sub.add_parser("rollback")
    rb.add_argument("--backup", required=True)
    rb.add_argument("--confirm", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "plan":
            out = preflight(args.db)
        elif args.command == "apply":
            out = apply_migration(args.db, args.backup_dir,
                                  args.confirm_owner_id)
        elif args.command == "verify":
            out = verify(args.db)
            print(json.dumps(out, indent=2, default=str))
            return 0 if out["ok"] else 1
        else:
            out = rollback(args.db, args.backup, args.confirm)
    except MigrationError as e:
        print(f"FAIL: {e}", file=sys.stderr)
        return 1
    print(json.dumps(out, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
