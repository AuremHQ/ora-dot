"""Dot v2 lane H — backup & restore (9.8), desktop toasts (7.8),
quiet hours (7.11), resume paused model download (10.10).

No real Ollama, no Windows, no PC: the Ollama pull is faked with
an injectable stream, the Windows toast is checked at the "not on
Windows" boundary plus its exact XML payload, and the HTTP Range
download runs against a real local HTTP server that speaks Range.
"""

import asyncio
import hashlib
import io
import json
import sys
import threading
import zipfile
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import autopilot, backup, downloads, notifications, scheduler, vault  # noqa: E402
from ora_dot.config import Settings  # noqa: E402
from ora_dot.database import Database  # noqa: E402
from ora_dot.profile import get_preference  # noqa: E402

LOCAL = {"host": "127.0.0.1:8898"}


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

        def is_available(self):
            return True

        def chat(self, messages, tools=None, model=None):
            return {"role": "assistant", "content": "ok"}

    app.state.adapter = PlainAdapter()
    client = TestClient(app)
    client.get("/api/health", headers=LOCAL)
    token = (tmp_path / "desktop-token").read_text(encoding="utf-8").strip()
    return client, {**LOCAL, "x-ora-dot-token": token}


def _at(hour, minute=0):
    return datetime(2026, 11, 26, hour, minute)


# ---------------------------------------------------------------------------
# Quiet hours (7.11)
# ---------------------------------------------------------------------------

def test_quiet_hours_off_by_default(tmp_path):
    db, _ = _setup(tmp_path)
    qh = notifications.get_quiet_hours(db)
    assert qh == {"enabled": False, "start": "22:00", "end": "08:00"}
    assert notifications.quiet_hours_active(db, _at(23)) is False


def test_quiet_hours_overnight_wrap(tmp_path):
    db, _ = _setup(tmp_path)
    assert notifications.set_quiet_hours(
        db, enabled=True, start="22:00", end="07:00")["ok"] is True
    assert notifications.quiet_hours_active(db, _at(22)) is True
    assert notifications.quiet_hours_active(db, _at(23, 30)) is True
    assert notifications.quiet_hours_active(db, _at(0, 30)) is True
    assert notifications.quiet_hours_active(db, _at(6, 59)) is True
    assert notifications.quiet_hours_active(db, _at(7)) is False
    assert notifications.quiet_hours_active(db, _at(12)) is False
    assert notifications.quiet_hours_active(db, _at(21, 59)) is False


def test_quiet_hours_daytime_window(tmp_path):
    db, _ = _setup(tmp_path)
    notifications.set_quiet_hours(db, enabled=True, start="09:00",
                                  end="17:00")
    assert notifications.quiet_hours_active(db, _at(9)) is True
    assert notifications.quiet_hours_active(db, _at(12)) is True
    assert notifications.quiet_hours_active(db, _at(16, 59)) is True
    assert notifications.quiet_hours_active(db, _at(17)) is False
    assert notifications.quiet_hours_active(db, _at(8, 59)) is False


def test_quiet_hours_zero_length_window_is_never_quiet(tmp_path):
    db, _ = _setup(tmp_path)
    notifications.set_quiet_hours(db, enabled=True, start="22:00",
                                  end="22:00")
    assert notifications.quiet_hours_active(db, _at(22)) is False
    assert notifications.quiet_hours_active(db, _at(3)) is False


def test_quiet_hours_bad_time_rejected_not_stored(tmp_path):
    db, _ = _setup(tmp_path)
    r = notifications.set_quiet_hours(db, enabled=True, start="25:00")
    assert r["ok"] is False
    assert "25:00" in r["error"]
    assert get_preference(db, "quiet_hours_start") is None
    r = notifications.set_quiet_hours(db, enabled=True, end="7pm")
    assert r["ok"] is False


def test_quiet_hours_corrupt_stored_value_means_not_quiet(tmp_path):
    # A stored value the checker cannot read must never swallow a
    # notification — Dot notifies instead of staying quiet.
    db, _ = _setup(tmp_path)
    from ora_dot.profile import set_preference

    set_preference(db, "quiet_hours_enabled", "1")
    set_preference(db, "quiet_hours_start", "garbage")
    set_preference(db, "quiet_hours_end", "07:00")
    assert notifications.quiet_hours_active(db, _at(23)) is False


def test_quiet_hours_settings_api(tmp_path):
    client, auth = _client(tmp_path)
    r = client.get("/api/notifications/settings", headers=auth)
    assert r.status_code == 200
    assert r.json()["quiet_hours"]["enabled"] is False
    r = client.put("/api/notifications/settings",
                   json={"enabled": True, "start": "21:30", "end": "06:30"},
                   headers=auth)
    assert r.status_code == 200
    assert r.json()["quiet_hours"] == {
        "enabled": True, "start": "21:30", "end": "06:30"}
    r = client.put("/api/notifications/settings",
                   json={"start": "99:99"}, headers=auth)
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# Notifications / toasts (7.8)
# ---------------------------------------------------------------------------

def test_notify_writes_row_in_app_on_linux(tmp_path):
    db, _ = _setup(tmp_path)
    note = notifications.notify(db, "task", "Task finished",
                                "Status: ok.")
    assert note["kind"] == "task"
    assert note["title"] == "Task finished"
    assert note["read"] is False
    # This VM is Linux: no Windows toast fires, and the row says so
    # honestly instead of claiming a native toast.
    assert note["delivered_via"] == "in-app"
    assert note["suppressed_quiet_hours"] is False
    rows = notifications.list_notifications(db)
    assert len(rows) == 1 and rows[0]["id"] == note["id"]


def test_notify_held_during_quiet_hours_never_toasts(tmp_path):
    db, _ = _setup(tmp_path)
    notifications.set_quiet_hours(db, enabled=True, start="00:00",
                                  end="23:59")
    note = notifications.notify(db, "task", "Late task finished")
    assert note["delivered_via"] == "held"
    assert note["suppressed_quiet_hours"] is True
    # And the OS toast for it is refused while quiet hours hold it.
    from ora_dot.notifications import send_os_toast

    note2 = notifications.notify(db, "task", "Another late task",
                                 os_eligible=True, long_task=True)
    assert note2["delivered_via"] == "held"
    notifications.set_notification_permission(db, "allowed")
    result = send_os_toast(db, "http://127.0.0.1:8898", note2["id"])
    assert result["ok"] is False
    assert "quiet hours" in str(result.get("error", ""))


def test_notify_refuses_error_and_decision_kinds(tmp_path):
    # Spec 6: NEVER an error in a toast, NEVER a decision in a toast.
    db, _ = _setup(tmp_path)
    for kind in ("error", "decision"):
        with pytest.raises(ValueError) as exc:
            notifications.notify(db, kind, "Should not exist")
        assert "never a toast" in str(exc.value)
    assert notifications.list_notifications(db) == []


def test_notifications_off_switch_records_nothing(tmp_path):
    # Spec 6: one off-switch — off means no row, no toast.
    db, _ = _setup(tmp_path)
    notifications.set_notifications_enabled(db, False)
    result = notifications.notify(db, "task", "Task finished")
    assert result == {"ok": False, "disabled": True}
    assert notifications.list_notifications(db) == []
    notifications.set_notifications_enabled(db, True)
    note = notifications.notify(db, "task", "Task finished")
    assert note["title"] == "Task finished"


def test_blocker_breaks_through_quiet_hours(tmp_path):
    # Spec 6: quiet hours 22:00–08:00 local EXCEPT a blocker. An
    # approval wait is the blocker — it is never held.
    db, _ = _setup(tmp_path)
    notifications.set_quiet_hours(db, enabled=True, start="00:00",
                                  end="23:59")
    plain = notifications.notify(db, "task", "Plain task finished")
    assert plain["delivered_via"] == "held"
    blocker = notifications.notify(db, "approval",
                                   "Dot is waiting for your approval",
                                   "Click X to approve")
    assert blocker["delivered_via"] == "pending"
    assert blocker["suppressed_quiet_hours"] is False
    assert blocker["blocker"] is True
    assert blocker["os_eligible"] is True


def test_windows_toast_is_plain_noop_off_windows():
    # On this Linux VM the native path refuses cleanly — it never
    # shells out to powershell and never pretends it toasted.
    result = notifications.send_windows_toast("Title", "Body")
    assert result == {"ok": False, "reason": "not-windows"}


def test_toast_xml_escapes_markup():
    xml = notifications.build_toast_xml(
        "Task <done> & dusted", 'Say "hi" <script>')
    assert "<script>" not in xml
    assert "&lt;script&gt;" in xml
    assert "Task &lt;done&gt; &amp; dusted" in xml
    assert "ORA.Dot" not in xml  # the AUMID lives in the PS1, not the XML
    assert "ToastGeneric" in xml


def test_toast_xml_deep_link_is_escaped():
    # The OS toast deep-links to the exact thread (spec 6).
    xml = notifications.build_toast_xml(
        "Approval waits", "Click to review",
        launch="http://127.0.0.1:8898/?conversation=abc&x=1")
    assert 'launch="http://127.0.0.1:8898/?conversation=abc&amp;x=1"' in xml
    assert notifications.deep_link("http://127.0.0.1:8898/", "conv-1") == (
        "http://127.0.0.1:8898/?conversation=conv-1")
    assert notifications.deep_link("http://127.0.0.1:8898/", None) is None


def test_no_browser_notification_api_in_frontend():
    # G35: the OS notification is a Windows toast via WinRT — NEVER
    # the browser Notification API. This test fails the build if
    # anyone adds `new Notification(` or requestPermission.
    root = Path(__file__).resolve().parents[1] / "frontend" / "src"
    hits = []
    for path in root.rglob("*.ts*"):
        text = path.read_text(encoding="utf-8")
        for needle in ("new Notification(", "Notification.requestPermission",
                       "Notification.permission"):
            if needle in text:
                hits.append(f"{path.name}: {needle}")
    assert hits == [], f"browser Notification API used: {hits}"


def test_notifications_api_list_mark_read_and_test(tmp_path):
    client, auth = _client(tmp_path)
    r = client.post("/api/notifications/test", headers=auth)
    assert r.status_code == 200
    note = r.json()["notification"]
    assert note["title"] == "Dot test toast"
    assert note["delivered_via"] == "in-app"  # Linux: no native toast
    r = client.get("/api/notifications?unread_only=true", headers=auth)
    assert r.status_code == 200
    assert len(r.json()["notifications"]) == 1
    assert r.json()["quiet_hours_active"] is False
    r = client.post(f"/api/notifications/{note['id']}/read", headers=auth)
    assert r.status_code == 200
    assert r.json()["notification"]["read"] is True
    r = client.get("/api/notifications?unread_only=true", headers=auth)
    assert r.json()["notifications"] == []
    r = client.post("/api/notifications/999/read", headers=auth)
    assert r.status_code == 404
    # The list response carries the settings the ToastCenter needs:
    # quiet-hours state + the permission-ask flag.
    r = client.get("/api/notifications", headers=auth)
    assert r.json()["settings"]["permission"] == "unset"
    assert r.json()["settings"]["permission_ask_due"] is False
    assert r.json()["settings"]["notifications_enabled"] is True


def test_scheduled_task_completion_emits_notification(tmp_path):
    """A finished scheduled task tells the user (item 7.8) — the
    toast hook in scheduler.run_task writes the row."""
    db, settings = _setup(tmp_path)
    task = scheduler.create_task(
        db, name="write note", instruction="write hello.txt with hello",
        schedule_kind="interval", schedule_value="60")
    assert task["ok"] is True

    class WritingAdapter:
        def chat(self, messages, tools=None, model=None):
            return {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "write_file", "arguments": {
                    "path": "hello.txt", "content": "hello"}}}]}

    result = asyncio.run(scheduler.run_task(
        db, settings, WritingAdapter(), task["task"]))
    assert result["status"] == "ok"
    notes = notifications.list_notifications(db)
    assert len(notes) == 1
    assert notes[0]["kind"] == "task"
    assert "write note" in notes[0]["title"]
    assert "ok" in notes[0]["body"]
    assert notes[0]["os_eligible"] is True
    assert notes[0]["long_task"] is True
    assert notes[0]["job_key"] == f"task:{task['task']['id']}"


def test_failed_scheduled_task_notifies_nothing(tmp_path):
    """Spec 6: NEVER an error in a toast — a failed task leaves no
    notification row at all."""
    db, settings = _setup(tmp_path)
    task = scheduler.create_task(
        db, name="failing", instruction="do the thing",
        schedule_kind="interval", schedule_value="60")
    assert task["ok"] is True

    class FailingAdapter:
        def chat(self, messages, tools=None, model=None):
            raise RuntimeError("boom")

    result = asyncio.run(scheduler.run_task(
        db, settings, FailingAdapter(), task["task"]))
    assert result["status"] == "failed"
    assert notifications.list_notifications(db) == []


def test_approval_notification_created_and_cleared(tmp_path):
    """Spec 6: an approval that waits is the one OS notification —
    a blocker, OS-eligible, deep-linked to its thread — and it is
    cleared the moment the approval is decided."""
    from ora_dot import gates

    db, _ = _setup(tmp_path)
    approval = gates.create_approval(
        db, tool="write_file", args={"path": "x.txt", "content": "x"},
        what="Write x.txt", why="user asked", files=[], kind="change",
        source="chat", conversation_id="conv-42")
    rows = [n for n in notifications.list_notifications(db)
            if n["kind"] == "approval"]
    assert len(rows) == 1
    assert rows[0]["blocker"] is True
    assert rows[0]["os_eligible"] is True
    assert rows[0]["thread_id"] == "conv-42"
    assert rows[0]["job_key"] == f"approval:{approval['id']}"
    assert rows[0]["delivered_via"] == "pending"
    # Deciding clears it — it never lingers.
    gates.approve(db, None, approval["id"], executor=lambda t, a: {"ok": True})
    assert [n for n in notifications.list_notifications(db, unread_only=True)
            if n["kind"] == "approval"] == []


def test_os_toast_endpoint_gates(tmp_path):
    """The OS toast fires only with permission allowed, only for an
    OS-eligible row, and never during quiet hours unless a blocker.
    On this Linux VM the fire itself honestly reports not-windows."""
    from ora_dot.notifications import send_os_toast

    db, _ = _setup(tmp_path)
    note = notifications.notify(db, "task", "Task finished",
                                os_eligible=True, long_task=True)
    # Permission unset: refused.
    result = send_os_toast(db, "http://127.0.0.1:8898", note["id"])
    assert result["ok"] is False
    assert "not allowed yet" in str(result.get("error", ""))
    notifications.set_notification_permission(db, "allowed")
    # Allowed but not quiet: the attempt runs — Linux says not-windows.
    result = send_os_toast(db, "http://127.0.0.1:8898", note["id"])
    assert result == {"ok": False, "reason": "not-windows",
                      "notification": note}
    # Quiet hours hold a plain row even when allowed…
    notifications.set_quiet_hours(db, enabled=True, start="00:00",
                                  end="23:59")
    note2 = notifications.notify(db, "task", "Late task",
                                 os_eligible=True, long_task=True)
    assert note2["delivered_via"] == "held"
    result = send_os_toast(db, "http://127.0.0.1:8898", note2["id"])
    assert result["ok"] is False
    assert "quiet hours" in str(result.get("error", ""))
    # …but a blocker breaks through to the attempt.
    blocker = notifications.notify(db, "approval", "Approval waits")
    result = send_os_toast(db, "http://127.0.0.1:8898", blocker["id"])
    assert result["ok"] is False
    assert result["reason"] == "not-windows"


def test_permission_ask_due_after_first_long_task(tmp_path):
    """Spec 22: never at launch — the ask is due only once a long
    job has finished and the permission is still unset."""
    db, _ = _setup(tmp_path)
    assert notifications.permission_ask_due(db) is False
    notifications.notify(db, "task", "Task finished",
                         os_eligible=True, long_task=True)
    assert notifications.permission_ask_due(db) is True
    notifications.mark_permission_asked(db)
    assert notifications.permission_ask_due(db) is False
    # A plain backup toast does not make the ask due.
    db2 = Database(tmp_path / "other.sqlite3")
    notifications.notify(db2, "backup", "Backup ready")
    assert notifications.permission_ask_due(db2) is False


# ---------------------------------------------------------------------------
# Backup & restore (9.8)
# ---------------------------------------------------------------------------

def _seed_data(db, settings, tmp_path):
    """Real user data to round-trip: a vault login, a memory item, a
    note, a managed document file, a preference, and a local.env."""
    vault.create_login(db, tmp_path, "example.com", "teji",
                       "s3cret-password")
    from ora_dot import documents, memory

    memory.propose_memory(db, "likes", "fact", "chai, not coffee",
                          approved=True)
    from ora_dot import notes

    notes.create_note(db, "Shopping", "milk, eggs", "home")
    doc = documents.create_document(
        db, settings, "Plan", "line one\nline two\n")
    assert doc["ok"] is True
    from ora_dot.profile import set_preference

    set_preference(db, "language", "hinglish")
    (tmp_path / "local.env").write_text(
        "ORA_DOT_MODEL=qwen3:8b\n", encoding="utf-8")
    return doc["document"]


def test_backup_round_trip_is_byte_identical(tmp_path):
    db, settings = _setup(tmp_path)
    doc = _seed_data(db, settings, tmp_path)
    doc_path = Path(doc["path"])
    doc_bytes = doc_path.read_bytes()
    (tmp_path / "desktop-token").write_text("odd_test-token\n")

    blob, filename = backup.build_backup(db, tmp_path)
    assert filename.endswith(".zip")
    zf = zipfile.ZipFile(io.BytesIO(blob))
    names = zf.namelist()
    assert "manifest.json" in names
    assert "db/ora.sqlite3" in names
    assert "vault.key" in names
    assert "local.env" in names
    assert any(n.startswith("documents/") for n in names)
    # The desktop token is NEVER in a backup.
    assert "desktop-token" not in names
    assert not any("desktop-token" in n for n in names)
    manifest = json.loads(zf.read("manifest.json"))
    assert manifest["app"] == "ora-dot"
    assert manifest["schema_version"] == backup.SCHEMA_VERSION
    for entry in manifest["files"]:
        content = zf.read(entry["path"])
        assert len(content) == entry["size_bytes"]
        assert hashlib.sha256(content).hexdigest() == entry["sha256"]

    # Wipe everything the backup holds, then restore.
    vault_key_before = (tmp_path / "vault.key").read_bytes()
    (tmp_path / "test.sqlite3").unlink()
    for suffix in ("-wal", "-shm"):
        (tmp_path / ("test.sqlite3" + suffix)).unlink(missing_ok=True)
    (tmp_path / "vault.key").unlink()
    (tmp_path / "local.env").unlink()
    doc_path.unlink()
    db2 = Database(tmp_path / "test.sqlite3")
    result = backup.restore_backup(db2, tmp_path, blob)
    assert result["ok"] is True
    assert "db/ora.sqlite3" in result["restored"]

    # Byte-identical: the document file, the vault key, local.env.
    assert doc_path.read_bytes() == doc_bytes
    assert (tmp_path / "vault.key").read_bytes() == vault_key_before
    assert (tmp_path / "local.env").read_text() == "ORA_DOT_MODEL=qwen3:8b\n"
    # And the data: the vault login still decrypts, the preference
    # and the note and the memory item are all back.
    stored = db2.query_one(
        "SELECT password_enc FROM vault_logins")["password_enc"]
    assert vault._decrypt(tmp_path, stored) == "s3cret-password"
    assert get_preference(db2, "language") == "hinglish"
    assert db2.query_one(
        "SELECT body FROM notes WHERE title = 'Shopping'")["body"] == "milk, eggs"
    assert db2.query_one(
        "SELECT content FROM memory_items WHERE key = 'likes'")["content"] == "chai, not coffee"


def test_restore_refuses_tampered_backup_and_keeps_live_data(tmp_path):
    db, settings = _setup(tmp_path)
    _seed_data(db, settings, tmp_path)
    blob, _ = backup.build_backup(db, tmp_path)
    zf = zipfile.ZipFile(io.BytesIO(blob))
    manifest = json.loads(zf.read("manifest.json"))
    # Tamper: change one byte of a listed file, keep the manifest —
    # same length, so the size check passes and the checksum must
    # catch it.
    tampered = io.BytesIO()
    with zipfile.ZipFile(tampered, "w", zipfile.ZIP_DEFLATED) as out:
        for name in zf.namelist():
            data = zf.read(name)
            if name == "local.env":
                data = b"ORA_DOT_MODEL=qwen3:8X\n"
            out.writestr(name, data)
    live_before = get_preference(db, "language")
    with pytest.raises(backup.BackupError) as exc:
        backup.restore_backup(db, tmp_path, tampered.getvalue())
    assert "checksum" in str(exc.value)
    assert "local.env" in str(exc.value)
    # Live data untouched by the refused restore.
    assert get_preference(db, "language") == live_before
    assert db.query_one(
        "SELECT content FROM memory_items WHERE key = 'likes'") is not None


def test_restore_refuses_newer_schema_and_non_backup(tmp_path):
    db, settings = _setup(tmp_path)
    _seed_data(db, settings, tmp_path)
    blob, _ = backup.build_backup(db, tmp_path)
    zf = zipfile.ZipFile(io.BytesIO(blob))
    manifest = json.loads(zf.read("manifest.json"))
    manifest["schema_version"] = 999
    newer = io.BytesIO()
    with zipfile.ZipFile(newer, "w", zipfile.ZIP_DEFLATED) as out:
        for name in zf.namelist():
            out.writestr(
                name, json.dumps(manifest).encode() if name == "manifest.json"
                else zf.read(name))
    with pytest.raises(backup.BackupError) as exc:
        backup.restore_backup(db, tmp_path, newer.getvalue())
    assert "newer Dot" in str(exc.value)
    with pytest.raises(backup.BackupError):
        backup.restore_backup(db, tmp_path, b"this is not a backup at all")


def test_encrypted_backup_round_trip_and_wrong_passphrase(tmp_path):
    db, settings = _setup(tmp_path)
    _seed_data(db, settings, tmp_path)
    blob, filename = backup.build_backup(db, tmp_path,
                                         passphrase="correct horse")
    assert filename.endswith(".dotbackup")
    assert not blob.startswith(b"PK")  # not a readable zip
    # Wrong passphrase: refused, live data untouched.
    with pytest.raises(backup.BackupError) as exc:
        backup.restore_backup(db, tmp_path, blob,
                              passphrase="wrong horse")
    assert "wrong passphrase" in str(exc.value)
    assert get_preference(db, "language") == "hinglish"
    # No passphrase at all on an encrypted backup: refused too.
    with pytest.raises(backup.BackupError):
        backup.restore_backup(db, tmp_path, blob)
    # Right passphrase: full round-trip.
    (tmp_path / "test.sqlite3").unlink()
    db2 = Database(tmp_path / "test.sqlite3")
    result = backup.restore_backup(db2, tmp_path, blob,
                                   passphrase="correct horse")
    assert result["ok"] is True
    assert get_preference(db2, "language") == "hinglish"


def test_backup_api_create_info_and_restore_double_confirm(tmp_path):
    client, auth = _client(tmp_path)
    r = client.get("/api/backup/info", headers=auth)
    assert r.status_code == 200
    assert r.json()["vault_key_present"] is False
    r = client.post("/api/backup/create", json={}, headers=auth)
    assert r.status_code == 200
    assert "attachment" in r.headers["content-disposition"]
    assert r.headers["content-disposition"].endswith('.zip"')
    blob = r.content
    assert zipfile.is_zipfile(io.BytesIO(blob))
    # Restore needs BOTH confirmations (v2 rule 4, delete-class).
    files = {"file": ("dot-backup.zip", blob, "application/zip")}
    r = client.post("/api/backup/restore", files=files,
                    data={"confirm": "true", "confirm_again": "false"},
                    headers=auth)
    assert r.status_code == 400
    assert "confirm twice" in r.json()["error"]
    r = client.post("/api/backup/restore", files=files,
                    data={"confirm": "true", "confirm_again": "true"},
                    headers=auth)
    assert r.status_code == 200
    assert r.json()["ok"] is True
    # A tampered upload is refused with the live data untouched.
    bad = bytearray(blob)
    bad[len(bad) // 2] ^= 0xFF
    files = {"file": ("dot-backup.zip", bytes(bad), "application/zip")}
    r = client.post("/api/backup/restore", files=files,
                    data={"confirm": "true", "confirm_again": "true"},
                    headers=auth)
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# Resumable downloads (10.10) — real local HTTP server, Range support
# ---------------------------------------------------------------------------

class _RangeHandler(BaseHTTPRequestHandler):
    """Serves CONTENT with real HTTP Range; IGNORE_RANGE serves it
    whole (a server that does not speak Range)."""
    CONTENT = bytes(range(256)) * 400  # 102,400 bytes, deterministic
    IGNORE_RANGE = False
    GETS = 0

    def log_message(self, *args):
        pass

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Length", str(len(self.CONTENT)))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()

    def do_GET(self):
        type(self).GETS += 1
        total = len(self.CONTENT)
        start, end = 0, total - 1
        status = 200
        range_header = self.headers.get("Range")
        if range_header and not type(self).IGNORE_RANGE:
            try:
                start = int(range_header.split("=")[1].split("-")[0])
                status = 206
            except (ValueError, IndexError):
                start = 0
                status = 200
        body = self.CONTENT[start:end + 1]
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Accept-Ranges", "bytes")
        if status == 206:
            self.send_header(
                "Content-Range", f"bytes {start}-{end}/{total}")
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="module")
def range_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _RangeHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/model.bin"
    server.shutdown()


def test_resumed_download_is_byte_identical(range_server, tmp_path):
    dest = tmp_path / "model.bin"
    part = tmp_path / "model.bin.part"
    # Interrupt the download halfway: a .part with the first half.
    half = len(_RangeHandler.CONTENT) // 2
    part.write_bytes(_RangeHandler.CONTENT[:half])
    result = downloads.download_file_resumable(range_server, dest)
    assert result["ok"] is True
    assert result["resumed"] is True
    assert result["resumed_from"] == half
    assert result["bytes"] == len(_RangeHandler.CONTENT)
    assert dest.read_bytes() == _RangeHandler.CONTENT
    assert hashlib.sha256(dest.read_bytes()).hexdigest() == hashlib.sha256(
        _RangeHandler.CONTENT).hexdigest()
    assert not part.exists()  # the part is moved, not left behind


def test_fresh_download_is_byte_identical(range_server, tmp_path):
    dest = tmp_path / "fresh.bin"
    result = downloads.download_file_resumable(range_server, dest)
    assert result["ok"] is True
    assert result["resumed"] is False
    assert dest.read_bytes() == _RangeHandler.CONTENT


def test_server_without_range_restarts_but_stays_correct(range_server,
                                                         tmp_path):
    _RangeHandler.IGNORE_RANGE = True
    try:
        dest = tmp_path / "norange.bin"
        part = tmp_path / "norange.bin.part"
        part.write_bytes(_RangeHandler.CONTENT[:1000])
        result = downloads.download_file_resumable(range_server, dest)
        # Honest restart: resumed False, and the file is still right.
        assert result["resumed"] is False
        assert dest.read_bytes() == _RangeHandler.CONTENT
    finally:
        _RangeHandler.IGNORE_RANGE = False


def test_sha_mismatch_deletes_and_raises(range_server, tmp_path):
    dest = tmp_path / "bad.bin"
    with pytest.raises(downloads.DownloadError) as exc:
        downloads.download_file_resumable(
            range_server, dest, expected_sha256="0" * 64)
    assert "SHA-256" in str(exc.value)
    assert not dest.exists()
    assert not (tmp_path / "bad.bin.part").exists()


def test_complete_part_is_verified_not_refetched(range_server, tmp_path):
    dest = tmp_path / "done.bin"
    part = tmp_path / "done.bin.part"
    part.write_bytes(_RangeHandler.CONTENT)
    _RangeHandler.GETS = 0
    result = downloads.download_file_resumable(
        range_server, dest,
        expected_sha256=hashlib.sha256(_RangeHandler.CONTENT).hexdigest())
    assert result["ok"] is True
    assert _RangeHandler.GETS == 0  # no bytes fetched again
    assert dest.read_bytes() == _RangeHandler.CONTENT


def test_file_download_endpoint_validates(tmp_path):
    client, auth = _client(tmp_path)
    # No consent.
    r = client.post("/api/models/file-download",
                    json={"url": "https://example.com/m.bin",
                          "filename": "m.bin", "consent": False},
                    headers=auth)
    assert r.status_code == 400
    # Bad URL scheme.
    r = client.post("/api/models/file-download",
                    json={"url": "ftp://example.com/m.bin",
                          "filename": "m.bin", "consent": True},
                    headers=auth)
    assert r.status_code == 400
    # Path traversal in the filename.
    r = client.post("/api/models/file-download",
                    json={"url": "https://example.com/m.bin",
                          "filename": "../evil.bin", "consent": True},
                    headers=auth)
    assert r.status_code == 400
    # Bad SHA.
    r = client.post("/api/models/file-download",
                    json={"url": "https://example.com/m.bin",
                          "filename": "m.bin", "sha256": "xyz",
                          "consent": True},
                    headers=auth)
    assert r.status_code == 400
    r = client.get("/api/models/downloads", headers=auth)
    assert r.status_code == 200
    assert r.json()["downloads"] == []


# ---------------------------------------------------------------------------
# Ollama pull pause / resume (10.10) — fake pull stream
# ---------------------------------------------------------------------------

class _FakePullStream:
    """A stand-in for httpx.stream over POST /api/pull: yields JSON
    lines, then optionally stops with 'success'."""

    def __init__(self, events):
        self.events = events

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    @property
    def status_code(self):
        return 200

    def iter_lines(self):
        for event in self.events:
            yield json.dumps(event)


def _pull_events(final=5000, steps=(1000, 2500, 4000)):
    events = [{"status": "pulling manifest", "completed": 0, "total": final}]
    for done in steps:
        events.append({"status": "downloading", "completed": done,
                       "total": final})
    events.append({"status": "success", "completed": final, "total": final})
    return events


def test_pull_pause_aborts_and_records_progress(tmp_path):
    db, _ = _setup(tmp_path)
    calls = {"n": 0}

    def control():
        # Pause after the second progress event reaches pull_model.
        calls["n"] += 1
        return "pause" if calls["n"] >= 2 else None

    def stream_fn(name):
        return _FakePullStream(_pull_events())

    with pytest.raises(autopilot.PullPaused) as exc:
        autopilot.pull_model("http://127.0.0.1:11434", "qwen3:1.7b",
                             stream_fn=stream_fn, control=control)
    # The pause carries the bytes reached, so the resume knows.
    assert exc.value.completed >= 1000
    assert exc.value.total == 5000


def test_pull_pause_is_not_retried(tmp_path):
    """A pause is a user action, not a failure — pull_model must not
    burn its one retry on it."""
    attempts = {"n": 0}

    def stream_fn(name):
        attempts["n"] += 1
        return _FakePullStream(_pull_events())

    with pytest.raises(autopilot.PullPaused):
        autopilot.pull_model("http://127.0.0.1:11434", "qwen3:1.7b",
                             stream_fn=stream_fn,
                             control=lambda: "pause")
    assert attempts["n"] == 1


def test_run_pull_persists_progress_and_resume_completes(tmp_path,
                                                         monkeypatch):
    db, settings = _setup(tmp_path)
    monkeypatch.setattr(autopilot, "detect_disk",
                        lambda: {"free_bytes": 10 ** 12, "free_gb": 1000.0})
    # First attempt: pause mid-download.
    state = {"phase": "pause"}

    def fake_pull(base_url, name, on_progress=None, control=None,
                  sim_path=None, sim_new_reason=None):
        if state["phase"] == "pause":
            for done in (1000, 2500):
                if on_progress:
                    on_progress({"status": "downloading",
                                 "completed": done, "total": 5000})
                if control and control() == "pause":
                    raise autopilot.PullPaused(name, done, 5000)
            raise AssertionError("control never said pause")
        for done in (2500, 4000, 5000):
            if on_progress:
                on_progress({"status": "downloading",
                             "completed": done, "total": 5000})
        return {"ok": True, "model": name, "status": "success",
                "bytes_total": 5000, "bytes_completed": 5000,
                "attempts": 1, "seconds": 0.5}

    monkeypatch.setattr(autopilot, "pull_model", fake_pull)
    autopilot._PULL_CONTROL["qwen3:1.7b"] = "pause"
    result = autopilot._run_pull(db, settings, "qwen3:1.7b")
    assert result["ok"] is False
    assert result["paused"] is True
    assert result["bytes_completed"] == 1000
    row = downloads.get_download(db, "qwen3:1.7b")
    assert row["status"] == "paused"
    assert row["bytes_completed"] == 1000
    assert row["bytes_total"] == 5000

    # Resume: the next attempt starts from the persisted floor —
    # on_progress never reports fewer bytes than 1000, and the row
    # ends completed.
    state["phase"] = "resume"
    result = autopilot._run_pull(db, settings, "qwen3:1.7b")
    assert result["ok"] is True
    row = downloads.get_download(db, "qwen3:1.7b")
    assert row["status"] == "completed"
    assert row["bytes_completed"] == 5000
    # And the user was told it finished.
    notes = notifications.list_notifications(db)
    assert any(n["kind"] == "download" and "qwen3:1.7b" in n["title"]
               for n in notes)
    # Spec 6, mutation in place: every toast for this download —
    # start, paused, start again, done — shares ONE job_key, so the
    # UI mutates one toast instead of stacking four.
    keyed = [n for n in notes
             if n["job_key"] == "download:qwen3:1.7b"]
    assert len(keyed) == 4
    # list_notifications is newest first; read oldest first.
    assert [n["job_state"] for n in sorted(keyed, key=lambda n: n["id"])] == [
        "working", "done", "working", "done"]
    done_row = sorted(keyed, key=lambda n: n["id"])[-1]
    assert done_row["os_eligible"] is True
    assert done_row["long_task"] is True


def test_failed_pull_retracts_working_toast(tmp_path, monkeypatch):
    """Spec 6: a failed job is never toasted — the "Working…"
    toast is retracted, and the failure stays visible in Profile →
    Model downloads and the audit log."""
    db, settings = _setup(tmp_path)
    monkeypatch.setattr(autopilot, "detect_disk",
                        lambda: {"free_bytes": 10 ** 12, "free_gb": 1000.0})

    def fake_pull(base_url, name, on_progress=None, control=None,
                  sim_path=None, sim_new_reason=None):
        if on_progress:
            on_progress({"status": "downloading",
                         "completed": 2000, "total": 5000})
        raise autopilot.PullError("Ollama died mid-pull")

    monkeypatch.setattr(autopilot, "pull_model", fake_pull)
    with pytest.raises(autopilot.PullError):
        autopilot._run_pull(db, settings, "qwen3:1.7b")
    working = [n for n in notifications.list_notifications(db, unread_only=True)
               if n["job_key"] == "download:qwen3:1.7b"]
    assert working == []  # retracted, not left hanging as "Working…"
    # And the failure is visible where the download started, with
    # the bytes Ollama already finished kept for the next attempt.
    row = downloads.get_download(db, "qwen3:1.7b")
    assert row["status"] == "failed"
    assert row["bytes_completed"] == 2000
    assert row["bytes_total"] == 5000


def test_pause_cancel_endpoints_need_a_running_download(tmp_path):
    client, auth = _client(tmp_path)
    r = client.post("/api/autopilot/download/qwen3:1.7b/pause", headers=auth)
    assert r.status_code == 409
    assert "no download" in r.json()["error"]
    r = client.post("/api/autopilot/download/qwen3:1.7b/cancel",
                    headers=auth)
    assert r.status_code == 409
    r = client.post("/api/autopilot/download/nope/pause", headers=auth)
    assert r.status_code == 400


def test_resume_endpoint_reports_already_downloaded(tmp_path):
    client, auth = _client(tmp_path)
    db = Database(tmp_path / "test.sqlite3")
    downloads.record_download(db, "qwen3:1.7b", "ollama", "completed",
                              bytes_completed=5000, bytes_total=5000)
    r = client.post("/api/autopilot/download/qwen3:1.7b/resume",
                    json={"consent": True}, headers=auth)
    assert r.status_code == 200
    assert r.json()["already"] is True
    r = client.post("/api/autopilot/download/qwen3:1.7b/resume",
                    json={"consent": False}, headers=auth)
    assert r.status_code == 400


def test_migration_v18_tables_exist_on_fresh_db(tmp_path):
    db, _ = _setup(tmp_path)
    rows = db.query(
        "SELECT version FROM schema_migrations WHERE version = 18")
    assert len(rows) == 1
    tables = {r[0] for r in db.query(
        "SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert "notifications" in tables
    assert "model_downloads" in tables
    # Spec 6/22: the v18 notification row carries the thread, the
    # OS eligibility, the blocker flag, the job key/state, and the
    # long-task flag the ToastCenter and the WinRT trigger read.
    cols = {r[1] for r in db.query("PRAGMA table_info(notifications)")}
    for col in ("thread_id", "os_eligible", "blocker", "job_key",
                "job_state", "long_task"):
        assert col in cols


def test_backup_zip_holds_chats_memory_vault_settings(tmp_path):
    """G45: the backup is a zip holding chats, memory, vault and
    settings — proven by opening the zip's own database and reading
    the rows back, not by trusting the build step."""
    import sqlite3

    db, settings = _setup(tmp_path)
    _seed_data(db, settings, tmp_path)
    now = datetime.now().isoformat()
    db.execute(
        "INSERT INTO conversations (id, title, created_at, updated_at) "
        "VALUES ('conv-9', 'chai chat', ?, ?)", (now, now))
    db.execute(
        "INSERT INTO messages (conversation_id, role, content, created_at) "
        "VALUES ('conv-9', 'user', 'make me chai', ?)", (now,))
    blob, filename = backup.build_backup(db, tmp_path)
    assert filename.endswith(".zip")
    zf = zipfile.ZipFile(io.BytesIO(blob))
    # The zip's own DB, read directly: chats, memory, vault, settings.
    zf.extract("db/ora.sqlite3", tmp_path / "unzipped")
    inner = sqlite3.connect(tmp_path / "unzipped" / "db" / "ora.sqlite3")
    assert inner.execute(
        "SELECT content FROM messages WHERE conversation_id = 'conv-9'"
        ).fetchone()[0] == "make me chai"
    assert inner.execute(
        "SELECT content FROM memory_items WHERE key = 'likes'"
        ).fetchone()[0] == "chai, not coffee"
    assert inner.execute(
        "SELECT COUNT(*) FROM vault_logins").fetchone()[0] == 1
    assert inner.execute(
        "SELECT value FROM preferences WHERE key = 'language'"
        ).fetchone()[0] == "hinglish"
    inner.close()
    # And the zip itself carries the vault key and the manifest.
    assert "vault.key" in zf.namelist()
    assert "manifest.json" in zf.namelist()
    manifest = json.loads(zf.read("manifest.json"))
    assert manifest["format"] == 1
    assert {f["path"] for f in manifest["files"]} >= {
        "db/ora.sqlite3", "vault.key", "local.env"}
