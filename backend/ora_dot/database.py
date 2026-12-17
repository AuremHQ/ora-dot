"""SQLite storage (WAL mode). One database file, eleven tables.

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
- tool_permissions / site_permissions (v12, version-neutral like
  preferences): per-tool and per-site permission rules, user-set only
  via the API — a site can never grant itself a power.
- conversations.summary (v12, lane A streaming-context): the auto
  summary of the dropped earlier turns, so the next turn (and the
  next session) can pick up where the chat left off.
- projects / saved_prompts (v13, Dot v2 chat table-stakes): projects
  are folders for conversations (conversations.project_id, NULL =
  no project — deleting a project unassigns its chats, never deletes
  them); saved_prompts is the prompt library (title + body).
  conversations.temporary (v13) marks a temporary / incognito chat,
  which is never written to the database at all.
- conversations flags + messages_fts (v14): pin / archive / trash /
  branch columns on conversations, and an FTS5 full-text index over
  messages (search across all history). FTS is best-effort: a SQLite
  without FTS5 still runs, and search falls back to LIKE.
- voice_latency_turns (v15): live-voice turn timings for the published
  voice-latency p95 (lane I). Timings + engine name only — no audio,
  no transcript, no reply text ever lands here.
- vault_totp / vault_notes (v16): TOTP authenticator entries (the
  secret is encrypted with the vault key; only the current code is
  ever shown) and secure notes (the body is encrypted; listings
  carry titles only).
- recall_snapshots (v16): Recall snapshots — content encrypted with
  the vault key. Nothing is ever recorded unless the owner opted in
  AND a Windows Hello check passed for that request; turning the
  opt-in off deletes every snapshot.

- connector_tokens (v17): OAuth tokens for connectors (Gmail first).
  access_token_enc / refresh_token_enc hold Fernet ciphertext —
  the key lives in <data_dir>/vault.key, never in the DB. No token
  ever leaves the server in an API response.
- local_webhooks (v17): outbound webhook URLs for the local API.
  Loopback only — enforced when registering AND at delivery time.
- watched_folders (v20): folders watched as a knowledge base — one
  row per folder; the documents registered from them live in the
  documents table (managed=0).
- bots / conversations.bot_id (v21): the bot roster (Phase 1,
  multi-bot) — one row per bot (name, job, instructions, model,
  skill subset); conversations.bot_id says which bot a thread
  belongs to ('main' = the one assistant Dot has always been).
  Deleting a bot moves its chats to main; chats are never deleted.
- bots.voice (v24): per-bot Piper voice id (Phase 6); '' means the
  reply-language default voice, exactly as before.
Plain sqlite3, one connection per operation, guarded by a lock.
"""

import sqlite3
import threading
from pathlib import Path

SCHEMA_VERSION = 26

_SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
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

-- Sidebar v3 chunk 0: chat cards that survive a reload. Version-
-- neutral (CREATE IF NOT EXISTS); each row carries its own card
-- version, so the schema number is not touched.
CREATE TABLE IF NOT EXISTS message_cards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL,
    message_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    v INTEGER NOT NULL DEFAULT 1,
    state TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_message_cards_conv
    ON message_cards(conversation_id, message_id);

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

-- Permanent-link Chunk 2: 90-day browser sessions per device
-- (sliding expiry, 1-year absolute cap, revocable; token hashed)
-- and pairing-claim attempts for the brute-force limit (IP hashed,
-- code never stored). CREATE TABLE IF NOT EXISTS on every init, so
-- no migration number is claimed (see the MIGRATIONS rules below).
CREATE TABLE IF NOT EXISTS device_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL REFERENCES devices(id),
    token_hash TEXT NOT NULL UNIQUE,
    user_agent TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    last_seen_at TEXT,
    expires_at TEXT NOT NULL,
    absolute_expires_at TEXT NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_device_sessions_device
    ON device_sessions(device_id, revoked);

CREATE TABLE IF NOT EXISTS claim_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ip_hash TEXT NOT NULL,
    success INTEGER NOT NULL DEFAULT 0,
    ts TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_claim_attempts_ip
    ON claim_attempts(ip_hash, ts);
CREATE INDEX IF NOT EXISTS idx_claim_attempts_ts
    ON claim_attempts(ts);

-- Phase 0 (multi-user v2): generic login/invite/pairing-claim
-- rate-limit attempts. Bucket + hashed key only — no raw IP,
-- account name or secret is stored (see sessions.py).
CREATE TABLE IF NOT EXISTS auth_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bucket TEXT NOT NULL,
    key_hash TEXT NOT NULL,
    success INTEGER NOT NULL DEFAULT 0,
    ts TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_auth_attempts_bucket_key
    ON auth_attempts(bucket, key_hash, ts);
CREATE INDEX IF NOT EXISTS idx_auth_attempts_bucket_ts
    ON auth_attempts(bucket, ts);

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
-- one, and only inside the 24-hour undo window.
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
-- happened on the last run. task_type is 'task' or 'digest' (v19):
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

-- scheduled_drafts (v19): a scheduled run's output waits here as a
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

-- v12 (Dot v2 trust & honesty, lane L): per-tool and per-site
-- permission rules. Written ONLY by the user through the
-- token-protected API — never by the model, never by page or file
-- content (no tool writes them). mode is 'allow' | 'ask' | 'deny';
-- no row means 'ask' (the existing gate behaviour). A site rule
-- covers browser tools only, keyed by lowercased host. Like the
-- `preferences` table, these are created idempotently on every init,
-- so no version bump is needed.
CREATE TABLE IF NOT EXISTS tool_permissions (
    tool TEXT PRIMARY KEY,
    mode TEXT NOT NULL DEFAULT 'ask',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS site_permissions (
    site TEXT NOT NULL,
    tool TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'ask',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (site, tool)
);

-- CV-1: the result of the last test of a saved credential, per
-- site + account. Status and a fixed message only; never the secret.
-- Version-neutral (no migration): CREATE IF NOT EXISTS.
CREATE TABLE IF NOT EXISTS credential_status (
    site TEXT NOT NULL,
    account_id TEXT NOT NULL,
    status TEXT NOT NULL,
    message TEXT NOT NULL DEFAULT '',
    checked_at TEXT NOT NULL,
    PRIMARY KEY (site, account_id)
);

-- CV-3: what the vault list shows beside a credential: its kind (pat /
-- token / api_key) and when a tool last used it. No secret.
CREATE TABLE IF NOT EXISTS credential_meta (
    site TEXT NOT NULL,
    account_id TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT '',
    last_used_at TEXT,
    PRIMARY KEY (site, account_id)
);

CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, id);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_events(id DESC);
CREATE INDEX IF NOT EXISTS idx_memory_status ON memory_items(status, id);
CREATE INDEX IF NOT EXISTS idx_documents_title ON documents(title);
CREATE INDEX IF NOT EXISTS idx_notes_title ON notes(title);
-- Sidebar v3 chunk 1: which bot wrote / answered a message in the one
-- shared thread. Version-neutral (no migration); rows go with the
-- message (ON DELETE CASCADE, foreign_keys is ON).
CREATE TABLE IF NOT EXISTS message_bots (
    message_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
    conversation_id TEXT NOT NULL,
    bot_id TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_message_bots_conv ON message_bots(conversation_id);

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
    def _migrate_v19(conn: sqlite3.Connection) -> None:
        """Idempotent v19 migration: scheduler extras (v2 items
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
    @staticmethod
    def _migrate_v17(conn: sqlite3.Connection) -> None:
        """Idempotent v17 migration: connector OAuth tokens + local
        webhooks (lane G, MCP + Gmail + local API).

        connector_tokens: one row per connector (Gmail first).
        Tokens are Fernet ciphertext (vault key), never plaintext;
        account_email is the only readable field. local_webhooks:
        outbound webhook URLs for the local API — loopback only
        (enforced in local_api.py at register AND delivery time).
        CREATE TABLE IF NOT EXISTS, so running it twice (or on a
        fresh database) is safe.
        """
        conn.executescript("""
CREATE TABLE IF NOT EXISTS connector_tokens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    connector TEXT NOT NULL UNIQUE,
    account_email TEXT NOT NULL DEFAULT '',
    access_token_enc TEXT NOT NULL DEFAULT '',
    refresh_token_enc TEXT NOT NULL DEFAULT '',
    token_expires_at INTEGER NOT NULL DEFAULT 0,
    scopes TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS local_webhooks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT NOT NULL,
    event TEXT NOT NULL DEFAULT 'chat_done',
    created_at TEXT NOT NULL,
    last_status TEXT,
    last_delivered_at TEXT
);
""")

    @staticmethod
    def _migrate_v16(conn: sqlite3.Connection) -> None:
        """Idempotent v16 migration: vault TOTP + secure notes and
        Recall snapshots (Dot v2, lane F — renumbered from v12 at
        rebase time because lanes A–E and I merged first and kept
        v12–v15).

        vault_totp: secret_enc holds the Fernet ciphertext of the
        base32 TOTP secret — the secret is never returned by any
        route; only the current 6-digit code is computed and shown.
        vault_notes: body_enc holds the Fernet ciphertext of the
        note body; listings carry titles only. recall_snapshots:
        content_enc holds the Fernet ciphertext of the snapshot
        content; nothing is recorded unless the owner opted in AND
        a Windows Hello check passed. CREATE TABLE / CREATE INDEX
        IF NOT EXISTS, so running it twice (or on a fresh database)
        is safe.
        """
        conn.executescript("""
CREATE TABLE IF NOT EXISTS credential_skip (
    conversation_id TEXT NOT NULL,
    service TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 0,
    skipped INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (conversation_id, service)
);

CREATE TABLE IF NOT EXISTS vault_totp (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    site TEXT NOT NULL,
    username TEXT NOT NULL,
    secret_enc TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_vault_totp_site ON vault_totp(site);

CREATE TABLE IF NOT EXISTS vault_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    body_enc TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_vault_notes_title ON vault_notes(title);

CREATE TABLE IF NOT EXISTS recall_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    content_enc TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_recall_created ON recall_snapshots(created_at);
""")


    @staticmethod
    def _migrate_v12(conn: sqlite3.Connection) -> None:
        """Idempotent v12 migration: session-summary column on
        conversations (lane A, Dot v2). The auto summary of the
        dropped earlier turns lives here, so the next turn (and the
        next session) can pick up where the chat left off. ALTER
        TABLE ... ADD COLUMN, only when the column is missing, so
        running it twice (or on a fresh database, where _SCHEMA
        already creates it) is safe.
        """
        existing = {r[1] for r in conn.execute(
            "PRAGMA table_info(conversations)")}
        if "summary" not in existing:
            conn.execute(
                "ALTER TABLE conversations ADD COLUMN summary "
                "TEXT NOT NULL DEFAULT ''")


    @staticmethod
    def _migrate_v13(conn: sqlite3.Connection) -> None:
        """Idempotent v13 migration: chat table-stakes (Dot v2 lane B).

        - projects: folders for conversations. A project name is
          unique; deleting a project unassigns its conversations
          (project_id -> NULL) — chats are never deleted with it.
        - saved_prompts: the prompt library — title + body.
        - conversations.project_id / conversations.temporary: the
          project a chat belongs to (NULL = none), and whether the
          chat is temporary (1 = incognito — such a chat is never
          written to the database at all, so the flag is only ever
          0 on a stored row; it exists so the API can report it).
        CREATE TABLE / CREATE INDEX IF NOT EXISTS plus a
        PRAGMA table_info check before each ALTER, so running it
        twice (or on a fresh database) is safe.
        """
        conn.executescript("""
CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS saved_prompts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
""")
        existing = {r[1] for r in conn.execute(
            "PRAGMA table_info(conversations)")}
        for column, ddl in (
            ("project_id", "INTEGER REFERENCES projects(id) ON DELETE SET NULL"),
            ("temporary", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if column not in existing:
                conn.execute(
                    f"ALTER TABLE conversations ADD COLUMN {column} {ddl}")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_conversations_project "
            "ON conversations(project_id, updated_at DESC)")


    @staticmethod
    def _migrate_v14(conn: sqlite3.Connection) -> None:
        """Idempotent v14 migration: chat search + pin / archive /
        trash + branching (Lane C, Dot v2 items 1.5/1.8/1.9).

        conversations gains four columns: pinned, archived, trashed
        (all INTEGER 0/1, default 0) and parent_id (the conversation
        a branch came from, NULL otherwise). Trash is recoverable by
        design — nothing here deletes a row.

        messages_fts is an FTS5 index over message content AND
        conversation titles (G24 — search must be a real full-text
        index, not LIKE %q%, and must find a chat by its title as
        well as by its messages). It is kept in sync by three
        triggers (insert / delete / update) and backfilled from
        existing messages. Renaming a conversation re-indexes its
        titles — see chat_history.set_flags. FTS5 is required for
        search: if this SQLite was built without it, the DDL raises
        and is caught here so startup never fails over search, and
        chat_history.search_conversations then returns a plain error
        instead of silently scanning with LIKE. The backfill only
        indexes rows not already indexed, so running it twice is safe.
        If the table exists from the pre-G24 shape (no title column)
        it is rebuilt — that shape never shipped, so no real index
        is lost.
        """
        existing = {r[1] for r in conn.execute(
            "PRAGMA table_info(conversations)")}
        for column, ddl in (
            ("pinned", "INTEGER NOT NULL DEFAULT 0"),
            ("archived", "INTEGER NOT NULL DEFAULT 0"),
            ("trashed", "INTEGER NOT NULL DEFAULT 0"),
            ("parent_id", "TEXT"),
        ):
            if column not in existing:
                conn.execute(
                    f"ALTER TABLE conversations ADD COLUMN {column} {ddl}")
        try:
            fts_cols = {r[1] for r in conn.execute(
                "PRAGMA table_info(messages_fts)")}
            if fts_cols and "title" not in fts_cols:
                conn.execute("DROP TABLE messages_fts")
                for trigger in ("messages_fts_insert",
                                "messages_fts_delete",
                                "messages_fts_update"):
                    conn.execute(f"DROP TRIGGER IF EXISTS {trigger}")
            conn.execute("""
CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
    content, title, conversation_id UNINDEXED, role UNINDEXED,
    created_at UNINDEXED, tokenize='porter unicode61'
);
""")
            conn.executescript("""
CREATE TRIGGER IF NOT EXISTS messages_fts_insert
AFTER INSERT ON messages BEGIN
  INSERT INTO messages_fts(rowid, content, title, conversation_id, role, created_at)
  VALUES (new.id, new.content,
          (SELECT title FROM conversations WHERE id = new.conversation_id),
          new.conversation_id, new.role, new.created_at);
END;

CREATE TRIGGER IF NOT EXISTS messages_fts_delete
AFTER DELETE ON messages BEGIN
  DELETE FROM messages_fts WHERE rowid = old.id;
END;

CREATE TRIGGER IF NOT EXISTS messages_fts_update
AFTER UPDATE ON messages BEGIN
  DELETE FROM messages_fts WHERE rowid = old.id;
  INSERT INTO messages_fts(rowid, content, title, conversation_id, role, created_at)
  VALUES (new.id, new.content,
          (SELECT title FROM conversations WHERE id = new.conversation_id),
          new.conversation_id, new.role, new.created_at);
END;
""")
            conn.execute("""
INSERT INTO messages_fts(rowid, content, title, conversation_id, role, created_at)
SELECT m.id, m.content, c.title, m.conversation_id, m.role, m.created_at
FROM messages m JOIN conversations c ON c.id = m.conversation_id
WHERE NOT EXISTS (SELECT 1 FROM messages_fts WHERE rowid = m.id)
""")
        except sqlite3.Error:
            # No FTS5 in this SQLite build — search reports it plainly.
            pass


    @staticmethod
    def _migrate_v15(conn: sqlite3.Connection) -> None:
        """Idempotent v15 migration: live-voice turn-latency table
        (lane I, Dot v2 2.8 — the published voice-latency p95).

        Timings only (STT / think / first-TTS-chunk / utterance-end
        -> first-audio total), the barge-in flag, and the engine name
        that produced them. No audio, no transcript, no reply text
        ever lands here. CREATE TABLE / CREATE INDEX IF NOT EXISTS,
        so running it twice (or on a fresh database) is safe.
        """
        conn.executescript("""
CREATE TABLE IF NOT EXISTS voice_latency_turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    turn_id TEXT NOT NULL,
    started_at TEXT NOT NULL,
    stt_ms REAL NOT NULL DEFAULT 0,
    think_ms REAL NOT NULL DEFAULT 0,
    tts_first_ms REAL NOT NULL DEFAULT 0,
    total_ms REAL NOT NULL DEFAULT 0,
    barge_in INTEGER NOT NULL DEFAULT 0,
    engine TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_voice_latency_started
    ON voice_latency_turns(started_at, id);
""")

    @staticmethod
    def _migrate_v18(conn: sqlite3.Connection) -> None:
        """Idempotent v18 migration: notifications + model_downloads
        tables (Dot v2 lane H — desktop toasts 7.8, quiet hours 7.11,
        resume paused model download 10.10).

        notifications holds one row per toast: kind/title/body, the
        delivery state (delivered_via: pending/in-app/windows/held),
        the thread it deep-links to, whether the OS toast may fire
        for it (os_eligible), whether it breaks through quiet hours
        (blocker), and the job it belongs to (job_key/job_state) so
        the UI mutates one toast in place instead of stacking a
        second. long_task marks the rows that make the permission
        ask due. model_downloads is the resume state for model
        pulls: the bytes Ollama already finished survive a pause, a
        cancel, a crash, or a restart. CREATE TABLE IF NOT EXISTS,
        so running it twice (or on a fresh database) is safe.
        """
        conn.executescript("""
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    read INTEGER NOT NULL DEFAULT 0,
    delivered_via TEXT NOT NULL DEFAULT 'in-app',
    suppressed_quiet_hours INTEGER NOT NULL DEFAULT 0,
    thread_id TEXT NOT NULL DEFAULT '',
    os_eligible INTEGER NOT NULL DEFAULT 0,
    blocker INTEGER NOT NULL DEFAULT 0,
    job_key TEXT NOT NULL DEFAULT '',
    job_state TEXT NOT NULL DEFAULT 'done',
    long_task INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_notifications_unread
    ON notifications(read, created_at);

CREATE TABLE IF NOT EXISTS model_downloads (
    model TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    source_url TEXT NOT NULL DEFAULT '',
    bytes_completed INTEGER NOT NULL DEFAULT 0,
    bytes_total INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
""")


    @staticmethod
    def _migrate_v20(conn: sqlite3.Connection) -> None:
        """Idempotent v20 migration: watched folders table (lane K,
        6.3). One row per watched folder: the absolute folder path,
        enabled flag, timestamps. Documents registered from a folder
        live in the documents table (managed=0); unwatching never
        deletes them. CREATE TABLE / CREATE INDEX IF NOT EXISTS, so
        running it twice (or on a fresh database) is safe.
        """
        conn.executescript("""
CREATE TABLE IF NOT EXISTS watched_folders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    folder TEXT NOT NULL UNIQUE,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_watched_folders_enabled
    ON watched_folders(enabled, id);
""")


    @staticmethod
    def _migrate_v21(conn: sqlite3.Connection) -> None:
        """Idempotent v21 migration: bot roster (Phase 1, multi-bot).

        - bots table: one row per bot — name, job, instructions,
          model (empty = the default model), skills_json (JSON list;
          empty = all skills). Seeded with the starter roster (Dot
          + Coder + Researcher + Support) via bots.seed_bots, which
          uses INSERT OR IGNORE, so running it twice is safe.
        - conversations.bot_id: which bot a thread belongs to.
          ALTER TABLE ... ADD COLUMN only when missing, so a v20
          database gets it on open; existing rows backfill to
          'main' (the one assistant Dot has always been).
        CREATE TABLE / CREATE INDEX IF NOT EXISTS, so running it
        twice (or on a fresh database) is safe. The bots import is
        deferred: bots.py imports this module, so a top-level
        import would be a cycle.
        """
        from . import bots as _bots

        conn.executescript("""
CREATE TABLE IF NOT EXISTS bots (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    job TEXT NOT NULL DEFAULT '',
    instructions TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    -- voice arrived in v24; it is in the CREATE too so a bots
    -- table recreated by v21 (record deleted) is never missing it.
    voice TEXT NOT NULL DEFAULT '',
    skills_json TEXT NOT NULL DEFAULT '[]',
    -- custom_skills_json arrived in v25; in the CREATE too, same
    -- reason as voice above.
    custom_skills_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_bots_created ON bots(created_at, id);

""")
        existing = {r[1] for r in conn.execute(
            "PRAGMA table_info(conversations)")}
        if "bot_id" not in existing:
            conn.execute(
                "ALTER TABLE conversations ADD COLUMN bot_id "
                "TEXT NOT NULL DEFAULT 'main'")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_conversations_bot "
            "ON conversations(bot_id, updated_at DESC)")
        conn.execute(
            "UPDATE conversations SET bot_id = 'main' "
            "WHERE bot_id IS NULL OR bot_id = ''")
        _bots.seed_bots(conn)


    @staticmethod
    def _migrate_v22(conn: sqlite3.Connection) -> None:
        """Idempotent v22 migration: triggers (Phase 2, automations).

        - scheduled_tasks gains the trigger columns: trigger_kind
          ('schedule' | 'gmail' | 'webhook', default 'schedule' —
          every existing task is a time trigger), bot_id (default
          'main' — the bot that runs it and whose chat the firing
          surfaces in), event_match_json (the Gmail from/subject
          match or the webhook path slug), webhook_secret_hash
          (SHA-256 of the secret shown once at creation — the
          secret itself is never stored). ALTER TABLE ... ADD
          COLUMN only when missing, so a v21 database gets them
          on open.
        - trigger_events: the seen-set + the event log. One row per
          firing event (Gmail message id, or a short hash of the
          webhook body) — the poll checks it before firing, so the
          same email never fires twice.
        CREATE TABLE / CREATE INDEX IF NOT EXISTS, so running it
        twice (or on a fresh database) is safe.
        """
        existing = {r[1] for r in conn.execute(
            "PRAGMA table_info(scheduled_tasks)")}
        for column, definition in (
                ("trigger_kind",
                 "TEXT NOT NULL DEFAULT 'schedule'"),
                ("bot_id", "TEXT NOT NULL DEFAULT 'main'"),
                ("event_match_json", "TEXT NOT NULL DEFAULT '{}'"),
                ("webhook_secret_hash", "TEXT NOT NULL DEFAULT ''")):
            if column not in existing:
                conn.execute(
                    "ALTER TABLE scheduled_tasks ADD COLUMN "
                    f"{column} {definition}")
        conn.executescript("""
CREATE TABLE IF NOT EXISTS trigger_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trigger_id INTEGER NOT NULL REFERENCES scheduled_tasks(id),
    source TEXT NOT NULL,
    external_id TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    seen_at TEXT NOT NULL,
    run_status TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_trigger_events_trigger
    ON trigger_events(trigger_id, seen_at DESC);
CREATE INDEX IF NOT EXISTS idx_trigger_events_seen
    ON trigger_events(trigger_id, source, external_id);
""")

    @staticmethod
    def _migrate_v23(conn: sqlite3.Connection) -> None:
        """Idempotent v23 migration: calendar reminders (Phase 4,
        connected apps).

        - calendar_reminders: the seen-set for upcoming-event
          reminders that surface in chat. One row per reminded
          event occurrence (Google event id + its start — recurring
          occurrences carry per-occurrence ids), so the reminder
          poll never posts the same line twice, even across a
          restart. trigger_events cannot hold these: its
          trigger_id references a scheduled task, and a calendar
          reminder belongs to no trigger.
        CREATE TABLE / CREATE INDEX IF NOT EXISTS, so running it
        twice (or on a fresh database) is safe.
        """
        conn.executescript("""
CREATE TABLE IF NOT EXISTS calendar_reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL,
    event_start TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    reminded_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_calendar_reminders_seen
    ON calendar_reminders(event_id, event_start);
""")

    @staticmethod
    def _migrate_v24(conn: sqlite3.Connection) -> None:
        """Idempotent v24 migration: per-bot Piper voice (Phase 6,
        voices + playbooks).

        bots.voice is the bot's own local Piper voice id; '' means
        the reply-language default, exactly the pre-Phase-6
        behaviour. ALTER TABLE ... ADD COLUMN only when missing.
        On a fresh database the bots table is created by v21 in the
        same init, so the column check works there too.
        """
        existing = {r[1] for r in conn.execute(
            "PRAGMA table_info(bots)")}
        if existing and "voice" not in existing:
            conn.execute(
                "ALTER TABLE bots ADD COLUMN voice "
                "TEXT NOT NULL DEFAULT ''")

    @staticmethod
    def _migrate_v25(conn: sqlite3.Connection) -> None:
        """Idempotent v25 migration: per-bot custom skill files.

        bots.custom_skills_json holds the skill/plugin files the
        user added to that one bot in the editor (JSON list of
        {name, filename, content}; '[]' = none, exactly the old
        behaviour). ALTER TABLE ... ADD COLUMN only when missing.
        """
        existing = {r[1] for r in conn.execute(
            "PRAGMA table_info(bots)")}
        if existing and "custom_skills_json" not in existing:
            conn.execute(
                "ALTER TABLE bots ADD COLUMN custom_skills_json "
                "TEXT NOT NULL DEFAULT '[]'")


    @staticmethod
    def _migrate_v26(conn: sqlite3.Connection) -> None:
        """Idempotent v26 migration: credential_skip table.

        The table first landed inside _migrate_v16 AFTER live
        databases had already recorded v16 (PC, Dec 16: migrations
        to v25, vault tables present, credential_skip absent), so
        those databases never got it and every credential-skip path
        died with "no such table: credential_skip" and no reply.
        A new version is the only route that reaches them:
        CREATE TABLE IF NOT EXISTS, safe on fresh databases too
        (where v16 already created it)."""
        conn.executescript("""
CREATE TABLE IF NOT EXISTS credential_skip (
    conversation_id TEXT NOT NULL,
    service TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 0,
    skipped INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (conversation_id, service)
);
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
#   #22→v11). SCHEMA_VERSION must stay equal to the highest version
#   in this list. v12 is lane A (session summary), v13 is lane B
#   (projects / saved prompts), v14 is Lane C (chat search +
#   pin/archive/trash + branch, Dot v2 items 1.5/1.8/1.9),
#   v15 is lane I (voice_latency_turns).
#   v16 is lane F (vault_totp / vault_notes / recall_snapshots),
#   v17 is lane G (connector_tokens / local_webhooks).
#   v18 is lane H (notifications + model_downloads).
#   v19 is lane J (scheduled_tasks.task_type + scheduled_drafts).
#   v20 is lane K (watched_folders).
#   v21 is Phase 1 (bot roster: bots table + conversations.bot_id).
# - A table that CREATE TABLE IF NOT EXISTS already creates on every
#   init (like #21's version-neutral `preferences`) needs no entry.
#   v20 (lane K): watched_folders.
#   v21 is Phase 1 (bot roster: bots table + conversations.bot_id).
#   v22 is Phase 2 (triggers: scheduled_tasks trigger columns +
#   trigger_events).
#   v23 is Phase 4 (connected apps: calendar_reminders seen-set).
#   v24 is Phase 6 (voices + playbooks: bots.voice).
#   v25 is per-bot custom skill files (bots.custom_skills_json).
#   v26 is credential_skip (landed in v16 after live DBs
#   had recorded v16, so it never reached them).
MIGRATIONS = [
    (8, Database._migrate_v8),
    (9, Database._migrate_v9),
    (10, Database._migrate_v10),
    (11, Database._migrate_v11),
    (12, Database._migrate_v12),
    (13, Database._migrate_v13),
    (14, Database._migrate_v14),
    (15, Database._migrate_v15),
    (16, Database._migrate_v16),
    (17, Database._migrate_v17),
    (18, Database._migrate_v18),
    (19, Database._migrate_v19),
    (20, Database._migrate_v20),
    (21, Database._migrate_v21),
    (22, Database._migrate_v22),
    (23, Database._migrate_v23),
    (24, Database._migrate_v24),
    (25, Database._migrate_v25),
    (26, Database._migrate_v26),
]


def row_to_dict(row: sqlite3.Row) -> dict:
    return dict(row)
