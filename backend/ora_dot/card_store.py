"""Chat cards that survive a reload (Sidebar v3, chunk 0).

A card is stored against the assistant message it belongs to, with its own
version and a small, whitelisted, secret-masked state. On reload each
message gets its cards back. A card that was still "running" when the app
went away comes back marked ``interrupted`` (stale) instead of looking
live. A vault card keeps NAMES only — never a value."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any

from . import audit, guard

CARD_VERSION = 1
KINDS = ("browser", "failure", "needs_setup", "vault",
         "memory", "documents", "inbox", "credential",
         "notes", "triggers", "plugins", "media", "proactive")
# Cards a user opens on purpose (Ctrl+K). They hold VIEW state only.
OPENABLE = ("memory", "documents", "inbox", "credential",
            "notes", "vault", "triggers", "plugins", "media")
STALE_AFTER_S = 600
MAX_STATE_BYTES = 8000
_LIVE = {"running", "queued", "pending", "awaiting_approval"}
_APPROVAL_STATES = ("pending", "approved", "rejected")
# An approval only moves forward: pending -> approved|rejected.
_APPROVAL_RANK = {"pending": 0, "approved": 1, "rejected": 1}


def _s(v, n: int) -> str:
    return str(v if v is not None else "")[:n]


def _clean_browser(state: dict) -> dict:
    out: dict = {}
    for key, n in (("task", 500), ("status", 40), ("summary", 500),
                   ("last_status", 40)):
        if key in state and state[key] is not None:
            out[key] = _s(state[key], n)
    if isinstance(state.get("run_id"), int) and not isinstance(
            state["run_id"], bool):
        out["run_id"] = state["run_id"]
    if isinstance(state.get("offered"), bool):
        out["offered"] = state["offered"]
    ap = state.get("approval")
    if isinstance(ap, dict) and isinstance(ap.get("id"), int) \
            and ap.get("state") in _APPROVAL_STATES:
        out["approval"] = {"id": ap["id"], "state": ap["state"]}
    ls = state.get("last_step")
    if isinstance(ls, dict):
        out["last_step"] = {
            "turn": ls["turn"] if isinstance(ls.get("turn"), int) else 0,
            "tool": _s(ls.get("tool"), 60), "what": _s(ls.get("what"), 200)}
    return out


def _clean_failure(state: dict) -> dict:
    f = state.get("failure")
    if not isinstance(f, dict):
        return {}
    out: dict[str, Any] = {k: _s(f.get(k), n) for k, n in (
        ("kind", 40), ("title", 300), ("detail", 500), ("safe", 300),
        ("ollama_url", 200), ("prompt", 500)) if f.get(k) is not None}
    out["attempts"] = f["attempts"] if isinstance(
        f.get("attempts"), int) and not isinstance(
        f.get("attempts"), bool) else 1
    return {"failure": out}


def _clean_needs(state: dict) -> dict:
    items = state.get("items")
    if not isinstance(items, list):
        return {}
    keep = []
    for i in items[:10]:
        if isinstance(i, dict):
            keep.append({k: _s(i.get(k), 120)
                         for k in ("service", "label", "section")
                         if i.get(k) is not None})
    return {"items": keep}


def _clean_vault(state: dict) -> dict:
    names = state.get("names")
    if not isinstance(names, list):
        return {}
    return {"names": [n[:80] for n in names if isinstance(n, str)][:50]}


def _clean_view(state: dict) -> dict:
    """Memory / Documents / Drop Inbox cards: the search word and
    nothing else. Their data is read live from the app, never copied
    into the card."""
    q = state.get("q")
    return {"q": _s(q, 100)} if isinstance(q, str) and q.strip() else {}


_CRED_SERVICE = re.compile(r"^[a-z0-9][a-z0-9.-]{0,39}$")


def _clean_credential(state: dict) -> dict:
    """Who needs what and why — never the value. A credential card
    keeps the service, the kind, a short reason and whether it was
    saved; nothing else survives, whatever is sent."""
    out: dict = {}
    svc = state.get("service")
    if isinstance(svc, str) and _CRED_SERVICE.match(svc.strip().lower()):
        out["service"] = svc.strip().lower()
    if state.get("kind") in ("pat", "token", "api_key"):
        out["kind"] = state["kind"]
    if isinstance(state.get("reason"), str) and state["reason"].strip():
        out["reason"] = _s(state["reason"].strip(), 200)
    if isinstance(state.get("saved"), bool):
        out["saved"] = state["saved"]
    c = state.get("cancelled")
    if isinstance(c, int) and not isinstance(c, bool) and 0 < c <= 9:
        out["cancelled"] = c
    if isinstance(state.get("skipped"), bool):
        out["skipped"] = state["skipped"]
    return out


def _clean_proactive(state: dict) -> dict:
    """A proactive message card: which notification, what kind, and
    the title/body Dot said. Nothing else survives."""
    out: dict = {}
    nid = state.get("notification_id")
    if isinstance(nid, int) and not isinstance(nid, bool):
        out["notification_id"] = nid
    for key, n in (("kind", 40), ("title", 300), ("body", 500)):
        if isinstance(state.get(key), str) and state[key].strip():
            out[key] = _s(state[key].strip(), n)
    return out


_CLEAN = {"browser": _clean_browser, "failure": _clean_failure,
          "needs_setup": _clean_needs, "vault": _clean_vault,
          "memory": _clean_view, "documents": _clean_view,
          "inbox": _clean_view, "credential": _clean_credential,
          "notes": _clean_view, "triggers": lambda state: {},
          "plugins": lambda state: {}, "media": _clean_view,
          "proactive": _clean_proactive}


def _prepare(settings, kind, state) -> dict | None:
    if kind not in KINDS or not isinstance(state, dict):
        return None
    cleaned = _CLEAN[kind](state)
    # Mask any secret-looking text, field by field, then size-check.
    masked = json.loads(guard.mask_secrets(settings, json.dumps(cleaned)))
    if len(json.dumps(masked)) > MAX_STATE_BYTES:
        return None
    return masked


def save_card(db, settings, conversation_id, message_id, kind,
              state) -> dict:
    clean = _prepare(settings, kind, state)
    if clean is None:
        return {"ok": False, "error": "unknown card kind or bad state"}
    row = db.query_one(
        "SELECT id FROM messages WHERE id = ? AND conversation_id = ?",
        (message_id, conversation_id))
    if row is None:
        return {"ok": False, "error": "message not in this conversation"}
    now = audit.now_iso()
    cur = db.execute(
        "INSERT INTO message_cards (conversation_id, message_id, kind, v, "
        "state, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (conversation_id, message_id, kind, CARD_VERSION,
         json.dumps(clean), now, now))
    return {"ok": True, "id": cur.lastrowid}


def _parse(ts) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(ts))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def _view(row, now: datetime) -> dict:
    try:
        state = json.loads(row["state"])
    except (TypeError, ValueError):
        state = {}
    stale = False
    if row["kind"] == "browser" and state.get("status") in _LIVE:
        then = _parse(row["updated_at"])
        if then is not None and (now - then).total_seconds() > STALE_AFTER_S:
            stale = True
            state["last_status"] = state["status"]
            state["status"] = "interrupted"
    return {"id": row["id"], "kind": row["kind"], "v": row["v"],
            "state": state, "stale": stale, "updated_at": row["updated_at"]}


def list_cards(db, conversation_id, now: str | None = None) -> dict:
    """{message_id: [card, ...]} for one conversation, oldest first."""
    moment = _parse(now) if now else None
    moment = moment or datetime.now(UTC)
    rows = db.query(
        "SELECT c.id, c.message_id, c.kind, c.v, c.state, c.updated_at "
        "FROM message_cards c JOIN messages m ON m.id = c.message_id "
        "WHERE c.conversation_id = ? ORDER BY c.id", (conversation_id,))
    out: dict = {}
    for r in rows:
        out.setdefault(r["message_id"], []).append(_view(r, moment))
    return out


def update_state(db, settings, conversation_id, card_id, patch) -> dict:
    """Merge a small patch into one card (button pending -> approved,
    last live step, status). Approvals only move forward."""
    if not isinstance(patch, dict):
        return {"ok": False, "error": "patch must be an object"}
    row = db.query_one(
        "SELECT id, kind, state FROM message_cards "
        "WHERE id = ? AND conversation_id = ?", (card_id, conversation_id))
    if row is None:
        return {"ok": False, "error": "card not found"}
    try:
        cur = json.loads(row["state"])
    except (TypeError, ValueError):
        cur = {}
    merged = {**cur, **{k: v for k, v in patch.items() if k != "approval"}}
    new_ap = patch.get("approval")
    old_ap = cur.get("approval")
    if isinstance(new_ap, dict) and (
            new_ap.get("state") not in _APPROVAL_STATES
            or not isinstance(new_ap.get("id"), int)):
        new_ap = None                       # an invented state is ignored
    if isinstance(new_ap, dict):
        keep_old = (isinstance(old_ap, dict)
                    and new_ap.get("state") in _APPROVAL_RANK
                    and old_ap.get("state") in _APPROVAL_RANK
                    and _APPROVAL_RANK[new_ap["state"]]
                    < _APPROVAL_RANK[old_ap["state"]])
        if not keep_old:
            merged["approval"] = new_ap
    clean = _prepare(settings, row["kind"], merged)
    if clean is None:
        return {"ok": False, "error": "bad state"}
    db.execute("UPDATE message_cards SET state = ?, updated_at = ? "
               "WHERE id = ?", (json.dumps(clean), audit.now_iso(), card_id))
    return {"ok": True}


def persist_from_result(db, settings, result) -> list[dict]:
    """Turn the cards a finished chat turn carries into stored cards on
    its assistant message. Best effort: a problem here never fails a
    turn. Temporary chats store nothing."""
    try:
        if not isinstance(result, dict):
            return []
        cid = result.get("conversation_id")
        if not isinstance(cid, str) or not cid or cid.startswith("tmp-"):
            return []
        want: list[tuple[str, dict]] = []
        run_id = result.get("browser_agent_run_id")
        offer = result.get("browser_agent_offer")
        if isinstance(run_id, int) and not isinstance(run_id, bool):
            want.append(("browser", {
                "task": result.get("browser_agent_task") or "",
                "run_id": run_id, "status": "running"}))
        elif isinstance(offer, dict):
            want.append(("browser", {"task": offer.get("task") or "",
                                     "offered": True}))
        if isinstance(result.get("failure"), dict):
            want.append(("failure", {"failure": result["failure"]}))
        if result.get("needs_setup"):
            want.append(("needs_setup", {"items": result["needs_setup"]}))
        for req in (result.get("credential_requests") or [])[:3]:
            if isinstance(req, dict):
                want.append(("credential", req))
        if not want:
            return []
        row = db.query_one(
            "SELECT id FROM messages WHERE conversation_id = ? AND "
            "role = 'assistant' ORDER BY id DESC LIMIT 1", (cid,))
        if row is None:
            return []
        out: list[dict] = []
        for kind, state in want:
            clean = _prepare(settings, kind, state)
            dup = db.query_one(
                "SELECT id FROM message_cards WHERE message_id = ? AND "
                "kind = ? AND state = ?",
                (row["id"], kind, json.dumps(clean)))
            if dup is not None:
                out.append({"id": dup["id"], "kind": kind})
                continue
            saved = save_card(db, settings, cid, row["id"], kind, state)
            if saved.get("ok"):
                out.append({"id": saved["id"], "kind": kind})
        return out
    except Exception:  # noqa: BLE001 — cards must never break a turn
        return []


def purge_conversation(db, conversation_id) -> None:
    db.execute("DELETE FROM message_cards WHERE conversation_id = ?",
               (conversation_id,))


def purge_from(db, conversation_id, message_id) -> None:
    db.execute("DELETE FROM message_cards WHERE conversation_id = ? AND "
               "message_id >= ?", (conversation_id, message_id))
