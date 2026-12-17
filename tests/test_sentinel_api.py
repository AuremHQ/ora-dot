"""Lane B: Sentinel API wiring (owner-only, no fix/auto-merge).

Core is Lane A/coordinator-owned: SentinelStore(data_dir,
audit_log=None).ingest(event, reproduced, confirmation_source),
digest(), pause(), resume(). These tests inject a fake store via
app.state.sentinel_store (and monkeypatch the class for the lazy
construction path) — no stub core module is created here.

Member proof uses the REAL DeviceAuthMiddleware with a fake
auth_v2 service on app.state (verify_session only), because this
venv has no argon2 for the full invite flow; the middleware
confinement + router guard are the code under test either way.
"""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import sentinel_api  # noqa: E402
from ora_dot.access import DeviceAuthMiddleware, _member_allowed  # noqa: E402

SECRET = "sk-live-SENTINEL-SECRET-12345"
PATHS = [("GET", "/api/sentinel/digest"),
         ("POST", "/api/sentinel/events"),
         ("POST", "/api/sentinel/pause"),
         ("POST", "/api/sentinel/resume")]


class FakeStore:
    def __init__(self):
        self.calls = []
        self.digest_result = {"paused": False, "open": 2,
                              "api_key": SECRET,
                              "note": f"Authorization: Bearer {SECRET}"}
        self.ingest_result = {"id": "evt-1", "status": "recorded",
                              "token": SECRET}
        self.pause_result = {"paused": True}
        self.resume_result = None
        self.raise_exc = None

    def _maybe_raise(self):
        if self.raise_exc is not None:
            raise self.raise_exc

    def digest(self):
        self.calls.append(("digest",))
        self._maybe_raise()
        return self.digest_result

    def ingest(self, event, reproduced, confirmation_source):
        self.calls.append(("ingest", event, reproduced,
                           confirmation_source))
        self._maybe_raise()
        return self.ingest_result

    def pause(self):
        self.calls.append(("pause",))
        self._maybe_raise()
        return self.pause_result

    def resume(self):
        self.calls.append(("resume",))
        self._maybe_raise()
        return self.resume_result


class FakeAuthV2:
    """verify_session only — what access.py calls per request."""

    def verify_session(self, token):
        if token == "member-session":
            return {"id": 7, "role": "member", "name": "Member"}
        if token == "owner-session":
            return {"id": 1, "role": "owner", "name": "Owner"}
        return None


def make_client(tmp_path, store=None, with_middleware=True):
    app = FastAPI()
    app.state.settings = SimpleNamespace(
        port=8898, public_url="", data_dir=tmp_path)
    from ora_dot.database import Database
    app.state.db = Database(tmp_path / "ora.sqlite3")
    app.state.auth_v2 = FakeAuthV2()
    if store is not None:
        app.state.sentinel_store = store
    app.include_router(sentinel_api.sentinel_router)
    if with_middleware:
        app.add_middleware(DeviceAuthMiddleware)
    return TestClient(app, raise_server_exceptions=False), app


def as_member(client):
    client.cookies.clear()
    client.cookies.set("od_user_session", "member-session")
    client.cookies.set("od_csrf", "csrf-1")
    return {"host": "localhost", "origin": "http://localhost:8898",
            "x-csrf-token": "csrf-1"}


def as_owner(client):
    client.cookies.clear()
    client.cookies.set("od_user_session", "owner-session")
    client.cookies.set("od_csrf", "csrf-1")
    return {"host": "localhost", "origin": "http://localhost:8898",
            "x-csrf-token": "csrf-1"}


def call(client, method, path, headers=None):
    body = {"event": {"kind": "ci_red", "detail": "x"}}
    if method == "GET":
        return client.get(path, headers=headers)
    return client.post(path, json=body, headers=headers)


# --------------------------------------------------------------- digest

def test_digest_desktop_ok_and_secrets_never_echo(tmp_path):
    store = FakeStore()
    client, _ = make_client(tmp_path, store)
    r = client.get("/api/sentinel/digest")  # testclient = desktop
    assert r.status_code == 200, r.text
    assert SECRET not in r.text
    body = r.json()
    assert body["open"] == 2 and body["paused"] is False
    assert store.calls == [("digest",)]


def test_digest_owner_session_ok(tmp_path):
    store = FakeStore()
    client, _ = make_client(tmp_path, store)
    r = client.get("/api/sentinel/digest", headers=as_owner(client))
    assert r.status_code == 200, r.text
    assert SECRET not in r.text


# --------------------------------------------------------------- events

def test_ingest_passes_event_flags_and_scrubs_secret(tmp_path):
    store = FakeStore()
    client, _ = make_client(tmp_path, store)
    r = client.post("/api/sentinel/events", json={
        "event": {"kind": "ci_red", "detail": f"key={SECRET}",
                  "api_key": SECRET, "nested": {"password": SECRET}},
        "reproduced": True, "confirmation_source": "pytest-rerun"})
    assert r.status_code == 201, r.text
    assert SECRET not in r.text
    assert r.json()["id"] == "evt-1"
    (_, event, reproduced, source) = store.calls[0]
    assert reproduced is True and source == "pytest-rerun"
    assert SECRET not in str(event)  # scrubbed before the store sees it
    assert event["kind"] == "ci_red"


def test_ingest_defaults_and_flat_event_form(tmp_path):
    store = FakeStore()
    client, _ = make_client(tmp_path, store)
    r = client.post("/api/sentinel/events",
                    json={"kind": "deploy_failed", "detail": "boom"})
    assert r.status_code == 201, r.text
    (_, event, reproduced, source) = store.calls[0]
    assert event == {"kind": "deploy_failed", "detail": "boom"}
    assert reproduced is False and source is None


@pytest.mark.parametrize("body", [
    {},
    {"event": {}},
    {"event": "not-a-dict"},
    {"event": {"kind": "x"}, "reproduced": "yes"},
    {"event": {"kind": "x"}, "reproduced": 1},
    {"event": {"kind": "x"}, "confirmation_source": 42},
    {"event": {"kind": "x"}, "confirmation_source": "y" * 201},
    {"event": {"kind": "x", "api_key": SECRET}, "reproduced": "no"},
])
def test_ingest_invalid_body_422_no_echo_store_untouched(tmp_path, body):
    store = FakeStore()
    client, _ = make_client(tmp_path, store)
    r = client.post("/api/sentinel/events", json=body)
    assert r.status_code == 422, r.text
    assert SECRET not in r.text
    assert store.calls == []


def test_ingest_invalid_json_and_oversized_no_echo(tmp_path):
    store = FakeStore()
    client, _ = make_client(tmp_path, store)
    r = client.post("/api/sentinel/events",
                    content=b'{"event": {"api_key": "' + SECRET.encode(),
                    headers={"content-type": "application/json"})
    assert r.status_code == 422 and SECRET not in r.text
    big = {"event": {"kind": "x", "detail": "z" * 70_000}}
    r = client.post("/api/sentinel/events", json=big)
    assert r.status_code == 413 and store.calls == []


# ----------------------------------------------------------- pause/resume

def test_pause_resume_delegate_and_normalize(tmp_path):
    store = FakeStore()
    client, _ = make_client(tmp_path, store)
    r = client.post("/api/sentinel/pause")
    assert r.status_code == 200 and r.json()["paused"] is True
    r = client.post("/api/sentinel/resume")  # store returns None
    assert r.status_code == 200 and r.json() == {"ok": True,
                                                 "paused": False}
    assert store.calls == [("pause",), ("resume",)]


# ------------------------------------------------------------ owner-only

def test_member_404_every_sentinel_path_store_untouched(tmp_path):
    store = FakeStore()
    client, _ = make_client(tmp_path, store)
    headers = as_member(client)
    for method, path in PATHS:
        r = call(client, method, path, headers)
        assert r.status_code == 404, (method, path, r.text)
        assert SECRET not in r.text
    assert store.calls == []


def test_member_not_in_access_allowlist():
    for method, path in PATHS:
        assert _member_allowed(path, method) is False


def test_stranger_401_every_sentinel_path(tmp_path):
    store = FakeStore()
    client, _ = make_client(tmp_path, store)
    client.cookies.clear()
    headers = {"host": "localhost", "origin": "http://localhost:8898"}
    for method, path in PATHS:
        r = call(client, method, path, headers)
        assert r.status_code == 401, (method, path, r.text)
    assert store.calls == []


def test_router_guard_without_middleware(tmp_path):
    """Defense in depth: mounted bare, member state still 404 and
    no auth state still 401 — the router never trusts the mount."""
    from starlette.middleware.base import BaseHTTPMiddleware

    store = FakeStore()
    client, app = make_client(tmp_path, store, with_middleware=False)

    async def stamp(request, call_next):
        role = request.headers.get("x-test-role")
        if role:
            request.state.user = {"id": 7, "role": role}
            request.state.auth_kind = "user"
        kind = request.headers.get("x-test-kind")
        if kind:
            request.state.auth_kind = kind
        return await call_next(request)

    app.add_middleware(BaseHTTPMiddleware, dispatch=stamp)
    for method, path in PATHS:
        r = call(client, method, path, {"x-test-role": "member"})
        assert r.status_code == 404, (method, path, r.text)
        r = call(client, method, path)  # no auth state at all
        assert r.status_code == 401, (method, path, r.text)
    assert store.calls == []
    # owner role and paired-device kind pass the guard
    r = client.get("/api/sentinel/digest",
                   headers={"x-test-role": "owner"})
    assert r.status_code == 200
    r = client.get("/api/sentinel/digest",
                   headers={"x-test-kind": "device"})
    assert r.status_code == 200


# ------------------------------------------------------------- failures

def test_store_errors_generic_no_secret_echo(tmp_path):
    store = FakeStore()
    client, _ = make_client(tmp_path, store)
    store.raise_exc = ValueError(f"bad event {SECRET}")
    r = client.post("/api/sentinel/events",
                    json={"event": {"kind": "x"}})
    assert r.status_code == 422 and SECRET not in r.text
    store.raise_exc = RuntimeError(f"disk exploded {SECRET}")
    r = client.get("/api/sentinel/digest")
    assert r.status_code == 500 and SECRET not in r.text
    r = client.post("/api/sentinel/pause")
    assert r.status_code == 500 and SECRET not in r.text


def test_core_missing_503_generic_not_crash(tmp_path, monkeypatch):
    monkeypatch.setattr(sentinel_api, "SentinelStore", None)
    client, _ = make_client(tmp_path, store=None)
    r = client.get("/api/sentinel/digest")
    assert r.status_code == 503, r.text
    assert SECRET not in r.text


def test_lazy_construction_once_with_data_dir_and_audit(tmp_path,
                                                        monkeypatch):
    made = []

    class FakeCore(FakeStore):
        def __init__(self, data_dir, audit_log=None):
            super().__init__()
            made.append((data_dir, audit_log))

    monkeypatch.setattr(sentinel_api, "SentinelStore", FakeCore)
    client, app = make_client(tmp_path, store=None)
    assert client.get("/api/sentinel/digest").status_code == 200
    assert client.post("/api/sentinel/pause").status_code == 200
    assert len(made) == 1  # cached on app.state, built once
    data_dir, audit_log = made[0]
    assert Path(data_dir) == tmp_path
    assert audit_log is not None
    # the audit adapter writes a real, redacted audit row
    audit_log(action="ingest", detail=f"token={SECRET}")
    from ora_dot import audit
    rows = audit.list_events(app.state.db, limit=5)
    assert rows and SECRET not in str(rows)


# ---------------------------------------------------------------- wiring

def test_main_wires_sentinel_router():
    main_src = (Path(__file__).resolve().parents[1]
                / "backend" / "ora_dot" / "main.py").read_text(
                    encoding="utf-8")
    assert "sentinel_router" in main_src
    assert "app.include_router(sentinel_router)" in main_src
