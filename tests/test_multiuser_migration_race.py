"""Fix3 — migration race: Dot zinda ho to REFUSE, aadha tode to DB
intact + dobara resume, Windows WAL lock conflict par saaf mana.

Race jo band hota hai: pehle sirf BEGIN IMMEDIATE probe tha jo turant
ROLLBACK ho jata tha — Dot zinda par idle (WAL, koi active writer
nahi) ho to probe pass, migration Dot ke saath-saath chalti, Dot ke
naye rows NULL user_id ke saath ghuste / rollback copy open WAL par
phat-ti. Ab apply/rollback se pehle teen signal: health 200/401,
port bind (poori migration tak pakda), lockfile (pid zinda = mana,
pid mara = stale reclaim karke resume).
"""
import json
import os
import socket
import sqlite3
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import multiuser_migration as mig  # noqa: E402
from ora_dot.user_wall import MigrationError  # noqa: E402

OWNER = "1"


def make_db(tmp_path):
    db_path = tmp_path / "ora.sqlite3"
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        "CREATE TABLE auth_v2_users (id INTEGER PRIMARY KEY,"
        " name TEXT, status TEXT, role TEXT)")
    conn.execute("INSERT INTO auth_v2_users VALUES (1,'Teji','active',"
                 "'owner')")
    conn.execute(
        "CREATE TABLE conversations (id TEXT PRIMARY KEY, title TEXT,"
        " summary TEXT, created_at TEXT, updated_at TEXT)")
    conn.execute("INSERT INTO conversations VALUES"
                 " ('c1','owner chat','','2026-12-16','2026-12-16')")
    conn.execute(
        "CREATE TABLE messages (id INTEGER PRIMARY KEY,"
        " conversation_id TEXT, role TEXT, content TEXT,"
        " created_at TEXT)")
    conn.execute("INSERT INTO messages (conversation_id, role,"
                 " content, created_at) VALUES"
                 " ('c1','user','owner secret','2026-12-16')")
    conn.execute(
        "CREATE TABLE notes (id INTEGER PRIMARY KEY, title TEXT,"
        " body TEXT, tags TEXT, created_at TEXT, updated_at TEXT)")
    conn.execute("INSERT INTO notes (title, body, tags, created_at,"
                 " updated_at) VALUES ('owner note','x','',"
                 "'2026-12-16','2026-12-16')")
    conn.execute(
        "CREATE TABLE mu_notes (id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " user_id TEXT NOT NULL, title TEXT NOT NULL DEFAULT '',"
        " body TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL)")
    conn.execute("INSERT INTO mu_notes (user_id, title, body,"
                 " created_at) VALUES ('7','member note','hello',"
                 "'2026-12-16')")
    conn.commit()
    conn.close()
    return db_path


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def snapshot(db_path):
    conn = sqlite3.connect(str(db_path))
    try:
        cols = {t: {r[1] for r in conn.execute(f"PRAGMA table_info({t})")}
                for t in ("conversations", "messages", "notes")}
        counts = {t: conn.execute(
            f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("conversations", "messages", "notes", "mu_notes")}
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        return cols, counts, integrity
    finally:
        conn.close()


class _Health(BaseHTTPRequestHandler):
    status = 200

    def do_GET(self):
        self.send_response(self.status)
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *a):
        pass


def live_dot(status):
    handler = type("H", (_Health,), {"status": status})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


# ------------------------------------------------------------- Dot live
@pytest.mark.parametrize("status", [200, 401])
def test_dot_live_health_refuses_clean(tmp_path, status):
    db_path = make_db(tmp_path)
    before = snapshot(db_path)
    server, port = live_dot(status)
    try:
        with pytest.raises(MigrationError) as exc:
            mig.apply_migration(db_path, tmp_path / "b", OWNER,
                                port=port)
    finally:
        server.shutdown()
    msg = str(exc.value)
    assert "REFUSE" in msg and "Dot" in msg and str(status) in msg
    assert snapshot(db_path) == before          # DB ko haath nahi laga
    assert not (tmp_path / "b").exists()        # backup bhi nahi bana


def test_port_occupied_non_http_refuses(tmp_path):
    """Health jawab na de par port pakda ho (Dot start ho raha ho /
    dusra process) — bind fail = REFUSE."""
    db_path = make_db(tmp_path)
    before = snapshot(db_path)
    holder = socket.socket()
    holder.bind(("127.0.0.1", 0))
    holder.listen(1)
    port = holder.getsockname()[1]
    try:
        with pytest.raises(MigrationError, match="REFUSE"):
            mig.apply_migration(db_path, tmp_path / "b", OWNER,
                                port=port)
    finally:
        holder.close()
    assert snapshot(db_path) == before


def test_lockfile_live_pid_refuses(tmp_path):
    db_path = make_db(tmp_path)
    lock = tmp_path / mig.LOCKFILE_NAME
    lock.write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
    with pytest.raises(MigrationError, match="REFUSE"):
        mig.apply_migration(db_path, tmp_path / "b", OWNER,
                            port=free_port())
    assert lock.exists()                        # dusre ka lock nahi toda


def test_dot_lockfile_present_refuses(tmp_path):
    db_path = make_db(tmp_path)
    (tmp_path / mig.DOT_LOCKFILE_NAME).write_text("x", encoding="utf-8")
    with pytest.raises(MigrationError, match="REFUSE"):
        mig.apply_migration(db_path, tmp_path / "b", OWNER,
                            port=free_port())


# ------------------------------------------------------------- Dot band
def test_dot_band_passes_and_guard_released(tmp_path):
    db_path = make_db(tmp_path)
    port = free_port()
    out = mig.apply_migration(db_path, tmp_path / "b", OWNER, port=port)
    assert out["ok"] and out["mu_notes_merge"]["merged"] == 1
    assert mig.verify(db_path)["ok"]
    # guard chhoota: lockfile gaya, port phir bind ho sakta hai
    assert not (tmp_path / mig.LOCKFILE_NAME).exists()
    s = socket.socket()
    s.bind(("127.0.0.1", port))
    s.close()
    # dobara chalao: idempotent, duplicate nahi
    out2 = mig.apply_migration(db_path, tmp_path / "b", OWNER, port=port)
    assert out2["ok"] and out2["mu_notes_merge"]["merged"] == 0
    assert snapshot(db_path)[1]["notes"] == 2


def test_stale_lockfile_dead_pid_reclaimed_resume(tmp_path):
    """Beech me mara migration lockfile chhod jata hai — pid mara ho
    to stale maan kar resume, zinda ho to upar wala test mana karta
    hai."""
    db_path = make_db(tmp_path)
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    lock = tmp_path / mig.LOCKFILE_NAME
    lock.write_text(json.dumps({"pid": proc.pid}), encoding="utf-8")
    out = mig.apply_migration(db_path, tmp_path / "b", OWNER,
                              port=free_port())
    assert out["ok"]
    assert not lock.exists()


# ------------------------------------------------- Windows WAL conflict
def test_wal_writer_lock_conflict_refuses_db_intact(tmp_path):
    """Dot (ya koi writer) WAL write lock pakde ho — Windows par yahi
    WinError 32 / database-is-locked banta hai. Saaf REFUSE, DB
    intact, aadha migration nahi."""
    db_path = make_db(tmp_path)
    before = snapshot(db_path)
    writer = sqlite3.connect(str(db_path), timeout=5)
    writer.execute("BEGIN IMMEDIATE")
    writer.execute("INSERT INTO notes (title, body, tags, created_at,"
                   " updated_at) VALUES ('dot live row','','',"
                   "'2026-12-16','2026-12-16')")
    try:
        with pytest.raises(MigrationError) as exc:
            mig.apply_migration(db_path, tmp_path / "b", OWNER,
                                port=free_port())
    finally:
        writer.rollback()
        writer.close()
    assert "REFUSE" in str(exc.value) or "locked" in str(exc.value)
    assert snapshot(db_path) == before
    # writer band -> ab chal jata hai (resume)
    out = mig.apply_migration(db_path, tmp_path / "b", OWNER,
                              port=free_port())
    assert out["ok"]


def test_rollback_windows_replace_locked_db_intact(tmp_path,
                                                    monkeypatch):
    """Windows: Dot ne DB file khuli rakhi ho to os.replace
    PermissionError (WinError 32) deta hai — purani DB waisi ki
    waisi rehni chahiye, aadhi copy kabhi nahi."""
    db_path = make_db(tmp_path)
    port = free_port()
    out = mig.apply_migration(db_path, tmp_path / "b", OWNER, port=port)
    migrated = snapshot(db_path)

    def locked_replace(src, dst):
        raise PermissionError(32, "file in use by another process")

    monkeypatch.setattr(mig.os, "replace", locked_replace)
    with pytest.raises(MigrationError) as exc:
        mig.rollback(db_path, out["backup"], "ROLLBACK", port=port)
    assert "REFUSE" in str(exc.value)
    assert snapshot(db_path) == migrated        # intact, torn nahi
    monkeypatch.undo()
    rb = mig.rollback(db_path, out["backup"], "ROLLBACK", port=port)
    assert rb["ok"]
    cols, counts, integrity = snapshot(db_path)
    assert "user_id" not in cols["notes"] and counts["notes"] == 1
    assert integrity == "ok"


def test_rollback_dot_live_refuses(tmp_path):
    db_path = make_db(tmp_path)
    out = mig.apply_migration(db_path, tmp_path / "b", OWNER,
                              port=free_port())
    server, port = live_dot(401)
    try:
        with pytest.raises(MigrationError, match="REFUSE"):
            mig.rollback(db_path, out["backup"], "ROLLBACK", port=port)
    finally:
        server.shutdown()
    assert mig.verify(db_path)["ok"]            # migrated haalat intact


# ------------------------------------------------------- beech me tod
def test_break_mid_transaction_rolls_back_then_resume(tmp_path):
    db_path = make_db(tmp_path)
    before = snapshot(db_path)
    port = free_port()

    def boom(stage):
        raise RuntimeError(f"bijli gayi: {stage}")

    with pytest.raises(RuntimeError, match="bijli"):
        mig.apply_migration(db_path, tmp_path / "b", OWNER, port=port,
                            fail_hook=boom)
    # ek hi transaction tha: user_id column bhi nahi aaya, counts same
    assert snapshot(db_path) == before
    assert not (tmp_path / mig.LOCKFILE_NAME).exists()
    # dobara resume: poora migration, member note ek hi baar
    out = mig.apply_migration(db_path, tmp_path / "b", OWNER, port=port)
    assert out["ok"] and out["mu_notes_merge"]["merged"] == 1
    assert snapshot(db_path)[1]["notes"] == 2
    assert mig.verify(db_path)["ok"]


def test_kill_mid_transaction_db_intact_then_resume(tmp_path):
    """Asal kill -9 beech transaction me: sqlite rollback + stale
    lock reclaim + dobara resume. Restore proof: counts/schema/
    integrity pehle jaise, phir migration saaf poora."""
    db_path = make_db(tmp_path)
    before = snapshot(db_path)
    port = free_port()
    backend = Path(__file__).resolve().parents[1] / "backend"
    child = (
        "import sys, time; sys.path.insert(0, %r);"
        "from ora_dot import multiuser_migration as mig;"
        "mig.apply_migration(%r, %r, %r, port=%d,"
        " fail_hook=lambda stage: time.sleep(60))"
        % (str(backend), str(db_path), str(tmp_path / "b"), OWNER,
           port))
    proc = subprocess.Popen([sys.executable, "-c", child])
    try:
        # lockfile aane tak ruko = guard pakda, transaction ke andar hai
        lock = tmp_path / mig.LOCKFILE_NAME
        for _ in range(200):
            if lock.exists():
                break
            threading.Event().wait(0.05)
        assert lock.exists(), "child guard tak nahi pahuncha"
        threading.Event().wait(1.0)             # txn ke beech me
    finally:
        proc.kill()
        proc.wait()
    assert snapshot(db_path) == before          # DB intact
    out = mig.apply_migration(db_path, tmp_path / "b", OWNER, port=port)
    assert out["ok"] and out["mu_notes_merge"]["merged"] == 1
    assert mig.verify(db_path)["ok"]
    assert snapshot(db_path)[1]["notes"] == 2
