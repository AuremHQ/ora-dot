"""Tests for Phase 5: owner setup + device pairing.

No Ollama needed, no browser worker — the pairing flow is pure
database + HTTP. The "phone" is simulated with TestClient requests
carrying a non-loopback Host header, exactly the way a tunnel
presents the phone's requests.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import audit, pairing
from ora_dot.config import Settings
from ora_dot.database import Database

# The Host header a phone over the tunnel arrives with, and the Origin
# its browser sends on POSTs. Pairing requires the public URL to be
# configured — the QR is built from it — so the test client sets it,
# exactly the way a real install does.
PHONE_HOST = {"host": "phone.tunnel.example"}
PHONE_ORIGIN = {"origin": "https://phone.tunnel.example"}


def _setup(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    return db, settings


def _client(tmp_path):
    from fastapi.testclient import TestClient
    from ora_dot import skills
    from ora_dot.main import create_app

    app = create_app()
    app.state.db = Database(tmp_path / "test.sqlite3")
    app.state.settings = Settings(
        data_dir=tmp_path, workdir=tmp_path,
        public_url="https://phone.tunnel.example")
    app.state.skills = skills.load_skills()

    class PlainAdapter:
        model = "qwen3:8b"

        def chat(self, messages, tools=None, model=None):
            return {"role": "assistant", "content": "ok"}

    app.state.adapter = PlainAdapter()
    return TestClient(app)


def _setup_owner(client):
    r = client.post("/api/setup/owner", json={"name": "Teji"})
    assert r.status_code == 200
    assert r.json()["ok"] is True
    return r.json()["owner"]


# --- owner ---------------------------------------------------------------

def test_owner_setup_once_and_validation(tmp_path):
    db, _ = _setup(tmp_path)
    assert pairing.get_owner(db) is None

    assert pairing.setup_owner(db, "", "qwen3:8b")["ok"] is False
    assert pairing.setup_owner(db, "  ", "qwen3:8b")["ok"] is False
    assert pairing.setup_owner(db, "Teji", "")["ok"] is False
    assert pairing.setup_owner(db, "x" * 101, "qwen3:8b")["ok"] is False

    r = pairing.setup_owner(db, "Teji", "qwen3:8b")
    assert r["ok"] is True
    owner = r["owner"]
    assert owner["name"] == "Teji"
    assert owner["default_model"] == "qwen3:8b"
    assert owner["pairing_enabled"] is False

    # A second setup is an error, not a silent overwrite.
    assert pairing.setup_owner(db, "Someone Else", "qwen3:8b")["ok"] is False
    assert pairing.get_owner(db)["name"] == "Teji"

    r2 = pairing.update_owner(db, name="Tejinder", default_model="qwen2.5:0.5b")
    assert r2["ok"] is True
    assert r2["owner"]["name"] == "Tejinder"
    assert r2["owner"]["default_model"] == "qwen2.5:0.5b"
    assert pairing.update_owner(db, name="")["ok"] is False


def test_owner_model_applied_at_startup(tmp_path, monkeypatch):
    import ora_dot.main as main_module
    from ora_dot.database import Database

    # The owner must live in the DB create_app() opens: <data_dir>/ora.sqlite3.
    db = Database(tmp_path / "ora.sqlite3")
    pairing.setup_owner(db, "Teji", "qwen2.5:0.5b")
    test_settings = Settings(data_dir=tmp_path, model="qwen3:8b")
    monkeypatch.setattr(main_module, "settings", test_settings)
    app = main_module.create_app()
    assert app.state.settings.model == "qwen2.5:0.5b"
    assert app.state.adapter.model == "qwen2.5:0.5b"


# --- pairing codes ---------------------------------------------------------

def test_pairing_code_requires_enabled_owner(tmp_path):
    db, _ = _setup(tmp_path)
    # No owner at all.
    assert pairing.create_pairing_code(db)["ok"] is False
    assert pairing.claim_pairing_code(db, "ABCDEFGH", "Phone")["ok"] is False

    pairing.setup_owner(db, "Teji", "qwen3:8b")
    # Pairing off by default.
    assert pairing.create_pairing_code(db)["ok"] is False
    assert pairing.claim_pairing_code(db, "ABCDEFGH", "Phone")["ok"] is False

    assert pairing.set_pairing_enabled(db, True)["ok"] is True
    r = pairing.create_pairing_code(db)
    assert r["ok"] is True
    code = r["code"]
    assert len(code) == 8
    assert all(c in pairing.CODE_ALPHABET for c in code)
    assert pairing.pairing_code_active(db) is True


def test_pairing_code_single_use_and_one_live(tmp_path):
    db, _ = _setup(tmp_path)
    pairing.setup_owner(db, "Teji", "qwen3:8b")
    pairing.set_pairing_enabled(db, True)

    first = pairing.create_pairing_code(db)["code"]
    second = pairing.create_pairing_code(db)["code"]
    assert first != second
    # The first code died when the second was created.
    assert pairing.claim_pairing_code(db, first, "Phone")["ok"] is False

    r = pairing.claim_pairing_code(db, second, "Teji's phone")
    assert r["ok"] is True
    assert r["device"]["name"] == "Teji's phone"
    assert r["token"].startswith("odt_")
    # The same code cannot be claimed twice.
    assert pairing.claim_pairing_code(db, second, "Another phone")["ok"] is False
    assert pairing.pairing_code_active(db) is False


def test_pairing_code_wrong_and_expired(tmp_path):
    db, _ = _setup(tmp_path)
    pairing.setup_owner(db, "Teji", "qwen3:8b")
    pairing.set_pairing_enabled(db, True)
    code = pairing.create_pairing_code(db)["code"]

    assert pairing.claim_pairing_code(db, "ZZZZZZZZ", "Phone")["ok"] is False
    assert pairing.claim_pairing_code(db, code.lower(), "Phone")["ok"] is True

    # An expired code fails. (Inserted directly — the module only ever
    # creates 10-minute codes.)
    db.execute(
        "INSERT INTO pairing_codes (code_hash, created_at, expires_at, used)"
        " VALUES (?, '2020-01-01T00:00:00+00:00', '2020-01-01T00:10:00+00:00', 0)",
        (pairing._hash("ABCDEFGH"),),
    )
    assert pairing.claim_pairing_code(db, "ABCDEFGH", "Phone")["ok"] is False

    # Blank device name fails.
    code2 = pairing.create_pairing_code(db)["code"]
    assert pairing.claim_pairing_code(db, code2, "   ")["ok"] is False


def test_device_token_verify_and_revoke(tmp_path):
    db, _ = _setup(tmp_path)
    pairing.setup_owner(db, "Teji", "qwen3:8b")
    pairing.set_pairing_enabled(db, True)
    code = pairing.create_pairing_code(db)["code"]
    claim = pairing.claim_pairing_code(db, code, "Teji's phone")
    token = claim["token"]
    device_id = claim["device"]["id"]

    # The plain token is nowhere in the database — only its hash.
    rows = db.query("SELECT token_hash FROM devices")
    assert token not in [r["token_hash"] for r in rows]
    assert token.encode() not in str(rows).encode()

    device = pairing.verify_device_token(db, token)
    assert device is not None and device["name"] == "Teji's phone"
    assert pairing.verify_device_token(db, "odt_nope") is None
    assert pairing.verify_device_token(db, "") is None
    assert pairing.verify_device_token(db, token[:-4] + "xxxx") is None

    # last_seen is bookkeeping, updated at most once a minute.
    pairing.touch_device(db, device_id)
    seen = pairing.list_devices(db)
    assert len(seen) == 1 and seen[0]["last_seen_at"] is not None

    assert pairing.revoke_device(db, device_id)["ok"] is True
    assert pairing.verify_device_token(db, token) is None
    assert pairing.revoke_device(db, device_id)["ok"] is False
    assert pairing.revoke_device(db, 9999)["ok"] is False
    assert pairing.list_devices(db)[0]["revoked"] is True


# --- HTTP: setup -----------------------------------------------------------

def test_api_setup_flow(tmp_path):
    client = _client(tmp_path)
    r = client.get("/api/setup/status")
    assert r.json() == {"setup_done": False, "owner": None}

    _setup_owner(client)
    r = client.get("/api/setup/status")
    assert r.json()["setup_done"] is True
    assert r.json()["owner"]["name"] == "Teji"

    # Second setup fails; update works.
    r = client.post("/api/setup/owner", json={"name": "Other"})
    assert r.json()["ok"] is False
    r = client.put("/api/setup/owner", json={"name": "Tejinder"})
    assert r.json()["ok"] is True
    assert r.json()["owner"]["name"] == "Tejinder"

    # The setup is audited.
    events = audit.list_events(client.app.state.db, limit=10)
    kinds = [(e["kind"], e["action"]) for e in events]
    assert ("setup", "owner") in kinds
    assert ("setup", "owner_update") in kinds


def test_api_setup_owner_is_local_only(tmp_path):
    client = _client(tmp_path)
    r = client.post("/api/setup/owner", json={"name": "Stranger"}, headers=PHONE_HOST)
    assert r.status_code in (401, 403)
    assert client.get("/api/setup/status").json()["setup_done"] is False


# --- HTTP: pairing over the tunnel -----------------------------------------

def _enable_and_code(client):
    _setup_owner(client)
    r = client.post("/api/pairing/enable", json={"enabled": True})
    assert r.json()["ok"] is True
    r = client.post("/api/pairing/code")
    assert r.json()["ok"] is True
    return r.json()


def test_api_unpaired_phone_gets_nothing(tmp_path):
    client = _client(tmp_path)
    _setup_owner(client)

    # The API answers 401 to a phone with no token.
    r = client.get("/api/audit", headers=PHONE_HOST)
    assert r.status_code == 401
    r = client.get("/api/health", headers=PHONE_HOST)
    assert r.status_code == 401
    r = client.post("/api/chat", json={"message": "hi"},
                    headers={**PHONE_HOST, **PHONE_ORIGIN})
    assert r.status_code == 401

    # And the app page itself is the pairing page, not the app.
    r = client.get("/", headers=PHONE_HOST)
    assert r.status_code == 200
    assert "Pair this device" in r.text
    assert "ORA dot" in r.text

    # The desktop (loopback) is untouched.
    assert client.get("/api/audit").status_code == 200


def test_api_pairing_claim_flow(tmp_path):
    client = _client(tmp_path)
    code_info = _enable_and_code(client)
    code = code_info["code"]
    assert code_info["pairing_url"].endswith(f"/pair?code={code}")
    assert code not in str(
        audit.list_events(client.app.state.db, limit=5))

    # The phone browser is on https://phone.tunnel.example — the
    # Secure session cookie only round-trips over that scheme.
    from fastapi.testclient import TestClient
    client = TestClient(client.app,
                        base_url="https://phone.tunnel.example")
    # The pairing page loads for the phone, code prefilled by the URL.
    r = client.get(f"/pair?code={code}", headers=PHONE_HOST)
    assert r.status_code == 200
    assert "Pair this device" in r.text

    # Wrong code fails; right code pairs. (A phone browser sends its
    # Origin on the POST; the claim endpoint is public, so the Origin
    # check applies to it.)
    r = client.post("/api/pairing/claim",
                    json={"code": "ZZZZZZZZ", "device_name": "Phone"},
                    headers={**PHONE_HOST, **PHONE_ORIGIN})
    assert r.json()["ok"] is False
    r = client.post("/api/pairing/claim",
                    json={"code": code, "device_name": "Teji's phone"},
                    headers={**PHONE_HOST, **PHONE_ORIGIN})
    assert r.json()["ok"] is True
    token = r.json()["token"]
    assert token.startswith("odt_")
    # Chunk 2: the claim set the 90-day session cookie (not the raw
    # device token), so the same client is paired now.
    assert r.cookies.get("od_session", "").startswith("ods_")
    assert "Max-Age=7776000" in r.headers.get("set-cookie", "")

    # With the cookie, the phone gets the app and the API.
    r = client.get("/api/audit", headers=PHONE_HOST)
    assert r.status_code == 200
    r = client.get("/", headers=PHONE_HOST)
    assert r.status_code == 200
    assert "Pair this device" not in r.text

    # The claim is audited — without the token in it.
    events = audit.list_events(client.app.state.db, limit=10)
    claims = [e for e in events if e["kind"] == "pairing" and e["action"] == "claim"]
    assert len(claims) == 1
    assert claims[0]["target"] == "Teji's phone"
    assert token not in claims[0]["detail"]


def test_api_phone_token_header_and_revoke(tmp_path):
    client = _client(tmp_path)
    code_info = _enable_and_code(client)
    r = client.post("/api/pairing/claim",
                    json={"code": code_info["code"], "device_name": "Phone"},
                    headers={**PHONE_HOST, **PHONE_ORIGIN})
    token = r.json()["token"]

    # A fresh client (no cookie) can use the token header instead.
    from fastapi.testclient import TestClient
    phone = TestClient(client.app)
    r = phone.get("/api/audit", headers={**PHONE_HOST, "x-ora-dot-token": token})
    assert r.status_code == 200
    r = phone.get("/api/audit",
                  headers={**PHONE_HOST, "authorization": f"Bearer {token}"})
    assert r.status_code == 200
    r = phone.get("/api/audit", headers={**PHONE_HOST, "x-ora-dot-token": "odt_nope"})
    assert r.status_code == 401

    # The desktop revokes the device; the token stops working at once.
    devices = client.get("/api/pairing/devices").json()["devices"]
    assert len(devices) == 1
    r = client.post(f"/api/pairing/devices/{devices[0]['id']}/revoke")
    assert r.json()["ok"] is True
    r = phone.get("/api/audit", headers={**PHONE_HOST, "x-ora-dot-token": token})
    assert r.status_code == 401


def test_api_pairing_admin_is_local_only(tmp_path):
    client = _client(tmp_path)
    _setup_owner(client)
    # A phone cannot turn pairing on, make codes, or list devices —
    # even a paired one would get 403; an unpaired one gets 401 first.
    for method, path, body in [
        ("post", "/api/pairing/enable", {"enabled": True}),
        ("post", "/api/pairing/code", None),
        ("get", "/api/pairing/devices", None),
    ]:
        call = getattr(client, method)
        r = call(path, json=body, headers=PHONE_HOST) if body is not None \
            else call(path, headers=PHONE_HOST)
        assert r.status_code in (401, 403)


def test_api_phone_actions_audited_as_device(tmp_path):
    client = _client(tmp_path)
    code_info = _enable_and_code(client)
    r = client.post("/api/pairing/claim",
                    json={"code": code_info["code"], "device_name": "Teji's phone"},
                    headers={**PHONE_HOST, **PHONE_ORIGIN})
    token = r.json()["token"]

    from fastapi.testclient import TestClient
    phone = TestClient(client.app)
    r = phone.post("/api/tools/run",
                   json={"tool": "list_dir", "args": {"path": "."}},
                   headers={**PHONE_HOST, "x-ora-dot-token": token})
    assert r.status_code == 200
    assert r.json()["ok"] is True

    events = audit.list_events(client.app.state.db, limit=5)
    tool_events = [e for e in events if e["kind"] == "tool"]
    assert tool_events and tool_events[0]["actor"] == "device:Teji's phone"
