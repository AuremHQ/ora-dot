"""P1 pre-step (2026-11-25): ordered idempotent MIGRATIONS list +
router-registration guard.

Migration tests:
1. MIGRATIONS is ordered by version, versions are unique, and the
   highest version equals SCHEMA_VERSION (23 — Phase 4's v23 on top
   of Phase 2's v22, Phase 1's v21, lane K's v20, lane J's v19, lane H's v18, lane G's v17,
   lane F's v16, lane I's v15, Lane C's v14, lane B's v13,
   lane A's v12, PR #22's v11, PR #18's v10, PR #17's v9 and P0's
   v8, never renumbered).
2. _init is idempotent: opening the same database twice leaves the
   schema (tables, columns, indexes) and schema_migrations identical.
3. A v6 database (approvals table WITHOUT the three v8 columns, no
   row in schema_migrations) gets the columns added and versions 8,
   9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22 and 23 recorded
   on open; a v23 database is left untouched.
   A v8 database (drop_inbox tables + version 9 removed) gets the v9
   migration on open; a v9 database (voice_settings + version 10
   removed) gets the v10 migration on open; a v10 database
   (vault_logins + version 11 removed) gets the v11 migration on
   open; a v15 database (vault_totp / vault_notes /
   recall_snapshots + version 16 removed) gets the v16 migration
   on open; a v16 database (connector_tokens +
   local_webhooks + version 17 removed) gets the v17 migration
   on open; a v17 database (notifications + model_downloads
   tables and version 18 removed) gets the v18 migration on open;
   a v18 database (scheduled_drafts table + task_type column
   + version 19 removed) gets the v19 migration on open;
   a v19 database (watched_folders table + version 20 removed)
   gets the v20 migration on open; a v20 database (bots table +
   conversations.bot_id column + version 21 removed) gets the v21
   migration on open; a v21 database (trigger columns +
   trigger_events table + version 22 removed) gets the v22
   migration on open; a v22 database (calendar_reminders table +
   version 23 removed) gets the v23 migration on open.

Router guard (#16 incident: routers were silently missing from
create_app(), so endpoints 404'd with no test failing):
create_app() must register ALL 39 routers — the 29 defined in
api/__init__.py plus autopilot_router and demo_invoices_router,
plus profile_router (PR #21), drop_inbox_router (PR #17),
voice_router (PR #18) and vault_router (PR #22),
plus projects_router and prompts_router (Dot v2 lane B),
plus hello_router, recall_router and data_router (lane F),
plus mcp_router, connectors_router and local_router (lane G),
plus notifications_router, backup_router and downloads_router (lane H),
plus scheduler_router (lane J),
plus watched_router (lane K),
plus bots_router (Phase 1 — bot roster),
plus triggers_router (Phase 2 — trigger run history).
Lane C adds no router — its routes live on chat_router (list/search/pin/
trash/branch/import), and each one is listed in EXPECTED_ROUTES
below.
Every route path each router owns is asserted present in app.routes,
so dropping any router (or any of its routes) fails this test.
"""

import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.database import MIGRATIONS, SCHEMA_VERSION, Database

V8_COLUMNS = ("result_ok", "result_json", "credential_authorized")

# Pre-v8 approvals table: every column _SCHEMA has EXCEPT the three
# v8 outcome columns. This is what a v6 user database looks like.
V6_APPROVALS_COLUMNS = (
    "id INTEGER PRIMARY KEY AUTOINCREMENT",
    "kind TEXT NOT NULL",
    "tool TEXT NOT NULL",
    "args_json TEXT NOT NULL DEFAULT '{}'",
    "what TEXT NOT NULL DEFAULT ''",
    "why TEXT NOT NULL DEFAULT ''",
    "files_json TEXT NOT NULL DEFAULT '[]'",
    "status TEXT NOT NULL DEFAULT 'pending'",
    "confirmations INTEGER NOT NULL DEFAULT 0",
    "confirmations_required INTEGER NOT NULL DEFAULT 1",
    "source TEXT NOT NULL DEFAULT 'chat'",
    "run_id TEXT",
    "conversation_id TEXT",
    "undo_data_json TEXT",
    "created_at TEXT NOT NULL",
    "decided_at TEXT",
    "executed_at TEXT",
    "undo_until TEXT",
)


def _schema_snapshot(path):
    """(tables, columns, indexes) of a database, for before/after."""
    conn = sqlite3.connect(str(path))
    try:
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")
        }
        columns = {
            t: tuple(
                (c[1], c[2], c[3])
                for c in conn.execute(f"PRAGMA table_info({t})")
            )
            for t in sorted(tables)
        }
        indexes = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'")
        }
        return tables, columns, indexes
    finally:
        conn.close()


def _applied_versions(path):
    conn = sqlite3.connect(str(path))
    try:
        return {
            r[0]
            for r in conn.execute("SELECT version FROM schema_migrations")
        }
    finally:
        conn.close()


def test_migrations_ordered_unique_and_capped_by_schema_version():
    versions = [v for v, _ in MIGRATIONS]
    assert versions, "MIGRATIONS must not be empty"
    assert versions == sorted(versions), (
        f"MIGRATIONS out of order: {versions}")
    assert len(set(versions)) == len(versions), (
        f"duplicate version in MIGRATIONS: {versions}")
    assert versions[-1] == SCHEMA_VERSION, (
        f"highest migration {versions[-1]} != SCHEMA_VERSION "
        f"{SCHEMA_VERSION}")
    assert SCHEMA_VERSION == 26, "v26 (credential_skip) is the highest version"
    for version, fn in MIGRATIONS:
        assert callable(fn), f"migration {version} is not callable"


def test_init_idempotent_second_open_changes_nothing(tmp_path):
    path = tmp_path / "test.sqlite3"
    Database(path)
    first = _schema_snapshot(path)
    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}
    assert set(V8_COLUMNS) <= {
        c[0] for c in first[1]["approvals"]}

    Database(path)  # second open: must be a no-op
    second = _schema_snapshot(path)
    assert second == first, "second _init changed the schema"
    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}

def test_v6_database_gets_v8_migration_on_open(tmp_path):
    path = tmp_path / "v6.sqlite3"
    conn = sqlite3.connect(str(path))
    conn.execute(
        "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY)")
    conn.execute(
        "CREATE TABLE approvals ("
        + ", ".join(V6_APPROVALS_COLUMNS) + ")")
    conn.commit()
    conn.close()
    # Precondition: no v8 columns, no recorded version.
    assert _applied_versions(path) == set()
    assert not set(V8_COLUMNS) & {
        c[1] for c in sqlite3.connect(str(path)).execute(
            "PRAGMA table_info(approvals)")}

    Database(path)

    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}
    cols = {
        c[1] for c in sqlite3.connect(str(path)).execute(
            "PRAGMA table_info(approvals)")}
    assert set(V8_COLUMNS) <= cols
    # The v9, v10, v11, v12, v13, v14, v15, v16, v17, v18, v19 and v20 migrations ran on
    # the same open: Drop Inbox tables, the voice_settings table, the
    # vault_logins table — and the conversations table carries the
    # v12 summary column — and the lane-B projects / saved_prompts
    # tables exist, plus Lane C's v14 flag columns and messages_fts,
    # plus the v15 voice_latency_turns table and the v16 vault_totp /
    # vault_notes / recall_snapshots tables, and the v17 connector_tokens /
    # local_webhooks tables, and the v18 notifications + model_downloads
    # tables, and the v19 scheduled_drafts table, and the v20
    # watched_folders table.
    tables = {
        r[0] for r in sqlite3.connect(str(path)).execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"drop_inbox_config", "drop_inbox_items"} <= tables
    assert "voice_settings" in tables
    assert "vault_logins" in tables
    assert {"vault_totp", "vault_notes", "recall_snapshots"} <= tables
    assert "projects" in tables
    assert "saved_prompts" in tables
    summary_cols = {
        c[1] for c in sqlite3.connect(str(path)).execute(
            "PRAGMA table_info(conversations)")}
    assert "summary" in summary_cols
    assert {"pinned", "archived", "trashed", "parent_id"} <= summary_cols
    assert "messages_fts" in tables
    assert "voice_latency_turns" in tables
    assert "connector_tokens" in tables
    assert "local_webhooks" in tables
    assert "notifications" in tables
    assert "model_downloads" in tables
    assert "scheduled_drafts" in tables
    assert "watched_folders" in tables


def test_v20_database_skips_migration(tmp_path):
    # Renamed from test_v19_database_skips_migration: a fresh database
    # is v20 now, and a second open must still be a no-op.
    path = tmp_path / "v20.sqlite3"
    Database(path)
    before = _schema_snapshot(path)
    Database(path)
    assert _schema_snapshot(path) == before
    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}


def test_v16_database_gets_v17_migration_on_open(tmp_path):
    """A database that stopped at v16 (connector_tokens +
    local_webhooks + version 17 removed, simulating a user DB from
    before lane G) gains the v17 tables on open, and version 17 is
    recorded."""
    path = tmp_path / "v16only.sqlite3"
    Database(path)
    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}
    conn = sqlite3.connect(str(path))
    conn.execute("DROP TABLE IF EXISTS connector_tokens")
    conn.execute("DROP TABLE IF EXISTS local_webhooks")
    conn.execute("DELETE FROM schema_migrations WHERE version = 17")
    conn.commit()
    conn.close()
    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16, 18, 19, 20, 21, 22, 23, 24, 25, 26}
    Database(path)

    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}
    tables, _, _ = _schema_snapshot(path)
    assert "connector_tokens" in tables
    assert "local_webhooks" in tables


def test_v17_database_gets_v18_migration_on_open(tmp_path):
    """A database that stopped at v17 (notifications + model_downloads
    tables and version 18 removed, simulating a user DB from before
    lane H) gains the v18 tables on open, and version 18 is recorded."""
    path = tmp_path / "v17only.sqlite3"
    Database(path)
    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}
    conn = sqlite3.connect(str(path))
    conn.execute("DROP TABLE IF EXISTS notifications")
    conn.execute("DROP TABLE IF EXISTS model_downloads")
    conn.execute("DELETE FROM schema_migrations WHERE version = 18")
    conn.commit()
    conn.close()
    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 19, 20, 21, 22, 23, 24, 25, 26}

    Database(path)

    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}
    tables, _, indexes = _schema_snapshot(path)
    assert "notifications" in tables
    assert "model_downloads" in tables
    assert "idx_notifications_unread" in indexes


def test_v18_database_gets_v19_migration_on_open(tmp_path):
    """A database that stopped at v18 (scheduled_drafts table +
    task_type column + version 19 removed, simulating a user DB from
    before lane J) gains both on open, and version 19 is recorded."""
    path = tmp_path / "v18only.sqlite3"
    Database(path)
    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}
    conn = sqlite3.connect(str(path))
    conn.execute("DROP TABLE IF EXISTS scheduled_drafts")
    conn.execute("ALTER TABLE scheduled_tasks DROP COLUMN task_type")
    conn.execute("DELETE FROM schema_migrations WHERE version = 19")
    conn.commit()
    conn.close()
    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 20, 21, 22, 23, 24, 25, 26}

    Database(path)

    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}
    tables, columns, _ = _schema_snapshot(path)
    assert "scheduled_drafts" in tables
    assert "task_type" in {c[0] for c in columns["scheduled_tasks"]}


def test_v19_database_gets_v20_migration_on_open(tmp_path):
    """A database that stopped at v19 (watched_folders table +
    version 20 removed, simulating a user DB from before lane K)
    gains the v20 table and index on open, and version 20 is
    recorded."""
    path = tmp_path / "v19only.sqlite3"
    Database(path)
    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}
    conn = sqlite3.connect(str(path))
    conn.execute("DROP TABLE IF EXISTS watched_folders")
    conn.execute("DELETE FROM schema_migrations WHERE version = 20")
    conn.commit()
    conn.close()
    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 21, 22, 23, 24, 25, 26}

    Database(path)

    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}
    tables, _, indexes = _schema_snapshot(path)
    assert "watched_folders" in tables
    assert "idx_watched_folders_enabled" in indexes


def test_v20_database_gets_v21_migration_on_open(tmp_path):
    """A database that stopped at v20 (bots table +
    conversations.bot_id column + version 21 removed, simulating a
    user DB from before the Phase 1 roster) gains the v21 table,
    column, index and the seeded starter roster on open, and
    version 21 is recorded."""
    path = tmp_path / "v20only.sqlite3"
    Database(path)
    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16,
                                       17, 18, 19, 20, 21, 22, 23, 24, 25, 26}
    conn = sqlite3.connect(str(path))
    conn.execute("DROP TABLE IF EXISTS bots")
    conn.execute("DROP INDEX IF EXISTS idx_conversations_bot")
    conn.execute("ALTER TABLE conversations DROP COLUMN bot_id")
    conn.execute("DELETE FROM schema_migrations WHERE version = 21")
    conn.commit()
    conn.close()
    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16,
                                       17, 18, 19, 20, 22, 23, 24, 25, 26}

    Database(path)

    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16,
                                       17, 18, 19, 20, 21, 22, 23, 24, 25, 26}
    tables, columns, indexes = _schema_snapshot(path)
    assert "bots" in tables
    assert "bot_id" in {c[0] for c in columns["conversations"]}
    assert "idx_conversations_bot" in indexes
    from ora_dot import bots
    roster = bots.list_bots(Database(path))
    assert [b["id"] for b in roster] == [
        "main", "coder", "researcher", "support"]


def test_v21_database_gets_v22_migration_on_open(tmp_path):
    """A database that stopped at v21 (trigger columns +
    trigger_events table + version 22 removed, simulating a user
    DB from before the Phase 2 triggers) gains the trigger
    columns, the events table and index on open, and version 22
    is recorded. Existing tasks backfill to time triggers for the
    main bot."""
    from ora_dot import scheduler

    path = tmp_path / "v21only.sqlite3"
    db = Database(path)
    made = scheduler.create_task(
        db, name="old", instruction="do it", schedule_kind="daily",
        schedule_value="09:00")
    assert made["ok"] is True
    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16,
                                       17, 18, 19, 20, 21, 22, 23, 24, 25, 26}
    conn = sqlite3.connect(str(path))
    conn.execute("DROP TABLE IF EXISTS trigger_events")
    for column in ("trigger_kind", "bot_id", "event_match_json",
                   "webhook_secret_hash"):
        conn.execute(
            f"ALTER TABLE scheduled_tasks DROP COLUMN {column}")
    conn.execute("DELETE FROM schema_migrations WHERE version = 22")
    conn.commit()
    conn.close()
    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16,
                                       17, 18, 19, 20, 21, 23, 24, 25, 26}

    Database(path)

    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16,
                                       17, 18, 19, 20, 21, 22, 23, 24, 25, 26}
    tables, columns, indexes = _schema_snapshot(path)
    assert "trigger_events" in tables
    assert "idx_trigger_events_trigger" in indexes
    task_cols = {c[0] for c in columns["scheduled_tasks"]}
    for column in ("trigger_kind", "bot_id", "event_match_json",
                   "webhook_secret_hash"):
        assert column in task_cols
    task = scheduler.get_task(Database(path), made["task"]["id"])
    assert task["trigger_kind"] == "schedule"
    assert task["bot_id"] == "main"
    assert task["event_match"] == {}


def test_v22_database_gets_v23_migration_on_open(tmp_path):
    """A database that stopped at v22 (calendar_reminders table +
    version 23 removed, simulating a user DB from before the
    Phase 4 calendar connector) gains the reminders seen-set table
    and index on open, and version 23 is recorded."""
    path = tmp_path / "v22only.sqlite3"
    Database(path)
    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16,
                                       17, 18, 19, 20, 21, 22, 23, 24, 25, 26}
    conn = sqlite3.connect(str(path))
    conn.execute("DROP TABLE IF EXISTS calendar_reminders")
    conn.execute("DELETE FROM schema_migrations WHERE version = 23")
    conn.commit()
    conn.close()
    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16,
                                       17, 18, 19, 20, 21, 22, 24, 25, 26}

    Database(path)

    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16,
                                       17, 18, 19, 20, 21, 22, 23, 24, 25, 26}
    tables, _columns, indexes = _schema_snapshot(path)
    assert "calendar_reminders" in tables
    assert "idx_calendar_reminders_seen" in indexes


def test_v12_database_gets_v13_migration_on_open(tmp_path):
    """A database that stopped at v12 (lane A merged, lane B not yet:
    projects / saved_prompts tables + version 13 removed) gains the
    v13 tables and columns on open, and version 13 is recorded."""
    path = tmp_path / "v12only.sqlite3"
    Database(path)
    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}
    conn = sqlite3.connect(str(path))
    conn.execute("DROP TABLE IF EXISTS saved_prompts")
    conn.execute("DROP TABLE IF EXISTS projects")
    conn.execute("DELETE FROM schema_migrations WHERE version = 13")
    conn.commit()
    conn.close()
    # v14, v15, v16 and v17 stay recorded: only v13 was removed, so only v13 re-runs.
    assert _applied_versions(path) == {8, 9, 10, 11, 12, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}

    Database(path)

    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}
    tables, columns, indexes = _schema_snapshot(path)
    assert {"projects", "saved_prompts"} <= tables
    conv_cols = {c[0] for c in columns["conversations"]}
    assert {"project_id", "temporary"} <= conv_cols
    assert "idx_conversations_project" in indexes


def test_v13_database_gets_v14_migration_on_open(tmp_path):
    """A database that stopped at v13 (lane B merged, Lane C not yet:
    messages_fts + triggers + version 14 removed) gains the v14
    flag columns, FTS table and triggers on open, and version 14
    is recorded."""
    path = tmp_path / "v13only.sqlite3"
    Database(path)
    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}
    conn = sqlite3.connect(str(path))
    conn.execute("DROP TABLE IF EXISTS messages_fts")
    for trigger in ("messages_fts_insert",
                    "messages_fts_delete",
                    "messages_fts_update"):
        conn.execute(f"DROP TRIGGER IF EXISTS {trigger}")
    conn.execute("DELETE FROM schema_migrations WHERE version = 14")
    conn.commit()
    conn.close()
    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}

    Database(path)

    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}
    tables, columns, _ = _schema_snapshot(path)
    assert "messages_fts" in tables
    conv_cols = {c[0] for c in columns["conversations"]}
    assert {"pinned", "archived", "trashed", "parent_id"} <= conv_cols
    triggers = {
        r[0] for r in sqlite3.connect(str(path)).execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger'")}
    assert {"messages_fts_insert", "messages_fts_delete",
            "messages_fts_update"} <= triggers



def test_v14_database_gets_v15_migration_on_open(tmp_path):
    """A database that stopped at v14 (voice_latency_turns + version
    15 removed, simulating a user DB from before lane I) gains the
    v15 table and index on open, and version 15 is recorded."""
    path = tmp_path / "v14only.sqlite3"
    Database(path)
    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}
    conn = sqlite3.connect(str(path))
    conn.execute("DROP TABLE IF EXISTS voice_latency_turns")
    conn.execute("DELETE FROM schema_migrations WHERE version = 15")
    conn.commit()
    conn.close()
    # v14, v16 and v17 stay recorded: only v15 was removed, so only v15 re-runs.
    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}

    Database(path)

    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}
    tables, _, indexes = _schema_snapshot(path)
    assert "voice_latency_turns" in tables
    assert "idx_voice_latency_started" in indexes


def test_v10_database_gets_v11_migration_on_open(tmp_path):
    """A database that stopped at v10 (vault_logins + version 11
    removed, simulating a user DB from before PR #22) gains the v11
    table and index on open, and version 11 is recorded."""
    path = tmp_path / "v10only.sqlite3"
    Database(path)
    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}
    conn = sqlite3.connect(str(path))
    conn.execute("DROP TABLE IF EXISTS vault_logins")
    conn.execute("DELETE FROM schema_migrations WHERE version = 11")
    conn.commit()
    conn.close()
    # v12, v13, v14, v15, v16 and v17 stay recorded: only v11 was removed, so only v11 re-runs.
    assert _applied_versions(path) == {8, 9, 10, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}

    Database(path)

    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}
    tables, _, indexes = _schema_snapshot(path)
    assert "vault_logins" in tables
    assert "idx_vault_site" in indexes


def test_v15_database_gets_v16_migration_on_open(tmp_path):
    """A database that stopped at v15 (vault_totp / vault_notes /
    recall_snapshots + version 16 removed, simulating a user DB from
    before lane F) gains the v16 tables and indexes on open, and
    version 16 is recorded."""
    path = tmp_path / "v15only.sqlite3"
    Database(path)
    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}
    conn = sqlite3.connect(str(path))
    conn.execute("DROP TABLE IF EXISTS vault_totp")
    conn.execute("DROP TABLE IF EXISTS vault_notes")
    conn.execute("DROP TABLE IF EXISTS recall_snapshots")
    conn.execute("DELETE FROM schema_migrations WHERE version = 16")
    conn.commit()
    conn.close()
    # v15 stays recorded: only v16 was removed, so only v16 re-runs.
    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}

    Database(path)

    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}
    tables, _, indexes = _schema_snapshot(path)
    assert {"vault_totp", "vault_notes", "recall_snapshots"} <= tables
    assert {"idx_vault_totp_site", "idx_vault_notes_title",
            "idx_recall_created"} <= indexes


def test_v9_database_gets_v10_migration_on_open(tmp_path):
    """A database that stopped at v9 (voice_settings + version 10
    removed, simulating a user DB from before PR #18) gains the v10
    table on open, and version 10 is recorded."""
    path = tmp_path / "v9only.sqlite3"
    Database(path)
    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}
    conn = sqlite3.connect(str(path))
    conn.execute("DROP TABLE IF EXISTS voice_settings")
    conn.execute("DELETE FROM schema_migrations WHERE version = 10")
    conn.commit()
    conn.close()
    assert _applied_versions(path) == {8, 9, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}

    Database(path)

    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}
    tables, _, _ = _schema_snapshot(path)
    assert "voice_settings" in tables


def test_v8_database_gets_v9_migration_on_open(tmp_path):
    """A database that stopped at v8 (Drop Inbox tables + version 9
    removed, simulating a user DB from before PR #17) gains the v9
    tables and indexes on open, and version 9 is recorded."""
    path = tmp_path / "v8only.sqlite3"
    Database(path)
    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}
    conn = sqlite3.connect(str(path))
    conn.execute("DROP TABLE IF EXISTS drop_inbox_items")
    conn.execute("DROP TABLE IF EXISTS drop_inbox_config")
    conn.execute("DELETE FROM schema_migrations WHERE version = 9")
    conn.commit()
    conn.close()
    # Versions 10 and 11 stay recorded (their tables were never removed).
    assert _applied_versions(path) == {8, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}

    Database(path)

    assert _applied_versions(path) == {8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26}
    tables, _, indexes = _schema_snapshot(path)
    assert {"drop_inbox_config", "drop_inbox_items"} <= tables
    assert {"idx_drop_inbox_state", "idx_drop_inbox_version"} <= indexes


# ------------------------------------------------------------------
# Router-registration guard (#16). Expected route paths per router,
# read from backend/ora_dot/api/__init__.py (lines 32–1265),
# backend/ora_dot/autopilot.py and backend/ora_dot/demo_invoices.py
# on main 2c47ce5642, PLUS the P1 additions: /api/plugins/builtin
# (PR #19), profile_router (PR #21), drop_inbox_router (PR #17),
# voice_router (PR #18), vault_router (PR #22), hello_router,
# recall_router and data_router (lane F), notifications_router,
# backup_router and downloads_router (lane H), scheduler_router
# (lane J), watched_router (lane K), bots_router (Phase 1).
# If a router gains a route, add it here; if a router is dropped
# from create_app(), this test MUST fail.
# ------------------------------------------------------------------

EXPECTED_ROUTES = {
    "health_router": ["/api/health", "/api/models",
        "/api/models/select", "/api/gpu-status"],
    "chat_router": [
        "/api/chat",
        "/api/chat/runs/{run_id}",
        "/api/chat/runs/{run_id}/stream",
        "/api/chat/runs/{run_id}/stop",
        "/api/conversations",
        "/api/conversations/search",
        "/api/conversations/import/preview",
        "/api/conversations/import/confirm",
        "/api/conversations/{conversation_id}",
        "/api/conversations/{conversation_id}/project",
        "/api/conversations/{conversation_id}/regenerate",
        "/api/conversations/{conversation_id}/messages/{message_id}/edit",
        "/api/conversations/{conversation_id}/trash",
        "/api/conversations/{conversation_id}/restore",
        "/api/conversations/{conversation_id}/branch",
    ],
    "citations_router": [
        "/api/chat/runs/{run_id}/citations",
        "/api/citations/{passage_id}",
    ],
    "tools_router": ["/api/tools/run"],
    "audit_router": ["/api/audit"],
    "skills_router": ["/api/skills", "/api/skills/{skill_name}"],
    "memory_router": [
        "/api/memory",
        "/api/memory/{item_id}",
        "/api/memory/{item_id}/approve",
    ],
    "documents_router": [
        "/api/documents",
        "/api/documents/{doc_id}",
    ],
    "notes_router": [
        "/api/notes",
        "/api/notes/{note_id}",
    ],
    "browser_router": ["/api/browser/status", "/api/browser/close"],
    "setup_router": [
        "/api/setup/status",
        "/api/setup/owner",
    ],
    "pairing_router": [
        "/api/pairing/status",
        "/api/pairing/enable",
        "/api/pairing/code",
        "/api/pairing/claim",
        "/api/pairing/devices",
        "/api/pairing/devices/{device_id}/revoke",
    ],
    "autopilot_router": [
        "/api/autopilot/status",
        "/api/autopilot/download",
        "/api/autopilot/download/{model}/pause",
        "/api/autopilot/download/{model}/cancel",
        "/api/autopilot/download/{model}/resume",
        "/api/autopilot/verify",
    ],
    "notifications_router": [
        "/api/notifications",
        "/api/notifications/{notification_id}/read",
        "/api/notifications/{notification_id}/os-toast",
        "/api/notifications/test",
        "/api/notifications/permission-asked",
        "/api/notifications/settings",
    ],
    "backup_router": [
        "/api/backup/info",
        "/api/backup/create",
        "/api/backup/restore",
    ],
    "downloads_router": [
        "/api/models/downloads",
        "/api/models/file-download",
    ],
    "approvals_router": [
        "/api/approvals",
        "/api/approvals/{approval_id}",
        "/api/approvals/{approval_id}/approve",
        "/api/approvals/{approval_id}/reject",
        "/api/approvals/{approval_id}/undo",
    ],
    "tasks_router": [
        "/api/tasks",
        "/api/tasks/{task_id}",
        "/api/tasks/{task_id}/run",
        "/api/tasks/from-text",
        "/api/tasks/digest",
        "/api/tasks/{task_id}/undo",
    ],
    "scheduler_router": [
        "/api/drafts",
        "/api/tasks/{task_id}/drafts",
        "/api/drafts/{draft_id}/review",
        "/api/drafts/{draft_id}/dismiss",
        "/api/scheduler/windows-status",
        "/api/scheduler/windows-sync",
        "/api/scheduler/windows-tasks/{task_id}",
    ],
    "watched_router": [
        "/api/watched-folders",
        "/api/watched-folders/scan-all",
        "/api/watched-folders/{folder_id}/scan",
        "/api/watched-folders/{folder_id}/enable",
        "/api/watched-folders/{folder_id}",
    ],
    "extension_router": [
        "/api/extension/status",
        "/api/extension/action",
    ],
    "browser_agent_router": [
        "/api/browser-agent/run",
        "/api/browser-agent/runs",
        "/api/browser-agent/runs/{run_id}",
        "/api/browser-agent/runs/{run_id}/stop",
        "/api/browser-agent/runs/{run_id}/resume",
        "/api/browser-agent/runs/{run_id}/secret",
    ],
    "media_router": [
        "/api/media/banner",
        "/api/media/image/resize",
        "/api/media/audio/trim",
        "/api/media/video/trim",
        "/api/media/video/vertical",
    ],
    "plugins_router": [
        "/api/plugins",
        "/api/plugins/builtin",
        "/api/plugins/install",
        "/api/plugins/{name}",
        "/api/plugins/{name}/enable",
        "/api/plugins/{name}/disable",
    ],
    "profile_router": [
        "/api/profile",
        "/api/profile/rotate-token",
    ],
    "drop_inbox_router": [
        "/api/drop-inbox/status",
        "/api/drop-inbox/configure",
        "/api/drop-inbox/intake",
        "/api/drop-inbox/scan",
        "/api/drop-inbox/items",
        "/api/drop-inbox/items/{item_id}",
        "/api/drop-inbox/items/{item_id}/read",
        "/api/drop-inbox/items/{item_id}/draft",
        "/api/drop-inbox/items/{item_id}/approve",
        "/api/drop-inbox/export",
        "/api/drop-inbox/export/{export_id}/commit",
        "/api/drop-inbox/export/{export_id}/cancel",
    ],
    "voice_router": [
        "/api/voice/settings",
        "/api/voice/barge-in",
        "/api/voice/last-reply",
        "/api/voice/latency",
        "/api/voice/live",
        "/api/voice/live/status",
    ],
    "vault_router": [
        "/api/vault",
        "/api/vault/{login_id}",
        "/api/vault/totp",
        "/api/vault/totp/{totp_id}",
        "/api/vault/totp/{totp_id}/code",
        "/api/vault/notes",
        "/api/vault/notes/{note_id}",
    ],
    "hello_router": [
        "/api/hello/status",
        "/api/hello/verify",
        "/api/hello/settings",
        "/api/vault/unlock",
        "/api/vault/lock",
    ],
    "recall_router": [
        "/api/recall/snapshots",
        "/api/recall/snapshots/{snapshot_id}",
    ],
    "data_router": [
        "/api/data/wipe",
    ],
    "projects_router": [
        "/api/projects",
        "/api/projects/{project_id}",
    ],
    "bots_router": [
        "/api/bots",
        "/api/bots/{bot_id}",
    ],
    "prompts_router": [
        "/api/prompts",
        "/api/prompts/{prompt_id}",
    ],
    "mcp_router": [
        "/api/mcp/servers",
        "/api/mcp/servers/{name}",
        "/api/mcp/servers/{name}/enable",
        "/api/mcp/servers/{name}/disable",
        "/api/mcp/servers/{name}/tools",
        "/api/mcp/servers/{name}/tools/{tool}/call",
    ],
    "connectors_router": [
        "/api/connectors",
        "/api/connectors/gmail/status",
        "/api/connectors/gmail/connect",
        "/api/connectors/gmail/callback",
        "/api/connectors/gmail/disconnect",
        "/api/connectors/gmail/search",
        "/api/connectors/gmail/messages/{message_id}",
        "/api/connectors/gmail/drafts",
        "/api/connectors/gmail/send",
        # Phase 4 (connected apps): Google Calendar (8.2) mirrors
        # Gmail's route shape on the same router.
        "/api/connectors/google-calendar/status",
        "/api/connectors/google-calendar/connect",
        "/api/connectors/google-calendar/callback",
        "/api/connectors/google-calendar/disconnect",
        "/api/connectors/google-calendar/events",
    ],
    "local_router": [
        "/api/local/status",
        "/api/local/chat",
        "/api/local/webhooks",
        "/api/local/webhooks/{webhook_id}",
        "/api/hooks/health",
        "/api/hooks/{path}",
    ],
    "triggers_router": [
        "/api/triggers/events",
        "/api/triggers/{trigger_id}/events",
    ],
    "demo_invoices_router": [
        "/demo/invoices",
        "/demo/invoices/login",
        "/demo/invoices/list",
        "/demo/invoices/{invoice_id}.pdf",
        "/demo/invoices/move-date",
    ],
}


def _registered_paths(app):
    """All route paths on the app, unwrapping FastAPI's
    _IncludedRouter wrappers (this FastAPI keeps an included
    router's routes on original_router, not on app.routes)."""
    paths = set()

    def walk(routes):
        for route in routes:
            original = getattr(route, "original_router", None)
            if original is not None:
                walk(original.routes)
            elif hasattr(route, "routes"):  # Mount (e.g. / frontend)
                walk(route.routes)
            elif hasattr(route, "path"):
                paths.add(route.path)

    walk(app.routes)
    return paths


def test_create_app_registers_all_routers():
    # Identity check first: each of the 38 router objects must be
    # among the routers create_app() included. This is the direct
    # guard against the #16 incident (a router silently dropped
    # from the include_router list in main.py).
    from ora_dot.api import (
        approvals_router,
        audit_router,
        autopilot_router,
        backup_router,
        bots_router,
        browser_agent_router,
        browser_router,
        chat_router,
        citations_router,
        connectors_router,
        data_router,
        documents_router,
        downloads_router,
        extension_router,
        health_router,
        hello_router,
        local_router,
        mcp_router,
        media_router,
        memory_router,
        notes_router,
        notifications_router,
        pairing_router,
        plugins_router,
        profile_router,
        projects_router,
        prompts_router,
        recall_router,
        scheduler_router,
        setup_router,
        skills_router,
        tasks_router,
        tools_router,
        triggers_router,
        vault_router,
        voice_router,
    )
    from ora_dot.api.drop_inbox import drop_inbox_router
    from ora_dot.api.watched_folders import watched_router
    from ora_dot.demo_invoices import router as demo_invoices_router
    from ora_dot.main import create_app

    expected_routers = {
        "health_router": health_router,
        "chat_router": chat_router,
        "citations_router": citations_router,
        "tools_router": tools_router,
        "audit_router": audit_router,
        "skills_router": skills_router,
        "memory_router": memory_router,
        "documents_router": documents_router,
        "notes_router": notes_router,
        "browser_router": browser_router,
        "setup_router": setup_router,
        "pairing_router": pairing_router,
        "autopilot_router": autopilot_router,
        "approvals_router": approvals_router,
        "tasks_router": tasks_router,
        "triggers_router": triggers_router,
        "scheduler_router": scheduler_router,
        "watched_router": watched_router,
        "extension_router": extension_router,
        "browser_agent_router": browser_agent_router,
        "media_router": media_router,
        "plugins_router": plugins_router,
        "profile_router": profile_router,
        "projects_router": projects_router,
        "bots_router": bots_router,
        "prompts_router": prompts_router,
        "drop_inbox_router": drop_inbox_router,
        "voice_router": voice_router,
        "vault_router": vault_router,
        "hello_router": hello_router,
        "connectors_router": connectors_router,
        "local_router": local_router,
        "mcp_router": mcp_router,
        "recall_router": recall_router,
        "data_router": data_router,
        "notifications_router": notifications_router,
        "backup_router": backup_router,
        "downloads_router": downloads_router,
        "demo_invoices_router": demo_invoices_router,
    }
    assert len(expected_routers) == 39
    assert set(expected_routers) == set(EXPECTED_ROUTES), (
        "router-name lists disagree — update both")

    app = create_app()
    included = [
        getattr(route, "original_router", None) for route in app.routes
    ]
    missing_routers = [
        name for name, router in expected_routers.items()
        if not any(router is inc for inc in included)
    ]
    assert not missing_routers, (
        "create_app() did not include these routers (#16): "
        f"{missing_routers}")

    # Path check second: every route each router owns must be
    # reachable, so dropping a single route fails too.
    registered = _registered_paths(app)
    missing = {
        router: [p for p in paths if p not in registered]
        for router, paths in EXPECTED_ROUTES.items()
    }
    missing = {k: v for k, v in missing.items() if v}
    assert not missing, (
        "create_app() is missing routes (router dropped?): "
        f"{missing}")
