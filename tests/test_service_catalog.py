"""CV-5: one service catalog. Each service has a display name, a hint
and a test ping. An unknown service falls back to "custom" with a
generic hint. Adding a service is a catalog entry — no tool code."""

import json
import sys
from pathlib import Path
from urllib.parse import urlparse

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ora_dot import credential_check, github, service_catalog
from ora_dot.config import Settings
from test_local_voice import _authed_client

SECRET = "sk-CATALOGCANARY0123456789abcdefXYZ"


class _Fake:
    def __init__(self, status=200):
        self.status, self.calls = status, []

    def request(self, method, url, headers, payload=None):
        self.calls.append((method, url, dict(headers or {})))
        return self.status, {}


@pytest.fixture
def fake():
    f = _Fake()
    github.set_fake_transport(f)
    yield f
    github.clear_fake_transport()


def _s(tmp_path):
    return Settings(data_dir=tmp_path, workdir=tmp_path)


IDS = ["github", "gmail", "calendar", "openai", "custom"]


def test_catalog_has_the_five_services_with_name_and_hint():
    for sid in IDS:
        svc = service_catalog.CATALOG[sid]
        assert svc.id == sid
        assert svc.name.strip() and svc.hint.strip()


def test_every_real_service_has_a_ping_and_custom_has_none():
    for sid in IDS:
        svc = service_catalog.CATALOG[sid]
        assert (svc.ping is None) == (sid == "custom")


@pytest.mark.parametrize("raw", ["", "  ", "nope", "../x", "a" * 80,
                                 "<script>", None, 5, ["github"]])
def test_unknown_or_odd_input_falls_back_to_custom(raw):
    svc = service_catalog.lookup(raw)
    assert svc.id == "custom"
    assert svc.hint.strip()


def test_lookup_is_case_and_space_insensitive_and_knows_sites():
    assert service_catalog.lookup(" GitHub ").id == "github"
    assert service_catalog.lookup("github.com").id == "github"
    assert service_catalog.lookup("openai.com").id == "openai"
    assert service_catalog.lookup("calendar.google.com").id == "calendar"


@pytest.mark.parametrize("sid,site,host", [
    ("github", "github.com", "api.github.com"),
    ("openai", "openai.com", "api.openai.com"),
    ("gmail", "gmail.com", "gmail.googleapis.com"),
    ("calendar", "calendar.google.com", "www.googleapis.com"),
])
@pytest.mark.parametrize("code,want", [(200, "works"), (401, "expired"),
                                       (403, "insufficient"),
                                       (503, "network")])
def test_each_ping_maps_status_and_only_calls_its_own_host(
        tmp_path, fake, sid, site, host, code, want):
    fake.status = code
    r = credential_check.check(site, SECRET, _s(tmp_path))
    assert r["status"] == want
    assert SECRET not in json.dumps(r)
    method, url, headers = fake.calls[0]
    assert method == "GET"
    u = urlparse(url)
    assert u.scheme == "https" and u.hostname == host
    assert headers["Authorization"] == f"Bearer {SECRET}"


def test_a_token_is_never_sent_to_another_services_host(tmp_path, fake):
    credential_check.check("openai.com", SECRET, _s(tmp_path))
    credential_check.check("example.com", SECRET, _s(tmp_path))
    hosts = {urlparse(c[1]).hostname for c in fake.calls}
    assert hosts == {"api.openai.com"}


def test_custom_is_saved_untested_without_a_call(tmp_path, fake):
    r = credential_check.check("my-internal-tool.example", SECRET, _s(tmp_path))
    assert r["status"] == "untested" and fake.calls == []


def test_adding_a_service_is_one_catalog_entry_no_tool_code(tmp_path, fake):
    def ping(token):
        return credential_check.ping_get(
            "https://api.example-service.test/v1/me", token)

    entry = service_catalog.Service(
        id="exsvc", name="Example service", hint="Make an API key.",
        site="exsvc.com", kind="api_key", ping=ping)
    service_catalog.register(entry)
    try:
        assert service_catalog.lookup("exsvc").name == "Example service"
        r = credential_check.check("exsvc.com", SECRET, _s(tmp_path))
        assert r["status"] == "works"
        assert urlparse(fake.calls[0][1]).hostname == "api.example-service.test"
    finally:
        service_catalog.unregister("exsvc")
    assert service_catalog.lookup("exsvc").id == "custom"


def test_register_refuses_a_bad_entry():
    with pytest.raises(ValueError):
        service_catalog.register(service_catalog.Service(
            id="Bad Id!", name="x", hint="y", site="x.com", kind="token",
            ping=None))
    with pytest.raises(ValueError):
        service_catalog.register(service_catalog.Service(
            id="github", name="dup", hint="y", site="x.com", kind="token",
            ping=None))


# --- API ---------------------------------------------------------------

def test_services_endpoint_lists_the_catalog_without_internals(tmp_path):
    c, h = _authed_client(tmp_path)
    r = c.get("/api/vault/services", headers=h)
    assert r.status_code == 200
    rows = r.json()["services"]
    assert [x["id"] for x in rows][:5] == IDS or {x["id"] for x in rows} >= set(IDS)
    for x in rows:
        assert set(x) == {"id", "name", "hint", "kind", "testable"}
    assert next(x for x in rows if x["id"] == "custom")["testable"] is False
    assert next(x for x in rows if x["id"] == "github")["testable"] is True


def test_services_endpoint_needs_auth(tmp_path):
    c, _ = _authed_client(tmp_path)
    r = c.get("/api/vault/services", headers={"host": "127.0.0.1:8898"})
    assert r.status_code in (401, 403)


def test_card_save_for_openai_is_tested_and_flagged(tmp_path, fake):
    fake.status = 401
    c, h = _authed_client(tmp_path)
    r = c.post("/api/vault/card-credential", headers=h, json={
        "platform": "openai", "account_id": "work", "credential": SECRET,
        "kind": "api_key"}).json()
    assert r["ok"] is True and r["test"]["status"] == "expired"
    assert r["account"]["site"] == "openai.com"


def test_calendar_saves_under_its_real_site(tmp_path, fake):
    c, h = _authed_client(tmp_path)
    r = c.post("/api/vault/card-credential", headers=h, json={
        "platform": "calendar", "account_id": "me", "credential": SECRET,
        "kind": "token"}).json()
    assert r["account"]["site"] == "calendar.google.com"
    assert r["test"]["status"] == "works"
