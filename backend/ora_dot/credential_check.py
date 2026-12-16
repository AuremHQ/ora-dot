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

from . import service_catalog
from .audit import now_iso
from .config import Settings
from .database import Database
from .http_ping import ping_get  # noqa: F401 — re-exported for catalog entries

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


def check(site: str, token: str, settings: Settings) -> dict:
    """Test one credential against its service (looked up in the
    catalog by vault site). Unknown service, no ping, or an unusable
    token -> ``untested``, and no call is made."""
    svc = service_catalog.lookup(site)
    token = token.strip() if isinstance(token, str) else ""
    if svc.ping is None or not token or len(token) > _MAX_TOKEN:
        return _result("untested")
    return _result(svc.ping(token))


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
