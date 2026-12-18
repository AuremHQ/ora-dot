"""FixBot card sirf usi user ki screen par jahan gap mila.

Leak pehle: events par user tag hi nahi tha, status owner-only tha —
ek user ka gap card har owner screen par dikhta tha, member ko apna
bhi nahi. Ab: event scope = actor (user:<id> / owner), status sirf
requesting user ke events deta hai.
"""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import access, fix_bot, fix_bot_api
from ora_dot.access import DeviceAuthMiddleware


class FakeAuthV2:
    def verify_session(self, token):
        users = {
            "member-a": {"id": 7, "role": "member", "name": "A"},
            "member-b": {"id": 8, "role": "member", "name": "B"},
            "owner-session": {"id": 1, "role": "owner", "name": "Owner"},
        }
        return users.get(token)


@pytest.fixture(autouse=True)
def _clean():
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


def _get(client, token):
    client.cookies.clear()
    if token:
        client.cookies.set("od_user_session", token)
    client.cookies.set("od_csrf", "csrf-1")
    return client.get("/api/fix-bot/status", headers={
        "host": "localhost", "origin": "http://localhost:8898",
        "x-csrf-token": "csrf-1"})


def _titles(r):
    assert r.status_code == 200, r.text
    return [e["title"] for e in r.json()["events"]]


def test_member_sees_only_own_card(tmp_path):
    fix_bot.record(tool="t", title="A ka gap", step="s",
                   status="fixing", scope="user:7")
    fix_bot.record(tool="t", title="B ka gap", step="s",
                   status="fixing", scope="user:8")
    fix_bot.record(tool="t", title="Owner ka gap", step="s",
                   status="fixing", scope="owner")
    client = make_client(tmp_path)
    assert _titles(_get(client, "member-a")) == ["A ka gap"]
    assert _titles(_get(client, "member-b")) == ["B ka gap"]
    assert _titles(_get(client, "owner-session")) == ["Owner ka gap"]


def test_desktop_sees_owner_scope_only(tmp_path):
    fix_bot.record(tool="t", title="member gap", step="s",
                   status="fixing", scope="user:7")
    fix_bot.record(tool="t", title="owner gap", step="s",
                   status="fixing", scope="owner")
    client = make_client(tmp_path)
    assert _titles(client.get("/api/fix-bot/status")) == ["owner gap"]


def test_observe_tags_actor_scope():
    fix_bot.observe_tool_result(
        "shell", {"ok": False, "error": "boom"}, scope="user:7")
    assert [e["title"] for e in fix_bot.recent(scope="user:7")]
    assert fix_bot.recent(scope="user:8") == []
    assert fix_bot.recent(scope="owner") == []


def test_member_allowlist_only_status_get():
    assert access._member_allowed("/api/fix-bot/status", "GET")
    assert not access._member_allowed("/api/fix-bot/status", "POST")
    assert not access._member_allowed("/api/fix-bot/other", "GET")
