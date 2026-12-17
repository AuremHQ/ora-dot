"""Persistence Phase 1: write-through artifacts + search honesty.

Root cause this fixes: a list/plan/decision made in chat was only
saved when the user explicitly asked, so it vanished with the chat
summary; and a failed store scan was reported as "zero results" —
blindness dressed as absence. Both destroyed trust.

Rules (Phase 1 only; recovery/inventory/metric are later phases):
- Every assistant output is classified at birth: ``ephemeral``,
  ``artifact`` (exactly six types), or ``ambiguous``.
- Artifact -> written to the notes store AND one index note
  (topic + date + source conversation + store path) in the same
  turn, both read back before success is claimed. Never claim a
  save without that proof.
- Ambiguous -> a one-line "save this?" prompt, never a silent write.
- Ephemeral (chit-chat) -> nothing saved, no index line.
- Every search returns FOUND / NOT_FOUND_COMPLETE /
  SEARCH_INCOMPLETE. A failed scan names the store and the error
  and is NEVER reported as not-found.
"""

import hashlib
import re

from . import chat_history, documents, notes
from .audit import now_iso
from .database import Database

ARTIFACT_TYPES = {
    "list", "plan", "decision", "link-set", "reference", "work-summary",
}

_BULLET = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+\S", re.MULTILINE)
_URL = re.compile(r"https?://\S+")
_STEP = re.compile(r"^\s*(?:step|phase|phase|चरण)\s*\d+\s*[:.)-]", re.IGNORECASE | re.MULTILINE)
_DECISION = re.compile(
    r"^\s*(?:decision|decided|final decision|फैसला|nirnay)\s*[:\-]",
    re.IGNORECASE | re.MULTILINE)
_PLAN_WORD = re.compile(r"\b(?:plan|roadmap|yojana)\b", re.IGNORECASE)
_SUMMARY_WORD = re.compile(
    r"^\s*(?:work summary|summary of (?:work|changes)|kaam ka summary)\b",
    re.IGNORECASE | re.MULTILINE)
_REFERENCE_WORD = re.compile(r"^\s*(?:references?|sources?|sandarbh)\s*[:\-]",
                             re.IGNORECASE | re.MULTILINE)

_BODY_MAX = 20000  # notes store limit; longer artifacts truncate loudly


def classify_output(text: str) -> dict:
    """Classify one assistant output at birth.

    Returns {"kind": "ephemeral"|"artifact"|"ambiguous",
    "artifact_type": one of ARTIFACT_TYPES or None}.
    Only clear artifact shapes auto-save; anything structured but
    unclear is ambiguous (prompt), plain talk is ephemeral.
    """
    text = (text or "").strip()
    if not text:
        return {"kind": "ephemeral", "artifact_type": None}
    bullets = len(_BULLET.findall(text))
    urls = len(_URL.findall(text))
    steps = len(_STEP.findall(text))

    if _DECISION.search(text):
        return {"kind": "artifact", "artifact_type": "decision"}
    if steps >= 3 or (steps >= 2 and _PLAN_WORD.search(text)):
        return {"kind": "artifact", "artifact_type": "plan"}
    if _SUMMARY_WORD.search(text) and bullets >= 2:
        return {"kind": "artifact", "artifact_type": "work-summary"}
    if _REFERENCE_WORD.search(text) and urls >= 1:
        return {"kind": "artifact", "artifact_type": "reference"}
    if urls >= 2 and bullets <= urls + 1:
        return {"kind": "artifact", "artifact_type": "link-set"}
    if bullets >= 3:
        return {"kind": "artifact", "artifact_type": "list"}
    # Structured or long but not clearly one of the six: ask, don't guess.
    if bullets == 2 or (len(text) > 600 and "\n" in text):
        return {"kind": "ambiguous", "artifact_type": None}
    return {"kind": "ephemeral", "artifact_type": None}


def _topic_of(text: str, artifact_type: str) -> str:
    for line in text.splitlines():
        line = line.strip().lstrip("#").strip()
        if line:
            return line[:120]
    return artifact_type


def write_through(db: Database, text: str, conversation_id: str = "") -> dict:
    """Classify and, for artifacts, save store entry + index entry now.

    Both writes are read back; success is only claimed with that
    proof. Same content twice = already_saved (no duplicate notes).
    """
    text = (text or "").strip()
    verdict = classify_output(text)
    if verdict["kind"] == "ephemeral":
        return {"status": "ephemeral", "artifact_type": None}
    if verdict["kind"] == "ambiguous":
        return {
            "status": "ambiguous", "artifact_type": None,
            "save_prompt": "Ye save karna hai? Bol do to note bana dunga.",
        }
    artifact_type = verdict["artifact_type"]
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    existing = notes.search_notes(db, f"artifact-hash:{digest}")
    for hit in existing:
        if f"artifact-hash:{digest}" in (hit.get("tags") or ""):
            return {"status": "already_saved", "artifact_type": artifact_type,
                    "note_id": hit["id"]}
    topic = _topic_of(text, artifact_type)
    body = text
    if len(body) > _BODY_MAX:
        body = body[:_BODY_MAX - 60] + "\n[truncated: pura text chat me hai]"
    saved = notes.create_note(
        db, title=f"[{artifact_type}] {topic}", body=body,
        tags=f"artifact, artifact:{artifact_type}, artifact-hash:{digest}")
    if not saved.get("ok"):
        return {"status": "save_failed", "artifact_type": artifact_type,
                "error": saved.get("error", "note write failed")}
    note_id = saved["note"]["id"]
    if notes.get_note(db, note_id) is None:
        return {"status": "save_failed", "artifact_type": artifact_type,
                "error": "store write not confirmed on read-back"}
    date = now_iso()[:10]
    index = notes.create_note(
        db, title=f"[artifact-index] {topic}",
        body=(f"topic: {topic}\ndate: {date}\n"
              f"source_conversation_id: {conversation_id}\n"
              f"store_path: notes/{note_id}\n"
              f"artifact_type: {artifact_type}\n"
              f"artifact-hash:{digest}"),
        tags="artifact-index")
    if not index.get("ok") or notes.get_note(db, index["note"]["id"]) is None:
        return {"status": "save_failed", "artifact_type": artifact_type,
                "note_id": note_id,
                "error": "index write not confirmed on read-back"}
    return {"status": "saved", "artifact_type": artifact_type,
            "note_id": note_id, "index_id": index["note"]["id"],
            "date": date, "topic": topic}


def _default_stores(db: Database) -> dict:
    def _notes(query):
        return [{"store": "notes", "id": m["id"], "title": m["title"],
                 "snippet": m["snippet"]}
                for m in notes.search_notes(db, query)]

    def _documents(query):
        return [{"store": "documents", "id": m.get("id"),
                 "title": m.get("title", ""),
                 "snippet": str(m.get("snippet", ""))[:300]}
                for m in documents.search_documents(db, query)]

    def _chats(query):
        found = chat_history.search_conversations(db, query, limit=5)
        if not found.get("ok"):
            raise RuntimeError(found.get("error", "chat search failed"))
        return [{"store": "chats",
                 "id": m.get("conversation_id"),
                 "title": m.get("title", ""),
                 "snippet": str(m.get("snippet", ""))[:300]}
                for m in found["matches"]]

    return {"notes": _notes, "documents": _documents, "chats": _chats}


def search_all(db: Database, query: str, stores: dict | None = None) -> dict:
    """Honest search across stores. Exactly one of three statuses;
    a failed scan is SEARCH_INCOMPLETE, never NOT_FOUND."""
    stores = stores if stores is not None else _default_stores(db)
    matches, scanned, failed = [], [], []
    for name, scan in stores.items():
        try:
            hits = scan(query)
        except Exception as exc:  # noqa: BLE001 — a scan failure is data, reported loud
            failed.append({"store": name,
                           "error": f"{type(exc).__name__}: {exc}"[:300]})
            continue
        scanned.append(name)
        matches.extend(hits or [])
    if failed:
        return {"status": "SEARCH_INCOMPLETE", "reliable": False,
                "matches": matches, "scanned": scanned, "failed": failed,
                "note": "result unreliable: kuch store scan nahi hue"}
    if matches:
        return {"status": "FOUND", "reliable": True, "matches": matches,
                "scanned": scanned, "failed": []}
    return {"status": "NOT_FOUND_COMPLETE", "reliable": True,
            "matches": [], "scanned": scanned, "failed": []}


STORE_INVENTORY = ["notes", "documents", "chats"]
_RECOVERY_QUESTION = (
    "Ye kis app me bana tha aur kis date ke aas-paas? "
    "(which app, around which date)")


def _audit_write_events(db: Database, query: str) -> list[dict]:
    """Audit write-events matching the query topic. Raises on scan
    failure so the caller can report INCONCLUSIVE, never absence."""
    tokens = [t for t in re.split(r"\W+", (query or "").lower()) if len(t) > 2]
    rows = db.query(
        "SELECT id, ts, kind, action, target, detail, status"
        " FROM audit_events WHERE status = 'ok'"
        " AND (kind = 'persistence' OR action IN"
        " ('write_through', 'save', 'create', 'delete'))"
        " ORDER BY id DESC LIMIT 200")
    events = []
    for row in rows:
        event = dict(row)
        haystack = f"{event.get('target', '')} {event.get('detail', '')}".lower()
        if tokens and sum(t in haystack for t in tokens) >= max(1, len(tokens) - 1):
            events.append(event)
    return events


def recover(db: Database, query: str, stores: dict | None = None) -> dict:
    """Phase 2 recovery protocol: fixed order, honest confidence.

    1. Stores from the inventory (hardcoded until Phase 3).
    2. Search each store (Phase 1 honest statuses).
    3. Not found -> audit write-events for that topic.
    4. Confidence: FOUND | LIKELY_NEVER_PERSISTED (complete scan,
       no audit write-event: chat-only) | INCONCLUSIVE (any scan
       failed, or audit says it WAS written but store is empty) |
       CONFIRMED_ABSENT (complete scan + audit delete-event).
    5. Not found -> exactly one targeted question (app + date).
    A failed scan is NEVER confirmed absence.
    """
    result = search_all(db, query, stores=stores)
    base = {"query": query, "stores": list(STORE_INVENTORY),
            "matches": result["matches"], "scanned": result["scanned"],
            "failed": result["failed"], "reliable": result["reliable"],
            "audit_write_events": [], "question": None}
    if result["status"] == "FOUND":
        return {**base, "status": "FOUND", "confidence": "FOUND"}
    base["question"] = _RECOVERY_QUESTION
    if result["status"] == "SEARCH_INCOMPLETE":
        return {**base, "status": "SEARCH_INCOMPLETE",
                "confidence": "INCONCLUSIVE"}
    try:
        events = _audit_write_events(db, query)
    except Exception as exc:  # noqa: BLE001 — audit scan failure is data
        return {**base, "status": "SEARCH_INCOMPLETE", "reliable": False,
                "failed": [{"store": "audit",
                            "error": f"{type(exc).__name__}: {exc}"[:300]}],
                "confidence": "INCONCLUSIVE"}
    base["audit_write_events"] = events
    if any(e["action"] == "delete" for e in events):
        return {**base, "status": "NOT_FOUND_COMPLETE",
                "confidence": "CONFIRMED_ABSENT"}
    if events:
        # Audit says it was written, store is empty: data-loss shape
        # (Phase 3 raises the incident) — never "never persisted".
        return {**base, "status": "NOT_FOUND_COMPLETE",
                "confidence": "INCONCLUSIVE"}
    return {**base, "status": "NOT_FOUND_COMPLETE",
            "confidence": "LIKELY_NEVER_PERSISTED"}


def honest_store_result(store: str, matches: list) -> dict:
    """Wrap one store's successful scan in the honest status shape."""
    return {
        "ok": True, "matches": matches,
        "search_status": "FOUND" if matches else "NOT_FOUND_COMPLETE",
        "scanned": [store], "failed": [], "reliable": True,
    }


def honest_store_failure(store: str, exc: Exception) -> dict:
    """One store scan blew up: SEARCH_INCOMPLETE, never zero results."""
    return {
        "ok": False, "matches": [],
        "search_status": "SEARCH_INCOMPLETE", "reliable": False,
        "scanned": [], "failed": [{"store": store,
                                    "error": f"{type(exc).__name__}: {exc}"[:300]}],
        "error": f"{store} scan fail hua, result unreliable hai",
    }
