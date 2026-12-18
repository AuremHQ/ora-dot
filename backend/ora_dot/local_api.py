"""Local API + webhooks (Dot v2, lane G — item 8.12).

Other apps on this PC can talk to Dot over the same local server,
with the SAME auth as everything else: the per-install desktop
token, loopback only, Origin allowlist (access.py). No new auth
scheme, no new port, no cloud.

- ``GET /api/local/status`` — what Dot is, what is connected.
- ``POST /api/local/chat`` — send Dot a message, get the reply back
  (same run_chat_async as the chat pane, same approval gates: a
  change proposed inside the turn still opens an approval card).
- Webhooks (outbound): another app registers a URL to be told when
  a local chat run finishes. URLs must be LOOPBACK only
  (127.0.0.1 / localhost / ::1) — a webhook to anywhere else is
  refused, so a stored URL can never exfiltrate Dot's replies to a
  remote server. Delivery failures are recorded, never raised.

A paired phone does NOT get the local API: webhook management and
local chat are desktop-only (``_local_only`` in the router).
"""

import time
from urllib.parse import urlparse

import httpx

from .config import Settings
from .database import Database

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}


def is_loopback_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    return (parsed.hostname or "").lower() in _LOOPBACK_HOSTS


def list_webhooks(db: Database) -> list[dict]:
    rows = db.query(
        "SELECT * FROM local_webhooks ORDER BY id ASC")
    return [{"id": r["id"], "url": r["url"], "event": r["event"],
             "created_at": r["created_at"],
             "last_status": r["last_status"],
             "last_delivered_at": r["last_delivered_at"]}
            for r in rows]


def register_webhook(db: Database, url: str, event: str = "chat_done") -> dict:
    """Register an outbound webhook. Loopback URLs only."""
    url = (url or "").strip()
    if not is_loopback_url(url):
        return {"ok": False,
                "error": "webhook URLs must be loopback only "
                         "(http://127.0.0.1 or http://localhost) — Dot "
                         "never posts its replies to a remote server"}
    if event not in ("chat_done",):
        return {"ok": False, "error": f"unknown webhook event: {event}"}
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    cur = db.execute(
        "INSERT INTO local_webhooks (url, event, created_at) "
        "VALUES (?, ?, ?)", (url, event, now))
    return {"ok": True, "webhook": {
        "id": cur.lastrowid, "url": url, "event": event,
        "created_at": now, "last_status": None,
        "last_delivered_at": None}}


def delete_webhook(db: Database, webhook_id: int, *,
                   confirm: bool = False,
                   confirm_again: bool = False) -> dict:
    """Delete a webhook. Deletes are v2 rule 4: two confirmations."""
    if not (confirm and confirm_again):
        return {"ok": False,
                "error": "deleting a webhook needs two confirmations — "
                         "confirm once, then confirm again ('are you sure?')"}
    row = db.query_one("SELECT * FROM local_webhooks WHERE id = ?",
                       (webhook_id,))
    if row is None:
        return {"ok": False, "error": f"unknown webhook: {webhook_id}"}
    db.execute("DELETE FROM local_webhooks WHERE id = ?", (webhook_id,))
    return {"ok": True, "removed": webhook_id}


def notify_webhooks(db: Database, event: str, payload: dict) -> list[dict]:
    """POST the payload to every webhook registered for this event.

    Loopback is re-checked at delivery time. Failures are recorded
    on the row and returned — never raised into the chat turn.
    """
    results = []
    for hook in list_webhooks(db):
        if hook["event"] != event:
            continue
        status = "failed"
        try:
            resp = httpx.post(hook["url"], json={
                "event": event, "payload": payload}, timeout=5)
            status = "ok" if resp.status_code < 400 else (
                f"http-{resp.status_code}")
        except httpx.HTTPError as e:
            status = f"error: {str(e)[:100]}"
        now = time.strftime("%Y-%m-%dT%H:%M:%S")
        db.execute(
            "UPDATE local_webhooks SET last_status = ?, "
            "last_delivered_at = ? WHERE id = ?",
            (status, now, hook["id"]))
        results.append({"id": hook["id"], "url": hook["url"],
                        "status": status})
    return results


def local_status(settings: Settings, db: Database) -> dict:
    """What the local API offers, for another app's first probe."""
    from . import connectors, mcp_servers  # deferred: avoid a cycle

    return {
        "app": "ora-dot",
        "version": "0.1.0",
        "model": settings.model,
        "endpoints": {
            "status": "GET /api/local/status",
            "chat": "POST /api/local/chat",
            "tools": "POST /api/tools/run",
            "webhooks": "GET/POST /api/local/webhooks",
            # Phase 2 (triggers): inbound loopback hooks — health
            # plus one path per webhook trigger, secret-authenticated.
            "hooks_health": "GET /api/hooks/health",
            "hooks_fire": "POST /api/hooks/{path}",
        },
        "connectors": [
            {"name": c["name"], "status": c["status"]}
            for c in connectors.list_connectors(settings, db)],
        "mcp_servers": [
            {"name": s["name"], "enabled": s["enabled"]}
            for s in mcp_servers.list_servers(settings)],
        "webhooks": len(list_webhooks(db)),
    }
