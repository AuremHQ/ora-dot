"""Google Calendar connector (Dot v2, lane G — item 8.2, Phase 4).

The second connector, native route, reusing Gmail's Google sign-in:
the SAME user-owned Google Cloud desktop-app OAuth client
(``ORA_DOT_GOOGLE_CLIENT_ID`` / ``ORA_DOT_GOOGLE_CLIENT_SECRET``)
and the same Google account. Calendar gets its own connector row
and its own consent for calendar scopes — Google grants scopes per
token, so a second consent is how this works; one shared
gmail+calendar token would force existing Gmail users to re-consent
and couple the two connectors' lifecycles (disconnect Gmail = lose
Calendar). The one new setup step vs Gmail: enable the **Google
Calendar API** on the same Cloud project. Nothing new to paste.

Scope is least-privilege for read + schedule:
``calendar.events`` (read and create/edit events). No full
``calendar`` (calendar management/sharing), no ACL scopes. Dot
exposes no delete tool and no attendees in v1 — deleting an event
and inviting people (which sends email) each need the user's
explicit go first.

Tokens are stored exactly like Gmail's: vault-encrypted in
``connector_tokens``, never in code, never in a log, never in an
API response. Creating an event is a change on the user's real
calendar: the chat tool ``calendar_create_event`` and the API's
create route both go through the approval gate, and a scheduled
run holds it for review instead of executing it. Reads run at
once inside a user request, like any read.

Chat is the surface (Teji's rule): the bot reads/creates events
through chat tools, and an upcoming event appears in chat on its
own — ``poll_calendar_reminders`` posts one line into the main
bot's thread before an event starts (lead time + poll cadence are
config, defaults 60 min / 5 min). No settings page to watch.

Live Calendar needs the user's Google sign-in, which this build
cannot do: the live path is exercised here only against a fake
transport in tests (see tests/test_google_calendar.py).

The OAuth/token code mirrors gmail.py on purpose instead of
extracting a shared base: refactoring the one live connector in
the same phase that adds the second risks Gmail for a cosmetic
win. Extract once two connectors prove the shape.
"""

import asyncio
import base64
import hashlib
import json
import secrets
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path

import httpx

from . import audit, vault
from .config import Settings
from .database import Database

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API_BASE = "https://www.googleapis.com/calendar/v3"
PRIMARY_URL = f"{API_BASE}/calendars/primary"
SCOPES = [
    "https://www.googleapis.com/auth/calendar.events",
]
CONNECTOR = "google-calendar"
_STATE_TTL_SECONDS = 600
_TOKEN_LEEWAY_SECONDS = 60
_DESCRIPTION_CAP = 500

# One-time OAuth states: state -> {verifier, created_at}. In-memory
# only (single-process desktop app); a restart invalidates a pending
# connect, which is the safe direction.
_PENDING: dict[str, dict] = {}

# Test hook (tests only): a fake Calendar transport. When set, the
# service skips real token loading and talks to the fake instead —
# no network, no Google account. Never set in production code.
_FAKE_TRANSPORT = None


def set_fake_transport(transport) -> None:
    global _FAKE_TRANSPORT
    _FAKE_TRANSPORT = transport


def clear_fake_transport() -> None:
    global _FAKE_TRANSPORT
    _FAKE_TRANSPORT = None


def _redirect_uri(settings: Settings) -> str:
    return (f"http://127.0.0.1:{settings.port}"
            f"/api/connectors/google-calendar/callback")


def is_configured(settings: Settings) -> bool:
    return bool(settings.google_client_id and settings.google_client_secret)


def setup_steps(settings: Settings) -> list[str]:
    return [
        ("Calendar reuses Gmail's Google sign-in — the same Google "
         "Cloud project and the same desktop-app OAuth client."),
        ("In that project at console.cloud.google.com, enable the "
         "Google Calendar API (Gmail needed the Gmail API; Calendar "
         "needs this one too)."),
        ("If Gmail is not set up yet: create OAuth credentials "
         "(Desktop app) and put the client ID and secret in this "
         "PC's environment or local.env as ORA_DOT_GOOGLE_CLIENT_ID "
         "and ORA_DOT_GOOGLE_CLIENT_SECRET, then restart Dot."),
        ("Come back here and press Connect — Google's own sign-in "
         "page opens and asks for calendar access; Dot never sees "
         "your Google password."),
    ]


def status(settings: Settings, db: Database) -> dict:
    """Public Calendar status — account + expiry only, never a token."""
    row = db.query_one(
        "SELECT account_email, scopes, token_expires_at FROM "
        "connector_tokens WHERE connector = ?", (CONNECTOR,))
    return {
        "connector": CONNECTOR,
        "configured": is_configured(settings),
        "connected": row is not None,
        "account": row["account_email"] if row else None,
        "scopes": json.loads(row["scopes"]) if row and row["scopes"] else [],
        "token_expires_at": row["token_expires_at"] if row else None,
        "setup_steps": [] if is_configured(settings) else setup_steps(settings),
    }


def start_connect(settings: Settings) -> dict:
    """Begin OAuth: return Google's auth URL (PKCE, one-time state)."""
    if not is_configured(settings):
        return {"ok": False, "error": "google_calendar_not_configured",
                "setup_steps": setup_steps(settings)}
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode("ascii")).digest()
    ).decode("ascii").rstrip("=")
    state = secrets.token_urlsafe(32)
    _PENDING[state] = {"verifier": verifier, "at": time.time()}
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": _redirect_uri(settings),
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    query = httpx.QueryParams(params)
    return {"ok": True, "auth_url": f"{AUTH_URL}?{query}",
            "state": state,
            "note": "Sign in on Google's own page. Dot never sees "
                    "your Google password."}


def finish_connect(settings: Settings, db: Database, code: str,
                   state: str) -> dict:
    """Exchange the OAuth code for tokens and store them encrypted."""
    pending = _PENDING.pop(state, None)
    if pending is None:
        return {"ok": False,
                "error": "unknown or expired sign-in — press Connect again"}
    if time.time() - pending["at"] > _STATE_TTL_SECONDS:
        return {"ok": False,
                "error": "sign-in expired — press Connect again"}
    if not code:
        return {"ok": False, "error": "Google sent no code"}
    try:
        resp = httpx.post(TOKEN_URL, data={
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "code": code,
            "code_verifier": pending["verifier"],
            "grant_type": "authorization_code",
            "redirect_uri": _redirect_uri(settings),
        }, timeout=30)
    except httpx.HTTPError as e:
        return {"ok": False, "error": f"could not reach Google: {e}"}
    if resp.status_code >= 400:
        return {"ok": False,
                "error": f"Google refused the sign-in (HTTP {resp.status_code})"}
    tokens = resp.json()
    if not tokens.get("access_token"):
        return {"ok": False, "error": "Google sent no access token"}
    account = _fetch_account(tokens["access_token"])
    _store_tokens(settings, db, account, tokens)
    return {"ok": True, "connected": True, "account": account}


def _fetch_account(access_token: str) -> str | None:
    """The primary calendar's id IS the account email — and reading
    it proves the token works against the Calendar API."""
    try:
        resp = httpx.get(PRIMARY_URL, headers={
            "Authorization": f"Bearer {access_token}"}, timeout=30)
        if resp.status_code == 200:
            return resp.json().get("id")
    except httpx.HTTPError:
        pass
    return None


def _store_tokens(settings: Settings, db: Database, account: str | None,
                  tokens: dict) -> None:
    data_dir = Path(settings.data_dir)
    access_enc = vault.encrypt_secret(data_dir, tokens["access_token"])
    refresh_enc = (vault.encrypt_secret(data_dir, tokens["refresh_token"])
                   if tokens.get("refresh_token") else None)
    expires_at = int(time.time()) + int(tokens.get("expires_in", 3600))
    existing = db.query_one(
        "SELECT id, refresh_token_enc FROM connector_tokens "
        "WHERE connector = ?", (CONNECTOR,))
    # Google only sends a refresh token on the first consent — keep
    # the old one when a refresh does not return a new one.
    if refresh_enc is None and existing is not None:
        refresh_enc = existing["refresh_token_enc"]
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    if existing is None:
        db.execute(
            "INSERT INTO connector_tokens (connector, account_email, "
            "access_token_enc, refresh_token_enc, token_expires_at, "
            "scopes, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (CONNECTOR, account or "", access_enc, refresh_enc or "",
             expires_at, json.dumps(SCOPES), now))
    else:
        db.execute(
            "UPDATE connector_tokens SET account_email = ?, "
            "access_token_enc = ?, refresh_token_enc = ?, "
            "token_expires_at = ?, scopes = ?, updated_at = ? "
            "WHERE connector = ?",
            (account or "", access_enc, refresh_enc or "", expires_at,
             json.dumps(SCOPES), now, CONNECTOR))


def _load_tokens(settings: Settings, db: Database) -> dict | None:
    row = db.query_one(
        "SELECT * FROM connector_tokens WHERE connector = ?", (CONNECTOR,))
    if row is None:
        return None
    data_dir = Path(settings.data_dir)
    try:
        access = vault.decrypt_secret(data_dir, row["access_token_enc"])
        refresh = (vault.decrypt_secret(data_dir, row["refresh_token_enc"])
                   if row["refresh_token_enc"] else None)
    except ValueError:
        return None
    return {"access_token": access, "refresh_token": refresh,
            "expires_at": row["token_expires_at"],
            "account": row["account_email"]}


def disconnect(settings: Settings, db: Database, *,
               confirm: bool = False, confirm_again: bool = False) -> dict:
    """Forget the Calendar connection (delete stored tokens).
    Deleting under v2 rule 4 needs two confirmations. Gmail's
    connection is a separate row and is untouched."""
    if not (confirm and confirm_again):
        return {"ok": False,
                "error": "disconnecting Google Calendar needs two "
                         "confirmations — confirm once, then confirm "
                         "again ('are you sure?')"}
    db.execute("DELETE FROM connector_tokens WHERE connector = ?",
               (CONNECTOR,))
    return {"ok": True, "disconnected": CONNECTOR}


class _HttpxTransport:
    """The real Calendar transport: one httpx call per request."""

    def request(self, method: str, url: str, headers: dict,
                payload: dict | None) -> tuple[int, dict]:
        try:
            resp = httpx.request(method, url, headers=headers,
                                 json=payload, timeout=30)
        except httpx.HTTPError as e:
            raise ConnectionError(
                f"could not reach Google Calendar: {e}") from e
        try:
            data = resp.json()
        except ValueError:
            data = {"raw": resp.text[:500]}
        return resp.status_code, data


def _public_event(item: dict) -> dict:
    start = item.get("start") or {}
    end = item.get("end") or {}
    all_day = "date" in start
    return {
        "id": item.get("id", ""),
        "title": item.get("summary") or "(no title)",
        "start": start.get("date") if all_day else start.get("dateTime", ""),
        "end": end.get("date") if all_day else end.get("dateTime", ""),
        "all_day": all_day,
        "location": item.get("location") or "",
        "description": (item.get("description") or "")[:_DESCRIPTION_CAP],
        "html_link": item.get("htmlLink") or "",
    }


def _parse_when(value: str) -> tuple[datetime | None, bool]:
    """Parse a model/user time string. Returns (moment, all_day).

    A date-only string ("2026-12-25") is an all-day event. A naive
    date-time gets the PC's local timezone. (None, False) when the
    string names neither."""
    text = (value or "").strip()
    if not text:
        return None, False
    try:
        day = datetime.strptime(text, "%Y-%m-%d")
        return day, True
    except ValueError:
        pass
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None, False
    if moment.tzinfo is None:
        # A naive date-time is the PC's local wall-clock time.
        moment = moment.astimezone()
    return moment, False


class GoogleCalendarService:
    """Calendar calls for one (settings, db). ``transport`` is
    injected by tests; production always uses the httpx transport +
    the stored encrypted tokens. Every method returns {"ok": ...} —
    never raises for a Google-side failure."""

    def __init__(self, settings: Settings, db: Database,
                 transport=None):
        self._settings = settings
        self._db = db
        self._transport = transport or _FAKE_TRANSPORT or _HttpxTransport()

    def _auth_headers(self) -> dict:
        """Authorisation headers, refreshing the token when needed.

        Returns headers, or ({"ok": False, "error": ...}) when
        Calendar is not connected. The fake transport (tests) skips
        tokens."""
        if _FAKE_TRANSPORT is not None and self._transport is _FAKE_TRANSPORT:
            return {"Authorization": "Bearer fake-test-token"}
        tokens = _load_tokens(self._settings, self._db)
        if tokens is None:
            return {"ok": False,
                    "error": "Google Calendar not connected — connect "
                             "your Google account in the Connectors "
                             "pane first"}
        if tokens["expires_at"] and tokens["expires_at"] - _TOKEN_LEEWAY_SECONDS <= int(time.time()):
            refreshed = self._refresh(tokens)
            if refreshed is not None:
                tokens = refreshed
            else:
                return {"ok": False,
                        "error": "Google Calendar sign-in expired — "
                                 "reconnect in the Connectors pane"}
        return {"Authorization": f"Bearer {tokens['access_token']}"}

    def _refresh(self, tokens: dict) -> dict | None:
        if not tokens.get("refresh_token"):
            return None
        try:
            resp = httpx.post(TOKEN_URL, data={
                "client_id": self._settings.google_client_id,
                "client_secret": self._settings.google_client_secret,
                "refresh_token": tokens["refresh_token"],
                "grant_type": "refresh_token",
            }, timeout=30)
        except httpx.HTTPError:
            return None
        if resp.status_code >= 400:
            return None
        _store_tokens(self._settings, self._db, tokens.get("account"),
                      resp.json())
        return _load_tokens(self._settings, self._db)

    def _call(self, method: str, path: str,
              payload: dict | None = None,
              params: dict | None = None) -> dict:
        headers = self._auth_headers()
        if isinstance(headers, dict) and headers.get("ok") is False:
            return headers
        url = f"{API_BASE}{path}"
        if params:
            url += "?" + str(httpx.QueryParams(params))
        try:
            code, data = self._transport.request(
                method, url, headers, payload)
        except ConnectionError as e:
            return {"ok": False, "error": str(e)}
        if code == 401 and _FAKE_TRANSPORT is None:
            # Token died mid-call: refresh once and retry once.
            tokens = _load_tokens(self._settings, self._db)
            refreshed = self._refresh(tokens) if tokens else None
            if refreshed is None:
                return {"ok": False,
                        "error": "Google Calendar sign-in expired — "
                                 "reconnect in the Connectors pane"}
            headers = {"Authorization": f"Bearer {refreshed['access_token']}"}
            try:
                code, data = self._transport.request(
                    method, url, headers, payload)
            except ConnectionError as e:
                return {"ok": False, "error": str(e)}
        if code >= 400:
            detail = data.get("error", {}).get("message", "") if isinstance(
                data.get("error"), dict) else str(data)[:300]
            return {"ok": False,
                    "error": f"Google Calendar refused (HTTP {code}): "
                             f"{detail}"}
        return {"ok": True, "data": data}

    def list_events(self, days_ahead: int = 7, query: str = "",
                    max_results: int = 25,
                    now: datetime | None = None) -> dict:
        """Upcoming events on the primary calendar, soonest first.
        Recurring series expand to occurrences (singleEvents)."""
        now = now or datetime.now().astimezone()
        try:
            days = max(1, min(60, int(days_ahead or 7)))
            limit = max(1, min(50, int(max_results or 25)))
        except (TypeError, ValueError):
            return {"ok": False,
                    "error": "days_ahead and max_results must be "
                             "whole numbers"}
        params = {
            "timeMin": now.isoformat(),
            "timeMax": (now + timedelta(days=days)).isoformat(),
            "singleEvents": "true",
            "orderBy": "startTime",
            "maxResults": limit,
        }
        if (query or "").strip():
            params["q"] = query.strip()
        listed = self._call("GET", "/calendars/primary/events",
                            params=params)
        if not listed.get("ok"):
            return listed
        return {"ok": True, "events": [
            _public_event(item)
            for item in (listed["data"].get("items") or [])]}

    def create_event(self, title: str, start: str, end: str = "",
                     description: str = "", location: str = "") -> dict:
        """Create one event on the primary calendar. A change — the
        caller gates it (approval card in chat, approved create in
        the API). No attendees in v1: inviting people sends email."""
        title = (title or "").strip()
        if not title:
            return {"ok": False, "error": "event needs a title"}
        start_moment, all_day = _parse_when(start)
        if start_moment is None:
            return {"ok": False,
                    "error": "event start must be an ISO date-time "
                             "like '2026-12-12T15:00:00' (or a date "
                             f"like '2026-12-25' for all day), got "
                             f"'{start}'"}
        if all_day:
            end_moment, end_all_day = _parse_when(end) if end else (None, True)
            if end and (end_moment is None or not end_all_day):
                return {"ok": False,
                        "error": "an all-day event's end must be a "
                                 "date like '2026-12-26'"}
            # Google's all-day end date is exclusive.
            end_day = (end_moment.date() if end_moment
                       else start_moment.date() + timedelta(days=1))
            if end_day <= start_moment.date():
                return {"ok": False,
                        "error": "event end must be after its start"}
            payload = {
                "summary": title,
                "start": {"date": start_moment.date().isoformat()},
                "end": {"date": end_day.isoformat()},
            }
        else:
            if end:
                end_moment, end_all_day = _parse_when(end)
                if end_moment is None or end_all_day:
                    return {"ok": False,
                            "error": "event end must be an ISO "
                                     "date-time like "
                                     "'2026-12-12T16:00:00'"}
            else:
                end_moment = start_moment + timedelta(hours=1)
            if end_moment <= start_moment:
                return {"ok": False,
                        "error": "event end must be after its start"}
            payload = {
                "summary": title,
                "start": {"dateTime": start_moment.isoformat()},
                "end": {"dateTime": end_moment.isoformat()},
            }
        if (description or "").strip():
            payload["description"] = description.strip()
        if (location or "").strip():
            payload["location"] = location.strip()
        created = self._call("POST", "/calendars/primary/events",
                             payload=payload)
        if not created.get("ok"):
            return created
        return {"ok": True, "event": _public_event(created["data"])}


def get_service(settings: Settings, db: Database,
                transport=None) -> GoogleCalendarService:
    return GoogleCalendarService(settings, db, transport=transport)


# --- Upcoming-event reminders surface in chat ---------------------------------
#
# Teji's rule: it works automatically and shows in chat when needed.
# The poll (beside the Gmail poll in the lifespan) lists events
# starting soon and posts ONE assistant line per due event into the
# main bot's thread. The calendar_reminders table (v23) is the
# seen-set: record FIRST, then surface, so a surfacing failure
# never double-reminds (the trigger pattern). Past events never
# remind — Dot closed through the start means no stale line on
# reopen. Not connected = silent no-op, no API call at all.

def _reminder_due(event: dict, now: datetime, lead_minutes: int) -> bool:
    if event.get("all_day"):
        # All-day: remind on its day, never the night before.
        try:
            day = datetime.strptime(event["start"], "%Y-%m-%d").date()
        except (ValueError, TypeError):
            return False
        return day == now.date()
    start, _ = _parse_when(event.get("start") or "")
    if start is None:
        return False
    return now < start <= now + timedelta(minutes=lead_minutes)


def _reminder_line(event: dict, now: datetime) -> str:
    title = event.get("title") or "(no title)"
    if event.get("all_day"):
        return f"Calendar: '{title}' is today (all day)."
    start, _ = _parse_when(event.get("start") or "")
    when = start.astimezone(now.tzinfo)
    minutes = max(1, round((start - now).total_seconds() / 60))
    clock = when.strftime("%I:%M %p").lstrip("0")
    day = "today" if when.date() == now.date() else when.strftime("%a %d %b")
    line = (f"Calendar: '{title}' starts at {clock} {day} "
            f"(in {minutes} min)")
    if event.get("location"):
        line += f" — {event['location']}"
    return line + "."


def _surface_reminder(db: Database, line: str) -> None:
    """One line into the main bot's chat — its most recent active
    conversation, or a fresh Calendar thread (the Phase 2
    _surface_in_chat shape). Deferred imports: agent imports tools,
    tools imports this module — no new top-level cycle edge."""
    from . import agent, projects

    try:
        rows = projects.list_conversations(db, state="active",
                                           bot_id="main")
    except ValueError:
        rows = []
    if rows:
        conversation_id = rows[0]["id"]
    else:
        conversation_id = agent.ensure_conversation(
            db, None, "Calendar", bot_id="main")
    agent.save_message(db, conversation_id, "assistant", line)


def poll_calendar_reminders(db: Database, settings: Settings,
                            service=None,
                            now: datetime | None = None) -> list[dict]:
    """One reminder sweep. Returns the reminders posted
    ([{event_id, title, start}]). Silent no-op when Calendar is
    not connected."""
    if not status(settings, db)["connected"]:
        return []
    now = now or datetime.now().astimezone()
    lead = max(5, min(1440, int(
        getattr(settings, "calendar_reminder_lead_minutes", 60) or 60)))
    service = service or get_service(settings, db)
    # Look a little past the lead window so an all-day event today
    # and a timed event just inside the window are both in the list.
    found = service.list_events(days_ahead=2, max_results=50, now=now)
    if not found.get("ok"):
        return []
    reminded: list[dict] = []
    for event in found.get("events") or []:
        if not _reminder_due(event, now, lead):
            continue
        seen = db.query_one(
            "SELECT id FROM calendar_reminders WHERE event_id = ? "
            "AND event_start = ? LIMIT 1",
            (event["id"], event["start"]))
        if seen is not None:
            continue
        # Record FIRST: the seen-set row means this occurrence
        # never reminds twice, even if surfacing fails below.
        db.execute(
            "INSERT INTO calendar_reminders (event_id, event_start, "
            "detail, reminded_at) VALUES (?, ?, ?, ?)",
            (event["id"], event["start"],
             (event.get("title") or "")[:500], audit.now_iso()))
        line = _reminder_line(event, now)
        try:
            _surface_reminder(db, line)
        except Exception:  # noqa: BLE001 — surfacing never breaks the poll
            audit.log_event(
                db, actor="calendar", kind="connector",
                action="calendar_reminder_surface_failed",
                target=event["id"], detail="", status="error")
            continue
        audit.log_event(
            db, actor="calendar", kind="connector",
            action="calendar_reminder", target=event["id"],
            detail=(event.get("title") or "")[:200], status="ok")
        reminded.append({"event_id": event["id"],
                         "title": event.get("title") or "",
                         "start": event["start"]})
    return reminded


async def calendar_reminder_loop(app, poll_seconds: int = 300) -> None:
    """Every poll interval, sweep for due event reminders. Started
    by the app lifespan only when the scheduler is enabled. A
    failed sweep never kills the loop — the next interval tries
    again, and the failure is silent (Calendar not connected is
    the normal case on a fresh install)."""
    while True:
        try:
            poll_calendar_reminders(app.state.db, app.state.settings)
        except asyncio.CancelledError:
            raise
        except (sqlite3.Error, IndexError, AttributeError):
            pass
        await asyncio.sleep(poll_seconds)


_LOOP_TASK = None


def start_calendar_reminder_loop(app, poll_seconds: int = 300):
    """Start the loop once; return the running task when one already
    exists in this process (a second caller shares it)."""
    global _LOOP_TASK
    if _LOOP_TASK is not None and not _LOOP_TASK.done():
        return _LOOP_TASK
    _LOOP_TASK = asyncio.create_task(
        calendar_reminder_loop(app, poll_seconds=poll_seconds))
    return _LOOP_TASK


def stop_calendar_reminder_loop(task) -> None:
    """Cancel the loop task the lifespan started, and clear the
    process guard — but only when the task being stopped IS the
    recorded one."""
    global _LOOP_TASK
    if task is not None:
        task.cancel()
    if _LOOP_TASK is task:
        _LOOP_TASK = None
