"""Tests for Phase 4 (connected apps): Google Calendar connector
(item 8.2 — the second connector, native route, reuses Gmail's
Google sign-in).

Live Calendar is NOT tested here — it needs Teji's Google sign-in
plus the Calendar API enabled on his Cloud project (his PC step,
like Gmail's was). The Calendar paths run against a fake transport
with canned events; the reminder poll runs against the same fake
with an injected clock.
"""

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import agent, connectors, gates, google_calendar, skills, tools
from ora_dot.config import Settings
from ora_dot.database import Database


def _settings(tmp_path: Path, **kw) -> Settings:
    s = Settings(data_dir=tmp_path / "data", workdir=tmp_path)
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def _db(tmp_path: Path) -> Database:
    return Database(tmp_path / "data" / "ora.sqlite3")


def _configured(tmp_path: Path, **kw) -> Settings:
    return _settings(
        tmp_path,
        google_client_id="cid.apps.googleusercontent.com",
        google_client_secret="test-secret", **kw)


# --- Fake Calendar transport -------------------------------------------------

def _timed(event_id, title, start, end, location="", description=""):
    return {
        "id": event_id, "summary": title,
        "start": {"dateTime": start}, "end": {"dateTime": end},
        "location": location, "description": description,
        "htmlLink": f"https://calendar.google.com/event?eid={event_id}",
    }


def _all_day(event_id, title, day, next_day):
    return {
        "id": event_id, "summary": title,
        "start": {"date": day}, "end": {"date": next_day},
        "htmlLink": f"https://calendar.google.com/event?eid={event_id}",
    }


class FakeCalendarTransport:
    """Canned Calendar API. Records creates; never touches Google."""

    def __init__(self, events=None):
        self.events = list(events or [])
        self.created = []
        self.list_urls = []

    def request(self, method, url, headers, payload):
        if method == "GET" and url.endswith("/calendars/primary"):
            return 200, {"id": "teji@example.com",
                         "summary": "teji@example.com",
                         "timeZone": "America/Toronto"}
        if method == "GET" and "/calendars/primary/events?" in url:
            self.list_urls.append(url)
            return 200, {"items": self.events}
        if method == "POST" and url.endswith("/calendars/primary/events"):
            self.created.append(payload)
            return 200, {
                "id": "evt-new",
                "summary": (payload or {}).get("summary", ""),
                "start": (payload or {}).get("start", {}),
                "end": (payload or {}).get("end", {}),
                "htmlLink": "https://calendar.google.com/event?eid=evt-new",
            }
        return 404, {"error": {"message": f"fake has no route for {url}"}}


def _calendar_service(tmp_path, transport):
    s = _configured(tmp_path)
    db = _db(tmp_path)
    google_calendar.set_fake_transport(transport)
    return s, db, google_calendar.get_service(s, db)


def _connect(db, s):
    """Store tokens so status/poll see a connected calendar."""
    google_calendar._store_tokens(s, db, "teji@example.com", {
        "access_token": "SECRET-ACCESS-123",
        "refresh_token": "SECRET-REFRESH-456",
        "expires_in": 3600})


# --- Status / connect ---------------------------------------------------------

def test_calendar_status_not_configured(tmp_path):
    s = _settings(tmp_path)
    db = _db(tmp_path)
    st = google_calendar.status(s, db)
    assert st["connector"] == "google-calendar"
    assert st["configured"] is False
    assert st["connected"] is False
    assert st["account"] is None
    assert st["setup_steps"], "must say how to set it up"
    assert any("Calendar API" in step for step in st["setup_steps"])


def test_calendar_connect_needs_oauth_client(tmp_path):
    s = _settings(tmp_path)
    started = google_calendar.start_connect(s)
    assert started["ok"] is False
    assert started["error"] == "google_calendar_not_configured"
    assert started["setup_steps"]

    s2 = _configured(tmp_path)
    started = google_calendar.start_connect(s2)
    assert started["ok"] is True, started
    assert started["auth_url"].startswith(
        "https://accounts.google.com/o/oauth2/v2/auth?")
    assert "code_challenge=" in started["auth_url"]
    # The calendar scope — and ONLY the calendar scope (least
    # privilege: no gmail scopes ride along, no full calendar).
    assert "calendar.events" in started["auth_url"]
    assert "gmail" not in started["auth_url"]
    assert "auth%2Fcalendar%22" not in started["auth_url"]
    # An unknown state is refused — no token exchange without it.
    db = _db(tmp_path)
    assert google_calendar.finish_connect(
        s2, db, code="x", state="nope")["ok"] is False


def test_calendar_tokens_encrypted_and_status_leaks_nothing(tmp_path):
    s = _configured(tmp_path)
    db = _db(tmp_path)
    _connect(db, s)
    row = db.query_one(
        "SELECT * FROM connector_tokens WHERE connector = ?",
        ("google-calendar",))
    assert row is not None
    assert "SECRET-ACCESS-123" not in row["access_token_enc"]
    assert "SECRET-REFRESH-456" not in row["refresh_token_enc"]
    loaded = google_calendar._load_tokens(s, db)
    assert loaded["access_token"] == "SECRET-ACCESS-123"
    st = google_calendar.status(s, db)
    assert st["connected"] is True
    assert st["account"] == "teji@example.com"
    assert "SECRET-ACCESS-123" not in json.dumps(st)
    assert "SECRET-REFRESH-456" not in json.dumps(st)
    gone = google_calendar.disconnect(s, db, confirm=True)
    assert gone["ok"] is False and "two confirmations" in gone["error"]
    assert google_calendar.disconnect(
        s, db, confirm=True, confirm_again=True)["ok"] is True
    assert google_calendar.status(s, db)["connected"] is False


def test_registry_calendar_is_live_not_planned(tmp_path):
    s = _settings(tmp_path)
    db = _db(tmp_path)
    entries = {c["name"]: c for c in connectors.list_connectors(s, db)}
    assert entries["google-calendar"]["status"] == "not_configured"
    assert entries["google-calendar"]["capabilities"] == ["read", "schedule"]
    assert entries["outlook-imap"]["status"] == "planned"
    _connect(db, _configured(tmp_path))
    entries = {c["name"]: c
               for c in connectors.list_connectors(_configured(tmp_path), db)}
    assert entries["google-calendar"]["status"] == "connected"
    assert entries["google-calendar"]["account"] == "teji@example.com"


# --- Service: list / create ---------------------------------------------------

def test_list_events_parses_timed_and_all_day(tmp_path):
    transport = FakeCalendarTransport(events=[
        _timed("e1", "Dentist", "2026-12-12T15:00:00-05:00",
               "2026-12-12T16:00:00-05:00", location="Clinic Road"),
        _all_day("e2", "Birthday", "2026-12-13", "2026-12-14"),
        _timed("series_20261214T140000Z", "Standup",
               "2026-12-14T09:00:00-05:00", "2026-12-14T09:15:00-05:00"),
    ])
    try:
        _, _, service = _calendar_service(tmp_path, transport)
        found = service.list_events(days_ahead=7)
        assert found["ok"], found
        events = found["events"]
        assert [e["title"] for e in events] == [
            "Dentist", "Birthday", "Standup"]
        assert events[0]["all_day"] is False
        assert events[0]["start"] == "2026-12-12T15:00:00-05:00"
        assert events[0]["location"] == "Clinic Road"
        assert events[1]["all_day"] is True
        assert events[1]["start"] == "2026-12-13"
        # The list call asks Google for expanded, ordered events.
        url = transport.list_urls[0]
        assert "singleEvents=true" in url
        assert "orderBy=startTime" in url
        assert "timeMin=" in url and "timeMax=" in url
    finally:
        google_calendar.clear_fake_transport()


def test_list_events_query_passes_through(tmp_path):
    transport = FakeCalendarTransport(events=[])
    try:
        _, _, service = _calendar_service(tmp_path, transport)
        assert service.list_events(query="dentist")["ok"] is True
        assert "q=dentist" in transport.list_urls[0]
    finally:
        google_calendar.clear_fake_transport()


def test_list_events_not_connected_is_plain(tmp_path):
    # No fake transport, no stored tokens: a plain not-connected
    # error, never invented events.
    s = _configured(tmp_path)
    db = _db(tmp_path)
    result = google_calendar.get_service(s, db).list_events()
    assert result["ok"] is False
    assert "not connected" in result["error"]


def test_create_event_timed_payload(tmp_path):
    transport = FakeCalendarTransport()
    try:
        _, _, service = _calendar_service(tmp_path, transport)
        made = service.create_event(
            "Dentist", "2026-12-12T15:00:00",
            location="Clinic Road", description="Bring the card")
        assert made["ok"], made
        assert made["event"]["id"] == "evt-new"
        payload = transport.created[0]
        assert payload["summary"] == "Dentist"
        assert payload["location"] == "Clinic Road"
        start = datetime.fromisoformat(payload["start"]["dateTime"])
        end = datetime.fromisoformat(payload["end"]["dateTime"])
        assert start.hour == 15 and start.tzinfo is not None
        # No end given: one hour by default.
        assert end - start == timedelta(hours=1)
        # No attendees ever ride along in v1 (inviting sends mail).
        assert "attendees" not in payload
    finally:
        google_calendar.clear_fake_transport()


def test_create_event_all_day_payload(tmp_path):
    transport = FakeCalendarTransport()
    try:
        _, _, service = _calendar_service(tmp_path, transport)
        made = service.create_event("Birthday", "2026-12-25")
        assert made["ok"], made
        payload = transport.created[0]
        assert payload["start"] == {"date": "2026-12-25"}
        # Google's all-day end date is exclusive: next day.
        assert payload["end"] == {"date": "2026-12-26"}
    finally:
        google_calendar.clear_fake_transport()


def test_create_event_validation(tmp_path):
    transport = FakeCalendarTransport()
    try:
        _, _, service = _calendar_service(tmp_path, transport)
        assert service.create_event("", "2026-12-12T15:00:00")["ok"] is False
        bad = service.create_event("X", "next friday-ish")
        assert bad["ok"] is False and "start" in bad["error"]
        backwards = service.create_event(
            "X", "2026-12-12T15:00:00", end="2026-12-12T14:00:00")
        assert backwards["ok"] is False
        assert transport.created == [], "nothing created on bad input"
    finally:
        google_calendar.clear_fake_transport()


# --- Chat tools + gate ----------------------------------------------------------

def test_calendar_create_is_gated_in_chat(tmp_path):
    transport = FakeCalendarTransport()
    try:
        s, db, _ = _calendar_service(tmp_path, transport)
        gate = gates.Gate.chat(run_id="r1", conversation_id="c1")
        made = tools.run_tool(db, s, "calendar_create_event", {
            "title": "Dentist", "start": "2026-12-12T15:00:00",
            "location": "Clinic Road"}, gate=gate)
        assert made["ok"] is False and "approval_id" in made, made
        assert transport.created == [], "nothing created before approval"
        approval = made["approval"]
        assert approval["tool"] == "calendar_create_event"
        # The card names the exact event: title + when + where.
        assert "Dentist" in approval["what"]
        assert "2026-12-12" in approval["what"]
        assert "Clinic Road" in approval["what"]
        result = gates.approve(
            db, s, approval["id"], actor="user",
            executor=lambda tool, args: tools.run_tool(
                db, s, tool, args, gate=gates.Gate(origin="approved")))
        assert result["ok"] is True, result
        assert result["result"]["ok"] is True
        assert len(transport.created) == 1
    finally:
        google_calendar.clear_fake_transport()


def test_calendar_list_runs_at_once_in_chat(tmp_path):
    transport = FakeCalendarTransport(events=[
        _timed("e1", "Dentist", "2026-12-12T15:00:00-05:00",
               "2026-12-12T16:00:00-05:00")])
    try:
        s, db, _ = _calendar_service(tmp_path, transport)
        gate = gates.Gate.chat(run_id="r1", conversation_id="c1")
        found = tools.run_tool(db, s, "calendar_list_events",
                               {"days_ahead": 7}, gate=gate)
        assert found["ok"] is True, found
        assert [e["title"] for e in found["events"]] == ["Dentist"]
        assert "approval_id" not in found
    finally:
        google_calendar.clear_fake_transport()


def test_calendar_create_held_in_scheduled_run(tmp_path):
    transport = FakeCalendarTransport()
    try:
        s, db, _ = _calendar_service(tmp_path, transport)
        gate = gates.Gate(origin="schedule", task_id=7)
        held = tools.run_tool(db, s, "calendar_create_event", {
            "title": "Dentist", "start": "2026-12-12T15:00:00"},
            gate=gate)
        assert held["ok"] is False, held
        assert "held_for_review" in held, held
        assert transport.created == [], (
            "a scheduled run never writes to the real calendar")
    finally:
        google_calendar.clear_fake_transport()


def test_calendar_skill_routes_and_declares_tools():
    registry = skills.load_skills()
    skill = registry["calendar-assistant"]
    assert skill.tools == ["calendar_list_events", "calendar_create_event"]
    assert skills.match_skill(
        "what is on my calendar tomorrow", registry).name == (
        "calendar-assistant")
    assert skills.match_skill(
        "add a dentist appointment to my calendar", registry).name == (
        "calendar-assistant")
    # Schedule-task keeps its own words.
    assert skills.match_skill(
        "schedule a task every day at 9", registry).name == "schedule-task"


# --- Reminders surface in chat --------------------------------------------------

def _reminder_setup(tmp_path, events):
    transport = FakeCalendarTransport(events=events)
    s = _configured(tmp_path)
    db = _db(tmp_path)
    _connect(db, s)
    google_calendar.set_fake_transport(transport)
    cid = agent.ensure_conversation(db, None, "chat", bot_id="main")
    return s, db, transport, cid


def _chat_lines(db, cid):
    return [r["content"] for r in db.query(
        "SELECT content FROM messages WHERE conversation_id = ? "
        "ORDER BY id ASC", (cid,))]


def test_reminder_due_event_lands_in_chat_once(tmp_path):
    now = datetime.now().astimezone()
    start = now + timedelta(minutes=45)
    end = start + timedelta(hours=1)
    try:
        s, db, _transport, cid = _reminder_setup(tmp_path, [
            _timed("e1", "Dentist", start.isoformat(), end.isoformat(),
                   location="Clinic Road")])
        reminded = google_calendar.poll_calendar_reminders(
            db, s, now=now)
        assert [r["event_id"] for r in reminded] == ["e1"], reminded
        lines = _chat_lines(db, cid)
        assert len(lines) == 1
        assert "Dentist" in lines[0]
        assert "45 min" in lines[0]
        assert "Clinic Road" in lines[0]
        # Second poll: the seen-set stops a duplicate line.
        assert google_calendar.poll_calendar_reminders(
            db, s, now=now) == []
        assert len(_chat_lines(db, cid)) == 1
    finally:
        google_calendar.clear_fake_transport()


def test_reminder_past_and_far_events_stay_quiet(tmp_path):
    now = datetime.now().astimezone()
    past = now - timedelta(minutes=30)
    far = now + timedelta(hours=5)
    try:
        s, db, _transport, cid = _reminder_setup(tmp_path, [
            _timed("past", "Already started", past.isoformat(),
                   (past + timedelta(hours=1)).isoformat()),
            _timed("far", "Later today", far.isoformat(),
                   (far + timedelta(hours=1)).isoformat()),
        ])
        assert google_calendar.poll_calendar_reminders(
            db, s, now=now) == []
        assert _chat_lines(db, cid) == []
    finally:
        google_calendar.clear_fake_transport()


def test_reminder_all_day_today_only(tmp_path):
    now = datetime.now().astimezone()
    today = now.date()
    tomorrow = today + timedelta(days=1)
    try:
        s, db, _transport, cid = _reminder_setup(tmp_path, [
            _all_day("bday", "Birthday", today.isoformat(),
                     tomorrow.isoformat()),
            _all_day("trip", "Trip", tomorrow.isoformat(),
                     (tomorrow + timedelta(days=1)).isoformat()),
        ])
        reminded = google_calendar.poll_calendar_reminders(
            db, s, now=now)
        assert [r["event_id"] for r in reminded] == ["bday"], reminded
        lines = _chat_lines(db, cid)
        assert len(lines) == 1 and "Birthday" in lines[0]
        assert "all day" in lines[0]
    finally:
        google_calendar.clear_fake_transport()


def test_reminder_not_connected_is_silent(tmp_path):
    transport = FakeCalendarTransport(events=[
        _timed("e1", "Dentist",
               (datetime.now().astimezone()
                + timedelta(minutes=10)).isoformat(),
               (datetime.now().astimezone()
                + timedelta(hours=1)).isoformat())])
    try:
        s = _configured(tmp_path)
        db = _db(tmp_path)  # no token row: not connected
        google_calendar.set_fake_transport(transport)
        assert google_calendar.poll_calendar_reminders(db, s) == []
        assert transport.list_urls == [], "no API call when disconnected"
    finally:
        google_calendar.clear_fake_transport()


def test_migration_v23_calendar_reminders_table(tmp_path):
    db = _db(tmp_path)
    tables = {r[0] for r in db.query(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert "calendar_reminders" in tables
    assert db.query_one(
        "SELECT version FROM schema_migrations WHERE version = 23")
    # Opening the same database again is safe.
    db2 = Database(tmp_path / "data" / "ora.sqlite3")
    assert db2.query_one(
        "SELECT version FROM schema_migrations WHERE version = 23")


# --- API routes -----------------------------------------------------------------

def _client(tmp_path):
    from fastapi.testclient import TestClient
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


def test_api_calendar_status_and_list(tmp_path):
    client = _client(tmp_path)
    r = client.get("/api/connectors")
    assert r.status_code == 200, r.text
    names = {c["name"]: c["status"] for c in r.json()["connectors"]}
    assert names["google-calendar"] == "not_configured"
    assert names["outlook-imap"] == "planned"
    r = client.get("/api/connectors/google-calendar/status")
    assert r.status_code == 200
    assert r.json()["connected"] is False
    assert r.json()["setup_steps"]


def test_api_calendar_events_list_and_gated_create(tmp_path):
    transport = FakeCalendarTransport(events=[
        _timed("e1", "Dentist", "2026-12-12T15:00:00-05:00",
               "2026-12-12T16:00:00-05:00")])
    google_calendar.set_fake_transport(transport)
    try:
        client = _client(tmp_path)
        r = client.get("/api/connectors/google-calendar/events")
        assert r.status_code == 200, r.text
        assert [e["title"] for e in r.json()["events"]] == ["Dentist"]
        r = client.post("/api/connectors/google-calendar/events", json={
            "title": "Dentist", "start": "2026-12-12T15:00:00"})
        assert r.status_code == 200, r.text
        data = r.json()
        assert data.get("needs_approval") is True, data
        assert transport.created == []
        approval_id = data["approval_id"]
        r = client.post(f"/api/approvals/{approval_id}/approve", json={})
        assert r.status_code == 200, r.text
        assert r.json()["result"]["ok"] is True, r.text
        assert len(transport.created) == 1
    finally:
        google_calendar.clear_fake_transport()
