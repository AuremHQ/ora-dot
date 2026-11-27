"""Tests for the desktop shell (v2 lane D): global hotkey + tray +
command palette + Ask Dot shell extension + always-on-top pin.

What is checked here, on the VM (Linux — there is no Windows here):
  - Hotkey parsing/validation + Win32 key codes (pure logic).
  - Desktop state file round-trips (settings, pin, heartbeat).
  - Ask Dot URL building/parsing + the handler's dry-run path.
  - The /api/desktop endpoints (TestClient, throwaway data dir).
  - The companion module imports on Linux and refuses to run
    there; --check validates hotkeys + token file without Win32.
  - The installer stages desktop/ + registers dot:// + Ask Dot,
    the launcher starts the companion, update-local stops pythonw.
  - The frontend wires the palette, shortcuts, deep links, pin.

What is NOT checked here (needs a Windows PC — see REPORT.md for
the PC test plan): RegisterHotKey actually firing, the tray icon
showing, the pin moving a real browser window, the NSIS-registered
menus appearing in Explorer, the .exe installing.
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "desktop"))

from ora_dot import desktop  # noqa: E402


# --- hotkey parsing -------------------------------------------------------

def test_default_hotkeys_are_valid():
    # G36 (Part E Week 4): Alt+Space summons Dot; Ctrl+Alt+V is PTT.
    assert desktop.validate_hotkey(desktop.DEFAULT_HOTKEY) == (
        True, "alt+space")
    assert desktop.validate_hotkey(desktop.DEFAULT_PTT_HOTKEY) == (
        True, "ctrl+alt+v")
    assert desktop.DEFAULT_HOTKEY != desktop.DEFAULT_PTT_HOTKEY
    # The old Ctrl+Alt+D default is still a valid custom choice.
    assert desktop.validate_hotkey("ctrl+alt+d") == (True, "ctrl+alt+d")


def test_hotkey_canonical_form():
    assert desktop.format_hotkey(
        desktop.parse_hotkey("Alt+Ctrl+D")) == "ctrl+alt+d"
    assert desktop.format_hotkey(
        desktop.parse_hotkey("SPACE+ALT")) == "alt+space"
    assert desktop.format_hotkey(
        desktop.parse_hotkey("win+shift+f12")) == "shift+win+f12"
    assert desktop.format_hotkey(
        desktop.parse_hotkey("ctrl+1")) == "ctrl+1"


@pytest.mark.parametrize("bad,why", [
    ("", "empty"),
    ("d", "no modifier"),
    ("space", "no modifier — a bare Space would steal typing"),
    ("ctrl+alt", "no key"),
    ("ctrl+ctrl+d", "repeats"),
    ("ctrl+banana", "unknown"),
    ("ctrl+enter", "steals typing"),
    ("ctrl++d", "empty part"),
])
def test_bad_hotkeys_rejected_with_reason(bad, why):
    ok, reason = desktop.validate_hotkey(bad)
    assert ok is False, f"{bad!r} ({why}) should be rejected"
    assert reason, "a rejection must say why in plain language"


def test_win32_key_codes():
    mods, vk = desktop.win32_hotkey(desktop.parse_hotkey("ctrl+alt+d"))
    assert mods == 0x0001 | 0x0002  # MOD_ALT | MOD_CONTROL
    assert vk == 0x44  # 'D'
    # G36: Alt+Space is MOD_ALT + VK_SPACE (0x20).
    mods, vk = desktop.win32_hotkey(desktop.parse_hotkey("alt+space"))
    assert mods == 0x0001
    assert vk == 0x20
    _, vk_f1 = desktop.win32_hotkey(desktop.parse_hotkey("ctrl+f1"))
    assert vk_f1 == 0x70
    mods_w, _ = desktop.win32_hotkey(desktop.parse_hotkey("win+shift+x"))
    assert mods_w == 0x0008 | 0x0004  # MOD_WIN | MOD_SHIFT


# --- state file -----------------------------------------------------------

def test_state_defaults_on_missing_dir(tmp_path):
    state = desktop.load_state(tmp_path)
    assert state["hotkey"] == "alt+space"
    assert state["ptt_hotkey"] == "ctrl+alt+v"
    assert state["pinned"] is False
    assert desktop.companion_alive(state) is False


def test_corrupt_state_file_falls_back_to_defaults(tmp_path):
    (tmp_path / "desktop-state.json").write_text("{not json",
                                                 encoding="utf-8")
    assert desktop.load_state(tmp_path)["hotkey"] == "alt+space"


def test_stored_custom_hotkey_is_never_force_migrated(tmp_path):
    # An install that already saved Ctrl+Alt+D keeps it when the
    # default changes to Alt+Space — the user rebinds, Dot does not.
    desktop.update_settings(tmp_path, hotkey="ctrl+alt+d")
    assert desktop.load_state(tmp_path)["hotkey"] == "ctrl+alt+d"


def test_update_settings_persists_and_canonicalizes(tmp_path):
    state, changed = desktop.update_settings(
        tmp_path, hotkey="Alt+Ctrl+J", ptt_hotkey="ctrl+alt+k")
    assert changed == ["hotkey", "ptt_hotkey"]
    assert state["hotkey"] == "ctrl+alt+j"
    assert desktop.load_state(tmp_path)["hotkey"] == "ctrl+alt+j"
    # A partial update touches only the field given.
    _, changed = desktop.update_settings(tmp_path, hotkey="ctrl+alt+j")
    assert changed == []


def test_update_settings_rejects_bad_hotkey_and_keeps_old(tmp_path):
    desktop.update_settings(tmp_path, hotkey="ctrl+alt+d")
    with pytest.raises(ValueError, match="hotkey"):
        desktop.update_settings(tmp_path, hotkey="d")
    assert desktop.load_state(tmp_path)["hotkey"] == "ctrl+alt+d"


def test_pin_round_trip(tmp_path):
    assert desktop.set_pinned(tmp_path, True)["pinned"] is True
    assert desktop.load_state(tmp_path)["pinned"] is True
    assert desktop.set_pinned(tmp_path, False)["pinned"] is False


def test_heartbeat_marks_companion_alive_then_stale(tmp_path):
    state = desktop.record_heartbeat(tmp_path, hotkey="ctrl+alt+d",
                                     ptt_hotkey="ctrl+alt+v")
    assert desktop.companion_alive(state) is True
    assert state["companion_hotkey"] == "ctrl+alt+d"
    old = dict(state, companion_seen_at=state["companion_seen_at"] - 60)
    assert desktop.companion_alive(old) is False


def test_public_status_has_no_secrets_or_paths(tmp_path):
    status = desktop.public_status(desktop.load_state(tmp_path))
    assert status["ok"] is True
    assert "token" not in json.dumps(status).lower()
    assert str(tmp_path) not in json.dumps(status)


# --- Ask Dot links ----------------------------------------------------------

def test_ask_url_round_trip():
    url = desktop.build_ask_url("http://127.0.0.1:8898", "hello Dot")
    assert url == "http://127.0.0.1:8898/?ask=hello%20Dot"
    assert desktop.parse_dot_url(
        "dot://ask?text=hello%20Dot") == "hello Dot"


def test_parse_dot_url_rejects_non_ask_links():
    assert desktop.parse_dot_url("https://example.com/?text=hi") is None
    assert desktop.parse_dot_url("dot://open?text=hi") is None
    assert desktop.parse_dot_url("dot://ask") is None
    assert desktop.parse_dot_url("not a url") is None


def test_ask_url_caps_long_text():
    long_text = "x" * 5000
    url = desktop.build_ask_url("http://127.0.0.1:8898", long_text)
    assert len(url) < 2000
    assert desktop.MAX_ASK_CHARS == 1500


def test_ask_text_for_path():
    assert desktop.ask_text_for_path(r"C:\Users\Teji\notes.txt") == (
        r"Ask Dot about this file: C:\Users\Teji\notes.txt")


# --- /api/desktop endpoints -------------------------------------------------

def _client(tmp_path):
    from fastapi.testclient import TestClient
    from ora_dot import skills
    from ora_dot.config import Settings
    from ora_dot.database import Database
    from ora_dot.main import create_app

    app = create_app()
    app.state.db = Database(tmp_path / "test.sqlite3")
    app.state.settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    app.state.skills = skills.load_skills()

    class PlainAdapter:
        def chat(self, messages, tools=None, model=None):
            return {"role": "assistant", "content": "ok"}

    app.state.adapter = PlainAdapter()
    return TestClient(app)


def test_status_defaults(tmp_path):
    r = _client(tmp_path).get("/api/desktop/status")
    assert r.status_code == 200
    body = r.json()
    assert body["hotkey"] == "alt+space"
    assert body["ptt_hotkey"] == "ctrl+alt+v"
    assert body["pinned"] is False
    assert body["companion_alive"] is False


def test_settings_put_valid_and_invalid(tmp_path):
    client = _client(tmp_path)
    r = client.put("/api/desktop/settings",
                   json={"hotkey": "Alt+Ctrl+J"})
    assert r.status_code == 200
    assert r.json()["hotkey"] == "ctrl+alt+j"
    assert r.json()["changed"] == ["hotkey"]
    r = client.put("/api/desktop/settings", json={"hotkey": "j"})
    assert r.status_code == 400
    assert "modifier" in r.json()["error"]
    # The bad value did not overwrite the good one.
    assert client.get("/api/desktop/status").json()["hotkey"] == "ctrl+alt+j"


def test_pin_post_round_trip_and_audit(tmp_path):
    from ora_dot import audit
    from ora_dot.database import Database

    client = _client(tmp_path)
    r = client.post("/api/desktop/pin", json={"pinned": True})
    assert r.status_code == 200
    assert r.json()["pinned"] is True
    assert client.get("/api/desktop/pin").json()["pinned"] is True
    db = Database(tmp_path / "test.sqlite3")
    assert any(e["kind"] == "desktop" and e["action"] == "pin_set"
               for e in audit.list_events(db, limit=20))


def test_heartbeat_marks_companion_alive(tmp_path):
    client = _client(tmp_path)
    r = client.post("/api/desktop/heartbeat",
                    json={"hotkey": "ctrl+alt+d",
                          "ptt_hotkey": "ctrl+alt+v"})
    assert r.status_code == 200
    body = r.json()
    assert body["companion_alive"] is True
    assert body["companion_hotkey"] == "ctrl+alt+d"


def test_settings_put_needs_a_token(tmp_path):
    # No token on a loopback host: the P0 middleware refuses before
    # the route runs (401 for a missing token on a read, 403 for a
    # state-changing request with no Origin) — either way a stranger
    # cannot rebind the hotkeys, and the stored value is untouched.
    client = _client(tmp_path)
    r = client.put("/api/desktop/settings", json={"hotkey": "ctrl+alt+j"},
                   headers={"host": "127.0.0.1:8898"})
    assert r.status_code in (401, 403)
    assert client.get("/api/desktop/status").json()["hotkey"] == "alt+space"


# --- companion + ask_dot on Linux (no Win32) --------------------------------

def test_companion_imports_and_refuses_linux(capsys):
    import dot_companion

    assert dot_companion.main(["--version"]) == 0
    assert "ora-dot-companion" in capsys.readouterr().out
    assert dot_companion.main([]) == 2  # Windows only
    assert "Windows only" in capsys.readouterr().out


def test_companion_check_needs_token_and_valid_hotkeys(tmp_path):
    import dot_companion

    ok, problems = dot_companion.check_config(tmp_path)
    assert ok is False
    assert any("desktop-token" in p for p in problems)
    (tmp_path / "desktop-token").write_text("odd_test-token",
                                            encoding="utf-8")
    ok, problems = dot_companion.check_config(tmp_path)
    assert ok is True, problems
    desktop.update_settings(tmp_path, hotkey="ctrl+alt+d",
                            ptt_hotkey="ctrl+alt+d")
    ok, problems = dot_companion.check_config(tmp_path)
    assert ok is False
    assert any("collide" in p for p in problems)


def test_ask_dot_question_from_arg():
    import ask_dot

    assert ask_dot.question_from_arg(
        "dot://ask?text=hello%20Dot") == "hello Dot"
    assert ask_dot.question_from_arg("dot://open?text=hi") is None
    assert ask_dot.question_from_arg("") is None
    assert ask_dot.question_from_arg(r"C:\x\notes.txt") == (
        r"Ask Dot about this file: C:\x\notes.txt")


def test_ask_dot_dry_run_prints_url(capsys):
    import ask_dot

    assert ask_dot.main(
        ["--dry-run", "dot://ask?text=hello"]) == 0
    assert capsys.readouterr().out.strip() == (
        "http://127.0.0.1:8898/?ask=hello")
    assert ask_dot.main(["--dry-run"]) == 2


def test_ask_dot_server_down_on_linux_exits_1(capsys):
    import ask_dot

    # Dead port + not Windows: no launcher to start, honest exit 1.
    assert ask_dot.main(
        ["--base-url=http://127.0.0.1:59999",
         "dot://ask?text=hi"]) == 1
    assert "Could not start" in capsys.readouterr().out


def test_server_is_up_false_on_closed_port():
    import ask_dot

    assert ask_dot.server_is_up("http://127.0.0.1:59999") is False


# --- installer / launcher ---------------------------------------------------

def _load_package_module():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "ora_dot_installer_package", ROOT / "installer" / "package.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_package_stages_desktop_files(tmp_path):
    pkg = _load_package_module()
    fake_repo = tmp_path / "repo"
    (fake_repo / "backend" / "ora_dot").mkdir(parents=True)
    (fake_repo / "backend" / "ora_dot" / "__init__.py").write_text(
        '__version__ = "0.1.0"\n', encoding="utf-8")
    (fake_repo / "frontend" / "dist").mkdir(parents=True)
    (fake_repo / "frontend" / "dist" / "index.html").write_text(
        "<html></html>", encoding="utf-8")
    (fake_repo / "requirements.txt").write_text("", encoding="utf-8")
    (fake_repo / "README.md").write_text("fake", encoding="utf-8")
    (fake_repo / "installer").mkdir(parents=True)
    shutil.copyfile(ROOT / "installer" / "launch-ora-dot.bat",
                    fake_repo / "installer" / "launch-ora-dot.bat")
    (fake_repo / "desktop").mkdir(parents=True)
    for name in ("dot_companion.py", "ask_dot.py"):
        shutil.copyfile(ROOT / "desktop" / name,
                        fake_repo / "desktop" / name)
    pkg.REPO_ROOT = fake_repo
    manifest = pkg.package(tmp_path / "staging")
    staged = {f["path"] for f in manifest["files"]}
    assert "desktop/dot_companion.py" in staged
    assert "desktop/ask_dot.py" in staged


def test_nsi_registers_dot_protocol_and_ask_dot():
    text = (ROOT / "installer" / "ora-dot.nsi").read_text(encoding="utf-8")
    assert 'Software\\Classes\\dot' in text
    assert '"URL Protocol"' in text
    assert 'Software\\Classes\\*\\shell\\AskDot' in text
    assert 'Software\\Classes\\Directory\\shell\\AskDot' in text
    assert "ask_dot.py" in text
    assert "pythonw.exe" in text
    # Uninstall removes all three registrations + the desktop dir.
    assert text.count("DeleteRegKey HKCU") >= 4
    assert 'RMDir /r "$INSTDIR\\desktop"' in text


def test_launcher_starts_companion_and_stays_crlf():
    data = (ROOT / "installer" / "launch-ora-dot.bat").read_bytes()
    assert not data.startswith(b"\xef\xbb\xbf")  # no UTF-8 BOM
    assert data.count(b"\r\n") > 0
    assert b"\n" not in data.replace(b"\r\n", b"")
    text = data.decode("utf-8")
    assert "desktop\\dot_companion.py" in text
    assert "pythonw.exe" in text
    # Still after :server_up, before the browser opens.
    assert text.index(":server_up") < text.index("dot_companion.py")
    assert text.index("dot_companion.py") < text.index(
        'start "" "http://127.0.0.1:8898"')
    for line in text.splitlines():
        if line.lstrip().startswith("echo "):
            assert line.count("(") == line.count(")"), line


def test_update_local_stops_companion_and_backs_up_state():
    text = (ROOT / "installer" / "update-local.ps1").read_text(
        encoding="utf-8-sig")
    assert "pythonw" in text
    assert "desktop-state.json" in text


# --- frontend wiring (static, like test_frontend_ui.py) ---------------------

def test_frontend_palette_shortcuts_deep_links_pin():
    app = (ROOT / "frontend" / "src" / "App.tsx").read_text(
        encoding="utf-8")
    assert "CommandPalette" in app
    assert "setPaletteOpen" in app
    assert "Ctrl+K" in app or "ctrl+alt" in app.lower()
    assert "Alt+N" in app and "Alt+V" in app
    assert '"?ask="' in app or "params.get(\"ask\")" in app
    assert "params.get(\"voice\")" in app
    assert "params.get(\"new\")" in app
    assert "autoListen" in app
    assert "togglePin" in app
    assert "api.desktop" in app
    assert "footerNote" in app
    assert "summons Dot from anywhere" in app
    palette = (ROOT / "frontend" / "src" / "components"
               / "CommandPalette.tsx").read_text(encoding="utf-8")
    assert "role=\"dialog\"" in palette
    assert "footerNote" in palette
    assert "ArrowDown" in palette and "ArrowUp" in palette
    voice = (ROOT / "frontend" / "src" / "components"
             / "VoicePane.tsx").read_text(encoding="utf-8")
    assert "autoListen" in voice
    assert "onAutoListenDone" in voice
    client = (ROOT / "frontend" / "src" / "api" / "client.ts").read_text(
        encoding="utf-8")
    assert "DesktopStatus" in client
    assert "/api/desktop/status" in client
    assert "/api/desktop/pin" in client
    assert "/api/desktop/settings" in client
    styles = (ROOT / "frontend" / "src" / "styles.css").read_text(
        encoding="utf-8")
    assert ".palette-backdrop" in styles
    assert ".palette-item" in styles
