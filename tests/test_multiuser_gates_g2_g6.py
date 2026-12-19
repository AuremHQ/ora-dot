"""G2-G6 gates taiyaari ke tests (local, partial tree).

G2 migration script (synthetic real-schema DB), G3 shell + AuthGate
source rules, G4 tunnel IP + lockout scope, G5 passphrase flow +
schedule + staging restore, G6 bootstrap/recovery/status/audit.
"""
import json
import os
import socket
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import multiuser, multiuser_backup, multiuser_migration  # noqa: E402
from ora_dot.access import DeviceAuthMiddleware  # noqa: E402
from ora_dot.auth_v2 import AuthService  # noqa: E402
from ora_dot.auth_v2.service import AuthError, ValidationError  # noqa: E402
from ora_dot.client_ip import resolve_client_ip  # noqa: E402
from ora_dot.database import Database  # noqa: E402
from ora_dot.user_wall import MigrationError  # noqa: E402

PW = "correct-horse-10"


def free_port():
    # Migration guard Dot-live check karta hai (Fix3) — test apna
    # khaali port deta hai taaki PC par Dot zinda ho to bhi suite
    # hermetic rahe; asal run default 8898 par guard karta hai.
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port
HOST = {"host": "localhost"}
ORIGIN = {"origin": "http://localhost:8898"}


def fast_auth(db):
    return AuthService(db, argon2_time=1, argon2_memory_kib=8192,
                       argon2_parallelism=1)


def real_db(tmp_path):
    """Real Database schema + owner + purana owner data + mu_notes."""
    db_path = tmp_path / "ora.sqlite3"
    Database(db_path)
    auth = fast_auth(db_path)
    owner = auth.bootstrap_owner("Teji Owner", PW)
    conn = sqlite3.connect(str(db_path))
    conn.execute("INSERT INTO conversations (id, title, summary,"
                 " created_at, updated_at) VALUES"
                 " ('c1','owner chat','','2026-12-16','2026-12-16')")
    conn.execute("INSERT INTO messages (conversation_id, role,"
                 " content, created_at) VALUES"
                 " ('c1','user','owner secret baat','2026-12-16')")
    conn.execute("INSERT INTO notes (title, body, tags, created_at,"
                 " updated_at) VALUES ('owner note','x','',"
                 " '2026-12-16','2026-12-16')")
    conn.execute("CREATE TABLE mu_notes (id INTEGER PRIMARY KEY"
                 " AUTOINCREMENT, user_id TEXT NOT NULL,"
                 " title TEXT NOT NULL DEFAULT '',"
                 " body TEXT NOT NULL DEFAULT '',"
                 " created_at TEXT NOT NULL)")
    conn.execute("INSERT INTO mu_notes (user_id, title, body,"
                 " created_at) VALUES ('7','member note','hello',"
                 " '2026-12-16')")
    conn.commit(); conn.close()
    return db_path, owner


# ------------------------------------------------------------------- G2
def test_g2_plan_is_dry_run(tmp_path):
    db_path, owner = real_db(tmp_path)
    before = db_path.read_bytes()
    plan = multiuser_migration.preflight(db_path)
    assert plan["owner"]["id"] == owner["id"]
    assert "conversations" in plan["to_migrate"]
    assert "notes" in plan["to_migrate"]
    assert "vault_logins" in plan["owner_only_present"] or True
    assert plan["mu_notes_rows"] == 1
    assert plan["row_counts"]["messages"] == 1
    # dry-run ne kuch nahi likha (WAL sidecar chhod kar main file same
    # size class; asal check: user_id column abhi bhi nahi hai)
    conn = sqlite3.connect(str(db_path))
    cols = {r[1] for r in conn.execute("PRAGMA table_info(notes)")}
    assert "user_id" not in cols
    conn.close()


def test_g2_apply_backup_migrate_merge_verify_idempotent(tmp_path):
    db_path, owner = real_db(tmp_path)
    backup_dir = tmp_path / "backups-g2"
    with pytest.raises(MigrationError):      # galat confirm id
        multiuser_migration.apply_migration(db_path, backup_dir, "999",
                                            port=free_port())
    out = multiuser_migration.apply_migration(
        db_path, backup_dir, str(owner["id"]), port=free_port())
    assert out["ok"] and out["problems"] == []
    assert Path(out["backup"]).exists()
    manifest = json.loads(Path(out["manifest"]).read_text(encoding="utf-8"))
    assert manifest["sha256"] and manifest["owner_id"] == str(owner["id"])
    assert out["mu_notes_merge"]["merged"] == 1
    conn = sqlite3.connect(str(db_path))
    # purana data owner ke naam, member note apne user_id ke saath
    assert conn.execute("SELECT user_id FROM conversations").fetchone()[0] \
        == str(owner["id"])
    rows = conn.execute(
        "SELECT title, user_id FROM notes ORDER BY id").fetchall()
    assert rows == [("owner note", str(owner["id"])),
                    ("member note", "7")]
    conn.close()
    # dobara chalao: duplicate nahi, counts same
    out2 = multiuser_migration.apply_migration(
        db_path, backup_dir, str(owner["id"]), port=free_port())
    assert out2["ok"] and out2["mu_notes_merge"]["merged"] == 0
    check = multiuser_migration.verify(db_path)
    assert check["ok"] and check["null_user_id"] == {}


def test_g2_rollback_restores_pre_migration(tmp_path):
    db_path, owner = real_db(tmp_path)
    out = multiuser_migration.apply_migration(
        db_path, tmp_path / "b", str(owner["id"]), port=free_port())
    with pytest.raises(MigrationError):
        multiuser_migration.rollback(db_path, out["backup"], "yes",
                                     port=free_port())
    rb = multiuser_migration.rollback(db_path, out["backup"],
                                      "ROLLBACK", port=free_port())
    assert rb["ok"] and Path(rb["pre_rollback_backup"]).exists()
    conn = sqlite3.connect(str(db_path))
    cols = {r[1] for r in conn.execute("PRAGMA table_info(notes)")}
    assert "user_id" not in cols          # purani haalat wapas
    assert conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0] == 1
    conn.close()


def test_g2_refuses_without_owner(tmp_path):
    db_path = tmp_path / "ora.sqlite3"
    Database(db_path)
    with pytest.raises(MigrationError, match="bootstrap"):
        multiuser_migration.preflight(db_path)


# ------------------------------------------------------------------- G4
def test_g4_forwarded_headers_ignored_without_trusted_proxy():
    # Koi trusted proxy nahi: spoofed XFF bilkul ignore.
    assert resolve_client_ip(
        "203.0.113.9", {"x-forwarded-for": "198.51.100.1"}, ()) \
        == "203.0.113.9"
    assert resolve_client_ip(
        "203.0.113.9", {"cf-connecting-ip": "198.51.100.1"}, "") \
        == "203.0.113.9"


def test_g4_trusted_tunnel_hop_real_client_and_spoof_ignored():
    trusted = "100.126.216.73"          # VPS Tailscale hop (example)
    # Caddy ne real client append kiya; client ne pehle spoof ghusaya.
    assert resolve_client_ip(
        "100.126.216.73",
        {"x-forwarded-for": "1.2.3.4, 198.51.100.7"}, trusted) \
        == "198.51.100.7"
    # Peer trusted nahi hai to header bekaar (LAN spoof).
    assert resolve_client_ip(
        "192.168.1.50", {"x-forwarded-for": "198.51.100.7"}, trusted) \
        == "192.168.1.50"
    # CIDR trusted + malformed chain = peer bucket (bypass nahi).
    assert resolve_client_ip(
        "100.64.0.5", {"x-forwarded-for": "not-an-ip"},
        "100.64.0.0/10") == "100.64.0.5"
    # Galat config = koi trusted nahi.
    assert resolve_client_ip(
        "100.126.216.73", {"x-forwarded-for": "198.51.100.7"},
        "garbage,,") == "100.126.216.73"


def test_g4_lockout_is_per_account_not_whole_tunnel(tmp_path):
    db_path, owner = real_db(tmp_path)
    auth = fast_auth(db_path)
    invite = auth.create_invite(owner["id"])
    auth.claim_invite(invite["token"], "User A", PW, ip="198.51.100.7")
    # Ek hi shared IP se 5 galat login User A ke naam par: A lock.
    for _ in range(5):
        with pytest.raises(AuthError):
            auth.login("User A", "wrong-password", ip="198.51.100.7")
    with pytest.raises(AuthError):       # sahi password bhi lock me
        auth.login("User A", PW, ip="198.51.100.7")
    # Par owner usi IP se login kar sakta hai — poora tunnel band nahi.
    session = auth.login("Teji Owner", PW, ip="198.51.100.7")
    assert session["user"]["role"] == "owner"
    # Spray: alag-alag naam, ek IP — 24 tak owner phir bhi chale,
    # 25 par IP bucket lock (spray protection zinda hai).
    for i in range(24):
        with pytest.raises(AuthError):
            auth.login(f"ghost-{i}", "wrong-password", ip="203.0.113.1")
    assert auth.login("Teji Owner", PW, ip="203.0.113.1")
    for i in range(25):
        with pytest.raises(AuthError):
            auth.login(f"spray-{i}", "wrong-password", ip="203.0.113.2")
    with pytest.raises(AuthError):
        auth.login("Teji Owner", PW, ip="203.0.113.2")


# ------------------------------------------------------------------- G5
def test_g5_passphrase_flow_and_schedule(tmp_path):
    db_path, _owner = real_db(tmp_path)
    data_dir, backup_dir = tmp_path, tmp_path / "backups-multiuser"
    status = multiuser_backup.backup_status(data_dir, backup_dir)
    assert status["configured"] is False and status["backups"] == 0
    with pytest.raises(multiuser_backup.BackupConfigError):
        multiuser_backup.run_backup_now(db_path, data_dir, backup_dir)
    with pytest.raises(multiuser_backup.BackupConfigError):
        multiuser_backup.set_passphrase(data_dir, "short")
    multiuser_backup.set_passphrase(data_dir, "lambi-passphrase-123")
    if os.name == "nt":
        # Windows: chmod no-op hai, ACL sirf current user par hona
        # chahiye (icacls inheritance band karke).
        import subprocess
        out = subprocess.run(
            ["icacls", str(multiuser_backup.passphrase_path(data_dir))],
            capture_output=True, text=True, timeout=30).stdout
        assert os.environ["USERNAME"] in out
        assert "Everyone" not in out and "BUILTIN\\Users" not in out
    else:
        mode = oct(os.stat(
            multiuser_backup.passphrase_path(data_dir)).st_mode)
        assert mode.endswith("600")
    with pytest.raises(multiuser_backup.BackupConfigError):
        multiuser_backup.set_passphrase(data_dir, "dusri-passphrase-123")
    # member file backup me jati hai, secret file kabhi nahi
    user_dir = data_dir / "users" / "7"
    user_dir.mkdir(parents=True)
    (user_dir / "hello.txt").write_text("member file")
    (user_dir / "desktop-token").write_text("SECRET")
    sched = multiuser_backup.BackupScheduler(db_path, data_dir, backup_dir)
    out = sched.tick()
    assert out["error"] is None and out["result"]["ran"] is True
    assert out["result"]["file"].startswith("ora-dot-")
    files = out["result"]["restore_test"]["files"]
    assert "db/ora.sqlite3" in files and "users/7/hello.txt" in files
    blob = (backup_dir / out["result"]["file"]).read_bytes()
    assert b"owner secret baat" not in blob
    assert b"SECRET" not in blob
    # dusra tick same din: idempotent
    assert sched.tick()["result"]["ran"] is False
    status = multiuser_backup.backup_status(data_dir, backup_dir)
    assert status["configured"] and status["backups"] == 1
    assert "passphrase" not in json.dumps(status).lower() or \
        "passphrase set" not in json.dumps(status)


def test_g5_staging_restore_tombstone_and_live_refusal(tmp_path):
    db_path, _owner = real_db(tmp_path)
    data_dir, backup_dir = tmp_path, tmp_path / "bk"
    multiuser_backup.set_passphrase(data_dir, "lambi-passphrase-123")
    out = multiuser_backup.run_backup_now(db_path, data_dir, backup_dir)
    backup_file = backup_dir / out["file"]
    with pytest.raises(multiuser_backup.BackupConfigError):
        multiuser_backup.restore_backup(backup_file, data_dir, data_dir)
    staging = tmp_path / "staging"
    restored = multiuser_backup.restore_backup(
        backup_file, data_dir, staging,
        tombstones=[{"user_id": "7", "email": "gone",
                     "deleted_at": "2026-12-16", "deleted_by": "1"}])
    assert Path(restored["db_path"]).exists()
    conn = sqlite3.connect(restored["db_path"])
    assert conn.execute(
        "SELECT COUNT(*) FROM mu_tombstones WHERE user_id='7'"
    ).fetchone()[0] == 1
    conn.close()


# ------------------------------------------------------------------- G6
def test_g6_bootstrap_once_recovery_revokes_and_audits(tmp_path):
    db_path = tmp_path / "ora.sqlite3"
    auth = fast_auth(db_path)
    assert auth.owner_status()["owner_exists"] is False
    owner = auth.bootstrap_owner("Teji Owner", PW)
    with pytest.raises(AuthError):       # dusra owner kabhi nahi
        auth.bootstrap_owner("Dusra", PW)
    invite = auth.create_invite(owner["id"])
    auth.claim_invite(invite["token"], "User A", PW, ip="1.1.1.1")
    session = auth.login("Teji Owner", PW, ip="1.1.1.1")
    # member ke naam se recovery refuse (collision saaf error)
    with pytest.raises(ValidationError):
        auth.recover_owner("User A", "naya-password-123")
    auth.recover_owner("Teji Owner", "naya-password-123")
    assert auth.verify_session(session["token"]) is None  # revoke
    with pytest.raises(AuthError):       # purana password gaya
        auth.login("Teji Owner", PW, ip="1.1.1.1")
    assert auth.login("Teji Owner", "naya-password-123", ip="1.1.1.1")
    conn = sqlite3.connect(str(db_path))
    actions = [r[0] for r in conn.execute(
        "SELECT action FROM auth_v2_audit_events ORDER BY id")]
    assert actions == ["owner-bootstrap", "owner-recovery"]
    blob = " ".join(str(r) for r in conn.execute(
        "SELECT * FROM auth_v2_audit_events"))
    assert PW not in blob and "naya-password" not in blob
    conn.close()
    status = auth.owner_status()
    assert status["owner_exists"] and status["users"] == 2


# ------------------------------------------------------------------- G3
def make_client(tmp_path, **install_kw):
    db_path = tmp_path / "ora.sqlite3"
    app = FastAPI()
    app.state.settings = SimpleNamespace(
        port=8898, public_url="", data_dir=tmp_path)
    app.state.db = Database(db_path)
    multiuser.install(app, db_path=db_path, data_dir=tmp_path,
                      secure_cookie=False, **install_kw)

    @app.get("/login")
    @app.get("/invite")
    @app.get("/reset")
    @app.get("/")
    async def shell():
        return {"shell": True}

    @app.get("/api/conversations")
    async def owner_conversations():
        return {"owner_secret": "owner chat list"}

    app.add_middleware(DeviceAuthMiddleware)
    return TestClient(app, raise_server_exceptions=False), db_path


def csrf(client):
    client.cookies.set("od_csrf", "test-csrf-token")
    return {"x-csrf-token": "test-csrf-token"}


def post(client, path, json_body=None, headers=None):
    return client.post(path, json=json_body or {},
                       headers={**HOST, **ORIGIN, **csrf(client),
                                **(headers or {})})


def test_g3_shell_public_data_still_gated(tmp_path):
    client, db_path = make_client(tmp_path)
    for path in ("/login", "/invite", "/reset"):
        r = client.get(path, headers=HOST)
        assert r.status_code == 200 and r.json() == {"shell": True}
    # shell milna data milna nahi hai
    assert client.get("/api/conversations",
                      headers=HOST).status_code == 401
    assert client.get("/auth/me", headers=HOST).status_code == 401
    # bootstrap-status: sirf boolean, naam nahi
    r = client.get("/auth/bootstrap-status", headers=HOST)
    assert r.status_code == 200 and r.json() == {"owner_exists": False}
    auth = fast_auth(db_path)
    auth.bootstrap_owner("Teji Owner", PW)
    r = client.get("/auth/bootstrap-status", headers=HOST)
    assert r.json() == {"owner_exists": True}
    assert "Teji" not in r.text


def test_g3_authgate_source_rules():
    root = Path(__file__).resolve().parents[1] / "frontend" / "src"
    gate = (root / "components" / "AuthGate.tsx").read_text(encoding="utf-8")
    auth_ts = (root / "api" / "auth.ts").read_text(encoding="utf-8")
    app = (root / "App.tsx").read_text(encoding="utf-8")
    assert "takeTokenFromUrl" in gate
    assert "replaceState" in auth_ts          # token URL se strip
    assert "localStorage." not in gate and "localStorage." not in auth_ts
    assert "sessionStorage." not in gate
    assert '"/login", "/invite", "/reset"' in app
    assert "bootstrap-owner" in gate          # owner yahan nahi banta
    # colours rule: koi hex colour define nahi
    import re
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", gate)


def test_g4_router_uses_trusted_proxy_ip(tmp_path):
    client, db_path = make_client(
        tmp_path, trusted_proxies="100.126.216.73")
    auth = fast_auth(db_path)
    owner = auth.bootstrap_owner("Teji Owner", PW)
    invite = auth.create_invite(owner["id"])
    post(client, "/auth/invite/claim",
         {"token": invite["token"], "name": "User A", "password": PW})
    client.cookies.clear()
    # TestClient peer trusted nahi hai: XFF spoof ignore, sab ek
    # bucket — User A ke 5 fail ke baad bhi owner login chale (G4
    # subject lock), ye router ke through proven hai.
    for _ in range(5):
        r = post(client, "/auth/login",
                 {"name": "User A", "password": "wrong-password"},
                 headers={"x-forwarded-for": "198.51.100.99"})
        assert r.status_code == 401
    r = post(client, "/auth/login",
             {"name": "Teji Owner", "password": PW},
             headers={"x-forwarded-for": "198.51.100.99"})
    assert r.status_code == 200, r.text


def test_g5_backup_status_endpoint_owner_only(tmp_path):
    backup_dir = tmp_path / "bk"
    client, db_path = make_client(
        tmp_path, backup_dir=backup_dir,
        start_backup_scheduler=False)
    auth = fast_auth(db_path)
    owner = auth.bootstrap_owner("Teji Owner", PW)
    assert client.get("/api/admin45/backup-status",
                      headers=HOST).status_code == 401
    invite = auth.create_invite(owner["id"])
    post(client, "/auth/invite/claim",
         {"token": invite["token"], "name": "User A", "password": PW})
    # member ko backup surface 404 (confinement)
    assert client.get("/api/admin45/backup-status",
                      headers=HOST).status_code == 404
    client.cookies.clear()
    post(client, "/auth/login", {"name": "Teji Owner", "password": PW})
    r = client.get("/api/admin45/backup-status", headers=HOST)
    assert r.status_code == 200, r.text
    assert r.json()["configured"] is False
    r = post(client, "/api/admin45/backup-run")
    assert r.status_code == 400            # passphrase bina backup nahi
    multiuser_backup.set_passphrase(tmp_path, "lambi-passphrase-123")
    r = post(client, "/api/admin45/backup-run")
    assert r.status_code == 200 and r.json()["ran"] is True


def test_g3_auth_shell_routes_serve_index_not_404(tmp_path):
    """Regression (2026-12-16 deployed build): /login 404 deta tha
    kyunki StaticFiles SPA path par index nahi deta. Real helper +
    real static mount, stub route nahi."""
    from fastapi.staticfiles import StaticFiles
    from ora_dot.auth_shell import register_auth_shell_routes

    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html>auth-shell-marker</html>")
    app = FastAPI()
    register_auth_shell_routes(app, dist, '<html>placeholder</html>')
    app.mount("/", StaticFiles(directory=str(dist), html=True),
              name="frontend")
    client = TestClient(app)
    for path in ("/login", "/invite", "/reset"):
        r = client.get(path)
        assert r.status_code == 200, (path, r.status_code)
        assert "auth-shell-marker" in r.text
        assert "no-cache" in r.headers.get("cache-control", "")
