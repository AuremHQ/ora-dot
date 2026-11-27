"""P1 pre-step (2026-11-25): ordered idempotent MIGRATIONS list +
router-registration guard.

Migration tests:
1. MIGRATIONS is ordered by version, versions are unique, and the
   highest version equals SCHEMA_VERSION (12 — lane G's v12 on top of
   PR #22's v11, PR #18's v10, PR #17's v9 and P0's v8, never
   renumbered).
2. _init is idempotent: opening the same database twice leaves the
   schema (tables, columns, indexes) and schema_migrations identical.
3. A v6 database (approvals table WITHOUT the three v8 columns, no
   row in schema_migrations) gets the columns added and versions 8,
   9, 10, 11 and 12 recorded on open; a v12 database is left
   untouched. A v8 database (drop_inbox tables + version 9 removed)
   gets the v9 migration on open; a v9 database (voice_settings +
   version 10 removed) gets the v10 migration on open; a v10
   database (vault_logins + version 11 removed) gets the v11
   migration on open; a v11 database (connector_tokens +
   local_webhooks + version 12 removed) gets the v12 migration on
   open.

Router guard (#16 incident: routers were silently missing from
create_app(), so endpoints 404'd with no test failing):
create_app() must register ALL 27 routers — the 20 defined in
api/__init__.py plus autopilot_router and demo_invoices_router,
plus profile_router (PR #21), drop_inbox_router (PR #17),
voice_router (PR #18), vault_router (PR #22), mcp_router,
connectors_router and local_router (lane G).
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
    assert SCHEMA_VERSION == 12, "lane G: v12 is the highest version"
    for version, fn in MIGRATIONS:
        assert callable(fn), f"migration {version} is not callable"


def test_init_idempotent_second_open_changes_nothing(tmp_path):
    path = tmp_path / "test.sqlite3"
    Database(path)
    first = _schema_snapshot(path)
    assert _applied_versions(path) == {8, 9, 10, 11, 12}
    assert set(V8_COLUMNS) <= {
        c[0] for c in first[1]["approvals"]}

    Database(path)  # second open: must be a no-op
    second = _schema_snapshot(path)
    assert second == first, "second _init changed the schema"
    assert _applied_versions(path) == {8, 9, 10, 11, 12}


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

    assert _applied_versions(path) == {8, 9, 10, 11, 12}
    cols = {
        c[1] for c in sqlite3.connect(str(path)).execute(
            "PRAGMA table_info(approvals)")}
    assert set(V8_COLUMNS) <= cols
    # The v9, v10, v11 and v12 migrations ran on the same open: Drop
    # Inbox tables, the voice_settings table, the vault_logins table
    # and the connector_tokens / local_webhooks tables exist.
    tables = {
        r[0] for r in sqlite3.connect(str(path)).execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"drop_inbox_config", "drop_inbox_items"} <= tables
    assert "voice_settings" in tables
    assert "vault_logins" in tables
    assert "connector_tokens" in tables
    assert "local_webhooks" in tables


def test_v12_database_skips_migration(tmp_path):
    # Renamed from test_v11_database_skips_migration: a fresh database
    # is v12 now, and a second open must still be a no-op.
    path = tmp_path / "v12.sqlite3"
    Database(path)
    before = _schema_snapshot(path)
    Database(path)
    assert _schema_snapshot(path) == before
    assert _applied_versions(path) == {8, 9, 10, 11, 12}


def test_v11_database_gets_v12_migration_on_open(tmp_path):
    """A database that stopped at v11 (connector_tokens +
    local_webhooks + version 12 removed, simulating a user DB from
    before lane G) gains the v12 tables on open, and version 12 is
    recorded."""
    path = tmp_path / "v11only.sqlite3"
    Database(path)
    assert _applied_versions(path) == {8, 9, 10, 11, 12}
    conn = sqlite3.connect(str(path))
    conn.execute("DROP TABLE IF EXISTS connector_tokens")
    conn.execute("DROP TABLE IF EXISTS local_webhooks")
    conn.execute("DELETE FROM schema_migrations WHERE version = 12")
    conn.commit()
    conn.close()
    assert _applied_versions(path) == {8, 9, 10, 11}

    Database(path)

    assert _applied_versions(path) == {8, 9, 10, 11, 12}
    tables, _, _ = _schema_snapshot(path)
    assert "connector_tokens" in tables
    assert "local_webhooks" in tables


def test_v10_database_gets_v11_migration_on_open(tmp_path):
    """A database that stopped at v10 (vault_logins + version 11
    removed, simulating a user DB from before PR #22) gains the v11
    table and index on open, and version 11 is recorded."""
    path = tmp_path / "v10only.sqlite3"
    Database(path)
    assert _applied_versions(path) == {8, 9, 10, 11, 12}
    conn = sqlite3.connect(str(path))
    conn.execute("DROP TABLE IF EXISTS vault_logins")
    conn.execute("DELETE FROM schema_migrations WHERE version = 11")
    conn.commit()
    conn.close()
    assert _applied_versions(path) == {8, 9, 10, 12}

    Database(path)

    assert _applied_versions(path) == {8, 9, 10, 11, 12}
    tables, _, indexes = _schema_snapshot(path)
    assert "vault_logins" in tables
    assert "idx_vault_site" in indexes


def test_v9_database_gets_v10_migration_on_open(tmp_path):
    """A database that stopped at v9 (voice_settings + version 10
    removed, simulating a user DB from before PR #18) gains the v10
    table on open, and version 10 is recorded."""
    path = tmp_path / "v9only.sqlite3"
    Database(path)
    assert _applied_versions(path) == {8, 9, 10, 11, 12}
    conn = sqlite3.connect(str(path))
    conn.execute("DROP TABLE IF EXISTS voice_settings")
    conn.execute("DELETE FROM schema_migrations WHERE version = 10")
    conn.commit()
    conn.close()
    assert _applied_versions(path) == {8, 9, 11, 12}

    Database(path)

    assert _applied_versions(path) == {8, 9, 10, 11, 12}
    tables, _, _ = _schema_snapshot(path)
    assert "voice_settings" in tables


def test_v8_database_gets_v9_migration_on_open(tmp_path):
    """A database that stopped at v8 (Drop Inbox tables + version 9
    removed, simulating a user DB from before PR #17) gains the v9
    tables and indexes on open, and version 9 is recorded."""
    path = tmp_path / "v8only.sqlite3"
    Database(path)
    assert _applied_versions(path) == {8, 9, 10, 11, 12}
    conn = sqlite3.connect(str(path))
    conn.execute("DROP TABLE IF EXISTS drop_inbox_items")
    conn.execute("DROP TABLE IF EXISTS drop_inbox_config")
    conn.execute("DELETE FROM schema_migrations WHERE version = 9")
    conn.commit()
    conn.close()
    # Versions 10 and 11 stay recorded (their tables were never removed).
    assert _applied_versions(path) == {8, 10, 11, 12}

    Database(path)

    assert _applied_versions(path) == {8, 9, 10, 11, 12}
    tables, _, indexes = _schema_snapshot(path)
    assert {"drop_inbox_config", "drop_inbox_items"} <= tables
    assert {"idx_drop_inbox_state", "idx_drop_inbox_version"} <= indexes


# ------------------------------------------------------------------
# Router-registration guard (#16). Expected route paths per router,
# read from backend/ora_dot/api/__init__.py (lines 32–1265),
# backend/ora_dot/autopilot.py and backend/ora_dot/demo_invoices.py
# on main 2c47ce5642, PLUS the P1 additions: /api/plugins/builtin
# (PR #19), profile_router (PR #21), drop_inbox_router (PR #17),
# voice_router (PR #18), vault_router (PR #22).
# If a router gains a route, add it here; if a router is dropped
# from create_app(), this test MUST fail.
# ------------------------------------------------------------------

EXPECTED_ROUTES = {
    "health_router": ["/api/health", "/api/models"],
    "chat_router": [
        "/api/chat",
        "/api/chat/runs/{run_id}",
        "/api/chat/runs/{run_id}/stop",
        "/api/conversations/{conversation_id}",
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
        "/api/autopilot/verify",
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
    ],
    "vault_router": [
        "/api/vault",
        "/api/vault/{login_id}",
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
    ],
    "local_router": [
        "/api/local/status",
        "/api/local/chat",
        "/api/local/webhooks",
        "/api/local/webhooks/{webhook_id}",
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
    # Identity check first: each of the 24 router objects must be
    # among the routers create_app() included. This is the direct
    # guard against the #16 incident (a router silently dropped
    # from the include_router list in main.py).
    from ora_dot.api import (
        approvals_router, audit_router, autopilot_router,
        browser_agent_router, browser_router, chat_router,
        citations_router, connectors_router, documents_router,
        extension_router, health_router, local_router, mcp_router,
        media_router, memory_router, notes_router, pairing_router,
        plugins_router, profile_router, setup_router, skills_router,
        tasks_router, tools_router, vault_router, voice_router,
    )
    from ora_dot.api.drop_inbox import drop_inbox_router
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
        "extension_router": extension_router,
        "browser_agent_router": browser_agent_router,
        "media_router": media_router,
        "plugins_router": plugins_router,
        "profile_router": profile_router,
        "drop_inbox_router": drop_inbox_router,
        "voice_router": voice_router,
        "vault_router": vault_router,
        "mcp_router": mcp_router,
        "connectors_router": connectors_router,
        "local_router": local_router,
        "demo_invoices_router": demo_invoices_router,
    }
    assert len(expected_routers) == 27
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
