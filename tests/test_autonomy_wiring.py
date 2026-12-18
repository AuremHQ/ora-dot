"""Autonomy wiring follow-up: A0 settings + A1 ledger + A3 config
ek jagah, A1 tool call-site, A4 caller, §6 daily digest."""
import json
from pathlib import Path

import pytest
from ora_dot import autonomy
from ora_dot import autonomy_wiring as wiring
from ora_dot.database import Database


@pytest.fixture()
def db(tmp_path):
    return Database(tmp_path / "t.sqlite3")


def test_lane_config_from_a0_settings(db):
    autonomy.update_settings(db, {"mode": "SEMI", "caps": {"daily_merge_cap": 2}})
    cfg = wiring.lane_config(db)
    assert cfg.mode == "SEMI" and cfg.daily_cap == 2
    assert cfg.enabled is True  # lanes ON, kill off
    assert cfg.code_cap_lines == 400 and cfg.safe_cap_lines == 2000


def test_shared_ledger_one_file(db, tmp_path):
    save_lane, merge_ledger = wiring.shared_lanes(db, tmp_path)
    assert save_lane._ledger_path == merge_ledger.path
    merge_ledger.append({"op": "auto-merge", "time": 0,
                         "evidence_tier": "TIER-2",
                         "evidence_label": "EVIDENCE: LOCAL-ONLY (minutes-exhausted)"})
    assert save_lane.ledger_entries()[0]["op"] == "auto-merge"


def test_tool_artifact_autosave_gated_by_flags(db, tmp_path):
    # Kill switch ON: kuch save nahi, saaf skipped report.
    autonomy.update_settings(db, {"kill_switch": True})
    r = wiring.save_tool_artifact(db, tmp_path, "task1", "report.md",
                                  "hello", kind="report")
    assert r["saved"] is False and "flag" in r["reason"]
    assert not list(tmp_path.rglob("report.md"))


def test_personal_and_chat_never_autosave(db, tmp_path):
    for kind in ("memory", "note", "contact", "chat_reply"):
        r = wiring.save_tool_artifact(db, tmp_path, "t", "x.md", "y", kind=kind)
        assert r["saved"] is False and r["gated"] is True


def test_deploy_caller_flag_off_and_token_broker(db, tmp_path):
    autonomy.update_settings(db, {"kill_switch": True})
    calls = []
    r = wiring.run_deploy(db, tmp_path, name="dot", rollback_tag="v1",
                          deploy=lambda: calls.append("deploy"),
                          revert=lambda: calls.append("revert"),
                          token_provider=lambda: "tok-secret",
                          transport=lambda m, p, h: (_ for _ in ()).throw(
                              AssertionError("no canary when the flag is OFF")))
    assert r.status == "blocked-flag-off" and calls == []
    assert "tok-secret" not in json.dumps(r.digest)


def test_daily_digest_base(db, tmp_path):
    _save_lane, merge_ledger = wiring.shared_lanes(db, tmp_path)
    merge_ledger.append({"op": "auto-merge", "time": 9999999999,
                         "evidence_tier": "TIER-2",
                         "evidence_label": "EVIDENCE: LOCAL-ONLY (minutes-exhausted)"})
    merge_ledger.append({"op": "auto-revert", "time": 9999999999})
    d = wiring.daily_digest(db, tmp_path)
    assert d["mode"] == "AUTO" and d["lanes_enabled"] is True
    assert d["breaker"]["reverts_24h"] >= 0
    assert any("LOCAL-ONLY" in line for line in d["lines"])
    assert "undo_window" in d


def test_frontend_single_autonomy_namespace():
    root = Path(__file__).resolve().parents[1] / "frontend" / "src"
    client = (root / "api" / "client.ts").read_text(encoding="utf-8")
    settings = (root / "components" / "SettingsPane.tsx").read_text(encoding="utf-8")
    assert "autonomyPack" not in client and "autonomyPack" not in settings
    assert "api.autonomy.pack" in settings


def test_run_deploy_vault_token_join_live(db, tmp_path):
    """Vault join: pass no token_provider, only data_dir — the canary
    gets the desktop token in its header, never in ledger/digest/result.
    Transport is fake, but the token is the real access.py one (tmp data_dir)."""
    from ora_dot import access
    from ora_dot.autonomy_deploy import HttpResponse

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    seen = []

    def transport(method, path, headers):
        seen.append((path, dict(headers)))
        body = "ora-dot" if path == "/" else "{}"
        return HttpResponse(200, body)

    r = wiring.run_deploy(db, tmp_path, name="dot", rollback_tag="v1",
                          deploy=lambda: None, revert=lambda: None,
                          data_dir=data_dir, transport=transport)
    assert r.status == "deployed", r.digest
    token = access.get_or_create_desktop_token(data_dir)
    assert token
    assert seen, "canary never ran"
    for _path, headers in seen:
        assert headers.get("Authorization") == f"Bearer {token}"
    ledger_text = (tmp_path / wiring.LEDGER_NAME).read_text(encoding="utf-8")
    assert token not in ledger_text
    assert token not in json.dumps(r.digest)
    assert token not in json.dumps(wiring.daily_digest(db, tmp_path))


def test_desktop_token_provider_fresh_after_rotation(tmp_path):
    """The provider reads a fresh token on every call — after rotation
    the old token must not reach the canary."""
    from ora_dot import access

    provider = wiring.desktop_token_provider(tmp_path)
    first = provider()
    assert first and provider() == first
    assert access.rotate_desktop_token(tmp_path) is True
    second = provider()
    assert second and second != first


def test_loopback_transport_http_error_is_response_not_crash():
    """401 = response (ALIVE signal), not an exception; refused = OSError
    (DEAD signal) — the canary two-signal contract."""
    import http.server
    import threading

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(401)
            self.end_headers()
            self.wfile.write(b"no")

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        t = wiring.loopback_transport(port=srv.server_address[1], timeout=5)
        resp = t("GET", "/api/health", {})
        assert resp.status == 401
    finally:
        srv.shutdown()
    dead = wiring.loopback_transport(port=srv.server_address[1], timeout=2)
    with pytest.raises(OSError):
        dead("GET", "/api/health", {})
