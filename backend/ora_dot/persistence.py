"""Persistence Phases 1-4: write-through, recovery, inventory, metric.

Root cause this fixes: a list/plan/decision made in chat was only
saved when the user explicitly asked, so it vanished with the chat
summary; and a failed store scan was reported as "zero results" —
blindness dressed as absence. Both destroyed trust.

Rules (F2 SAVE-GATE ne write-through ko hara diya — mechanical
gate jeetega):
- Every assistant output is classified at birth: ``ephemeral``,
  ``artifact`` (exactly six types), or ``ambiguous``.
- Artifact / ambiguous -> NO silent write, kabhi nahi. Reply me
  ek-line offer: "save karun?" Save sirf tab, jab user bole aur
  approval card approve ho (gates.PERSISTENCE_TOOLS). List/plan/
  summary mangna save mangna nahi hai.
- Ephemeral (chit-chat) -> nothing saved, no offer.
- Search honesty Phase 1-4 jaisi ki taisi: FOUND /
  NOT_FOUND_COMPLETE / SEARCH_INCOMPLETE.
- Every search returns FOUND / NOT_FOUND_COMPLETE /
  SEARCH_INCOMPLETE. A failed scan names the store and the error
  and is NEVER reported as not-found.
"""

import hashlib
import json
import re
from pathlib import Path

from . import chat_history, documents, notes
from .audit import log_event, now_iso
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


SAVE_OFFER = ("Ye abhi chat me hi hai, save nahi hua. "
              "Save karun? Bol do to approval card khulega.")

_SAVE_WORD = re.compile(
    r"\b(save|note bana|document bana|remember|yaad rakh|likh lo|"
    r"store kar|save kar)\b", re.IGNORECASE)


def user_asked_to_save(message: str) -> bool:
    """User ke apne shabdon me save manga gaya hai ya nahi."""
    return bool(_SAVE_WORD.search(message or ""))


def save_offer_for(message: str, reply: str, actions=None,
                   pending_approvals=None,
                   autonomy_auto: bool = False) -> str | None:
    """F2: list/plan/summary reply par offer line, auto-save nahi.

    Offer tabhi jab: reply artifact/ambiguous shape ki ho, user ne
    save NA manga ho (save manga to card path hai, offer nahi), is
    turn me koi persistence tool chala/pending na ho, aur reply me
    offer pehle se na ho.

    Unify (Teji 2026-12-18): fully-autonomous AUTO mode me ye
    footer nahi aata — user ne ek baar automation ON kar diya,
    har reply par "save karun?" poochna usi order ke khilaf hai.
    Is turn me file asal me save/write ho chuki ho to bhi offer
    jhootha hai ("save nahi hua" galat), isliye nahi aata.
    """
    if autonomy_auto:
        return None
    if user_asked_to_save(message):
        return None
    if pending_approvals:
        return None
    for action in actions or []:
        name = action.get("tool") or action.get("name") or ""
        if name in ("save_note", "save_document", "remember",
                    "write_file"):
            return None
    if "save karun" in (reply or "").lower():
        return None
    if classify_output(reply or "")["kind"] != "ephemeral":
        return SAVE_OFFER
    # Final reply sanitizer list ko ek line me samet sakta hai
    # ("- doodh - anda - aata") — inline bullets bhi list hai.
    if len(re.findall(r"(?:^|\s)-\s+\S", reply or "")) >= 3:
        return SAVE_OFFER
    return None


def write_through(db: Database, text: str, conversation_id: str = "") -> dict:
    """F2 SAVE-GATE: classify karo, par likho mat — offer do.

    Pehle ye artifact ko notes store + index me chup-chaap likh
    deta tha (Phase 1). Ab mechanical gate jeetega: koi write nahi,
    sirf "save karun?" offer. Asli save approval card se hota hai
    (tools.run_tool -> gates). Pehle se saved artifact ka read-only
    check rehta hai taaki jhootha offer na jaye.
    """
    text = (text or "").strip()
    verdict = classify_output(text)
    if verdict["kind"] == "ephemeral":
        return {"status": "ephemeral", "artifact_type": None}
    artifact_type = verdict["artifact_type"]
    if artifact_type:
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
        try:
            existing = notes.search_notes(db, f"artifact-hash:{digest}")
        except Exception:  # noqa: BLE001 — read fail = offer, write nahi
            existing = []
        for hit in existing:
            if f"artifact-hash:{digest}" in (hit.get("tags") or ""):
                return {"status": "already_saved",
                        "artifact_type": artifact_type,
                        "note_id": hit["id"]}
    return {"status": "offer", "artifact_type": artifact_type,
            "save_prompt": SAVE_OFFER}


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
    if stores is None:
        stores = _all_stores(db)
    result = search_all(db, query, stores=stores)
    base = {"query": query, "stores": list(stores),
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
        # Phase 3 audit cross-check: audit says it WAS written but
        # every store is empty = DATA_LOSS_INCIDENT. Alert +
        # escalation audit row, never "not found"/"never persisted".
        incident = {
            "alert": ("DATA_LOSS_INCIDENT: audit me write-event hai par "
                      "store khali hai — cheez kho gayi hai, "
                      "'nahi mili' nahi hai"),
            "query": query,
            "audit_write_events": events,
            "scanned": result["scanned"],
        }
        try:
            log_event(db, actor="owner", kind="persistence",
                      action="data_loss_incident", target=query[:200],
                      detail=f"audit write-events {len(events)} store empty",
                      status="error")
        except Exception:  # noqa: BLE001 — alert still returns loud
            incident["escalation_error"] = "audit escalation write failed"
        return {**base, "status": "DATA_LOSS_INCIDENT",
                "confidence": "DATA_LOSS_INCIDENT", "incident": incident}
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


# ---- Phase 3: store inventory + audit cross-check -------------------
# Root cause of the original bug: a store nobody knew about was never
# searched, and its absence looked like "zero results". Every store
# registers here; inventory is the single list recovery searches.

_REGISTERED_STORES: dict = {}


def register_store(name: str, path: str = "", scan=None) -> dict:
    """Register a store so inventory + recovery include it at once.
    An unregistered store is the original bug; registration is the fix."""
    _REGISTERED_STORES[name] = {"name": name, "path": path, "scan": scan}
    return {"name": name, "path": path, "registered": True}


def unregister_store(name: str) -> None:
    _REGISTERED_STORES.pop(name, None)


def _all_stores(db: Database) -> dict:
    stores = _default_stores(db)
    for name, entry in _REGISTERED_STORES.items():
        if entry.get("scan") is not None:
            stores[name] = entry["scan"]
    return stores


def _probe_table(db: Database, table: str) -> tuple[str, str | None]:
    try:
        db.query(f"SELECT COUNT(*) AS n FROM {table}")
        return "healthy", None
    except Exception as exc:  # noqa: BLE001 — health is data, reported
        return "fail", f"{type(exc).__name__}: {exc}"[:300]


def store_inventory(db: Database) -> list[dict]:
    """Every known store: name, path, health, last index update.
    Default stores probe their table; a registered store whose path
    is missing reports partial, never silently healthy."""
    db_path = str(getattr(db, "path", ""))
    try:
        rows = db.query(
            "SELECT MAX(updated_at) AS ts FROM notes"
            " WHERE tags LIKE '%artifact-index%'")
        last_index = rows[0]["ts"] if rows else None
    except Exception:  # noqa: BLE001
        last_index = None
    inventory = []
    for name, table in (("notes", "notes"), ("documents", "documents"),
                        ("chats", "conversations")):
        health, error = _probe_table(db, table)
        inventory.append({
            "name": name, "path": f"{db_path}#{table}",
            "health": health, "error": error,
            "last_index_update": last_index if name == "notes" else None,
        })
    for name, entry in _REGISTERED_STORES.items():
        path = entry.get("path", "")
        health = "healthy" if path and Path(path).exists() else "partial"
        inventory.append({
            "name": name, "path": path, "health": health, "error": None,
            "last_index_update": None,
        })
    return inventory


def write_inventory_file(db: Database, path) -> dict:
    """Write the inventory JSON file and read it back before claiming
    success — same proof rule as every other save."""
    path = Path(path)
    payload = {"generated_at": now_iso(), "stores": store_inventory(db)}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        back = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 — failure is loud
        return {"ok": False, "path": str(path),
                "error": f"{type(exc).__name__}: {exc}"[:300]}
    names = {s["name"] for s in back.get("stores", [])}
    if not {"notes", "documents", "chats"} <= names:
        return {"ok": False, "path": str(path),
                "error": "inventory read-back missing default stores"}
    return {"ok": True, "path": str(path), "stores": back["stores"]}


def integrity_check(db: Database) -> dict:
    """Periodic integrity: stores reachable? index fresh? writes
    reflected in the index? Any gap is reported, never hidden."""
    stores = store_inventory(db)
    try:
        artifacts = db.query(
            "SELECT COUNT(*) AS n FROM notes"
            " WHERE tags LIKE '%artifact:%'")[0]["n"]
        indexed = db.query(
            "SELECT COUNT(*) AS n FROM notes"
            " WHERE tags LIKE '%artifact-index%'")[0]["n"]
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "stores": stores, "index_fresh": False,
                "writes_reflected": False,
                "error": f"{type(exc).__name__}: {exc}"[:300]}
    writes_reflected = indexed >= artifacts
    index_fresh = writes_reflected
    defaults_ok = all(s["health"] == "healthy" for s in stores
                      if s["name"] in ("notes", "documents", "chats"))
    return {"ok": bool(defaults_ok and index_fresh and writes_reflected),
            "stores": stores, "index_fresh": index_fresh,
            "writes_reflected": writes_reflected,
            "artifact_notes": artifacts, "index_notes": indexed}


# ---- Phase 4: prevention metric -------------------------------------
# Monthly count of artifact-worthy outputs that stayed chat-only:
# classified artifact at birth, but no saved note carries their
# artifact-hash. Target zero. Month 1 is record-only (the number is
# written to the audit log, no alert); from month 2 any count above
# zero is over target. Prevention is measured, not assumed.

METRIC_TARGET = 0
_MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def _artifact_digest(text: str) -> str:
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()[:16]


def _metric_mode(db: Database, month: str) -> str:
    """record_only until an earlier month has been recorded."""
    try:
        rows = db.query(
            "SELECT COUNT(*) AS n FROM audit_events"
            " WHERE action = 'prevention_metric' AND target < ?", (month,))
    except Exception:  # noqa: BLE001 — unknown history = record only
        return "record_only"
    return "enforce" if rows and rows[0]["n"] else "record_only"


def prevention_metric(db: Database, month: str | None = None) -> dict:
    """Count this month's chat-only artifacts. Read-only.

    Scans assistant messages in the month, classifies each with the
    Phase 1 classifier, and checks the notes store for the same
    artifact-hash write_through would have saved. Same artifact
    repeated in chat counts once (unique digest).
    """
    month = (month or now_iso()[:7]).strip()
    if not _MONTH.match(month):
        raise ValueError(f"month must be YYYY-MM, got {month!r}")
    rows = db.query(
        "SELECT conversation_id, content, created_at FROM messages"
        " WHERE role = 'assistant' AND substr(created_at, 1, 7) = ?"
        " ORDER BY id", (month,))
    saved_hashes = set()
    for note in db.query(
            "SELECT tags FROM notes WHERE tags LIKE '%artifact-hash:%'"):
        match = re.search(r"artifact-hash:([0-9a-f]{16})", note["tags"] or "")
        if match:
            saved_hashes.add(match.group(1))
    seen, chat_only, saved_count, ambiguous = set(), [], 0, 0
    for row in rows:
        text = (row["content"] or "").strip()
        verdict = classify_output(text)
        if verdict["kind"] == "ambiguous":
            ambiguous += 1
            continue
        if verdict["kind"] != "artifact":
            continue
        digest = _artifact_digest(text)
        if digest in seen:
            continue
        seen.add(digest)
        if digest in saved_hashes:
            saved_count += 1
        else:
            chat_only.append({
                "artifact_type": verdict["artifact_type"],
                "topic": _topic_of(text, verdict["artifact_type"]),
                "conversation_id": row["conversation_id"],
                "created_at": row["created_at"],
            })
    mode = _metric_mode(db, month)
    count = len(chat_only)
    return {
        "month": month, "target": METRIC_TARGET, "mode": mode,
        "chat_only_count": count, "saved_count": saved_count,
        "artifact_total": count + saved_count,
        "ambiguous_count": ambiguous,
        "over_target": mode == "enforce" and count > METRIC_TARGET,
        "chat_only": chat_only,
    }


def record_prevention_metric(db: Database, month: str | None = None) -> dict:
    """Compute the metric and record it once per month in the audit
    log (audit rows are never edited; a second record is a no-op).
    Month 1 record-only: this write IS the whole action, no alert."""
    metric = prevention_metric(db, month=month)
    existing = db.query(
        "SELECT id FROM audit_events WHERE action = 'prevention_metric'"
        " AND target = ?", (metric["month"],))
    if existing:
        return {**metric, "recorded": False}
    log_event(
        db, actor="owner", kind="persistence", action="prevention_metric",
        target=metric["month"],
        detail=(f"chat_only {metric['chat_only_count']}"
                f" saved {metric['saved_count']}"
                f" target {metric['target']} mode {metric['mode']}"),
        status="ok" if not metric["over_target"] else "error")
    return {**metric, "recorded": True}
