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
0. Dot-live guard (Fix3 race band): apply/rollback se pehle health
   probe (200/401 = Dot zinda), port bind (poori migration tak pakda
   rehta hai taaki Dot beech me start na ho), aur lockfile (pid zinda
   = dusri migration/Dot, pid mara = stale, reclaim karke resume).
   Zinda mila to saaf REFUSE, DB ko haath nahi lagta. Sirf BEGIN
   IMMEDIATE probe kaafi nahi tha: Dot zinda par idle (WAL, koi
   active writer nahi) ho to probe pass ho jata tha aur migration
   Dot ke saath-saath chalti thi.
1. Preflight: DB hai, integrity ok, auth_v2 owner hai (G6 bootstrap
   pehle), koi dusra writer lock nahi pakde hue (BEGIN IMMEDIATE probe).
2. Backup: SQLite online-backup API se nayi file (overwrite kabhi
   nahi), backup ki integrity + row counts pre-migration se match,
   sha256 manifest JSON saath me. Backup fail = migration shuru nahi.
3. Migrate: user_id columns + mu_notes merge EK hi BEGIN IMMEDIATE
   transaction me (purani rows owner ke naam — pre-multi-user data
   owner ka hai; marker se merge idempotent, mu_notes delete nahi
   hote). Counts/NULL check commit se pehle transaction ke andar —
   mismatch = poora rollback, aadha migration kabhi commit nahi
   hota. Beech me kill/bijli jaye to sqlite transaction rollback
   karta hai aur dobara chalana resume hai (stale lock reclaim,
   merged rows duplicate nahi).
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
import contextlib
import gc
import stat
import hashlib
import http.client
import json
import os
import shutil
import socket
import sqlite3
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from .user_wall import (
    MigrationError,
    backup_database,
    row_counts,
    validate_user_id,
)

# Dot-live guard (Fix3). Default wahi jo config.py ka hai; env
# ORA_DOT_HOST / ORA_DOT_PORT ya CLI --host/--port se badlo agar Dot
# kisi aur port par chalta hai — guard galat port dekhe to race khula
# reh jata hai, isliye runbook me port confirm karna lazmi hai.
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8898
LOCKFILE_NAME = "ora-dot-migration.lock"
DOT_LOCKFILE_NAME = "ora-dot.lock"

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
    """WAL writer lock pakda ho to ruk jao (Windows par yahi
    database-is-locked / WinError 32 banta hai). Guard ke baad bhi
    lazmi hai: Dot dusre port par ho to health/bind use nahi
    pakadte, writer lock pakad leta hai."""
    conn.execute("PRAGMA busy_timeout=2000")
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("ROLLBACK")
    except sqlite3.OperationalError as e:
        raise _refuse(
            f"database locked hai, koi writer zinda hai ({e})") from e
    finally:
        conn.execute("PRAGMA busy_timeout=5000")


def _resolve_host_port(host, port):
    if host is None:
        host = os.environ.get("ORA_DOT_HOST") or DEFAULT_HOST
    if port is None:
        raw = os.environ.get("ORA_DOT_PORT")
        port = int(raw) if raw else DEFAULT_PORT
    port = int(port)
    if not 1 <= port <= 65535:
        raise MigrationError(f"galat port: {port}")
    # 0.0.0.0 par bind hota hai, probe hamesha loopback par.
    probe_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    return probe_host, port


def _refuse(reason: str) -> MigrationError:
    return MigrationError(
        f"REFUSE: {reason} — migration nahi chalega. Dot poori tarah "
        "band karo (health jawab na de, port khaali ho), phir dobara "
        "chalao. DB ko haath nahi laga.")


def _pid_alive(pid) -> bool:
    """Lockfile wala pid zinda hai? Windows par os.kill(pid, 0)
    process ko maar sakta hai — wahan OpenProcess se poochho."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return True            # samajh na aaye to zinda maano (safe)
    if pid <= 0:
        return True
    if pid == os.getpid():
        return True
    if sys.platform == "win32":
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong(0)
            if not kernel32.GetExitCodeProcess(
                    handle, ctypes.byref(code)):
                return True
            return code.value == 259        # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@contextlib.contextmanager
def dot_stopped_guard(db_path, host=None, port=None):
    """Teen signal, teeno saaf hon tabhi aage; guard poori apply/
    rollback tak pakda rehta hai (port bind + lockfile), taaki Dot
    beech me start hokar race na bana sake.

    1. health: GET /api/health par 200/401 (ya koi bhi HTTP jawab)
       = Dot zinda.
    2. port bind: bind fail = port pakda hai (Dot start ho raha hai
       ya dusra process). Bind migration khatm hone tak pakda.
    3. lockfile: <db_dir>/ora-dot-migration.lock pid zinda = dusri
       migration chal rahi hai; pid mara = beech me tooti migration
       ka stale lock, reclaim karke resume. <db_dir>/ora-dot.lock
       maujood ho to bhi mana (Dot ka apna lock signal).
    """
    db_path = Path(db_path)
    probe_host, port = _resolve_host_port(host, port)
    dot_lock = db_path.parent / DOT_LOCKFILE_NAME
    if dot_lock.exists():
        raise _refuse(f"Dot lockfile maujood hai: {dot_lock}")
    # 1) health probe — http.client seedha, proxy env beech me nahi.
    status = None
    conn = http.client.HTTPConnection(probe_host, port, timeout=2)
    try:
        conn.request("GET", "/api/health")
        status = conn.getresponse().status
    except (OSError, http.client.HTTPException):
        status = None          # koi HTTP jawab nahi — bind check aage
    finally:
        conn.close()
    if status is not None:
        raise _refuse(
            f"Dot live hai — health {status} "
            f"http://{probe_host}:{port}/api/health par")
    # 2) port bind, poori migration tak pakda.
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):   # Windows steal band
        sock.setsockopt(socket.SOL_SOCKET,
                        socket.SO_EXCLUSIVEADDRUSE, 1)
    try:
        sock.bind((probe_host, port))
        sock.listen(1)
    except OSError as e:
        sock.close()
        raise _refuse(
            f"port {port} pakda hua hai ({e}) — Dot ya dusra "
            "process zinda hai") from e
    # 3) lockfile, stale (mara pid) reclaim karke resume.
    lock_path = db_path.parent / LOCKFILE_NAME
    fd = None
    acquired = False
    try:
        for _ in range(3):
            try:
                fd = os.open(lock_path,
                             os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                break
            except FileExistsError:
                try:
                    info = json.loads(
                        lock_path.read_text(encoding="utf-8"))
                    pid = info.get("pid")
                except (OSError, ValueError):
                    pid = None
                if _pid_alive(pid):
                    raise _refuse(
                        f"lockfile {lock_path} pid {pid} ke paas hai "
                        "— dusri migration chal rahi hai ya Dot band "
                        "nahi hua")
                # Mara pid = aadhi tooti migration. Stale lock hata
                # kar resume; O_EXCL dobara race sambhal lega.
                with contextlib.suppress(FileNotFoundError):
                    lock_path.unlink()
        if fd is None:
            raise _refuse(f"lockfile {lock_path} nahi mila")
        os.write(fd, json.dumps({
            "pid": os.getpid(), "db": str(db_path),
            "started_at": datetime.now(UTC).isoformat(),
        }).encode("utf-8"))
        os.fsync(fd)
        os.close(fd)
        fd = None
        acquired = True
        yield {"host": probe_host, "port": port,
               "lockfile": str(lock_path)}
    finally:
        if fd is not None:
            os.close(fd)
        # Sirf apna (acquire kiya hua) lock hatao — mana hue run ko
        # dusre ka lock todna nahi hai, aur beech me kisi aur ne
        # reclaim kiya ho to uska lock todna race khol dega.
        if acquired:
            try:
                info = json.loads(
                    lock_path.read_text(encoding="utf-8"))
                if info.get("pid") == os.getpid():
                    lock_path.unlink()
            except (OSError, ValueError):
                pass
        sock.close()


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _migrate_one_transaction(conn, plan, owner_id, fail_hook=None):
    """user_id columns + mu_notes merge, EK BEGIN IMMEDIATE
    transaction. Commit se pehle counts/NULL/FK check andar hi —
    kuch bhi mismatch ya beech me tod = poora rollback, DB pehle
    jaisi. Idempotent: column hai to sirf NULL backfill, merge
    marker table se duplicate band."""
    validate_user_id(owner_id)
    present = plan["tables_present"]
    try:
        conn.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as e:
        raise _refuse(
            f"database locked hai, koi writer zinda hai ({e})") from e
    try:
        existing = _tables(conn)
        migrated, skipped = [], []
        for table in REAL_USER_TABLES:
            if table not in existing:
                skipped.append(table)
                continue
            if "user_id" not in _columns(conn, table):
                conn.execute(
                    f"ALTER TABLE {table} ADD COLUMN user_id TEXT")
            conn.execute(
                f"UPDATE {table} SET user_id = ? WHERE user_id IS NULL",
                (owner_id,))
            conn.execute(
                f"CREATE INDEX IF NOT EXISTS idx_{table}_user_id "
                f"ON {table}(user_id)")
            migrated.append(table)
        if fail_hook is not None:
            fail_hook("after_user_id")
        # mu_notes -> notes merge, usi transaction me.
        merge = {"merged": 0, "skipped": "mu_notes table nahi hai"}
        if "mu_notes" in existing:
            if "notes" not in existing:
                raise MigrationError(
                    "notes table nahi hai — merge nahi ho sakta")
            notes_before = conn.execute(
                "SELECT COUNT(*) FROM notes").fetchone()[0]
            conn.execute(
                "CREATE TABLE IF NOT EXISTS mu_notes_merged ("
                " mu_id INTEGER PRIMARY KEY, notes_id INTEGER NOT NULL)")
            rows = conn.execute(
                "SELECT id, user_id, title, body, created_at"
                " FROM mu_notes WHERE id NOT IN"
                " (SELECT mu_id FROM mu_notes_merged) ORDER BY id"
            ).fetchall()
            for mu_id, user_id, title, body, created_at in rows:
                validate_user_id(str(user_id))
                cur = conn.execute(
                    "INSERT INTO notes (title, body, tags, created_at,"
                    " updated_at, user_id) VALUES (?,?,?,?,?,?)",
                    (title or "Untitled", body or "", "", created_at,
                     created_at, str(user_id)))
                conn.execute(
                    "INSERT INTO mu_notes_merged VALUES (?,?)",
                    (mu_id, cur.lastrowid))
            notes_after = conn.execute(
                "SELECT COUNT(*) FROM notes").fetchone()[0]
            if notes_after != notes_before + len(rows):
                raise MigrationError(
                    f"notes count mismatch: {notes_before} -> "
                    f"{notes_after}, merged {len(rows)}")
            merge = {"merged": len(rows), "notes_before": notes_before,
                     "notes_after": notes_after}
        if fail_hook is not None:
            fail_hook("after_mu_merge")
        # Commit se pehle sach check, transaction ke andar: koi
        # rogue writer backup ke baad ghusa ho to counts yahin
        # phat-te hain aur sab rollback ho jata hai.
        after_counts = row_counts(conn, present)
        problems = []
        for table, count in plan["row_counts"].items():
            want = count + (merge.get("merged", 0)
                            if table == "notes" else 0)
            if after_counts.get(table) != want:
                problems.append(
                    f"{table} count {count} -> "
                    f"{after_counts.get(table)} (chaahiye {want})")
        for table in migrated:
            n = conn.execute(
                f"SELECT COUNT(*) FROM {table}"
                " WHERE user_id IS NULL").fetchone()[0]
            if n:
                problems.append(f"{table}: {n} rows NULL user_id")
        fk = _fk_violations(conn)
        if fk:
            problems.append(f"foreign_key_check: {fk} violations")
        if problems:
            raise MigrationError(
                "migration check FAIL, sab rollback: "
                + "; ".join(problems))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    mig = {"migrated": migrated, "skipped_missing": skipped,
           "row_counts_before": plan["row_counts"],
           "row_counts_after": after_counts, "owner_user_id": owner_id}
    return mig, merge


def apply_migration(db_path, backup_dir, confirm_owner_id,
                    host=None, port=None, fail_hook=None) -> dict:
    """Guard (Dot band proof) -> backup -> ek transaction -> verify.
    fail_hook sirf test ke liye hai (beech me tod kar rollback/
    resume proof); asal run me None rehta hai."""
    db_path, backup_dir = Path(db_path), Path(backup_dir)
    with dot_stopped_guard(db_path, host=host, port=port):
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
            # 2) Ek hi transaction: user_id + mu_notes merge + check.
            mig, merge = _migrate_one_transaction(
                conn, plan, owner_id, fail_hook=fail_hook)
            mig["backup"] = str(master_backup)
            merge["backup"] = str(master_backup)
        finally:
            conn.close()
        # 3) Verify fresh connection par, guard abhi bhi pakda hai
        # (Dot verify ke beech start nahi ho sakta).
        check = verify(db_path)
        problems = list(check["problems"])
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
            "backup": str(master_backup),
            "manifest": str(manifest_path),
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


def _atomic_restore(db_path: Path, backup_path: Path) -> None:
    """Backup ko temp file me copy + fsync, phir os.replace — aadhi
    copy kabhi DB nahi banti. Windows par Dot ne file khuli rakhi ho
    to replace PermissionError (WinError 32) deta hai: saaf REFUSE,
    purani DB waisi ki waisi. Sidecar (-wal/-shm) replace ke baad
    hat-te hain warna purana WAL restore par replay ho jata hai."""
    tmp = db_path.with_name(
        f"{db_path.name}.restore-{os.getpid()}.tmp")
    try:
        shutil.copyfile(backup_path, tmp)
        with open(tmp, "r+b") as f:
            os.fsync(f.fileno())
        # Windows WinError 5/32 aksar transient: band sqlite handle
        # release, antivirus/indexer, ya read-only bit. Ek try par
        # REFUSE rollback bina wajah rokta tha. Bounded retry;
        # permanent lock phir bhi saaf REFUSE, DB intact.
        gc.collect()
        with contextlib.suppress(OSError):
            db_path.chmod(db_path.stat().st_mode | stat.S_IWRITE)
        last = None
        for attempt in range(25):
            try:
                os.replace(tmp, db_path)
                last = None
                break
            except PermissionError as e:
                last = e
                if attempt < 24:
                    time.sleep(0.2)
        if last is not None:
            raise _refuse(
                f"DB file khuli/locked hai, restore nahi hua ({last})"
            ) from last
    finally:
        with contextlib.suppress(FileNotFoundError, PermissionError):
            tmp.unlink()
    for suffix in ("-wal", "-shm"):
        sidecar = db_path.with_name(db_path.name + suffix)
        last = None
        for _ in range(25):
            try:
                sidecar.unlink()
                last = None
                break
            except FileNotFoundError:
                last = None
                break
            except PermissionError as e:   # Windows lock chhoot raha hai
                last = e
                time.sleep(0.2)
        if last is not None:
            raise MigrationError(
                f"restore ho gaya par {sidecar} locked hai ({last}) — "
                "Dot band karke ye sidecar haath se hatao, warna "
                "purana WAL restore par replay ho jayega")


def rollback(db_path, backup_path, confirm, host=None, port=None) -> dict:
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
    with dot_stopped_guard(db_path, host=host, port=port):
        # Current state bhi bachao pehle (galti se rollback ho to wapas).
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        safety = backup_path.parent / f"g2-pre-rollback-{stamp}.sqlite3"
        conn = _connect(db_path)
        try:
            _probe_no_writer(conn)
            backup_database(conn, safety)
            # WAL main file me fold karo taaki replace ke baad koi
            # purana frame bacha na rahe.
            busy = conn.execute(
                "PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
            if busy:
                raise _refuse(
                    "WAL checkpoint busy hai — koi reader/writer zinda hai")
        finally:
            conn.close()
        _atomic_restore(db_path, backup_path)
        check = _connect(db_path)
        try:
            if _integrity(check) != "ok":
                raise MigrationError(
                    "restore ke baad integrity fail — safety backup: "
                    f"{safety}")
        finally:
            check.close()
    return {"ok": True, "restored_from": str(backup_path),
            "pre_rollback_backup": str(safety)}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="ora_dot.multiuser_migration")
    parser.add_argument("--db", required=True)
    parser.add_argument("--host", default=None,
                        help="Dot host (default env/127.0.0.1)")
    parser.add_argument("--port", type=int, default=None,
                        help="Dot port (default env/8898); guard "
                             "isi port par health/bind check karta hai")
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
                                  args.confirm_owner_id,
                                  host=args.host, port=args.port)
        elif args.command == "verify":
            out = verify(args.db)
            print(json.dumps(out, indent=2, default=str))
            return 0 if out["ok"] else 1
        else:
            out = rollback(args.db, args.backup, args.confirm,
                           host=args.host, port=args.port)
    except MigrationError as e:
        print(f"FAIL: {e}", file=sys.stderr)
        return 1
    print(json.dumps(out, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
