"""Dec 16 live reply bugs (PC logs 22:00 EST).

1. Forge hijack: a Jarvis-plan message containing "update" (twice)
   got a forge-progress reply in <1s for job forge-18b454fd7b38,
   whose real status was aborted_restart (stage writing, 50%).
   Root: forge_status_line triggered on update+update and picked
   (active or rows)[-1] — a terminal job presented as running.
2. credential_skip missing on the PC database: the table was added
   inside _migrate_v16 AFTER the PC had recorded v16 (migrations
   ran to v25, vault tables exist, credential_skip absent), so it
   was never created and audit runs failed "no such table:
   credential_skip" with no reply.
3. Stale local.env ORA_DOT_NUM_CTX=12288 pinned Qwen4-35B below
   its tier (prompt_tokens 11903 against ctx 12288, timeouts).
"""
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import capability_routing, credential_skip
from ora_dot.config import Settings
from ora_dot.database import SCHEMA_VERSION, Database

ABORTED = {"id": "forge-18b454fd7b38", "status": "aborted_restart",
           "stage": "writing", "progress_percent": 50}
RUNNING = {"id": "forge-aaa111", "status": "running",
            "stage": "writing", "progress_percent": 50}

JARVIS_PLAN = (
    "Jarvis jaisa plan banao: pehle ghar ke saare kaam ki list "
    "update karo, phir har job ke liye alag agent rakho, roz "
    "subah mujhe update do ki kya hua, aur voice se baat karo. "
    "Poora plan step by step likho.")


# --- 1. forge status intent -------------------------------------------

def test_jarvis_plan_not_hijacked_by_aborted_job():
    assert capability_routing.forge_status_line(
        JARVIS_PLAN, [ABORTED]) is None


def test_update_update_alone_never_triggers():
    assert capability_routing.forge_status_line(
        "plan update karo aur mujhe update do", [ABORTED]) is None
    assert capability_routing.forge_status_line(
        "status update do", [RUNNING]) is None


def test_unrelated_message_not_hijacked_by_running_job():
    assert capability_routing.forge_status_line(
        "kal ka mausam batao, job interview ki tayari bhi karni hai",
        [RUNNING]) is None


def test_explicit_forge_status_running_job_progress():
    line = capability_routing.forge_status_line(
        "forge job ka status batao", [RUNNING])
    assert line is not None
    assert "forge-aaa111" in line and "50%" in line


def test_explicit_forge_status_terminal_job_truthful():
    line = capability_routing.forge_status_line(
        "forge job ka status batao", [ABORTED])
    assert line is not None
    assert "aborted_restart" in line
    # Terminal job must never be sold as running / finishing soon.
    assert "ho gaya" not in line
    assert "announce" not in line


def test_explicit_job_id_terminal_truthful():
    line = capability_routing.forge_status_line(
        "forge-18b454fd7b38 ka status kya hai", [ABORTED])
    assert line is not None and "aborted_restart" in line


def test_explicit_status_no_jobs_truthful():
    line = capability_routing.forge_status_line(
        "forge status batao", [])
    assert line is not None and "No active forge job" in line


# --- 2. credential_skip on an old database ----------------------------

def _old_db(tmp_path):
    """PC-shaped DB: migrations 8..25 recorded, vault tables exist,
    credential_skip absent (it landed in v16 after v16 was recorded)."""
    path = tmp_path / "old.db"
    conn = sqlite3.connect(str(path))
    conn.execute(
        "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY)")
    conn.executemany(
        "INSERT INTO schema_migrations VALUES (?)",
        [(v,) for v in range(8, 26)])
    conn.execute(
        "CREATE TABLE vault_totp (id INTEGER PRIMARY KEY, "
        "site TEXT NOT NULL DEFAULT '')")
    conn.commit()
    conn.close()
    return path


def test_old_db_missing_credential_skip_gets_table(tmp_path):
    db = Database(_old_db(tmp_path))
    assert SCHEMA_VERSION >= 26
    row = db.query_one(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name='credential_skip'")
    assert row is not None
    # The exact paths that failed on the PC now work.
    assert credential_skip.is_skipped(db, "conv-1", "github") is False
    credential_skip.clear(db, "github")
    versions = {r[0] for r in db.query(
        "SELECT version FROM schema_migrations")}
    assert 26 in versions


def test_credential_skip_self_heals_if_table_dropped(tmp_path):
    db = Database(tmp_path / "fresh.db")
    db.execute("DROP TABLE credential_skip")
    assert credential_skip.is_skipped(db, "conv-1", "github") is False
    credential_skip.clear(db, "github")


# --- 3. stale num_ctx pin ---------------------------------------------

def test_stale_local_env_num_ctx_12288_ignored(tmp_path, monkeypatch):
    (tmp_path / "local.env").write_text(
        "ORA_DOT_NUM_CTX=12288\n", encoding="utf-8")
    monkeypatch.setenv("ORA_DOT_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("ORA_DOT_NUM_CTX", raising=False)
    s = Settings.from_env()
    assert s.num_ctx_explicit is False
    assert s.num_ctx_for(
        "orcarouter/Qwen4-35B-A3B-abliterated:mix-31g") >= 32768


def test_real_env_num_ctx_still_honoured(tmp_path, monkeypatch):
    monkeypatch.setenv("ORA_DOT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ORA_DOT_NUM_CTX", "12288")
    s = Settings.from_env()
    assert s.num_ctx == 12288 and s.num_ctx_explicit is True


def test_other_local_env_num_ctx_still_honoured(tmp_path, monkeypatch):
    (tmp_path / "local.env").write_text(
        "ORA_DOT_NUM_CTX=8192\n", encoding="utf-8")
    monkeypatch.setenv("ORA_DOT_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("ORA_DOT_NUM_CTX", raising=False)
    s = Settings.from_env()
    assert s.num_ctx == 8192 and s.num_ctx_explicit is True
