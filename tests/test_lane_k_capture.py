"""Lane K tests — capture + browser + docs-watch (Dot v2).

4.5 Screenshot capture + analyse (browser screenshot, saved PNG,
    metadata-only results — never a base64 blob to the model).
4.6 Screen / vision awareness (desktop screenshot on Windows;
    honest "Windows only" on Linux; PNG encoder unit-tested).
4.7 Undo / rewind agent edits (24-hour window, byte-exact restore,
    rewind-a-run with an honest skipped list).
5.3 Watchable browser + take control (headed mode, take-control
    stops the run and leaves the browser open).
5.4 Survive CAPTCHA / login walls (detection + honest hand-off:
    the run ends 'needs_user', never 'done', never a fake pass).
5.5 Chat with current page (ask endpoint answers from live page text).
6.3 Folder -> knowledge base (watched-folder scan indexes new files).

No real Ollama is needed: the model is faked where a turn runs.
The real Playwright worker IS used for screenshot/wall tests —
Chromium is installed on this VM — against data: URLs, so no
network is involved. Headed mode is NOT tested here: this VM has
no display, so a headed launch fails (that failure path is covered
by the API test asserting an honest error).
"""

import asyncio
import struct
import sys
import zlib
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from datetime import UTC

from ora_dot import (
    browser,
    browser_agent,
    documents,
    gates,
    gui,
    screenshots,
    watched_folders,
)
from ora_dot.config import Settings
from ora_dot.database import Database
from ora_dot.gui import encode_png
from ora_dot.tools import run_tool
from ora_dot.wall_detection import detect_wall, wall_message

LOCAL = {"host": "127.0.0.1:8898"}
LOCAL_ORIGIN = {"origin": "http://127.0.0.1:8898"}


def _setup(tmp_path):
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    return db, settings


def _approve_write(db, settings, target, content, run_id=None):
    """Run a write_file through the gate and approve it. Returns the
    approval id. ``run_id`` tags the approval for rewind tests."""
    gate = gates.Gate.chat(run_id=run_id) if run_id else gates.Gate.chat()
    r = run_tool(db, settings, "write_file",
                 {"path": str(target), "content": content}, gate=gate)
    assert r["ok"] is False  # needs approval
    out = gates.approve(db, settings, r["approval_id"], actor="user",
                        executor=lambda t, a: run_tool(
                            db, settings, t, a,
                            gate=gates.Gate(origin="approved")))
    assert out["ok"] is True
    return r["approval_id"]


# --- 5.4: wall detection (pure) -------------------------------------------


def test_detect_wall_captcha_phrases():
    for text in (
        "Please verify you are human to continue",
        "Verify you're human — checkbox below",
        "Checking your browser before accessing example.com",
        "Unusual traffic from your computer network",
        "Complete the CAPTCHA to proceed",
        "Select all images with traffic lights",
        "This page uses reCAPTCHA to keep bots out",
        "hCaptcha challenge loading",
    ):
        wall = detect_wall(text)
        assert wall is not None, text
        assert wall["kind"] == "captcha", text
        assert wall["evidence"] in text.lower(), text


def test_detect_wall_login_phrases():
    for text in (
        "Sign in to continue reading this article",
        "Log in to view this page",
        "Sign up to continue",
        "Create an account to continue",
        "Subscribe to read the full story",
    ):
        wall = detect_wall(text)
        assert wall is not None, text
        assert wall["kind"] == "login", text


def test_detect_wall_negatives():
    # A normal page, a nav "Sign in" link, and an article ABOUT
    # captchas must NOT match — the phrases require the wall wording.
    for text in (
        "Welcome to Example News. Today's headlines: markets rise.",
        "Home About Contact Sign in",
        "How CAPTCHAs work: a history of the Turing test and bots",
        "Buyer's guide: the best robot vacuums of 2026",
        "Please sign in with your account in the top right corner",
    ):
        assert detect_wall(text) is None, text
    assert detect_wall("") is None
    assert detect_wall(title="Example page") is None


def test_wall_message_never_claims_success():
    captcha = wall_message(
        {"kind": "captcha", "evidence": "verify you are human"},
        "https://example.com/login")
    assert "cannot solve" in captcha
    assert "will not pretend" in captcha
    assert "verify you are human" in captcha
    assert "example.com" in captcha
    login = wall_message(
        {"kind": "login", "evidence": "sign in to continue"})
    assert "cannot sign in" in login
    assert "Take control" in login
    for msg in (captcha, login):
        assert "passed" not in msg.lower()
        assert "got through" not in msg.lower()


# --- 4.6: PNG encoder + screen capture ------------------------------------


def test_encode_png_round_trip():
    # 2x1: red, green (BGRA input rows, top first).
    rows = [bytes([0, 0, 255, 255, 0, 255, 0, 255])]
    png = encode_png(2, 1, rows)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    # IHDR: width 2, height 1, bit depth 8, colour type 2 (RGB).
    assert struct.unpack(">IIBBBBB", png[16:29]) == (2, 1, 8, 2, 0, 0, 0)
    # Decode the IDAT payload and check the pixels came back as RGB.
    pos = 8
    idat = b""
    while pos < len(png):
        (length,) = struct.unpack(">I", png[pos:pos + 4])
        kind = png[pos + 4:pos + 8]
        if kind == b"IDAT":
            idat += png[pos + 8:pos + 8 + length]
        pos += 12 + length
    raw = zlib.decompress(idat)
    assert raw == b"\x00\xff\x00\x00\x00\xff\x00"  # filter 0 + red + green


def test_encode_png_rejects_bad_rows():
    with pytest.raises(ValueError):
        encode_png(2, 1, [b"\x00\x00"])
    with pytest.raises(ValueError):
        encode_png(0, 1, [])


def test_screen_capture_honest_on_linux():
    """This VM has no Windows desktop: screen capture must say so,
    never return a blank image."""
    result = gui.screenshot()
    assert result["ok"] is False
    assert "Windows only" in result["error"]


# --- 4.5/4.6: screenshot store --------------------------------------------


def test_save_png_and_resolve(tmp_path):
    _, settings = _setup(tmp_path)
    png = encode_png(1, 1, [bytes([10, 20, 30, 255])])
    saved = screenshots.save_png(settings, png, "browser")
    assert saved["ok"] is True
    assert Path(saved["path"]).read_bytes() == png
    listed = screenshots.list_screenshots(settings)
    assert [s["filename"] for s in listed] == [saved["filename"]]
    assert screenshots.resolve_screenshot(
        settings, saved["filename"]) is not None
    # Traversal names are refused, never resolved.
    assert screenshots.resolve_screenshot(settings, "../secret") is None
    assert screenshots.resolve_screenshot(settings, "nope.png") is None
    assert screenshots.resolve_screenshot(settings, "") is None


def test_save_png_empty_is_an_error(tmp_path):
    _, settings = _setup(tmp_path)
    assert screenshots.save_png(settings, b"", "browser")["ok"] is False


# --- 4.5: browser screenshot via a fake driver ----------------------------


class _FakeScreenshotDriver:
    def screenshot(self):
        png = encode_png(1, 1, [bytes([1, 2, 3, 255])])
        return {"ok": True, "png_bytes": png, "width": 1, "height": 1,
                "url": "https://example.com", "title": "Example"}

    def open(self, url):
        return {"ok": True, "url": url, "title": "Example",
                "text": "Please verify you are human",
                "wall": {"kind": "captcha",
                         "evidence": "verify you are human"}}


def test_browser_screenshot_tool_saves_file_not_blob(tmp_path, monkeypatch):
    db, settings = _setup(tmp_path)
    monkeypatch.setattr(browser, "get_worker",
                        lambda s, bot_id=None: _FakeScreenshotDriver())
    # capture_page_screenshot goes through get_worker for playwright.
    r = run_tool(db, settings, "browser_screenshot", {},
                 gate=gates.Gate.chat())
    assert r["ok"] is True
    assert r["filename"].endswith(".png")
    assert Path(r["path"]).is_file()
    assert Path(r["path"]).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    # The result carries metadata only — no image blob for the model.
    assert "png_bytes" not in r and "png_base64" not in r
    assert r["url"] == "https://example.com"


def test_open_page_carries_wall(tmp_path, monkeypatch):
    db, settings = _setup(tmp_path)
    monkeypatch.setattr(browser, "get_driver",
                        lambda s, bot_id=None: _FakeScreenshotDriver())
    monkeypatch.setattr(browser, "_validate_public_url", lambda url: url)
    r = browser.open_page(db, settings, "https://example.com")
    assert r["ok"] is True
    assert r["wall"] == {"kind": "captcha",
                         "evidence": "verify you are human"}


# --- 4.5/5.4: real worker — screenshot + wall on data: URLs ---------------


@pytest.fixture(scope="module")
def _worker(tmp_path_factory):
    """One real Playwright worker for the module, headless. data:
    URLs need no network."""
    tmp = tmp_path_factory.mktemp("worker")
    settings = Settings(data_dir=tmp, workdir=tmp, browser_headed=False)
    worker = browser.BrowserWorker(settings)
    try:
        worker.start(headed=False)
    except browser.BrowserError as e:
        # No Playwright browser on this machine (CI installs the
        # package, not the browser): owed-hardware, said plainly.
        pytest.skip(f"real browser worker unavailable: {e}")
    yield worker
    worker.stop()


def test_worker_screenshot_real_png(_worker):
    shot = _worker.send({
        "cmd": "open",
        "url": "data:text/html,<h1>Hello Dot</h1><p>Some page text.</p>",
    })
    assert shot["ok"] is True
    assert shot["wall"] is None
    reply = _worker.send({"cmd": "screenshot"})
    assert reply["ok"] is True
    import base64

    png = base64.b64decode(reply["png_base64"])
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert reply["bytes"] == len(png) > 100
    assert reply["url"].startswith("data:text/html")


def test_worker_open_reports_captcha_wall(_worker):
    reply = _worker.send({
        "cmd": "open",
        "url": "data:text/html,<h1>Please verify you are human</h1>",
    })
    assert reply["ok"] is True
    assert reply["wall"] == {"kind": "captcha",
                             "evidence": "verify you are human"}


def test_worker_headed_launch_fails_honestly_on_vm(tmp_path):
    """No display on this VM: a headed worker must fail with an
    error, never hang and never pretend it is visible."""
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    out = browser.ensure_headed(settings, True)
    assert out["ok"] is False
    assert out["error"]
    browser.close_worker()


# --- 4.7: durable undo + rewind -------------------------------------------


def test_undo_window_is_24_hours():
    assert gates.UNDO_WINDOW_SECONDS == 24 * 60 * 60


def test_undo_restores_exact_bytes(tmp_path):
    """Byte-exact: CRLF line endings, trailing spaces, and non-ASCII
    all come back identical — the snapshot is bytes, not text."""
    db, settings = _setup(tmp_path)
    target = tmp_path / "exact.bin"
    before = b"line one\r\nline two  \ncaf\xc3\xa9 \xe2\x82\xac\n\x00\x01\x02"
    target.write_bytes(before)
    approval_id = _approve_write(
        db, settings, target, "after\n")
    assert target.read_bytes() == b"after\n"
    undone = gates.undo(db, settings, approval_id, actor="user")
    assert undone["ok"] is True
    assert target.read_bytes() == before


def test_undo_still_works_hours_later(tmp_path):
    """The window is durable: an approval executed 23 hours ago can
    still be undone; one past 24 hours is refused."""
    from datetime import datetime, timedelta

    db, settings = _setup(tmp_path)
    target = tmp_path / "late.txt"
    target.write_text("before", encoding="utf-8")
    approval_id = _approve_write(db, settings, target, "after")
    far_future = (datetime.now(UTC)
                  + timedelta(hours=23)).isoformat()
    db.execute("UPDATE approvals SET undo_until = ? WHERE id = ?",
               (far_future, approval_id))
    assert gates.undo(db, settings, approval_id)["ok"] is True
    assert target.read_text() == "before"

    approval_id2 = _approve_write(db, settings, target, "after2")
    past = (datetime.now(UTC)
            - timedelta(seconds=1)).isoformat()
    db.execute("UPDATE approvals SET undo_until = ? WHERE id = ?",
               (past, approval_id2))
    refused = gates.undo(db, settings, approval_id2)
    assert refused["ok"] is False
    assert "24-hour" in refused["error"]


def test_rewind_run_undoes_newest_first_and_lists_skipped(tmp_path):
    db, settings = _setup(tmp_path)
    first = tmp_path / "first.txt"
    second = tmp_path / "second.txt"
    first.write_text("one-before", encoding="utf-8")
    second.write_text("two-before", encoding="utf-8")
    run_id = "browser-agent-7"
    _approve_write(db, settings, first, "one-after", run_id=run_id)
    _approve_write(db, settings, second, "two-after", run_id=run_id)
    # A shell change in the same run has no snapshot: it must be
    # listed as skipped, never silently dropped.
    r = run_tool(db, settings, "shell", {"command": "touch hi.txt"},
                 gate=gates.Gate.chat(run_id=run_id))
    gates.approve(db, settings, r["approval_id"], actor="user",
                  executor=lambda t, a: run_tool(
                      db, settings, t, a, gate=gates.Gate(origin="approved")))
    out = gates.rewind_run(db, settings, run_id)
    assert out["ok"] is True
    assert len(out["undone"]) == 2
    # Newest first: the second write undoes before the first.
    assert out["undone"][0] > out["undone"][1]
    assert first.read_text() == "one-before"
    assert second.read_text() == "two-before"
    assert len(out["skipped"]) == 1
    assert out["skipped"][0]["tool"] == "shell"
    assert "cannot be undone" in out["skipped"][0]["reason"]
    # A second rewind undoes nothing more — but the shell item is
    # still there, still un-undoable, and still listed honestly.
    again = gates.rewind_run(db, settings, run_id)
    assert again["undone"] == []
    assert len(again["skipped"]) == 1
    assert again["skipped"][0]["tool"] == "shell"


def test_rewind_unknown_run_is_empty_not_an_error(tmp_path):
    db, settings = _setup(tmp_path)
    out = gates.rewind_run(db, settings, "browser-agent-999")
    assert out["ok"] is True
    assert out["undone"] == [] and out["skipped"] == []


def test_old_text_snapshot_still_restores(tmp_path):
    """Back-compat: a snapshot written before lane K (plain text
    'content') still undoes."""
    db, settings = _setup(tmp_path)
    target = tmp_path / "legacy.txt"
    target.write_text("after", encoding="utf-8")
    import json as _json

    db.execute(
        "INSERT INTO approvals (kind, tool, args_json, what, why, "
        "files_json, status, confirmations, confirmations_required, "
        "source, run_id, created_at, decided_at, executed_at, "
        "undo_until, undo_data_json, result_ok) "
        "VALUES ('change', 'write_file', '{}', 'x', 'y', '[]', "
        "'executed', 1, 1, 'chat', 'legacy', '2026-01-01', "
        "'2026-01-01', '2026-01-01', '2999-01-01T00:00:00+00:00', ?, 1)",
        (_json.dumps({"kind": "file", "path": str(target),
                      "content": "legacy-before"}),))
    row = db.query_one("SELECT id FROM approvals ORDER BY id DESC LIMIT 1")
    assert gates.undo(db, settings, row["id"])["ok"] is True
    assert target.read_text() == "legacy-before"


# --- 5.4: drive_run ends needs_user on a wall -----------------------------


def test_drive_run_stops_needs_user_on_captcha(tmp_path, monkeypatch):
    db, settings = _setup(tmp_path)
    run = browser_agent.create_run(db, "open the invoices page")

    async def _fake_chat(*args, **kwargs):
        return {
            "reply": "opened the page",
            "conversation_id": None,
            "actions": [{
                "tool": "browser_open",
                "args": {"url": "https://example.com/login"},
                "result": {"ok": True, "url": "https://example.com/login",
                           "wall": {"kind": "captcha",
                                    "evidence": "verify you are human"}},
            }],
            "structured": None,
            "status": "ok",
            "pending_approvals": [],
        }

    monkeypatch.setattr(browser_agent, "run_chat_async", _fake_chat)
    done = asyncio.run(browser_agent.drive_run(
        db, settings, None, run["id"], "open the invoices page"))
    assert done["status"] == "needs_user"
    assert "CAPTCHA" in done["detail"]
    assert "cannot solve" in done["detail"]
    assert done["outstanding"] and "CAPTCHA" in done["outstanding"][0]
    # Never reported as done, and the run is terminal.
    assert done["status"] != "done"
    assert done["finished_at"] is not None


def test_take_control_stops_run_and_leaves_browser_open(tmp_path):
    db, _ = _setup(tmp_path)
    run = browser_agent.create_run(db, "do a thing")
    out = browser_agent.take_control(db, run["id"])
    assert out["status"] == "stopped"
    assert "took control" in out["detail"]
    assert "stays open" in out["detail"]
    # Idempotent: taking control of a finished run reports its state.
    again = browser_agent.take_control(db, run["id"])
    assert again["status"] == "stopped"


# --- 6.3: watched folders --------------------------------------------------


def test_watched_folder_scan_indexes_new_files(tmp_path):
    db, settings = _setup(tmp_path)
    folder = tmp_path / "notes"
    (folder / "sub").mkdir(parents=True)
    (folder / "a.md").write_text("alpha notes", encoding="utf-8")
    (folder / "b.txt").write_text("beta notes", encoding="utf-8")
    (folder / "sub" / "c.md").write_text("gamma notes", encoding="utf-8")
    (folder / "photo.pdf").write_bytes(b"%PDF-fake")
    added = watched_folders.add_watched(db, str(folder))
    assert added["ok"] is True
    out = watched_folders.scan_folder(db, settings, str(folder))
    assert out["ok"] is True
    assert sorted(out["added"]) == ["a", "b", "c"]
    assert out["already"] == 0
    assert out["skipped"] == 1  # the .pdf
    assert out["errors"] == []
    titles = [d["title"] for d in documents.list_documents(db)]
    assert sorted(titles) == ["a", "b", "c"]
    # A second scan adds nothing — files are already registered.
    again = watched_folders.scan_folder(db, settings, str(folder))
    assert again["added"] == [] and again["already"] == 3
    # A brand-new file is picked up by the next scan.
    (folder / "d.md").write_text("delta notes", encoding="utf-8")
    third = watched_folders.scan_folder(db, settings, str(folder))
    assert third["added"] == ["d"]


def test_watched_folder_crud_and_scan_all(tmp_path):
    db, settings = _setup(tmp_path)
    assert watched_folders.add_watched(
        db, str(tmp_path / "missing"))["ok"] is False
    assert watched_folders.add_watched(db, "relative/path")["ok"] is False
    folder = tmp_path / "kb"
    folder.mkdir()
    (folder / "x.md").write_text("x", encoding="utf-8")
    first = watched_folders.add_watched(db, str(folder))
    assert first["ok"] is True
    dup = watched_folders.add_watched(db, str(folder))
    assert dup["ok"] is True and dup.get("note") == "already watched"
    assert len(watched_folders.list_watched(db)) == 1
    # Disabled folders are skipped by scan_all.
    watched_folders.set_enabled(db, first["folder"]["id"], False)
    assert watched_folders.scan_all(db, settings)["added"] == 0
    watched_folders.set_enabled(db, first["folder"]["id"], True)
    assert watched_folders.scan_all(db, settings)["added"] == 1
    # Removing the watch never deletes the documents.
    out = watched_folders.remove_watched(db, first["folder"]["id"])
    assert out["ok"] is True
    from ora_dot.documents import list_documents

    assert [d["title"] for d in list_documents(db)] == ["x"]
    assert watched_folders.list_watched(db) == []
    assert watched_folders.remove_watched(db, 999)["ok"] is False


def test_schema_v20_has_watched_folders(tmp_path):
    db, _ = _setup(tmp_path)
    row = db.query_one(
        "SELECT version FROM schema_migrations WHERE version = 20")
    assert row is not None
    cols = {r[1] for r in db.query("PRAGMA table_info(watched_folders)")}
    assert {"id", "folder", "enabled", "created_at",
            "updated_at"} <= cols


# --- API: watched folders + rewind + screenshots ---------------------------


def _authed_client(tmp_path):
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
    token = (tmp_path / "desktop-token").read_text().strip()
    return client, {**LOCAL, **LOCAL_ORIGIN, "x-ora-dot-token": token}


def test_api_watched_folders_crud_and_scan(tmp_path):
    client, auth = _authed_client(tmp_path)
    folder = tmp_path / "api-kb"
    folder.mkdir()
    (folder / "hello.md").write_text("hello world", encoding="utf-8")
    r = client.post("/api/watched-folders", json={"folder": str(folder)},
                    headers=auth)
    assert r.status_code == 200, r.text
    fid = r.json()["folder"]["id"]
    r = client.post(f"/api/watched-folders/{fid}/scan", headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["added"] == ["hello"]
    r = client.get("/api/documents", headers=auth)
    assert any(d["title"] == "hello" for d in r.json()["documents"])
    r = client.get("/api/watched-folders", headers=auth)
    assert len(r.json()["folders"]) == 1
    r = client.post(f"/api/watched-folders/{fid}/enable",
                    json={"enabled": False}, headers=auth)
    assert r.json()["folder"]["enabled"] is False
    r = client.delete(f"/api/watched-folders/{fid}", headers=auth)
    assert r.status_code == 200
    r = client.post("/api/watched-folders", json={"folder": "/no/such/dir"},
                    headers=auth)
    assert r.status_code == 400
    # Without the token the routes refuse. Clear the cookie jar
    # first: an earlier authed response sets the od_desktop cookie,
    # which would authenticate the next call by itself.
    client.cookies.clear()
    r = client.get("/api/watched-folders", headers=LOCAL)
    assert r.status_code == 401


def test_api_rewind_endpoint(tmp_path):
    client, auth = _authed_client(tmp_path)
    db = Database(tmp_path / "test.sqlite3")
    settings = Settings(data_dir=tmp_path, workdir=tmp_path)
    target = tmp_path / "rw.txt"
    target.write_text("before", encoding="utf-8")
    _approve_write(db, settings, target, "after",
                   run_id="browser-agent-3")
    r = client.post("/api/approvals/rewind",
                    json={"run_id": "browser-agent-3"}, headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["undone"] != []
    assert target.read_text() == "before"
    r = client.post("/api/approvals/rewind",
                    json={"run_id": "browser-agent-3"}, headers=auth)
    assert r.json()["undone"] == []


def test_api_screenshot_serves_png_and_refuses_traversal(tmp_path, monkeypatch):
    client, auth = _authed_client(tmp_path)
    monkeypatch.setattr(browser, "get_worker",
                        lambda s, bot_id=None: _FakeScreenshotDriver())
    r = client.post("/api/browser/screenshot", headers=auth)
    assert r.status_code == 200, r.text
    name = r.json()["filename"]
    r = client.get(f"/api/browser/screenshots/{name}", headers=auth)
    assert r.status_code == 200
    assert r.content[:8] == b"\x89PNG\r\n\x1a\n"
    r = client.get("/api/browser/screenshots/..%2Fsecret", headers=auth)
    assert r.status_code in (400, 404)
    r = client.get("/api/browser/screenshots/nope.png", headers=auth)
    assert r.status_code == 404
    r = client.get("/api/browser/screenshots", headers=auth)
    assert any(s["filename"] == name
               for s in r.json()["screenshots"])


def test_api_screen_screenshot_honest_error_on_linux(tmp_path):
    client, auth = _authed_client(tmp_path)
    r = client.post("/api/screen/screenshot", headers=auth)
    assert r.status_code == 400
    assert "Windows only" in r.json()["error"]


def test_api_browser_status_reports_headed(tmp_path):
    client, auth = _authed_client(tmp_path)
    r = client.get("/api/browser/status", headers=auth)
    assert r.status_code == 200
    assert r.json()["running"] is False
    assert r.json()["headed"] is False
