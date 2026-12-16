"""CV-1: test a credential when it is saved.

One function, ``check(site, token, settings)``, returns
``{"status", "message"}`` where status is one of:

  works         the service accepted the token
  expired       the service said 401 (token expired / revoked / wrong)
  insufficient  the service said 403 (token lacks a permission)
  network       we could not reach the service, or it failed (5xx)
  untested      no test is known for this service (or no usable token)

The message is a FIXED sentence per status — nothing from the service's
reply and never the token is copied into it, so it is safe to show, log
and audit. The token is sent only as a Bearer header to the service's
own API host. ``record`` stores status + message (no secret) per
site + account so the vault list can show it later.
"""

from . import github
from .audit import now_iso
from .config import Settings
from .database import Database

_MAX_TOKEN = 4000

MESSAGES = {
    "works": "Token works ✓",
    "expired": "Expired ✗ — the service rejected this token (401). "
               "Make a new one and save it again.",
    "insufficient": "Permission insufficient — the service refused (403). "
                    "Give the token Metadata, Contents and Pull requests "
                    "= Read, and approve it for the organisation.",
    "network": "Network ✗ — could not reach the service just now. The "
               "token is saved; it was not tested.",
    "untested": "Saved — no automatic test exists for this service yet.",
}

# Statuses where the TOKEN is the problem (flag it); a network failure
# says nothing about the token.
FLAGGED = ("expired", "insufficient")


def _result(status: str) -> dict:
    return {"status": status, "message": MESSAGES[status],
            "flagged": status in FLAGGED}


def _github(token: str) -> dict:
    transport = github._FAKE_TRANSPORT or github._HttpxTransport()
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "Authorization": f"Bearer {token}",
    }
    try:
        status, _data = transport.request(
            "GET", f"{github.API_BASE}/user", headers, None)
    except Exception:  # noqa: BLE001 — a failed call is data
        return _result("network")
    if status == 200:
        return _result("works")
    if status == 401:
        return _result("expired")
    if status == 403:
        return _result("insufficient")
    return _result("network")


# site -> tester. CV-5 grows this into the service catalog.
_TESTERS = {"github.com": _github}


def check(site: str, token: str, settings: Settings) -> dict:
    tester = _TESTERS.get((site or "").strip().lower())
    token = token.strip() if isinstance(token, str) else ""
    if tester is None or not token or len(token) > _MAX_TOKEN:
        return _result("untested")
    return tester(token)


def record(db: Database, site: str, account_id: str, result: dict) -> None:
    """Remember the last test of one saved credential (no secret)."""
    db.execute(
        "INSERT INTO credential_status (site, account_id, status, "
        "message, checked_at) VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(site, account_id) DO UPDATE SET "
        "status = excluded.status, message = excluded.message, "
        "checked_at = excluded.checked_at",
        (site, account_id, result["status"], result["message"],
         now_iso()))
