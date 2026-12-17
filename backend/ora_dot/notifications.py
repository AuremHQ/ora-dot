"""Desktop toasts + quiet hours (Dot v2 lane H, items 7.8 + 7.11,
presentation guide spec 6 + spec 22, Week 3, G35).

The guide's rules, exactly:

- A toast is a low-priority confirm of something just done. NEVER
  an error in a toast, NEVER a decision in a toast — notify()
  refuses the 'error' and 'decision' kinds outright, and a failed
  job notifies nothing at all.
- OS notification (Windows toast) ONLY when Dot is in the
  background AND a long task finished or an approval waits. Never
  duplicate what is already on screen. The backend cannot see the
  window, so it only records the row (os_eligible = 1); the
  frontend fires the OS toast, and only when document.hidden.
- G35: the OS notification is a Windows toast via WinRT — NEVER the
  browser Notification API. Dot is a desktop app, not a web page:
  no `new Notification(`, no Notification.requestPermission,
  anywhere in this repo. The WinRT call runs through PowerShell on
  Windows only (os.name == "nt"); anywhere else it is a plain
  no-op that says "not-windows".
- Quiet hours 22:00–08:00 local by default, except a blocker: an
  approval wait (kind 'approval') is the one thing that breaks
  through, because it blocks Dot's work. Everything else is held
  and shown when quiet hours end — never dropped.
- One off-switch: notifications_enabled. Off means notify() records
  nothing and fires nothing.
- Permission (spec 22): NEVER asked at launch. After the FIRST long
  task completes, the app asks once: "Dot can notify you when a job
  finishes. [Allow] [Not now]". OS toasts fire only when the
  permission is "allowed". "Not now" records "denied" — the user
  can re-allow it in Settings; the ask never nags on every job.
- OS notification deep-links to the exact thread: the WinRT toast
  carries launch=<Dot URL>?conversation=<thread_id> when the row
  has one. Tapping it opens Dot in the browser; selecting that
  exact thread from the URL is follow-on work (lane D's deep links,
  item 11.16) — the link opens Dot, it does not yet jump to the
  thread. Stated plainly here, not oversold.

Nothing here sends anything anywhere: the toast is local, the rows
are local. Title/body are plain text, never a secret.
"""

import os
import re
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape as _xml_escape

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from . import access
from .audit import now_iso
from .database import Database, row_to_dict
from .profile import get_preference, set_preference

# The AppUserModelID the Windows toast is filed under. The installer
# must one day register a Start-menu shortcut with this same ID —
# until then a Windows toast may be swallowed silently, and the
# in-app toast is the delivery that always shows.
TOAST_AUMID = "ORA.Dot"

_QH_ENABLED_KEY = "quiet_hours_enabled"
_QH_START_KEY = "quiet_hours_start"
_QH_END_KEY = "quiet_hours_end"
_QH_DEFAULT_START = "22:00"
_QH_DEFAULT_END = "08:00"
_NOTIFICATIONS_ENABLED_KEY = "notifications_enabled"
_PERMISSION_KEY = "notification_permission"
_PERMISSION_ASKED_KEY = "notification_permission_asked"

# Kinds notify() refuses outright (spec 6): an error is never a
# toast, and a decision is never a toast — the one sanctioned
# exception is the permission ask itself, which the frontend
# renders, not notify().
_FORBIDDEN_KINDS = {"error", "decision"}

# Long jobs whose completion may trigger the permission ask and
# which are eligible for an OS toast when Dot is backgrounded.
_LONG_TASK_KINDS = {"task", "download"}


# ---------------------------------------------------------------------------
# Quiet hours (7.11) + the off-switch + the permission
# ---------------------------------------------------------------------------

def _parse_hhmm(value: str | None) -> tuple[int, int] | None:
    """'22:00' -> (22, 0). Anything else -> None (never raise)."""
    if not isinstance(value, str):
        return None
    m = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$").match(value.strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


def get_quiet_hours(db: Database) -> dict:
    """The stored quiet-hours settings, with defaults filled in when
    a key was never set. A stored value that is not a valid HH:MM is
    returned as-is — quiet_hours_active() treats it as "not quiet",
    so a corrupt setting can never silently swallow notifications."""
    enabled = get_preference(db, _QH_ENABLED_KEY, "0") == "1"
    start = get_preference(db, _QH_START_KEY, _QH_DEFAULT_START)
    end = get_preference(db, _QH_END_KEY, _QH_DEFAULT_END)
    return {"enabled": enabled, "start": start, "end": end}


def set_quiet_hours(db: Database, enabled: bool | None = None,
                    start: str | None = None,
                    end: str | None = None) -> dict:
    """Store quiet-hours settings. A bad HH:MM time is rejected, not
    stored — a stored value the checker cannot read would silently
    change when Dot stays quiet. Returns {"ok": True, ...} or an
    error dict."""
    if start is not None and _parse_hhmm(start) is None:
        return {"ok": False,
                "error": f"bad quiet-hours start time: {start!r} "
                         "(use HH:MM, 24-hour, e.g. 22:00)"}
    if end is not None and _parse_hhmm(end) is None:
        return {"ok": False,
                "error": f"bad quiet-hours end time: {end!r} "
                         "(use HH:MM, 24-hour, e.g. 08:00)"}
    if enabled is not None:
        set_preference(db, _QH_ENABLED_KEY, "1" if enabled else "0")
    if start is not None:
        set_preference(db, _QH_START_KEY, start.strip())
    if end is not None:
        set_preference(db, _QH_END_KEY, end.strip())
    return {"ok": True, "quiet_hours": get_quiet_hours(db)}


def quiet_hours_active(db: Database, now: datetime | None = None) -> bool:
    """True when quiet hours are enabled AND `now` (local time) falls
    inside them. Handles the overnight wrap (22:00–08:00): active
    when now >= start OR now < end. A stored value that cannot be
    parsed means "not quiet" — Dot must never swallow a notification
    because of a bad setting; it notifies instead."""
    qh = get_quiet_hours(db)
    if not qh["enabled"]:
        return False
    start = _parse_hhmm(qh["start"])
    end = _parse_hhmm(qh["end"])
    if start is None or end is None:
        return False
    now = now or datetime.now()
    now_minutes = now.hour * 60 + now.minute
    start_minutes = start[0] * 60 + start[1]
    end_minutes = end[0] * 60 + end[1]
    if start_minutes == end_minutes:
        # A zero-length window means "never quiet", not "always".
        return False
    if start_minutes < end_minutes:
        return start_minutes <= now_minutes < end_minutes
    return now_minutes >= start_minutes or now_minutes < end_minutes


def notifications_enabled(db: Database) -> bool:
    """The one off-switch (spec 6): on by default, off means
    notify() records nothing and fires nothing."""
    return get_preference(db, _NOTIFICATIONS_ENABLED_KEY, "1") == "1"


def set_notifications_enabled(db: Database, enabled: bool) -> None:
    set_preference(db, _NOTIFICATIONS_ENABLED_KEY,
                   "1" if enabled else "0")


def get_notification_permission(db: Database) -> dict:
    """OS-notification permission (spec 22): "unset" until the user
    answers the ask, then "allowed" or "denied". permission_asked
    records that the ask was shown once — it is never asked twice."""
    permission = get_preference(db, _PERMISSION_KEY, "unset")
    if permission not in ("unset", "allowed", "denied"):
        permission = "unset"
    asked = get_preference(db, _PERMISSION_ASKED_KEY, "0") == "1"
    return {"permission": permission, "permission_asked": asked}


def set_notification_permission(db: Database, permission: str) -> dict:
    """Store the permission answer. Only the three real values are
    accepted; anything else is rejected, not stored."""
    if permission not in ("unset", "allowed", "denied"):
        return {"ok": False,
                "error": f"bad notification permission: {permission!r}"}
    set_preference(db, _PERMISSION_KEY, permission)
    return {"ok": True, **get_notification_permission(db)}


def mark_permission_asked(db: Database) -> None:
    set_preference(db, _PERMISSION_ASKED_KEY, "1")


def permission_ask_due(db: Database) -> bool:
    """True when the ask (spec 22) should be shown: the permission
    is still unset, the ask has never been shown, and a finished
    long job is sitting unread. The frontend shows the ask after
    that job's toast — never at launch, never twice."""
    perm = get_notification_permission(db)
    if perm["permission"] != "unset" or perm["permission_asked"]:
        return False
    if not notifications_enabled(db):
        return False
    row = db.query_one(
        "SELECT id FROM notifications WHERE long_task = 1 AND read = 0"
        " LIMIT 1")
    return row is not None


def get_notification_settings(db: Database) -> dict:
    """Everything the Settings card shows, in one object."""
    return {
        "quiet_hours": get_quiet_hours(db),
        "notifications_enabled": notifications_enabled(db),
        **get_notification_permission(db),
        "permission_ask_due": permission_ask_due(db),
    }


# ---------------------------------------------------------------------------
# Windows toast via WinRT (G35) — Windows only, never the browser API
# ---------------------------------------------------------------------------

def build_toast_xml(title: str, body: str, launch: str | None = None) -> str:
    """The WinRT toast XML for one notification. Pure function, so
    tests can check the exact payload without touching Windows.
    Title/body/launch are XML-escaped — a notification must never
    break the XML or inject markup. `launch` is the deep link the
    toast opens when tapped (the Dot URL with ?conversation=…);
    without it the toast opens nothing."""
    title = _xml_escape(str(title or ""))[:200]
    body = _xml_escape(str(body or ""))[:500]
    launch_attr = (
        f' launch="{_xml_escape(launch)}"' if launch else "")
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f"<toast{launch_attr}>\n"
        "  <visual>\n"
        "    <binding template=\"ToastGeneric\">\n"
        f"      <text>{title}</text>\n"
        f"      <text>{body}</text>\n"
        "    </binding>\n"
        "  </visual>\n"
        "</toast>\n"
    )


_TOAST_PS1 = f"""\
param([string]$XmlPath)
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
$doc = New-Object Windows.Data.Xml.Dom.XmlDocument
$doc.LoadFromFile($XmlPath)
$toast = [Windows.UI.Notifications.ToastNotification]::new($doc)
$notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("{TOAST_AUMID}")
$notifier.Show($toast)
"""


def send_windows_toast(title: str, body: str, launch: str | None = None,
                       runner=None) -> dict:
    """Fire one native Windows toast via WinRT (G35). Returns
    {"ok": True, "delivered_via": "windows"} or {"ok": False,
    "reason": ...}.

    On a non-Windows machine this is a plain no-op — {"ok": False,
    "reason": "not-windows"} — so the caller can fall back to the
    in-app toast without pretending a native toast fired. The XML
    travels in a temp file, never on a command line, so a
    title/body with quotes or newlines cannot break out of it.
    `runner` is injectable for tests (defaults to subprocess.run).
    """
    if os.name != "nt":
        return {"ok": False, "reason": "not-windows"}
    runner = runner or subprocess.run
    try:
        with tempfile.TemporaryDirectory(prefix="dot-toast-") as tmp:
            xml_path = Path(tmp) / "toast.xml"
            ps1_path = Path(tmp) / "toast.ps1"
            xml_path.write_text(build_toast_xml(title, body, launch),
                                encoding="utf-8")
            ps1_path.write_text(_TOAST_PS1, encoding="utf-8")
            r = runner(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                 "-File", str(ps1_path), str(xml_path)],
                capture_output=True, text=True, timeout=30,
                # No visible console: a toast must not flash a
                # PowerShell window on the user's desktop.
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        if getattr(r, "returncode", 1) != 0:
            return {"ok": False,
                    "reason": "powershell failed: "
                              f"{str(getattr(r, 'stderr', ''))[:200]}"}
        return {"ok": True, "delivered_via": "windows"}
    except Exception as e:  # noqa: BLE001 — a failed toast must not raise
        return {"ok": False, "reason": f"toast failed: {e}"}


def deep_link(base_url: str, thread_id: str | None) -> str | None:
    """The URL a tapped OS toast opens: Dot with the exact thread.
    None when there is no thread to link to (a scheduled task, a
    download) — the toast then opens nothing."""
    if not thread_id:
        return None
    return f"{base_url.rstrip('/')}/?conversation={thread_id}"


# ---------------------------------------------------------------------------
# notify() — the one place finished work announces itself
# ---------------------------------------------------------------------------

def _public(row: dict) -> dict:
    return {
        "id": row["id"],
        "kind": row["kind"],
        "title": row["title"],
        "body": row["body"],
        "created_at": row["created_at"],
        "read": bool(row["read"]),
        "delivered_via": row["delivered_via"],
        "suppressed_quiet_hours": bool(row["suppressed_quiet_hours"]),
        "thread_id": row.get("thread_id") or "",
        "os_eligible": bool(row.get("os_eligible") or 0),
        "blocker": bool(row.get("blocker") or 0),
        "job_key": row.get("job_key") or "",
        "job_state": row.get("job_state") or "done",
        "long_task": bool(row.get("long_task") or 0),
    }


def notify(db: Database, kind: str, title: str, body: str = "",
           thread_id: str | None = None, os_eligible: bool = False,
           blocker: bool = False, job_key: str = "",
           job_state: str = "done", long_task: bool = False,
           chat_post: bool = True) -> dict:
    """Record a notification. The row IS the delivery of record;
    the Windows toast is fired later, by the frontend, only when Dot
    is in the background (see send_os_toast) — notify() itself never
    fires one, so it can never duplicate what is on screen.

    - kind 'error' or 'decision' raises ValueError: NEVER an error
      in a toast, NEVER a decision in a toast (spec 6). Callers with
      a failure simply do not call notify().
    - kind 'approval' is OS-only: it is the approval-wait
      notification (a blocker, os_eligible), and the in-app
      ToastCenter never renders it — the approval card is already on
      screen, and duplicating it as a toast would be noise.
    - The off-switch: notifications disabled means no row, no toast.
    - Quiet hours hold the row (delivered_via 'held') unless this
      is a blocker, which breaks through. A held row is never
      dropped — the app shows it when quiet hours end.
    - job_key groups one job's toasts so the frontend mutates a
      single toast in place ("Downloading…" → "Downloaded") instead
      of stacking a second one. job_state 'working' marks a toast
      that must stay until the job finishes.
    """
    kind = (kind or "info").strip() or "info"
    if kind in _FORBIDDEN_KINDS:
        raise ValueError(
            f"kind {kind!r} is never a toast (spec 6: never an error, "
            "never a decision)")
    if not notifications_enabled(db):
        return {"ok": False, "disabled": True}
    title = (title or "").strip() or "(no title)"
    body = (body or "").strip()
    if kind == "approval":
        # An approval wait is always a blocker and always OS-eligible.
        blocker, os_eligible = True, True
    held = quiet_hours_active(db) and not blocker
    if kind == "approval":
        delivered_via, suppressed = "pending", 0
    elif held:
        delivered_via, suppressed = "held", 1
    else:
        delivered_via, suppressed = "in-app", 0
    cur = db.execute(
        "INSERT INTO notifications (kind, title, body, created_at, read,"
        " delivered_via, suppressed_quiet_hours, thread_id, os_eligible,"
        " blocker, job_key, job_state, long_task)"
        " VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?)",
        (kind, title, body, now_iso(), delivered_via, suppressed,
         thread_id or "", 1 if os_eligible else 0, 1 if blocker else 0,
         job_key or "", job_state,
         1 if (long_task or kind in _LONG_TASK_KINDS) else 0),
    )
    row = db.query_one(
        "SELECT * FROM notifications WHERE id = ?", (cur.lastrowid,))
    note = _public(row_to_dict(row))
    # Chunk 7: Dot speaks first in the chat. Held rows wait for
    # quiet hours to end (release_held, on list); approvals and
    # working toasts never post (their card/toast is on screen).
    if not held and chat_post:
        try:
            from . import proactive

            proactive.post(db, note)
        except Exception:  # noqa: BLE001, S110 — row is delivery of record
            pass
    return note


def mark_job_read(db: Database, job_key: str) -> None:
    """Mark every unread notification of one job read — used when
    the job's decision is made (an approval decided, a download
    superseded), so a stale toast never lingers after its moment
    has passed."""
    if not job_key:
        return
    db.execute(
        "UPDATE notifications SET read = 1 WHERE job_key = ? AND read = 0",
        (job_key,))


def retract_notification(db: Database, job_key: str) -> None:
    """Silently drop a job's in-progress ("Working…") toast — used
    when the job FAILS. The error itself is never toasted (spec 6),
    so the working toast just goes away; the failure is visible
    where the job was started (Profile → Model downloads) and in
    the audit log. A no-op when no working toast exists."""
    if not job_key:
        return
    db.execute(
        "UPDATE notifications SET read = 1 WHERE job_key = ?"
        " AND job_state = 'working' AND read = 0",
        (job_key,))


def list_notifications(db: Database, unread_only: bool = False,
                       limit: int = 100) -> list[dict]:
    """Newest first. `unread_only` is what the in-app ToastCenter
    polls; held rows are included — the frontend hides them while
    quiet hours are active and shows them after."""
    sql = "SELECT * FROM notifications"
    params: list = []
    if unread_only:
        sql += " WHERE read = 0"
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(max(1, min(int(limit), 500)))
    try:
        from . import proactive

        proactive.release_held(db)
    except Exception:  # noqa: BLE001, S110 — held release retries on next list
        pass
    rows = db.query(sql, tuple(params))
    return [_public(row_to_dict(r)) for r in rows]


def mark_read(db: Database, notification_id: int) -> dict:
    """Mark one notification read (the user dismissed its toast).
    Returns {"ok": True, "notification": ...} or an error dict."""
    row = db.query_one(
        "SELECT * FROM notifications WHERE id = ?", (notification_id,))
    if row is None:
        return {"ok": False,
                "error": f"notification {notification_id} not found"}
    db.execute("UPDATE notifications SET read = 1 WHERE id = ?",
               (notification_id,))
    row = db.query_one(
        "SELECT * FROM notifications WHERE id = ?", (notification_id,))
    return {"ok": True, "notification": _public(row_to_dict(row))}


def send_os_toast(db: Database, base_url: str, notification_id: int,
                  toast_runner=None) -> dict:
    """Fire the OS toast for one notification row — the ONLY place a
    Windows toast fires. The caller is the frontend, which calls
    this only when Dot is in the background (document.hidden), so
    the toast never duplicates the screen.

    Refused (with the reason, not a crash) when: the row does not
    exist or is already read, the off-switch is off, the permission
    is not "allowed", the row is not OS-eligible, or quiet hours are
    active and the row is not a blocker. On success the row is
    marked delivered_via 'windows' — and on Linux the attempt
    honestly reports "not-windows" instead of pretending."""
    row = db.query_one(
        "SELECT * FROM notifications WHERE id = ?", (notification_id,))
    if row is None:
        return {"ok": False,
                "error": f"notification {notification_id} not found"}
    note = _public(row_to_dict(row))
    if note["read"]:
        return {"ok": False, "error": "notification already read"}
    if not notifications_enabled(db):
        return {"ok": False, "error": "notifications are switched off"}
    if get_notification_permission(db)["permission"] != "allowed":
        return {"ok": False,
                "error": "OS notifications are not allowed yet — answer "
                         "the ask after the first long job"}
    if not note["os_eligible"]:
        return {"ok": False,
                "error": "this notification is not OS-eligible"}
    if quiet_hours_active(db) and not note["blocker"]:
        return {"ok": False,
                "error": "quiet hours are on — held until they end"}
    result = send_windows_toast(
        note["title"], note["body"],
        launch=deep_link(base_url, note["thread_id"] or None),
        runner=toast_runner)
    if not result.get("ok"):
        return {"ok": False, "reason": result.get("reason"),
                "notification": note}
    db.execute("UPDATE notifications SET delivered_via = 'windows'"
               " WHERE id = ?", (notification_id,))
    row = db.query_one(
        "SELECT * FROM notifications WHERE id = ?", (notification_id,))
    return {"ok": True, "notification": _public(row_to_dict(row))}


# ---------------------------------------------------------------------------
# HTTP endpoints
# ---------------------------------------------------------------------------

notifications_router = APIRouter()


def _db(request: Request) -> Database:
    return request.app.state.db


def _settings(request: Request):
    return request.app.state.settings


@notifications_router.get("/api/notifications")
def get_notifications(request: Request, unread_only: bool = False,
                      limit: int = 100):
    """Unread notifications for the in-app ToastCenter, plus whether
    quiet hours are active right now (the frontend hides held rows
    while they are, and shows them after) and whether the permission
    ask is due (spec 22)."""
    db = _db(request)
    return {
        "notifications": list_notifications(db, unread_only=unread_only,
                                            limit=limit),
        "quiet_hours_active": quiet_hours_active(db),
        "settings": get_notification_settings(db),
    }


@notifications_router.post("/api/notifications/{notification_id}/read")
def read_notification(notification_id: int, request: Request):
    result = mark_read(_db(request), notification_id)
    if not result.get("ok"):
        return JSONResponse(result, status_code=404)
    return result


@notifications_router.post("/api/notifications/{notification_id}/os-toast")
def os_toast_notification(notification_id: int, request: Request):
    """Fire the OS (WinRT) toast for one notification. Called by the
    frontend ONLY when Dot is in the background — the backend
    enforces the rest (permission, quiet hours, eligibility).
    Desktop-only: a paired phone cannot make this PC pop toasts."""
    if not access.is_desktop(request):
        return JSONResponse(
            {"ok": False,
             "error": "OS toasts are only possible on this computer"},
            status_code=403,
        )
    result = send_os_toast(_db(request), _settings(request).base_url,
                           notification_id)
    if not result.get("ok"):
        status = 404 if "not found" in str(
            result.get("error", "")) else 400
        return JSONResponse(result, status_code=status)
    return result


@notifications_router.post("/api/notifications/test")
def test_notification(request: Request):
    """Send a test notification — the user taps "Send a test toast"
    in Profile and sees exactly what a finished task will look like.
    Desktop-only: a paired phone cannot make this PC pop toasts."""
    if not access.is_desktop(request):
        return JSONResponse(
            {"ok": False,
             "error": "test toasts are only possible on this computer"},
            status_code=403,
        )
    db = _db(request)
    note = notify(db, "test", "Dot test toast",
                  "If you can see this, finished-task toasts work.")
    return {"ok": True, "notification": note}


@notifications_router.post("/api/notifications/permission-asked")
def permission_asked_endpoint(request: Request):
    """Record that the permission ask was shown once (spec 22) — it
    is never asked twice."""
    if not access.is_desktop(request):
        return JSONResponse(
            {"ok": False,
             "error": "this is only possible on this computer"},
            status_code=403,
        )
    mark_permission_asked(_db(request))
    return {"ok": True, **get_notification_permission(_db(request))}


class NotificationSettingsUpdate(BaseModel):
    enabled: bool | None = None
    start: str | None = None
    end: str | None = None
    notifications_enabled: bool | None = None
    permission: str | None = None


@notifications_router.get("/api/notifications/settings")
def get_notification_settings_endpoint(request: Request):
    return get_notification_settings(_db(request))


@notifications_router.put("/api/notifications/settings")
def set_notification_settings_endpoint(
        body: NotificationSettingsUpdate, request: Request):
    if not access.is_desktop(request):
        return JSONResponse(
            {"ok": False,
             "error": "notification settings are only possible on this computer"},
            status_code=403,
        )
    db = _db(request)
    if (body.enabled is not None or body.start is not None
            or body.end is not None):
        result = set_quiet_hours(db, enabled=body.enabled,
                                 start=body.start, end=body.end)
        if not result.get("ok"):
            return JSONResponse(result, status_code=400)
    if body.notifications_enabled is not None:
        set_notifications_enabled(db, body.notifications_enabled)
    if body.permission is not None:
        result = set_notification_permission(db, body.permission)
        if not result.get("ok"):
            return JSONResponse(result, status_code=400)
    return {"ok": True, **get_notification_settings(db)}
