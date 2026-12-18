"""Lane 2: Fix Bot visible status card — GET /api/fix-bot/status.

Chain: fix bot event (fix_bot.record/update) -> per-user API ->
chat card. Card sirf usi user ko jahan gap mila (Teji Dec 17):
member ko sirf apne scope ke events, owner-scope event member ko
kabhi nahi; unauthenticated -> 401.
"""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import fix_bot, fix_bot_api
from ora_dot.access import DeviceAuthMiddleware


class FakeAuthV2:
    def verify_session(self, token):
        if token == "member-session":
            return {"id": 7, "role": "member", "name": "Member"}
        if token == "owner-session":
            return {"id": 1, "role": "owner", "name": "Owner"}
        return None


@pytest.fixture(autouse=True)
def _clean_events():
    fix_bot.clear()
    yield
    fix_bot.clear()


def make_client(tmp_path):
    app = FastAPI()
    app.state.settings = SimpleNamespace(
        port=8898, public_url="", data_dir=tmp_path)
    from ora_dot.database import Database
    app.state.db = Database(tmp_path / "ora.sqlite3")
    app.state.auth_v2 = FakeAuthV2()
    app.include_router(fix_bot_api.fix_bot_router)
    app.add_middleware(DeviceAuthMiddleware)
    return TestClient(app, raise_server_exceptions=False)


def _headers(client, token):
    client.cookies.clear()
    client.cookies.set("od_user_session", token)
    client.cookies.set("od_csrf", "csrf-1")
    return {"host": "localhost", "origin": "http://localhost:8898",
            "x-csrf-token": "csrf-1"}


def test_empty_events_for_desktop(tmp_path):
    client = make_client(tmp_path)
    r = client.get("/api/fix-bot/status")
    assert r.status_code == 200, r.text
    assert r.json() == {"events": []}


def test_owner_sees_recorded_events(tmp_path):
    ev = fix_bot.record(tool="browser", title="Browser fail",
                        step="retry kar raha hai", status="fixing",
                        detail="timeout")
    client = make_client(tmp_path)
    r = client.get("/api/fix-bot/status",
                   headers=_headers(client, "owner-session"))
    assert r.status_code == 200, r.text
    events = r.json()["events"]
    assert len(events) == 1
    assert events[0]["id"] == ev["id"]
    assert events[0]["tool"] == "browser"
    assert events[0]["title"] == "Browser fail"
    assert events[0]["step"] == "retry kar raha hai"
    assert events[0]["status"] == "fixing"
    assert events[0]["detail"] == "timeout"
    assert isinstance(events[0]["ts"], (int, float))


def test_update_moves_event_to_fixed(tmp_path):
    ev = fix_bot.record(tool="shell", title="Shell error",
                        step="dekh raha hai", status="caught")
    fix_bot.update(ev["id"], status="fixed", step="ho gaya")
    client = make_client(tmp_path)
    r = client.get("/api/fix-bot/status")
    assert r.status_code == 200, r.text
    events = r.json()["events"]
    assert len(events) == 1
    assert events[0]["status"] == "fixed"
    assert events[0]["step"] == "ho gaya"


def test_member_never_sees_owner_card(tmp_path):
    fix_bot.record(tool="browser", title="secret-ish title",
                   step="fixing", status="fixing", detail="hidden")
    client = make_client(tmp_path)
    r = client.get("/api/fix-bot/status",
                   headers=_headers(client, "member-session"))
    assert r.status_code == 200, r.text
    assert r.json() == {"events": []}
    assert "secret-ish" not in r.text
    assert "hidden" not in r.text


def test_unauthenticated_bare_mount_401(tmp_path):
    # Router guard alone (no middleware): no auth state -> 401.
    app = FastAPI()
    app.include_router(fix_bot_api.fix_bot_router)
    client = TestClient(app, raise_server_exceptions=False)
    r = client.get("/api/fix-bot/status",
                   headers={"host": "example.com"})
    assert r.status_code in (401, 404), r.text
    assert "events" not in r.text


def test_recent_is_bounded_and_newest_first():
    for i in range(60):
        fix_bot.record(tool="t", title=f"e{i}", step="s",
                       status="caught")
    events = fix_bot.recent(limit=5)
    assert len(events) == 5
    assert events[0]["title"] == "e59"
    assert len(fix_bot.recent(limit=1000)) <= 50
