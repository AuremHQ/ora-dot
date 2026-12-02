"""Self-Improvement Memory (SIM) for ORA Dot.

One structured log entry per attempted change, grouped by the
recurring problem it addresses: the problem group, the change, the
rationale, the PREDICTED outcome (written before evaluation) and
the OBSERVED outcome (appended after, with measured numbers), plus
the evaluation context (model, bench/task, round, date). Failed
attempts are kept, not deleted — a change that failed under one
model is never silently re-proposed under the same model.

The log lives at the repo root (SIM.md) so it travels with the
code, and it is append-only: an entry is never rewritten; an
outcome is a new block appended below the entry. Every public
function is best-effort and never raises — a SIM failure must never
fail a chat turn or a model download.

Model identity: every entry records the model name and the Ollama
digest when known (Dot's brain is qwen3:8b via Ollama; see
model_digest_for()). identity_matches() is fail-closed — a run
that knows its model never matches an entry that recorded neither,
and an entry learned under model A never applies to a run under
model B. When either side knows a digest, both must know it and it
must match; only when neither side has a digest does the name
decide.

Locking: Dot runs on Windows, where fcntl does not exist, so the
log lock is a PORTABLE lockfile — atomic O_CREAT|O_EXCL create
plus a timeout spin, with a stale-lock fallback. It works on
Windows and Linux. A SIM failure (including a lock timeout) means
no entry, never a raise.

Secrets are redacted before writing, using audit.redact() — the
one redaction in the codebase, never duplicated here.
"""

import json
import os
import re
import time
import urllib.request
from pathlib import Path

SIM_STATUSES = ("provisional", "kept", "reverted")

_HEADER = (
    "# ORA Dot — Self-Improvement Memory (SIM)\n"
    "\n"
    "Per the SIM paper (arXiv 2611.18856, Nov 13 2026): one entry\n"
    "per attempted change, grouped by recurring problem, with the\n"
    "predicted outcome written BEFORE evaluation and the measured\n"
    "outcome appended AFTER. Failed attempts are kept — a change\n"
    "that failed under one model is never silently re-proposed\n"
    "under the same model. Append-only: entries are never rewritten;\n"
    "an outcome is a new block appended below the entry.\n"
    "\n"
    "Rules:\n"
    "- Read the entry's group (failed first) before proposing a\n"
    "  change for that problem — see sim.read_group().\n"
    "- Status: provisional (attempt made, outcome not yet measured),\n"
    "  kept (measured outcome is good), reverted (attempt failed\n"
    "  or was undone).\n"
    "- Model identity is recorded on every entry (model name +\n"
    "  digest when known). An entry applies only to the model it\n"
    "  was learned under — see sim.identity_matches().\n"
    "- A reverted approach is never retried the same way under the\n"
    "  same model without a new reason — see sim.retry_allowed().\n"
    "  A new reason must be non-blank after strip().\n"
    "- The log path is <repo root>/SIM.md, unless ORA_DOT_SIM_PATH\n"
    "  is set or an explicit path is passed — so tests never write\n"
    "  here.\n"
    "\n"
)

_PENDING = "(pending evaluation)"

# A lockfile older than this is treated as stale (crashed holder)
# and removed so the log never wedges forever.
_STALE_LOCK_SECONDS = 30.0
_LOCK_TIMEOUT_SECONDS = 10.0

_REDACT = None


def _redact(text):
    """audit.redact(), cached; identity only when audit cannot be
    imported at all (the app is broken then anyway). The redaction
    itself lives in audit.py and is never duplicated here."""
    global _REDACT
    if _REDACT is None:
        try:
            from .audit import redact as _audit_redact

            _REDACT = _audit_redact
        except Exception:  # noqa: BLE001 - audit unavailable
            _REDACT = lambda t: t  # noqa: E731
    try:
        return _REDACT(text or "")
    except Exception:  # noqa: BLE001 - redaction must never raise
        return text or ""


def sim_path(path=None):
    """The SIM log path (``path`` overrides everything — tests use
    it to point at a temp file). Otherwise ORA_DOT_SIM_PATH, else
    the repo-root log (``parents[2]`` of this file), so it travels
    with the code."""
    if path:
        return str(path)
    if os.environ.get("ORA_DOT_SIM_PATH"):
        return os.environ["ORA_DOT_SIM_PATH"]
    return str(Path(__file__).resolve().parents[2] / "SIM.md")


def _now():
    return time.strftime("%Y-%m-%d %H:%M")


def _clean(value):
    """One line of log text: anything (incl. None) becomes a single
    stripped line; embedded newlines collapse to spaces so an entry
    can never break the file's parse. Secrets are redacted first."""
    return re.sub(r"\s+", " ", _redact(str(value or ""))).strip()


def _sig(text):
    """Short stable signature (12 hex chars) for one failure context,
    so a proposal id names one exact problem, not a whole group."""
    import hashlib

    return hashlib.sha256(
        re.sub(r"\s+", " ", str(text or "").strip().lower()).encode("utf-8")
    ).hexdigest()[:12]


def proposal_id(kind, context):
    """A stable proposal id for one approach + failure context:
    ``<kind>@<12-hex signature>``. The signature keeps the id
    short while scoping the block to one exact problem (one
    message, one tool call), not a whole group."""
    return "%s@%s" % (_clean(kind) or "attempt", _sig(context))


def problem_group(task_type, failure_kind):
    """The SIM group key for a problem: ``task-type/failure-kind``."""
    return "%s/%s" % (_clean(task_type) or "?",
                      _clean(failure_kind) or "?")


def identity_matches(entry_model, entry_digest, model, model_digest):
    """Fail closed: True when the entry's recorded identity matches
    the run's identity. A run that knows its model (name or digest)
    never matches an entry that recorded neither; a run that knows
    nothing matches everything (legacy callers keep old behaviour).
    When either side knows a digest, BOTH must know it and it must
    match — a name alone cannot prove the weights are the same
    (the tag may have been re-pulled). Only when neither side has
    a digest does the model name decide (API models, which have no
    Ollama digest, still match by name)."""
    if not model and not model_digest:
        return True
    if model_digest or entry_digest:
        return bool(model_digest and entry_digest
                    and model_digest == entry_digest)
    if model and entry_model:
        return model == entry_model
    return False


def entry_applies(entry, model=None, model_digest=None):
    """True when a SIM entry may be applied to a run under the
    given model identity (see identity_matches)."""
    if not isinstance(entry, dict):
        return False
    return identity_matches(entry.get("model") or "",
                            entry.get("model_digest") or "",
                            model, model_digest)


def has_new_reason(new_reason):
    """The new-reason rule: a reason counts only when it is
    non-blank after strip() — whitespace-only never bypasses a
    block."""
    return bool(str(new_reason or "").strip())


def make_entry(problem, change, rationale, predicted, model="",
               model_digest="", bench="", round_no="",
               proposal_id=""):
    """One SIM entry dict (no id yet — begin_attempt assigns it).
    ``predicted`` is the outcome expected BEFORE evaluation; the
    measured outcome arrives later via record_outcome."""
    return {
        "id": "",
        "problem": _clean(problem),
        "change": _clean(change),
        "rationale": _clean(rationale),
        "predicted": _clean(predicted),
        "observed": _PENDING,
        "model": _clean(model),
        "model_digest": _clean(model_digest),
        "bench": _clean(bench),
        "round": _clean(round_no),
        "proposal_id": _clean(proposal_id),
        "date": _now(),
        "status": "provisional",
    }


def new_entry_id(entries):
    """The next id for a log holding ``entries`` (SIM-0001, ...)."""
    seen = 0
    for entry in entries or []:
        try:
            num = int(str(entry.get("id") or "").split("-", 1)[1])
        except (IndexError, ValueError):
            continue
        seen = max(seen, num)
    return "SIM-%04d" % (seen + 1)


def _entry_block(entry):
    lines = ["## %s — %s — %s"
             % (entry["id"], entry["problem"], entry["status"])]
    for key, label in (("problem", "Problem"), ("change", "Change"),
                       ("rationale", "Rationale"),
                       ("predicted", "Predicted"),
                       ("observed", "Observed"),
                       ("model", "Model"),
                       ("model_digest", "Model digest"),
                       ("bench", "Bench"), ("round", "Round"),
                       ("proposal_id", "Proposal"),
                       ("date", "Date"), ("status", "Status")):
        lines.append("- %s: %s" % (label, entry.get(key) or ""))
    return "\n".join(lines) + "\n"


def _outcome_block(entry_id, observed, status):
    return ("\n### Outcome for %s\n"
            "- Date: %s\n"
            "- Observed: %s\n"
            "- Status: %s\n" % (entry_id, _now(), _clean(observed),
                                status))


def _read_text(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except (OSError, UnicodeDecodeError):
        return ""


class _PortableLock:
    """A lockfile that works on Windows AND Linux: atomic
    O_CREAT|O_EXCL create, spin with a timeout, stale-lock
    fallback (a lock older than _STALE_LOCK_SECONDS is a crashed
    holder and is removed). Best-effort, never raises."""

    def __init__(self, path):
        self.path = str(path) + ".lock"
        self._fd = None

    def acquire(self, timeout=_LOCK_TIMEOUT_SECONDS):
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            try:
                self._fd = os.open(self.path,
                                   os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                try:
                    os.write(self._fd,
                             str(os.getpid()).encode("utf-8"))
                except OSError:
                    pass
                return True
            except FileExistsError:
                try:
                    age = time.time() - os.stat(self.path).st_mtime
                    if age > _STALE_LOCK_SECONDS:
                        os.unlink(self.path)
                        continue
                except OSError:
                    pass
            except OSError:
                return False
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.05)

    def release(self):
        try:
            if self._fd is not None:
                os.close(self._fd)
                self._fd = None
        except OSError:
            pass
        try:
            os.unlink(self.path)
        except OSError:
            pass

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *exc):
        self.release()
        return False


def _append_text(path, text):
    """Append ``text`` to the log, writing the header first when
    the file is new or empty. Returns True on success."""
    try:
        existing = _read_text(path)
        with open(path, "a", encoding="utf-8") as f:
            if not existing.strip():
                f.write(_HEADER)
            f.write(text)
        return True
    except OSError:
        return False


def begin_attempt(problem, change, rationale, predicted, model="",
                  model_digest="", bench="", round_no="",
                  proposal_id="", path=None):
    """Log a change BEFORE it is evaluated: the predicted outcome
    is fixed now, honestly, and can never be rewritten to match
    what happened. Returns the entry dict (with its id), or None
    when the log cannot be written. Never raises."""
    path = sim_path(path)
    entry = make_entry(problem, change, rationale, predicted,
                       model=model, model_digest=model_digest,
                       bench=bench, round_no=round_no,
                       proposal_id=proposal_id)
    lock = _PortableLock(path)
    try:
        if not lock.acquire():
            return None
        try:
            entry["id"] = new_entry_id(read_entries(path))
            if not _append_text(path, "\n" + _entry_block(entry)):
                return None
            return entry
        finally:
            lock.release()
    except Exception:  # noqa: BLE001 - SIM write: any failure means no entry, never a raise
        return None


def record_outcome(entry_id, observed, status, path=None):
    """Append the MEASURED outcome for ``entry_id`` (status kept /
    provisional / reverted). The original entry text is never
    rewritten — the outcome is a new block, so a later read sees
    both the prediction and what actually happened. Returns True
    when the block was appended, False when the id is unknown, the
    status is invalid, or the log cannot be written. Never raises."""
    if status not in SIM_STATUSES:
        return False
    entry_id = _clean(entry_id)
    if not entry_id:
        return False
    path = sim_path(path)
    lock = _PortableLock(path)
    try:
        if not lock.acquire():
            return False
        try:
            ids = {e.get("id") for e in read_entries(path)}
            if entry_id not in ids:
                return False
            return _append_text(
                path, _outcome_block(entry_id, observed, status))
        finally:
            lock.release()
    except Exception:  # noqa: BLE001 - SIM write: any failure means no outcome, never a raise
        return False


def _parse_entries(text):
    """Parse the log text into entry dicts. A malformed line or
    block is skipped, never raised; the latest outcome block wins
    for observed/status (the original entry text is untouched).
    Outcome blocks are appended at the END of the file, so they
    are matched to their entry by id — never to whatever entry
    heading came last."""
    entries = []
    by_id = {}
    current = None
    outcome_for = None
    for line in (text or "").splitlines():
        head = re.match(r"^## (SIM-\d+) — (.*?) — (\S+)\s*$", line)
        if head:
            current = {"id": head.group(1),
                       "problem": head.group(2).strip(),
                       "change": "", "rationale": "",
                       "predicted": "", "observed": _PENDING,
                       "model": "", "model_digest": "", "bench": "",
                       "round": "", "proposal_id": "",
                       "date": "", "status": head.group(3)}
            entries.append(current)
            by_id[current["id"]] = current
            outcome_for = None
            continue
        out_head = re.match(r"^### Outcome for (SIM-\d+)\s*$", line)
        if out_head:
            outcome_for = out_head.group(1)
            continue
        field = re.match(r"^- ([A-Za-z ]+): (.*)$", line)
        if not field:
            continue
        key = {"Problem": "problem", "Change": "change",
               "Rationale": "rationale", "Predicted": "predicted",
               "Observed": "observed", "Model": "model",
               "Model digest": "model_digest", "Bench": "bench",
               "Round": "round", "Proposal": "proposal_id",
               "Date": "date", "Status": "status"}.get(
                   field.group(1))
        if key is None:
            continue
        value = field.group(2).strip()
        if outcome_for is not None:
            target = by_id.get(outcome_for)
            if target is not None \
                    and key in ("observed", "status") and value:
                target[key] = value
        elif current is not None:
            current[key] = value
    return entries


def read_entries(path=None):
    """All SIM entries in file order, with the latest outcome
    merged in. [] when the log is missing or unreadable. Never
    raises."""
    try:
        return _parse_entries(_read_text(sim_path(path)))
    except Exception:  # noqa: BLE001 - SIM read: any failure means no entries, never a raise
        return []


def entries_for_group(entries, problem):
    """The entries for one problem group, failed (reverted) FIRST
    then newest first — the mandatory-read order: the failures are
    what a proposer must see before trying the same change again."""
    group = [e for e in (entries or [])
             if isinstance(e, dict) and e.get("problem") == problem]
    failed = sorted([e for e in group if e.get("status") == "reverted"],
                    key=lambda e: e.get("date") or "", reverse=True)
    rest = sorted([e for e in group if e.get("status") != "reverted"],
                  key=lambda e: e.get("date") or "", reverse=True)
    return failed + rest


def read_group(problem, model=None, model_digest=None, path=None):
    """The mandatory read before proposing a change for ``problem``:
    the group's entries that apply to this model identity, failed
    first, plus the proposal ids a reverted entry already blocked
    under this model. ``blocked_proposal_ids`` is what a proposer
    must skip — a reverted entry's proposal is not tried again
    under the same model without a new reason."""
    entries = [e for e in entries_for_group(read_entries(path),
                                            problem)
               if entry_applies(e, model, model_digest)]
    blocked = sorted({e.get("proposal_id") for e in entries
                      if e.get("status") == "reverted"
                      and e.get("proposal_id")})
    return {"entries": entries,
            "failed": [e for e in entries
                       if e.get("status") == "reverted"],
            "blocked_proposal_ids": blocked}


def find_by_proposal_id(entries, proposal_id):
    """The latest entry carrying ``proposal_id`` (or None)."""
    wanted = _clean(proposal_id)
    if not wanted:
        return None
    found = None
    for entry in entries or []:
        if isinstance(entry, dict) \
                and entry.get("proposal_id") == wanted:
            found = entry
    return found


def retry_allowed(problem, proposal_id, model=None, model_digest=None,
                  new_reason=None, path=None):
    """The retry gate: True when ``proposal_id`` may be tried for
    ``problem`` under this model identity. False when a reverted
    entry already blocked that proposal under this model and no
    new (non-blank) reason was given. Never raises."""
    try:
        if has_new_reason(new_reason):
            return True
        group = read_group(problem, model=model,
                           model_digest=model_digest, path=path)
        return _clean(proposal_id) not in group["blocked_proposal_ids"]
    except Exception:  # noqa: BLE001 - a failed gate read must not block a turn
        return True


def model_digest_for(base_url, model):
    """The Ollama manifest digest for ``model`` (GET /api/tags),
    or "" when Ollama cannot be reached or the model is not
    listed. Best-effort, stdlib only, never raises — a missing
    digest only weakens the identity match to name-only."""
    try:
        url = (base_url or "").rstrip("/") + "/api/tags"
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        for item in payload.get("models") or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "")
            if name == model or name.startswith(str(model) + ":") \
                    or str(model).startswith(name):
                return str(item.get("digest") or "")
        return ""
    except Exception:  # noqa: BLE001 - digest lookup is best-effort
        return ""
