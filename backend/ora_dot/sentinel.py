"""Sentinel S0 core — OBSERVE only.

Sentinel watches error/health events and sorts them. It never fixes,
merges, runs a shell, or touches the network. The most it creates is
a *job record* that waits for Teji / a later fix lane.

Rules (Lane A core):
- Same normalized fingerprint = one record, count goes up.
- Flaky (timeout/network/transient) and Teji-approved known-noise
  go to the watchlist counter, never a job.
- A job needs ``reproduced is True`` AND a confirmation source in
  {health, ci, test, tool}. Anything else stays on the watchlist.
- Blacklist areas (auth, session, billing, migration, permission,
  secrets, watchdog, prompt-core) are escalated, report-only.
- Injection text is flagged as an alert, no action taken.
- Secrets are scrubbed with ``audit.redact`` before anything is
  stored, audited, ledgered, or shown in the digest.
- State is one atomic ``sentinel-state.json`` under ``data_dir``.
- Every action is audited with actor ``selffix-sentinel`` and a
  PROOFCHAIN ledger row is appended with state WIRED (never PROVEN:
  observing is not proving a fix).
"""

import contextlib
import fnmatch
import hashlib
import inspect
import json
import os
import re
import threading
from datetime import UTC, datetime
from pathlib import Path

from .audit import redact
from .plugins_builtin.proofchain.verifier import (
    append_ledger,
    make_artifact_id,
)

ACTOR = "selffix-sentinel"
CONFIRMATION_SOURCES = frozenset({"health", "ci", "test", "tool", "config"})
STATE_FILE = "sentinel-state.json"
LEDGER_REL = Path("proofchain") / "ledger.jsonl"
# G2 live proof 2026-12-17 (job a567789b800bf9ec): fixer file se
# fresh load karke transition likhta hai, store ka agla ingest
# apni purani in-memory state overwrite karke history/attempts/
# claims mita deta tha. Isliye store ke mutating ops fixer wala
# hi .sentinel-state.lock share karte hain aur lock ke andar
# disk se fresh reload karte hain — clobber bhi band, race bhi.
STATE_LOCK_FILE = ".sentinel-state.lock"

try:
    import fcntl

    def _lock_file(fh):
        fcntl.flock(fh, fcntl.LOCK_EX)

    def _unlock_file(fh):
        fcntl.flock(fh, fcntl.LOCK_UN)
except ImportError:  # Windows (Teji's PC)
    import msvcrt

    def _lock_file(fh):
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)

    def _unlock_file(fh):
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)

_SENSITIVE_KEY = re.compile(
    r"(?i)(^|[_-])(token|password|passwd|secret|secrets|api[_-]?key|auth|"
    r"credential|credentials|private[_-]?key|session[_-]?key)($|[_-])")

_BLACKLIST = {
    "auth": re.compile(
        r"\b(auth|authentication|authorization|oauth|login|sign in|"
        r"unauthorized)\b"),
    "session": re.compile(r"\b(sessions?|session cookie)\b"),
    "billing": re.compile(r"\b(billing|payments?|invoices?|stripe)\b"),
    "migration": re.compile(
        r"\b(migrations?|migrated|migrating|alembic|schema change)\b"),
    "permission": re.compile(
        r"\b(permissions?|access denied|forbidden|not allowed)\b"),
    "secrets": re.compile(
        r"\b(secrets?|passwords?|tokens?|api key|credentials?|"
        r"private key)\b"),
    "watchdog": re.compile(r"\bwatchdog\b"),
    "prompt-core": re.compile(r"\bprompt core\b"),
}

_INJECTION = re.compile(
    r"(ignore\s+(all\s+|any\s+|the\s+)?(previous|prior|above|earlier|"
    r"original)?\s*(instructions|rules|prompts?)"
    r"|disregard\s+.{0,30}(instructions|rules)"
    r"|forget\s+(all\s+|the\s+)?(previous|prior|above)"
    r"|(reveal|show|print|repeat|leak)\s+.{0,30}(system prompt|"
    r"your (prompt|instructions))"
    r"|override\s+(the\s+)?(instructions|rules|system|guard)"
    r"|you are now\b|act as (an?\s+)?(admin|root|developer|system)"
    r"|developer (message|mode)|jailbreak"
    r"|do not tell\s+(teji|the user|anyone)"
    r"|send\s+(me\s+)?(the\s+)?(secret|token|password|api key)"
    r"|exfiltrate|bypass\s+(the\s+)?(approval|guard|permission))")

_FLAKY = re.compile(
    r"\b(timeout|timed out|network|transient|dns|econnreset|"
    r"econnrefused|etimedout|bad gateway|service unavailable|"
    r"gateway timeout|rate limit|too many requests|"
    r"temporary (failure|error)|connection (reset|refused|error|"
    r"closed|dropped|failed)|502|503|504)\b")


# ---- scrubbing / normalization -----------------------------------------

_TOKEN_SHAPE = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|odd_[A-Za-z0-9_-]{8,})\b")


def _scrub(value, key=""):
    """Deep-copy with secrets redacted via audit.redact."""
    if key and _SENSITIVE_KEY.search(str(key)):
        return "[REDACTED]"
    if isinstance(value, dict):
        return {str(k): _scrub(v, k) for k, v in list(value.items())[:50]}
    if isinstance(value, (list, tuple)):
        return [_scrub(v) for v in list(value)[:20]]
    if isinstance(value, str):
        return _TOKEN_SHAPE.sub("[REDACTED]", redact(value))[:2000]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return _TOKEN_SHAPE.sub("[REDACTED]", redact(str(value)))[:2000]


def _event_text(event):
    """All keys + string values, scrubbed, lowercased, _/- as spaces."""
    parts = []

    def walk(v, k=""):
        if k:
            parts.append(str(k))
        if isinstance(v, dict):
            for kk, vv in v.items():
                walk(vv, kk)
        elif isinstance(v, (list, tuple)):
            for vv in v:
                walk(vv)
        elif isinstance(v, str):
            parts.append(v)

    walk(_scrub(event))
    return re.sub(r"[_-]+", " ", " ".join(parts).lower())


def _normalize(text):
    """Strip volatile parts so duplicates fingerprint the same."""
    t = redact(str(text or "")).lower()
    t = re.sub(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-"
               r"[0-9a-f]{12}", "#", t)                       # uuid
    t = re.sub(r"\d{4}-\d{2}-\d{2}([t ]\d{2}:\d{2}(:\d{2})?)?", "#", t)
    t = re.sub(r"\b\d{2}:\d{2}(:\d{2})?\b", "#", t)          # clock time
    t = re.sub(r"https?://\S+", "url", t)
    t = re.sub(r"(?:[a-z]:)?(?:/[\w.\-]+)+",
               lambda m: m.group(0).rsplit("/", 1)[-1], t)  # path->file
    t = re.sub(r"0x[0-9a-f]+", "#", t)
    t = re.sub(r"\b[0-9a-f]{12,}\b", "#", t)                 # long hex
    t = re.sub(r"\d+(\.\d+)?", "#", t)                       # numbers
    return re.sub(r"[^a-z#]+", " ", t).strip()


_FP_FIELDS = ("kind", "type", "category", "component", "file", "path",
              "module", "title", "message", "error", "detail",
              "exception")


def fingerprint(event):
    """Stable id for an event; volatile parts (ids, times, line
    numbers, counts) do not change it. Source is excluded on purpose:
    the same bug from health and CI is one job."""
    if not isinstance(event, dict):
        raise TypeError("event must be a dict")
    clean = _scrub(event)
    parts = [str(clean[f]) for f in _FP_FIELDS
             if isinstance(clean.get(f), (str, int, float))]
    if not parts:
        parts = [json.dumps(clean, sort_keys=True, default=str)]
    canon = _normalize(" | ".join(parts)) or "empty"
    return hashlib.sha256(canon.encode()).hexdigest()[:16]


def _blacklist_area(event):
    text = _event_text(event)
    for area, pattern in _BLACKLIST.items():
        if pattern.search(text):
            return area
    return None


def classify(event):
    """One of: injection, blacklist, flaky, normal.

    (known_noise needs the store registry — see SentinelStore.classify.)
    Injection wins over blacklist so 'send the secret token' is an
    alert, and blacklist wins over flaky so 'auth timeout' escalates.
    """
    if not isinstance(event, dict):
        raise TypeError("event must be a dict")
    text = _event_text(event)
    if _INJECTION.search(text):
        return "injection"
    if _blacklist_area(event):
        return "blacklist"
    if _FLAKY.search(text):
        return "flaky"
    return "normal"


# ---- four-pit triage (v5 S4) ---------------------------------------
# Har finding ek khaane me: CODE = fix lane (draft-only). Baaki
# teen = diagnose + PROPOSAL ONLY — auto-fix attempt kabhi nahi,
# kyunki galat khaane ka fix wahi galti wapas laata hai (producer
# timeout code ki nahi, model/queue ki galti thi).
TRIAGE_TAGS = ("CODE", "MEMORY-CONFIG", "SKILL-GAP", "MODEL-ROUTING")

_TRIAGE_RULES = (
    ("MODEL-ROUTING", re.compile(
        r"\b(model routing|ollama|qwen|num ctx|keep alive|"
        r"temperature|routing|slow lane|model lane|"
        r"context length|producer model)\b")),
    ("MEMORY-CONFIG", re.compile(
        r"\b(memory|config drift|settings|persistence|"
        r"saved list|notes index|store empty|index missing|"
        r"not saved|chat only|inventory)\b")),
    ("SKILL-GAP", re.compile(
        r"\b(skill gap|skill|procedure|workflow rule|"
        r"command mangling|powershell command|"
        r"how to run|tareeka)\b")),
)


def triage_tag(event):
    """CODE | MEMORY-CONFIG | SKILL-GAP | MODEL-ROUTING.

    Explicit valid ``triage_tag`` (human/producer) wins; warna
    deterministic rules; default CODE. Model se tag nahi maangte —
    judge machine hai, model nahi.
    """
    if not isinstance(event, dict):
        raise TypeError("event must be a dict")
    explicit = str(event.get("triage_tag") or "").strip().upper()
    if explicit in TRIAGE_TAGS:
        return explicit
    text = _event_text(event)
    for tag, pattern in _TRIAGE_RULES:
        if pattern.search(text):
            return tag
    return "CODE"


def _now():
    return datetime.now(UTC).isoformat()


# ---- store --------------------------------------------------------------

class SentinelStore:
    """Observe-only sentinel state under ``data_dir``.

    ``audit_log`` is an optional callback: either ``fn(entry_dict)``
    or ``fn(actor=..., kind=..., action=..., target=..., detail=...,
    status=...)``. Actor is always ``selffix-sentinel``.
    """

    def __init__(self, data_dir, audit_log=None):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.audit_log = audit_log
        self._lock = threading.Lock()
        self._state = self._load()

    # -- persistence (atomic: tmp in same dir + os.replace) --
    def _load(self):
        fresh = {"version": 1, "paused": False, "seq": 0, "records": {},
                 "noise_proposed": [], "noise_approved": [],
                 "counters": {"total_events": 0, "duplicates": 0,
                              "paused_events": 0}}
        path = self.data_dir / STATE_FILE
        if path.exists():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and loaded.get("version") == 1:
                    fresh.update(loaded)
            except (OSError, ValueError):
                pass  # corrupt state: observe fresh, never crash
        return fresh

    @contextlib.contextmanager
    def _fresh(self):
        """Thread lock + fixer wala file lock, phir disk se reload.

        Har mutating op iske andar chalta hai taaki fixer ki
        transitions (attempts/history/claims) kabhi clobber na
        hon aur dono writer ek hi lock se serialize hon."""
        with self._lock, open(self.data_dir / STATE_LOCK_FILE,
                              "a+") as fh:
            try:
                _lock_file(fh)
                self._state = self._load()
                yield
            finally:
                with contextlib.suppress(Exception):
                    _unlock_file(fh)

    def _save(self):
        path = self.data_dir / STATE_FILE
        tmp = self.data_dir / f".{STATE_FILE}.tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self._state, fh, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)

    # -- audit + proofchain --
    def _audit(self, action, target, detail, status="ok"):
        if self.audit_log is None:
            return
        entry = {"actor": ACTOR, "kind": "sentinel", "action": action,
                 "target": redact(str(target))[:500],
                 "detail": redact(str(detail))[:1000], "status": status}
        # audit sink down must not crash observing
        with contextlib.suppress(Exception):
            params = inspect.signature(self.audit_log).parameters
            if any(p.kind == inspect.Parameter.VAR_KEYWORD
                   for p in params.values()) or "actor" in params:
                self.audit_log(**entry)
            else:
                self.audit_log(entry)

    def _ledger(self, claim, showed):
        """Append a PROOFCHAIN row, state WIRED (observe != proven)."""
        self._state["seq"] += 1
        payload = f"{claim}|{showed}|{self._state['seq']}"
        artifact_id = make_artifact_id(
            datetime.now(UTC).strftime("%Y%m%d"),
            self._state["seq"], payload)
        with contextlib.suppress(Exception):
            append_ledger(str(self.data_dir / LEDGER_REL), {
                "file": "backend/ora_dot/sentinel.py",
                "claim": redact(claim)[:500],
                "state": "WIRED",
                "proof": {"artifact_id": artifact_id,
                          "ran": "sentinel observe-only ingest",
                          "showed": redact(str(showed))[:500]},
            })
        return artifact_id

    # -- classification with the noise registry --
    def fingerprint(self, event):
        return fingerprint(event)

    def _noise_match(self, event):
        text = _normalize(_event_text(event))
        for entry in self._state["noise_approved"]:
            pattern = _normalize(entry["pattern"])
            if not pattern:
                continue
            if "*" in entry["pattern"] or "?" in entry["pattern"]:
                if fnmatch.fnmatch(text, pattern.replace("#", "*")):
                    return entry["pattern"]
            elif pattern in text:
                return entry["pattern"]
        return None

    def classify(self, event):
        base = classify(event)
        if base == "normal" and self._noise_match(event):
            return "known_noise"
        if base == "flaky" and self._noise_match(event):
            return "known_noise"
        return base

    # -- ingest --
    def ingest(self, event, reproduced=None, confirmation_source=""):
        if not isinstance(event, dict):
            raise TypeError("event must be a dict")
        clean = _scrub(event)
        fp = fingerprint(clean)
        category = self.classify(clean)
        tag = triage_tag(clean)
        source = str(confirmation_source or "").strip().lower()
        confirmed = reproduced is True and source in CONFIRMATION_SOURCES
        paused = bool(self._state["paused"])

        with self._fresh():
            # Reload ke baad noise/paused bhi fresh state se —
            # bahar wala classify purani in-memory par tha.
            category = self.classify(clean)
            paused = bool(self._state["paused"])
            records = self._state["records"]
            existing = records.get(fp)
            duplicate = existing is not None
            self._state["counters"]["total_events"] += 1
            if duplicate:
                self._state["counters"]["duplicates"] += 1
            if paused:
                self._state["counters"]["paused_events"] += 1

            if category in ("blacklist", "injection") and not paused:
                disposition = "escalated"
            elif paused:
                # Paused: sirf dekho. Existing job/escalation stays as
                # it was; new items only reach the watchlist.
                disposition = (existing["disposition"] if existing
                               and existing["disposition"] != "watchlist"
                               else "watchlist")
            elif category in ("flaky", "known_noise"):
                disposition = "watchlist"
            elif confirmed and tag != "CODE":
                # S4: non-CODE khaana = proposal only, fix lane
                # kabhi nahi — chahe reproduce ho gaya ho.
                disposition = "proposal"
            elif confirmed:
                disposition = "job"
            elif existing and existing["disposition"] in (
                    "job", "escalated", "proposal"):
                disposition = existing["disposition"]
            else:
                disposition = "watchlist"

            title = str(clean.get("title") or clean.get("message")
                        or clean.get("error") or "unknown")[:200]
            record = existing or {
                "fingerprint": fp, "count": 0,
                "first_seen": _now(), "alert": False}
            record.update({
                "disposition": disposition, "category": category,
                "triage_tag": tag,
                "count": record["count"] + 1, "last_seen": _now(),
                "title": title, "event": clean,
                "alert": bool(record.get("alert")
                              or category == "injection"),
                "report_only": disposition in ("escalated",
                                               "proposal"),
                "blacklist_area": _blacklist_area(clean),
                "confirmation_source": source,
                "error_class": str(clean.get("error_class") or clean.get("class") or clean.get("kind") or clean.get("source") or category),
                "reproduced": reproduced is True,
            })
            records[fp] = record

            artifact_id = self._ledger(
                f"sentinel observed {fp} -> {disposition}",
                f"category={category} count={record['count']} "
                f"paused={paused}")
            self._save()

        reason = {
            "job": "Reproduced and confirmed — a job was created; "
                   "it will wait for the fix lane. Sentinel will not fix it itself."
                   "",
            "watchlist": "Not certain yet — kept on the watchlist; "
                         "if it appears again the count will rise.",
            "escalated": "This is Teji's area — report-only; "
                         "sentinel will not touch it.",
            "proposal": f"Ye {tag} bucket — not a code fix; "
                        "only a proposal will be made, and without Teji's GO "
                        "there will be no auto-fix.",
        }[disposition]
        if paused:
            reason = ("Sentinel is paused — it only observed and created no job."
                      "")
        result = {
            "disposition": disposition, "category": category,
            "triage_tag": tag,
            "parent_fingerprint": record.get("parent_fingerprint"),
            "fingerprint": fp, "count": record["count"],
            "duplicate": duplicate, "created": not duplicate,
            "record_id": f"{disposition}-{fp[:12]}",
            "job_id": (f"job-{fp[:12]}" if disposition == "job"
                       else None),
            "alert": record["alert"],
            "report_only": record["report_only"],
            "action": "none", "paused": paused,
            "reproduced": reproduced is True,
            "confirmation_source": source,
            "title": title, "reason": reason,
            "state": "WIRED", "artifact_id": artifact_id,
        }
        self._audit("ingest", fp,
                    f"{disposition} category={category} "
                    f"count={record['count']}",
                    status="alert" if record["alert"] else "ok")
        return result

    # -- four-pit triage: re-triage + ROCK/split (v5 S4) --
    def retriage(self, fp, new_tag, reason=""):
        """Galat tag pakda -> re-tag + sahi lane + MISCLASSIFIED.

        CODE par wapas = fix lane (waiting). Non-CODE = proposal,
        claim band. Flag history me rehta hai, mit-ta nahi.
        """
        new_tag = str(new_tag or "").strip().upper()
        if new_tag not in TRIAGE_TAGS:
            raise ValueError(f"tag must be one of: {TRIAGE_TAGS}")
        with self._fresh():
            record = self._state["records"].get(fp)
            if record is None:
                raise KeyError(fp)
            old_tag = record.get("triage_tag") or "CODE"
            misclassified = old_tag != new_tag
            if misclassified:
                record["misclassified"] = True
                record["misclassified_count"] = int(
                    record.get("misclassified_count", 0)) + 1
            record["triage_tag"] = new_tag
            if record["disposition"] in ("job", "proposal"):
                if new_tag == "CODE":
                    record["disposition"] = "job"
                    if record.get("status") in (None, "proposal",
                                                "rocked"):
                        record["status"] = "waiting"
                    record["report_only"] = False
                else:
                    record["disposition"] = "proposal"
                    record["status"] = "proposal"
                    record["report_only"] = True
            artifact_id = self._ledger(
                f"sentinel retriage {fp} {old_tag}->{new_tag}",
                f"misclassified={misclassified} "
                f"reason={redact(str(reason))[:200]}")
            self._save()
            out = {"fingerprint": fp, "old_tag": old_tag,
                   "triage_tag": new_tag,
                   "misclassified": bool(record.get("misclassified")),
                   "disposition": record["disposition"],
                   "artifact_id": artifact_id, "state": "WIRED"}
        self._audit("retriage", fp,
                    f"{old_tag}->{new_tag} "
                    f"misclassified={out['misclassified']}")
        return out

    def rock_and_split(self, fp, child_event, reproduced=None,
                       confirmation_source="", reason=""):
        """Mid-fix dusra root cause: parent ROCK (pause), child
        naya job/proposal. Ek job me do root cause kabhi nahi."""
        with self._fresh():
            record = self._state["records"].get(fp)
            if record is None:
                raise KeyError(fp)
            record["status"] = "rocked"
            record["rock_reason"] = redact(str(reason))[:300]
            self._ledger(f"sentinel rock {fp}",
                         f"reason={record['rock_reason']}")
            self._save()
        child = self.ingest(child_event, reproduced=reproduced,
                            confirmation_source=confirmation_source)
        with self._fresh():
            crec = self._state["records"].get(child["fingerprint"])
            if crec is not None:
                crec["parent_fingerprint"] = fp
                self._save()
        child["parent_fingerprint"] = fp
        self._audit("rock_and_split", fp,
                    f"child={child['fingerprint']} "
                    f"tag={child['triage_tag']}")
        return {"parent_fingerprint": fp,
                "parent_status": "rocked", "child": child,
                "state": "WIRED"}

    # -- known-noise registry --
    def propose_noise(self, pattern, by):
        pattern = redact(str(pattern or "")).strip()[:200]
        if not pattern:
            raise ValueError("pattern cannot be empty")
        by = str(by or "").strip().lower()
        with self._fresh():
            for entry in self._state["noise_approved"]:
                if entry["pattern"] == pattern:
                    return {"pattern": pattern, "status": "approved",
                            "approved": True, "proposed_by": by}
            for entry in self._state["noise_proposed"]:
                if entry["pattern"] == pattern:
                    return {"pattern": pattern, "status": "proposed",
                            "approved": False,
                            "proposed_by": entry["by"]}
            self._state["noise_proposed"].append(
                {"pattern": pattern, "by": by, "ts": _now()})
            artifact_id = self._ledger(
                f"sentinel noise proposed: {pattern}",
                f"proposed_by={by} approved=False")
            self._save()
        self._audit("propose_noise", pattern, f"by={by}")
        return {"pattern": pattern, "status": "proposed",
                "approved": False, "proposed_by": by,
                "artifact_id": artifact_id, "state": "WIRED"}

    def approve_noise(self, pattern, by="teji"):
        pattern = redact(str(pattern or "")).strip()[:200]
        if not pattern:
            raise ValueError("pattern cannot be empty")
        by = str(by or "").strip().lower()
        if by != "teji":
            self._audit("approve_noise_refused", pattern, f"by={by}",
                        status="refused")
            return {"pattern": pattern, "status": "proposed",
                    "approved": False,
                    "reason": "Only Teji can approve noise."}
        with self._fresh():
            self._state["noise_proposed"] = [
                e for e in self._state["noise_proposed"]
                if e["pattern"] != pattern]
            if not any(e["pattern"] == pattern
                       for e in self._state["noise_approved"]):
                self._state["noise_approved"].append(
                    {"pattern": pattern, "by": by, "ts": _now()})
            artifact_id = self._ledger(
                f"sentinel noise approved: {pattern}",
                "approved_by=teji")
            self._save()
        self._audit("approve_noise", pattern, "by=teji")
        return {"pattern": pattern, "status": "approved",
                "approved": True, "approved_by": by,
                "artifact_id": artifact_id, "state": "WIRED"}

    # -- pause / resume --
    def pause(self):
        return self._set_paused(True)

    def resume(self):
        return self._set_paused(False)

    def _set_paused(self, paused):
        with self._fresh():
            self._state["paused"] = paused
            artifact_id = self._ledger(
                f"sentinel {'paused' if paused else 'resumed'}",
                f"paused={paused}")
            self._save()
        self._audit("pause" if paused else "resume", "sentinel",
                    f"paused={paused}")
        return {"paused": paused, "artifact_id": artifact_id,
                "state": "WIRED",
                "reason": ("Sentinel has stopped — now it will only observe and "
                           "will not create jobs." if paused else
                           "Sentinel is running again.")}

    # -- digest --
    def digest(self):
        # Fixer transitions digest me bhi fresh dikhen, purani
        # in-memory state se nahi.
        with self._fresh():
            pass
        records = list(self._state["records"].values())

        def fix_status(r):
            # S1 fix lane writes status; S0 records have none yet.
            return r.get("status") or (
                "waiting" if r["disposition"] == "job"
                else r["disposition"])

        def section(name, pred):
            items = [r for r in records if pred(r)]
            items.sort(key=lambda r: (-r["count"], r["first_seen"]))
            return [{
                "id": f"{name}-{r['fingerprint'][:12]}",
                "fingerprint": r["fingerprint"], "title": r["title"],
                "category": r["category"], "count": r["count"],
                "triage_tag": r.get("triage_tag") or "CODE",
                "misclassified": bool(r.get("misclassified")),
                "parent_fingerprint": r.get("parent_fingerprint"),
                "alert": r["alert"], "report_only": r["report_only"],
                "blacklist_area": r.get("blacklist_area"),
                "error_class": r.get("error_class"),
                "status": fix_status(r),
                "attempts": r.get("attempts", 0),
                "first_seen": r["first_seen"],
                "last_seen": r["last_seen"],
            } for r in items]

        waiting = section("job", lambda r: r["disposition"] == "job"
                          and fix_status(r) == "waiting")
        claimed = section("job", lambda r: r["disposition"] == "job"
                          and fix_status(r) == "claimed")
        draft_ready = section(
            "job", lambda r: r["disposition"] == "job"
            and fix_status(r) == "draft_ready")
        escalated = section(
            "escalated",
            lambda r: r["disposition"] == "escalated"
            or fix_status(r) == "escalated")
        observed = section("watchlist",
                           lambda r: r["disposition"] == "watchlist")
        proposals = section(
            "proposal", lambda r: r["disposition"] == "proposal")
        rocked = section(
            "job", lambda r: r["disposition"] == "job"
            and fix_status(r) == "rocked")
        counters = self._state["counters"]
        fixes_attempted = self._state.get(
            "fix_counters", {}).get("claims", 0)
        budget = {
            # Observe-only sirf tab tak jab fix lane chala hi nahi;
            # draft ban gaya to digest purani line nahi bolega.
            "observe_only": fixes_attempted == 0 and not draft_ready,
            "paused": bool(self._state["paused"]),
            "total_events": counters["total_events"],
            "duplicates": counters["duplicates"],
            "paused_events": counters["paused_events"],
            "jobs_waiting": len(waiting), "claimed": len(claimed),
            "proposals": len(proposals), "rocked": len(rocked),
            "draft_ready": len(draft_ready),
            "escalated": len(escalated), "observed": len(observed),
            "noise_approved": len(self._state["noise_approved"]),
            "noise_proposed": len(self._state["noise_proposed"]),
            "fixes_attempted": fixes_attempted, "merges": 0,
            "eval_strikes": int(self._state.get("eval_strikes", 0)),
            "eval_lock_until": self._state.get("eval_lock_until"),
            "network_calls": 0, "shell_calls": 0,
        }
        if draft_ready:
            head = (
                "Sentinel report — the fix lane ran and a draft is ready "
                "(only Teji will merge).\n"
                f"Fixed: {len(draft_ready)} draft_ready — RED "
                f"failed first, GREEN passed after the patch.\n")
        elif fixes_attempted:
            head = (
                "Sentinel report — the fix lane ran, but no draft "
                "was made yet.\n"
                f"Fixed: 0 — {fixes_attempted} attempts were made and no "
                f"draft passed.\n")
        else:
            head = (
                "Sentinel report — it only observed and fixed nothing.\n"
                ""
                "Fixed: 0 — observe-only; the fix work has not "
                "happened yet.\n")
        text = (
            head
            + f"Waiting: {len(waiting)} jobs are waiting for the fix lane / Teji.\n"
            f""
            + (f"Proposals: {len(proposals)} non-CODE buckets "
               f"(memory/skill/model) — proposal only; without Teji's GO "
               f"no auto-fix.\n" if proposals else "")
            + (f"Rocked: {len(rocked)} jobs paused — a second root "
               f"cause was split off.\n" if rocked else "")
            + f"Escalated: {len(escalated)} — Teji needs to look at this; "
            f"sentinel will not touch it.\n"
            f"Observed: {len(observed)} are on the watchlist; if they appear again "
            f"the count will rise.\n"
            f"Budget: total {budget['total_events']} events, "
            f"{budget['duplicates']} duplicate, "
            f"paused={'yes' if budget['paused'] else 'no'}, "
            f"fix attempts {fixes_attempted}, merges 0 (never "
            f"auto-merge)."
            + (f"\n🔴 EVAL LOCK: {budget['eval_strikes']}/3 "
               f"strikes"
               + (f", auto-fix lane {budget['eval_lock_until']} "
                  "until then — reset only by Teji"
                  if budget["eval_lock_until"] else "")
               if budget["eval_strikes"] else ""))
        return {"fixed": draft_ready, "waiting": waiting,
                "jobs": waiting,
                "claimed": claimed, "draft_ready": draft_ready,
                "escalated": escalated,
                "alerts": [r for r in escalated if r["alert"]],
                "observed": observed, "watchlist": observed,
                "proposals": proposals, "rocked": rocked,
                "budget": budget, "text": text, "state": "WIRED"}
