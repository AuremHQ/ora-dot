"""SQLite storage (WAL mode). One database file, ten tables.

- conversations / messages: chat history, survives restarts.
- audit_events: append-only log of EVERY action the app takes.
  Never updated, never deleted by the app.
- memory_items (v2): user-approved local memory — preferences, facts,
  instructions, project knowledge. Only 'approved' items are ever shown
  to the model; 'proposed' items wait for the user's say-so.
- documents (v2): the document store — managed files live in
  <data_dir>/documents/, registered ones point at an existing file.
- notes (v2): notes and project knowledge the skills can read and write.
- owner / pairing_codes / devices (v3): first-run owner setup and
  device pairing — one owner row, one live pairing code at a time,
  paired devices with a hashed token each (revocable).
- preferences (Profile pane): owner preferences — language and the
  like, one row per key. Plain values only; never a secret (the
  desktop token lives in its own file, never in the database). The
  table is created idempotently on every init, like the rest of the
  schema, so no version bump was needed for it.
- citations (v4): verified claim-level citations saved per run, so the
  UI can open the excerpt after a restart (the run registry is
  in-memory and does not survive one).
- drop_inbox_config / drop_inbox_items (v9): Drop Inbox pilot — the one
  user-chosen read-only folder and its queue bookkeeping (filename, size,
  content hash, noticed time, state). No file contents, no draft text.
- voice_settings (v10): the Voice pane's three separate settings
  (ASR language / reply language / voice) — one row, id = 1.
- vault_logins (v11): Password Vault saved logins. password_enc holds
  the Fernet ciphertext of the password, never the password itself —
  the key lives in <data_dir>/vault.key (0600), never in the DB.

Plain sqlite3, one connection per operation, guarded by a lock.
"""

import json
import sqlite3
import threading
from pathlib import Path

SCHEMA_VERSION = 12

_SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL REFERENCES conversations(id),
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    actor TEXT NOT NULL,
    kind TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    duration_ms INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS memory_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,
    content TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'proposed',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    path TEXT NOT NULL,
    managed INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    body TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Phase 5: owner setup + device pairing. One owner row (id = 1),
-- pairing codes (one live code at a time, hashed, 10-minute life),
-- paired devices (token stored as a hash only, revocable).
CREATE TABLE IF NOT EXISTS owner (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    name TEXT NOT NULL,
    default_model TEXT NOT NULL,
    pairing_enabled INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pairing_codes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used INTEGER NOT NULL DEFAULT 0,
    used_by_device_id INTEGER
);

CREATE TABLE IF NOT EXISTS devices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    last_seen_at TEXT,
    revoked INTEGER NOT NULL DEFAULT 0
);

-- P2: verified citations, saved per run. The run registry lives in
-- memory; this table is what lets the UI open an excerpt after a
-- restart. One row per (run, passage) — re-saving is a no-op.
CREATE TABLE IF NOT EXISTS citations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    conversation_id TEXT,
    passage_id TEXT NOT NULL,
    doc_id INTEGER NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    excerpt TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE(run_id, passage_id)
);

CREATE INDEX IF NOT EXISTS idx_citations_run ON citations(run_id, id);

-- v5 (Dot v2, Permission Model v2): approval cards + scheduled tasks.
-- approvals: one row per action Dot asked about. kind is 'change' or
-- 'delete'; a delete needs confirmations_required = 2, a change 1.
-- undo_data_json is the snapshot taken before execution (previous file
-- content, or "did not exist") — only file/document/note writes have
-- one, and only inside the 60-second undo window.
-- v8 (P0 reliability): an approval now records the ACTUAL outcome
-- of its execution, so a failed execution is never replayed as a
-- success. result_ok is 1 only when the executor returned ok; 
-- result_json is the stored result dict (small, no secrets — a
-- credential fill stores the selector only, never the value).
-- credential_authorized is 1 only when the user explicitly ticked
-- the credential checkbox on the approval card; the model setting
-- allow_credentials=true never authorises a credential on its own.
CREATE TABLE IF NOT EXISTS approvals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    tool TEXT NOT NULL,
    args_json TEXT NOT NULL DEFAULT '{}',
    what TEXT NOT NULL DEFAULT '',
    why TEXT NOT NULL DEFAULT '',
    files_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'pending',
    confirmations INTEGER NOT NULL DEFAULT 0,
    confirmations_required INTEGER NOT NULL DEFAULT 1,
    source TEXT NOT NULL DEFAULT 'chat',
    run_id TEXT,
    conversation_id TEXT,
    undo_data_json TEXT,
    result_ok INTEGER NOT NULL DEFAULT 0,
    result_json TEXT,
    credential_authorized INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    decided_at TEXT,
    executed_at TEXT,
    undo_until TEXT
);

-- scheduled_tasks: rule 5 — a task approved once at scheduling time
-- runs on its schedule with zero prompts. last_* say plainly what
-- happened on the last run. task_type is 'task' or 'digest' (v12):
-- a digest is the morning briefing, whose run waits as a draft.
-- schedule_kind is 'daily', 'weekly', 'cron', 'interval' or 'once'
-- (v2: weekly / cron / once added; times are the PC's local time).
CREATE TABLE IF NOT EXISTS scheduled_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    instruction TEXT NOT NULL,
    schedule_kind TEXT NOT NULL,
    schedule_value TEXT NOT NULL,
    task_type TEXT NOT NULL DEFAULT 'task',
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_run_at TEXT,
    last_status TEXT,
    last_detail TEXT NOT NULL DEFAULT ''
);

-- scheduled_drafts (v12): a scheduled run's output waits here as a
-- reviewable draft — Dot never publishes or sends on its own (7.10).
-- content is the run's reply; actions_json is what ran (tool + ok);
-- held_json is what the run wanted to publish and did NOT
-- (browser_click / browser_fill, held by the gate). status is
-- 'pending', 'reviewed' or 'dismissed'; a dismissed draft's held
-- actions die with it and never run later.
CREATE TABLE IF NOT EXISTS scheduled_drafts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL REFERENCES scheduled_tasks(id),
    title TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    actions_json TEXT NOT NULL DEFAULT '[]',
    held_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'pending',
    run_at TEXT NOT NULL,
    reviewed_at TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_drafts_status ON scheduled_drafts(status, id);
CREATE INDEX IF NOT EXISTS idx_drafts_task ON scheduled_drafts(task_id, id);

CREATE INDEX IF NOT EXISTS idx_approvals_status ON approvals(status, id);
CREATE INDEX IF NOT EXISTS idx_tasks_enabled ON scheduled_tasks(enabled, id);

-- v6 (Dot browser agent): one row per browser run. status is
-- 'running', 'awaiting_approval', 'stopped', 'done', or 'failed'.
-- steps_json is the ordered list of {tool, args, result} the run took
-- (args never hold a credential value — a credential fill records the
-- selector only). summary_json is the Done card: steps, seconds,
-- approvals granted/denied, files downloaded, confirmation text.
CREATE TABLE IF NOT EXISTS browser_agent_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task TEXT NOT NULL,
    conversation_id TEXT,
    status TEXT NOT NULL DEFAULT 'running',
    driver TEXT NOT NULL DEFAULT 'playwright',
    pending_approval_id INTEGER,
    steps_json TEXT NOT NULL DEFAULT '[]',
    summary_json TEXT NOT NULL DEFAULT '{}',
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    finished_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_browser_runs_status ON browser_agent_runs(status, id);

-- Profile pane: owner preferences, one row per key. Plain
-- values only — never a secret. The desktop token lives in its own
-- file (access.py) and is never stored here.
CREATE TABLE IF NOT EXISTS preferences (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, id);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_events(id DESC);
CREATE INDEX IF NOT EXISTS idx_memory_status ON memory_items(status, id);
CREATE INDEX IF NOT EXISTS idx_documents_title ON documents(title);
CREATE INDEX IF NOT EXISTS idx_notes_title ON notes(title);
"""

_lock = threading.Lock()


class Database:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        # P0: a writer that briefly holds the lock (e.g. the scheduler
        # loop) must not fail a reader at once — wait up to 5 s.
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _init(self) -> None:
        with _lock, self._connect() as conn:
            conn.executescript(_SCHEMA)
            applied = {
                r[0]
                for r in conn.execute(
                    "SELECT version FROM schema_migrations")
            }
            for version, migrate in MIGRATIONS:
                if version not in applied:
                    migrate(conn)
                    conn.execute(
                        "INSERT OR IGNORE INTO schema_migrations "
                        "(version) VALUES (?)",
                        (version,),
                    )
            conn.execute(
                "INSERT OR IGNORE INTO schema_migrations (version) VALUES (?)",
                (SCHEMA_VERSION,),
            )
            conn.commit()

    @staticmethod
    def _migrate_v8(conn: sqlite3.Connection) -> None:
        """Idempotent v8 migration: add the approvals outcome columns
        to EXISTING user databases. CREATE TABLE IF NOT EXISTS only
        helps fresh databases — without this step a column-add would
        silently never reach a database created by an older version.
        This is the first entry of the ordered MIGRATIONS list below:
        check each column with PRAGMA table_info, add only the
        missing one. Safe to run on every open, on v6/v7/v8 databases
        alike.
        v7 is skipped on purpose: PRs #17/#18/#22 each already use v7
        for different tables, so P0 targets v8 to avoid colliding.
        """
        existing = {r[1] for r in conn.execute(
            "PRAGMA table_info(approvals)")}
        for column, ddl in (
            ("result_ok", "INTEGER NOT NULL DEFAULT 0"),
            ("result_json", "TEXT"),
            ("credential_authorized", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if column not in existing:
                conn.execute(
                    f"ALTER TABLE approvals ADD COLUMN {column} {ddl}")

    @staticmethod
    def _migrate_v9(conn: sqlite3.Connection) -> None:
        """Idempotent v9 migration: Drop Inbox pilot tables (PR #17).

        Renumbered from the branch's v7 — P0 already took v8, and v7
        was claimed three ways (#17/#18/#22). Queue bookkeeping ONLY:
        filename, size, content hash (the item's version), noticed
        time, state. No file contents, no draft text, no instruction
        text ever lands here. Drafts live in memory only; exports go
        to <data_dir>/exports/. CREATE TABLE / CREATE INDEX IF NOT
        EXISTS, so running it twice (or on a fresh database) is safe.
        """
        conn.executescript("""
CREATE TABLE IF NOT EXISTS drop_inbox_config (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    folder TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS drop_inbox_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filename TEXT NOT NULL,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    mtime_ns INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'new',
    noticed_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_drop_inbox_state ON drop_inbox_items(state, id);
CREATE INDEX IF NOT EXISTS idx_drop_inbox_version ON drop_inbox_items(filename, sha256);
""")

    def execute(self, sql: str, params=()):
        with _lock, self._connect() as conn:
            cur = conn.execute(sql, params)
            conn.commit()
            return cur

    def query(self, sql: str, params=()):
        with _lock, self._connect() as conn:
            return conn.execute(sql, params).fetchall()

    def query_one(self, sql: str, params=()):
        rows = self.query(sql, params)
        return rows[0] if rows else None


    @staticmethod
    def _migrate_v12(conn: sqlite3.Connection) -> None:
        """Idempotent v12 migration: scheduler extras (v2 items
        7.2/7.4/7.10).

        - scheduled_tasks.task_type ('task' | 'digest') for the
          morning briefing. ALTER TABLE ... ADD COLUMN only when
          missing, so a v11 database gets it on open.
        - scheduled_drafts table (reviewable output of scheduled
          runs). CREATE TABLE / CREATE INDEX IF NOT EXISTS, so
          running it twice (or on a fresh database) is safe.
        """
        existing = {r[1] for r in conn.execute(
            "PRAGMA table_info(scheduled_tasks)")}
        if "task_type" not in existing:
            conn.execute(
                "ALTER TABLE scheduled_tasks ADD COLUMN task_type "
                "TEXT NOT NULL DEFAULT 'task'")
        conn.executescript("""
CREATE TABLE IF NOT EXISTS scheduled_drafts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL REFERENCES scheduled_tasks(id),
    title TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    actions_json TEXT NOT NULL DEFAULT '[]',
    held_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'pending',
    run_at TEXT NOT NULL,
    reviewed_at TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_drafts_status ON scheduled_drafts(status, id);
CREATE INDEX IF NOT EXISTS idx_drafts_task ON scheduled_drafts(task_id, id);
""")


    @staticmethod
    def _migrate_v10(conn: sqlite3.Connection) -> None:
        """Idempotent v10 migration: Voice pane settings table (PR #18).

        Renumbered from the branch's v7 — P0 already took v8 and #17
        took v9. One row (id = 1) holding the three separate settings:
        asr_language (DEFAULT 'en-IN'), reply_language (DEFAULT 'en'),
        voice (DEFAULT ''). CREATE TABLE IF NOT EXISTS, so running it
        twice (or on a fresh database) is safe.
        """
        conn.executescript("""
CREATE TABLE IF NOT EXISTS voice_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    asr_language TEXT NOT NULL DEFAULT 'en-IN',
    reply_language TEXT NOT NULL DEFAULT 'en',
    voice TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);
""")

    @staticmethod
    def _migrate_v11(conn: sqlite3.Connection) -> None:
        """Idempotent v11 migration: Password Vault logins table (PR #22).

        Renumbered from the branch's v7 — P0 already took v8, #17 took
        v9 and #18 took v10. password_enc holds the Fernet ciphertext
        of the password, never the password itself; the key lives in
        <data_dir>/vault.key (0600), never in the DB. CREATE TABLE /
        CREATE INDEX IF NOT EXISTS, so running it twice (or on a fresh
        database) is safe.
        """
        conn.executescript("""
CREATE TABLE IF NOT EXISTS vault_logins (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    site TEXT NOT NULL,
    username TEXT NOT NULL,
    password_enc TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_vault_site ON vault_logins(site);
""")


# Ordered, idempotent schema migrations. Each entry is
# (version, function) where function(conn) upgrades a database to
# that version and is safe to run more than once — it checks before
# it alters (see _migrate_v8). Database._init() applies every
# migration whose version is not yet recorded in schema_migrations,
# in version order, and records each one it applies.
#
# Rules for adding one (P1 pre-step, 2026-11-25):
# - Append at the end with the NEXT version number — never renumber
#   an existing entry, and never reuse a version. v7 was claimed by
#   three PRs at once (#17/#18/#22), so P0 skipped to v8; the next
#   migrations take v9, v10, v11 in merge order (#17→v9, #18→v10,
#   #22→v11), then v12 (scheduler extras). SCHEMA_VERSION must stay
#   equal to the highest version in this list.
# - A table that CREATE TABLE IF NOT EXISTS already creates on every
#   init (like #21's version-neutral `preferences`) needs no entry.
MIGRATIONS = [
    (8, Database._migrate_v8),
    (9, Database._migrate_v9),
    (10, Database._migrate_v10),
    (11, Database._migrate_v11),
    (12, Database._migrate_v12),
]


def row_to_dict(row: sqlite3.Row) -> dict:
    return dict(row)
