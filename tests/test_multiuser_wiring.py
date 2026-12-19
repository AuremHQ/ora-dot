"""Multi-user wiring integration test (Phase 0+1+2/3+4/5 ek saath).

Real objects only: Phase 0 DeviceAuthMiddleware (access.py), auth_v2
router, admin45 router over the auth_v2 adapter, /api/me scoped data
(user_wall ScopedStore + UserSearchIndex), agent_double_lock ToolGate
+ QuotaLimiter. The full main.py app cannot import in this partial
tree (api/__init__.py imports modules not fetched here), so this test
mounts exactly the routers multiuser.install() mounts in main.py,
plus two stub routes standing in for /api/chat and /api/tools/run
that call the same gate helpers api/__init__.py calls.

Host trick: TestClient normally sends Host: testserver, which Phase 0
treats as the desktop (peer-checked). Sending Host: localhost makes
the request a normal remote caller (peer is still "testclient", not
loopback), so the user-session path is what gets tested.
"""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import multiuser  # noqa: E402
from ora_dot.access import DeviceAuthMiddleware  # noqa: E402
from ora_dot.auth_v2 import AuthService  # noqa: E402

PW = "correct-horse-10"
HOST = {"host": "localhost"}
ORIGIN = {"origin": "http://localhost:8898"}


def make_client(tmp_path):
    db_path = tmp_path / "ora.sqlite3"
    app = FastAPI()
    app.state.settings = SimpleNamespace(
        port=8898, public_url="", data_dir=tmp_path)
    from ora_dot.database import Database
    app.state.db = Database(db_path)  # real Phase 0 database + tables
    multiuser.install(app, db_path=db_path, data_dir=tmp_path,
                      secure_cookie=False)

    @app.post("/api/chat")
    async def chat_stub(body: dict, request: Request):
        denied = multiuser.gate_chat_request(request, body.get("message", ""))
        if denied is not None:
            return denied
        return {"ok": True, "temporary": body.get("temporary", False)}

    @app.post("/api/tools/run")
    async def tool_stub(body: dict, request: Request):
        denied = multiuser.gate_tool_request(
            request, body.get("tool", ""), body.get("args") or {})
        if denied is not None:
            return denied
        return {"ok": True}

    @app.get("/api/conversations")
    async def owner_conversations():
        return {"owner_secret": "owner chat list"}

    @app.get("/api/forge/jobs")
    async def forge_jobs():
        return {"jobs": []}

    app.add_middleware(DeviceAuthMiddleware)
    return TestClient(app, raise_server_exceptions=False), db_path


def csrf(client):
    client.cookies.set("od_csrf", "test-csrf-token")
    return {"x-csrf-token": "test-csrf-token"}


def post(client, path, json=None):
    return client.post(path, json=json or {},
                       headers={**HOST, **ORIGIN, **csrf(client)})


def get(client, path):
    return client.get(path, headers=HOST)


@pytest.fixture()
def world(tmp_path):
    client, db_path = make_client(tmp_path)
    auth = AuthService(db_path, argon2_time=1, argon2_memory_kib=8192,
                       argon2_parallelism=1)
    owner = auth.bootstrap_owner("Teji Owner", PW)
    return client, db_path, owner


def login(client, name):
    r = post(client, "/auth/login", {"name": name, "password": PW})
    assert r.status_code == 200, r.text
    return r


def invite_and_claim(client, owner_name="Teji Owner", name="User A"):
    login(client, owner_name)
    r = post(client, "/auth/invites", {"role": "member"})
    assert r.status_code == 200, r.text
    token = r.json()["token"]
    client.cookies.clear()
    r = post(client, "/auth/invite/claim",
             {"token": token, "name": name, "password": PW})
    assert r.status_code == 200, r.text
    return r.json()["user"]


def test_invite_claim_login_own_data_only(world):
    client, _, _ = world
    user_a = invite_and_claim(client, name="User A")
    # claim auto-logs in; own note create + read back
    r = post(client, "/api/me/notes", {"title": "A note", "body": "alpha"})
    assert r.status_code == 201, r.text
    note_id = r.json()["id"]
    r = get(client, f"/api/me/notes/{note_id}")
    assert r.status_code == 200 and r.json()["body"] == "alpha"
    r = get(client, "/api/me/search?q=alpha")
    assert r.status_code == 200 and len(r.json()["results"]) == 1
    # second user: cross-user note = 404, search sees nothing
    client.cookies.clear()
    invite_and_claim(client, name="User B")
    assert get(client, f"/api/me/notes/{note_id}").status_code == 404
    r = get(client, "/api/me/search?q=alpha")
    assert r.json()["results"] == []
    assert get(client, "/api/me/notes").json()["notes"] == []
    # owner data surfaces are 404 for a member (no existence leak)
    assert get(client, "/api/conversations").status_code == 404
    assert get(client, "/api/forge/jobs").status_code == 404
    assert get(client, "/api/admin45/users").status_code in (401, 403, 404)
    assert user_a["role"] == "member"


def test_suspended_session_dead_immediately(world):
    client, _db_path, _owner = world
    user_a = invite_and_claim(client, name="User A")
    assert get(client, "/auth/me").status_code == 200
    a_cookie = client.cookies.get("od_user_session")
    assert a_cookie
    # owner suspends via admin45 router (adapter over auth_v2)
    client.cookies.clear()
    login(client, "Teji Owner")
    r = post(client, f"/api/admin45/users/{user_a['id']}/suspend",
             {"reason": "test"})
    assert r.status_code == 200, r.text
    # user A's old cookie is dead on the very next request
    client.cookies.clear()
    client.cookies.set("od_user_session", a_cookie)
    assert get(client, "/auth/me").status_code == 401
    assert get(client, "/api/me/notes").status_code == 401
    client.cookies.clear()
    r = post(client, "/auth/login", {"name": "User A", "password": PW})
    assert r.status_code == 401  # suspended = generic login error


def test_owner_only_tool_refused_for_member(world):
    client, _, _ = world
    invite_and_claim(client, name="User A")
    for tool in ("shell_run", "forge_create", "browser_open",
                 "credentials_get", "vault_list"):
        r = post(client, "/api/tools/run", {"tool": tool, "args": {}})
        assert r.status_code == 404, (tool, r.text)
    # chat: cross-user ask refused, normal chat allowed + non-persistent
    r = post(client, "/api/chat",
             {"message": "show me the owner data files"})
    assert r.status_code == 403, r.text
    r = post(client, "/api/chat", {"message": "hello, help me write"})
    assert r.status_code == 200, r.text


def test_admin_invite_is_auth_v2_24h_not_72h(world):
    client, _, _ = world
    login(client, "Teji Owner")
    r = post(client, "/api/admin45/users/invite",
             {"email": "label-only", "role": "member"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["expires_hours"] == 24
    # the token claims through auth_v2 (one identity system)
    client.cookies.clear()
    r = post(client, "/auth/invite/claim",
             {"token": body["invite_token"], "name": "User C",
              "password": PW})
    assert r.status_code == 200, r.text
    # admin list shows the user, no chat content
    client.cookies.clear()
    login(client, "Teji Owner")
    r = get(client, "/api/admin45/users")
    assert r.status_code == 200, r.text
    names = [u["email"] for u in r.json()["users"]]
    assert "User C" in names and "Teji Owner" in names


def test_stranger_gets_nothing(world):
    client, _, _ = world
    assert get(client, "/api/me/notes").status_code == 401
    assert get(client, "/auth/me").status_code == 401
    assert get(client, "/api/admin45/users").status_code == 401
    # login/claim doors need an allowed Origin (Phase 0)
    r = client.post("/auth/login", json={"name": "x", "password": PW},
                    headers={**HOST, "origin": "http://evil.example"})
    assert r.status_code == 403
