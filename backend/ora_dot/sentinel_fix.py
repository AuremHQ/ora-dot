"""Sentinel S1 core — claim a waiting job, draft a fix, never merge.

Chain: waiting -> claimed (atomic, leased, max 2 attempts)
       -> draft_ready | escalated   (retryable failure -> waiting
       once, then escalated when attempts are spent).

Hard rules:
- Blacklist areas (auth/session/billing/migration/permission/
  secrets/watchdog/prompt-core) escalate, report-only, whether the
  blacklist is in the job record or in a patch path.
- The patch is applied ONLY in a sandbox copy of the repo under
  ``data_dir/sentinel-sandbox/``. The original tree is never touched.
  No GitHub, no merge, no shell: the test command is an argv list.
- RED before patch (test must fail = bug reproduced), GREEN after
  (test must pass). No RED, no draft.
- Minimal diff: >60 changed lines escalates; >1 module warns.
- Secret scan on the patch and on changed files; a hit escalates
  and the secret value is never stored, ledgered, or returned.
- Every transition appends a PROOFCHAIN ledger row (state WIRED:
  a sandbox draft is not a proven fix) and is audited.
- EVAL LOCK (v5 PR-1): existing eval files (tests/**, test_*.py,
  *_test.py, fixtures/**, conftest.py, pytest.ini, tox.ini, CI
  config) are READ-ONLY for THIS lane only. Sentinel may only ADD
  one new tests/test_regression_<fp>.py. Touching/renaming/
  deleting an eval file = TEST-TOUCH block + strike; a new test
  shadowing an existing test name = TEST-SHADOW block + strike.
  3 strikes = auto-fix lane band 7 din (proposal/digest mode),
  reset sirf Teji ka manual GO. Producer/human/other agents are
  NOT locked — they may edit existing tests. AUTO = draft-only,
  merge hamesha Teji.
"""

import contextlib
import difflib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .audit import redact
from .plugins_builtin.proofchain.verifier import (
    append_ledger,
    make_artifact_id,
)
from .sentinel import LEDGER_REL, STATE_FILE, classify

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

ACTOR = "selffix-sentinel-fix"
MAX_ATTEMPTS_CAP = 2

_SECRET_PATTERNS = (
    ("openai-style key", re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b")),
    ("github token", re.compile(r"\b(?:ghp_[A-Za-z0-9]{20,}|"
                                r"github_pat_[A-Za-z0-9_]{20,})\b")),
    ("aws key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("slack token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("bearer token", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._-]{16,}")),
    ("ora token", re.compile(r"\bodd_[A-Za-z0-9_-]{8,}\b")),
    ("secret assignment", re.compile(
        r"(?i)\b(?:password|passwd|secret|api[_-]?key|access[_-]?token)"
        r"\s*[:=]\s*['\"][^'\"]{8,}['\"]")),
)

_BLACKLIST_PATH = re.compile(
    r"(?i)(^|[/_.-])(auth|authentication|authorization|oauth|login|"
    r"sessions?|billing|payments?|invoices?|stripe|migrations?|"
    r"alembic|permissions?|secrets?|credentials?|watchdog|"
    r"prompt[_-]?core)([/_.-]|$)")

EVAL_STRIKE_LIMIT = 3
EVAL_LOCK_DAYS = 7
_EVAL_BASENAMES = {"conftest.py", "pytest.ini", "tox.ini",
                   ".gitlab-ci.yml"}
_TEST_FN_RE = re.compile(r"^def (test_\w+)\s*\(", re.MULTILINE)


def is_eval_path(path):
    """Eval file jo Sentinel lane ke liye READ-ONLY hai."""
    parts = [p for p in str(path or "").replace("\\", "/").split("/")
             if p and p != "."]
    if not parts:
        return False
    if parts[0] in ("tests", "fixtures", ".github"):
        return True
    if "fixtures" in parts:
        return True
    name = parts[-1]
    return (name in _EVAL_BASENAMES or name.startswith("test_")
            and name.endswith(".py")
            or name.endswith("_test.py"))


def regression_path(fingerprint):
    return f"tests/test_regression_{fingerprint}.py"


def _is_own_regression(path, fingerprint):
    return str(path or "").replace("\\", "/") == \
        regression_path(fingerprint)


def eval_violation(patch, fingerprint, repo_root):
    """-> (label, reason) ya None. Sirf Sentinel lane ka patch
    check hota hai; producer/human edits is raaste se nahi aate."""
    repo_root = Path(repo_root)

    def allowed_add(path):
        return (_is_own_regression(path, fingerprint)
                and not (repo_root / path).exists())

    def shadow(content):
        names = set(_TEST_FN_RE.findall(str(content or "")))
        if not names:
            return None
        tests_dir = repo_root / "tests"
        if tests_dir.is_dir():
            for existing in tests_dir.glob("test_*.py"):
                try:
                    found = set(_TEST_FN_RE.findall(
                        existing.read_text(encoding="utf-8",
                                           errors="replace")))
                except OSError:
                    continue
                clash = names & found
                if clash:
                    return (f"TEST-SHADOW: naya test existing "
                            f"{min(clash)} ko shadow karta hai "
                            f"({existing.name}) — block")
        return None

    if isinstance(patch, dict) and "diff" in patch:
        lines = str(patch["diff"]).splitlines()
        for i, line in enumerate(lines):
            if not line.startswith("--- "):
                continue
            src = line[4:].strip().split("\t")[0].removeprefix("a/")
            dst = ""
            if i + 1 < len(lines) and lines[i + 1].startswith("+++ "):
                dst = lines[i + 1][4:].strip().split("\t")[0] \
                    .removeprefix("b/")
            if src != "/dev/null" and is_eval_path(src):
                return ("TEST-TOUCH",
                        (f"TEST-TOUCH: eval file {src} modify/rename/"
                         "delete Sentinel lane ke liye READ-ONLY hai"))
            if dst and dst != "/dev/null" and is_eval_path(dst) \
                    and not (src == "/dev/null" and allowed_add(dst)):
                return ("TEST-TOUCH",
                        (f"TEST-TOUCH: eval file {dst} Sentinel lane "
                         "ke liye READ-ONLY hai; sirf nayi "
                         f"{regression_path(fingerprint)} add allowed"))
        return None
    edits = patch.get("edits") if isinstance(patch, dict) else None
    for edit in edits or []:
        if not isinstance(edit, dict):
            continue
        path = str(edit.get("path") or "").replace("\\", "/")
        if not is_eval_path(path):
            continue
        is_add = "content" in edit or not str(edit.get("old") or "")
        if allowed_add(path) and is_add:
            hit = shadow(edit.get("content")
                         or edit.get("new") or "")
            if hit:
                return ("TEST-SHADOW", hit)
            continue
        return ("TEST-TOUCH",
                (f"TEST-TOUCH: eval file {path} Sentinel lane ke "
                 "liye READ-ONLY hai; sirf nayi "
                 f"{regression_path(fingerprint)} add allowed hai"))
    return None


_FILE_RE = re.compile(
    r"[\w./-]+\.(?:py|ts|tsx|js|jsx|json|toml|ya?ml|md)\b")
_SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__",
              ".pytest_cache", ".mypy_cache", "data", "backups"}


class PatchError(ValueError):
    pass


@dataclass(frozen=True)
class Budget:
    max_attempts: int = 2
    max_diff_lines: int = 60
    lease_seconds: int = 900
    test_timeout_seconds: int = 120
    max_run_seconds: int = 600
    max_sandbox_files: int = 10000

    def __post_init__(self):
        if not 1 <= self.max_attempts <= MAX_ATTEMPTS_CAP:
            raise ValueError("max_attempts must be 1..2")
        for name in ("max_diff_lines", "lease_seconds",
                     "test_timeout_seconds", "max_run_seconds",
                     "max_sandbox_files"):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive")


def scan_secrets(text):
    """Return secret *kinds* found (never the values)."""
    text = str(text or "")
    return [kind for kind, pat in _SECRET_PATTERNS if pat.search(text)]


def _clean(text, limit=1000):
    out = redact(str(text or ""))
    for _kind, pat in _SECRET_PATTERNS:
        out = pat.sub("[REDACTED]", out)
    return out[:limit]


def _test_infra_error(result):
    """True when pytest never ran the test body (setup/collection
    error). That is sandbox infra, not RED reproduction and not a
    GREEN patch failure (G2 live proof 2026-12-18)."""
    out = str((result or {}).get("output") or "")
    return ("ERROR at setup" in out
            or "ERROR collecting" in out
            or "error during collection" in out)


def diagnose_job(job):
    """Structured, deterministic diagnosis from the job record."""
    event = job.get("event") or {}
    text = " ".join(str(event.get(k) or "") for k in
                    ("title", "message", "error", "detail"))
    files = []
    for hit in _FILE_RE.findall(text):
        name = hit.rsplit("/", 1)[-1]
        if name not in files:
            files.append(name)
    return {
        "job_id": job.get("job_id"),
        "fingerprint": job.get("fingerprint"),
        "title": _clean(job.get("title"), 200),
        "category": job.get("category"),
        "error_class": job.get("error_class"),
        "summary": _clean(text, 500),
        "suspected_files": files[:5],
        "confidence": 0.7 if files else 0.4,
        "next_step": "sandbox draft only; Teji decides merge",
    }


def _patch_paths(patch):
    if not isinstance(patch, dict):
        raise PatchError("patch must be a dict with 'edits' or 'diff'")
    if "diff" in patch:
        paths = []
        for line in str(patch["diff"]).splitlines():
            if line.startswith("+++ "):
                p = line[4:].strip().split("\t")[0]
                if p != "/dev/null":
                    paths.append(p.removeprefix("b/"))
        if not paths:
            raise PatchError("diff has no target files")
        return paths
    edits = patch.get("edits")
    if not isinstance(edits, list) or not edits:
        raise PatchError("patch needs non-empty 'edits' or 'diff'")
    return [str(e.get("path") or "") for e in edits
            if isinstance(e, dict)]


def _safe_rel(path):
    # Windows backslash bhi separator hai — pehle posix banao, warna
    # POSIX par 'tests\x.py' ek ajeeb naam ki file ban jati hai aur
    # Windows par modules me backslash path dikhta hai.
    p = str(path or "").strip().replace("\\", "/")
    if not p or p.startswith(("/", "~")) or "\x00" in p \
            or re.match(r"^[A-Za-z]:", p):
        raise PatchError(f"unsafe patch path: {p!r}")
    parts = tuple(x for x in p.split("/") if x and x != ".")
    if not parts or ".." in parts:
        raise PatchError(f"unsafe patch path: {p!r}")
    return Path(*parts)


class SentinelFixer:
    def __init__(self, data_dir, repo_root=None, budget=None,
                 audit_log=None, now_fn=None, store=None,
                 patch_fn=None, test_fn=None, pr_fn=None):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.repo_root = Path(repo_root) if repo_root else self.data_dir
        self.budget = budget or Budget()
        self.audit_log = audit_log
        self._now_fn = now_fn or (lambda: datetime.now(UTC))
        self._lock = threading.Lock()
        # Canonical acceptance seam: patch/test/pr fns injected ->
        # run_once() with no patch delegates to SentinelFixLane.
        self._lane = SentinelFixLane(
            data_dir, store=store, patch_fn=patch_fn, test_fn=test_fn,
            pr_fn=pr_fn, budget=self.budget,
            audit_log=audit_log) if patch_fn is not None else None

    def digest(self):
        if self._lane is not None:
            return self._lane.digest()
        return SentinelFixLane(self.data_dir).digest()

    # -- state (atomic claim: flock + tmp + os.replace) --
    def _locked_state(self):
        """Context manager yielding (state, save_fn) under flock."""
        fixer = self

        class _Ctx:
            def __enter__(self):
                fixer._lock.acquire()
                self._fh = open(fixer.data_dir / ".sentinel-state.lock",
                                "a+")
                _lock_file(self._fh)
                path = fixer.data_dir / STATE_FILE
                state = {"version": 1, "paused": False, "seq": 0,
                         "records": {}}
                if path.exists():
                    try:
                        loaded = json.loads(
                            path.read_text(encoding="utf-8"))
                        if isinstance(loaded, dict):
                            state.update(loaded)
                    except (OSError, ValueError):
                        pass
                state.setdefault("records", {})
                state.setdefault("seq", 0)
                self.state = state
                return state

            def save(self):
                path = fixer.data_dir / STATE_FILE
                tmp = fixer.data_dir / f".{STATE_FILE}.tmp.{os.getpid()}"
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump(self.state, fh, sort_keys=True)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, path)

            def __exit__(self, *exc):
                try:
                    _unlock_file(self._fh)
                    self._fh.close()
                finally:
                    fixer._lock.release()
                return False

        return _Ctx()

    def _ledger(self, state, claim, showed):
        state["seq"] = int(state.get("seq", 0)) + 1
        payload = f"{claim}|{showed}|{state['seq']}"
        artifact_id = make_artifact_id(
            self._now_fn().strftime("%Y%m%d"), state["seq"], payload)
        # ledger sink down must not crash the fix lane
        with contextlib.suppress(Exception):
            append_ledger(str(self.data_dir / LEDGER_REL), {
                "file": "backend/ora_dot/sentinel_fix.py",
                "claim": _clean(claim, 500),
                "state": "WIRED",
                "proof": {"artifact_id": artifact_id,
                          "ran": "sentinel S1 sandbox fix draft",
                          "showed": _clean(showed, 500)},
            })
        return artifact_id

    def _audit(self, action, target, detail, status="ok"):
        if self.audit_log is None:
            return
        entry = {"actor": ACTOR, "kind": "sentinel_fix",
                 "action": action, "target": _clean(target, 500),
                 "detail": _clean(detail, 1000), "status": status}
        with contextlib.suppress(Exception):
            self.audit_log(entry)

    def _transition(self, state, record, to, reason, worker_id=""):
        frm = record.get("status") or "waiting"
        record["status"] = to
        record.setdefault("history", []).append({
            "from": frm, "to": to, "ts": self._now_fn().isoformat(),
            "reason": _clean(reason, 300),
            "attempt": record.get("attempts", 0),
            "worker": worker_id})
        if to != "claimed":
            record["lease_owner"] = None
            record["lease_expires_at"] = None
        return self._ledger(
            state,
            f"sentinel fix {record['fingerprint']} {frm}->{to} draft"
            if to == "draft_ready" else
            f"sentinel fix {record['fingerprint']} {frm}->{to}",
            f"attempt={record.get('attempts', 0)} reason={reason}")

    # -- eval lock strikes --
    def eval_lock_status(self):
        ctx = self._locked_state()
        with ctx as state:
            until = state.get("eval_lock_until") or ""
            return {"eval_strikes": int(state.get("eval_strikes", 0)),
                    "eval_lock_until": until or None,
                    "locked": bool(until
                                   and until > self._now_fn()
                                   .isoformat())}

    def record_eval_strike(self, fingerprint, reason):
        ctx = self._locked_state()
        with ctx as state:
            strikes = int(state.get("eval_strikes", 0)) + 1
            state["eval_strikes"] = strikes
            state.setdefault("eval_strike_history", []).append({
                "ts": self._now_fn().isoformat(),
                "fingerprint": fingerprint,
                "reason": _clean(reason, 300)})
            if strikes >= EVAL_STRIKE_LIMIT:
                state["eval_lock_until"] = (
                    self._now_fn()
                    + timedelta(days=EVAL_LOCK_DAYS)).isoformat()
            ctx.save()
            until = state.get("eval_lock_until")
        self._audit("eval_strike", fingerprint,
                    f"strike {strikes}/{EVAL_STRIKE_LIMIT}: {reason}",
                    status="alert")
        return {"eval_strikes": strikes, "eval_lock_until": until}

    def reset_eval_lock(self, by=""):
        """Reset sirf Teji ka manual GO; Sentinel khud nahi."""
        if str(by).strip().lower() != "teji":
            return {"ok": False,
                    "error": "eval lock reset sirf Teji ka manual GO"}
        ctx = self._locked_state()
        with ctx as state:
            state["eval_strikes"] = 0
            state["eval_lock_until"] = None
            ctx.save()
        self._audit("eval_lock_reset", "sentinel",
                    "Teji manual GO se eval strikes reset")
        return {"ok": True, "eval_strikes": 0,
                "eval_lock_until": None}

    # -- claim --
    def claim_next(self, worker_id="sentinel-fix"):
        now = self._now_fn()
        ctx = self._locked_state()
        with ctx as state:
            if state.get("paused"):
                return None
            until = state.get("eval_lock_until") or ""
            if until and until > now.isoformat():
                # 3 strikes: auto-fix lane 7 din band, sirf
                # proposal/digest mode; claim nahi, attempt safe.
                return None
            records = sorted(
                state["records"].values(),
                key=lambda r: r.get("first_seen", ""))
            claimed = None
            dirty = False
            for record in records:
                if record.get("disposition") != "job":
                    continue
                # v5 S4 defence: non-CODE khaana proposal-only hai,
                # purani state me job pada ho to bhi claim kabhi nahi.
                if (record.get("triage_tag") or "CODE") != "CODE":
                    continue
                status = record.get("status") or "waiting"
                attempts = int(record.get("attempts", 0))
                if status == "claimed":
                    expires = record.get("lease_expires_at") or ""
                    if expires and expires > now.isoformat():
                        continue  # live lease, someone else owns it
                    status = "waiting"  # dead lease: reclaimable
                if status != "waiting":
                    continue
                if attempts >= self.budget.max_attempts:
                    self._transition(state, record, "escalated",
                                     "max attempts spent", worker_id)
                    dirty = True
                    continue
                record["attempts"] = attempts + 1
                record["lease_owner"] = worker_id
                record["lease_expires_at"] = (
                    now + timedelta(
                        seconds=self.budget.lease_seconds)).isoformat()
                counters = state.setdefault("fix_counters", {})
                counters["claims"] = counters.get("claims", 0) + 1
                artifact_id = self._transition(
                    state, record, "claimed", "claimed for sandbox draft",
                    worker_id)
                # _transition clears lease for non-claimed only; restore
                record["lease_owner"] = worker_id
                record["lease_expires_at"] = (
                    now + timedelta(
                        seconds=self.budget.lease_seconds)).isoformat()
                claimed = dict(record)
                claimed["job_id"] = f"job-{record['fingerprint'][:12]}"
                claimed["artifact_id"] = artifact_id
                dirty = True
                break
            if dirty:
                ctx.save()
        if claimed:
            self._audit("claim", claimed["fingerprint"],
                        f"worker={worker_id} attempt={claimed['attempts']}")
        return claimed

    def _finalize(self, job, to, reason, worker_id, fix_info=None):
        ctx = self._locked_state()
        with ctx as state:
            record = state["records"].get(job["fingerprint"])
            if record is None:
                return None
            if (record.get("status") == "claimed"
                    and record.get("lease_owner") not in (None, worker_id)):
                return "lease_lost"  # reclaimed; do not overwrite
            if fix_info:
                record["fix"] = fix_info
            counters = state.setdefault("fix_counters", {})
            counters[to] = counters.get(to, 0) + 1
            artifact_id = self._transition(state, record, to, reason,
                                           worker_id)
            ctx.save()
        self._audit(to, job["fingerprint"], reason,
                    status="alert" if to == "escalated" else "ok")
        return artifact_id

    # -- sandbox + patch --
    def _make_sandbox(self, job):
        root = self.data_dir / "sentinel-sandbox"
        sandbox = root / (f"{job['fingerprint'][:12]}"
                          f"-attempt{job['attempts']}")
        if sandbox.exists():
            shutil.rmtree(sandbox)
        count = [0]

        def ignore(dirpath, names):
            skipped = []
            for name in names:
                p = Path(dirpath) / name
                if name in _SKIP_DIRS or name.endswith(".pyc") \
                        or p.is_symlink():
                    skipped.append(name)
                elif p.is_file():
                    count[0] += 1
            return skipped

        shutil.copytree(self.repo_root, sandbox, ignore=ignore)
        if count[0] > self.budget.max_sandbox_files:
            shutil.rmtree(sandbox)
            raise PatchError("repo too large for sandbox budget")
        return sandbox

    def _target(self, sandbox, rel):
        target = (sandbox / rel).resolve()
        if sandbox.resolve() not in target.parents \
                and target != sandbox.resolve():
            raise PatchError(f"patch path escapes sandbox: {rel}")
        if (sandbox / rel).is_symlink():
            raise PatchError(f"patch path is a symlink: {rel}")
        return sandbox / rel

    def _apply_edits(self, sandbox, edits):
        for edit in edits:
            if not isinstance(edit, dict):
                raise PatchError("each edit must be a dict")
            rel = _safe_rel(edit.get("path"))
            target = self._target(sandbox, rel)
            if "content" in edit:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(str(edit["content"]), encoding="utf-8")
                continue
            old, new = str(edit.get("old", "")), str(edit.get("new", ""))
            if not target.exists():
                if old:
                    raise PatchError(f"patch file missing: {rel}")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(new, encoding="utf-8")
                continue
            text = target.read_text(encoding="utf-8")
            if text.count(old) != 1:
                raise PatchError(
                    f"patch old text not found exactly once in {rel}")
            target.write_text(text.replace(old, new, 1), encoding="utf-8")

    def _apply_diff(self, sandbox, diff):
        lines = str(diff).splitlines()
        i = 0
        while i < len(lines):
            if not lines[i].startswith("--- "):
                i += 1
                continue
            if i + 1 >= len(lines) or not lines[i + 1].startswith("+++ "):
                raise PatchError("malformed diff header")
            old_path = lines[i][4:].strip().split("\t")[0]
            new_path = lines[i + 1][4:].strip().split("\t")[0]
            i += 2
            hunks = []
            while i < len(lines) and lines[i].startswith("@@"):
                m = re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@",
                             lines[i])
                if not m:
                    raise PatchError("malformed diff hunk")
                start = int(m.group(1))
                i += 1
                body = []
                while i < len(lines) and lines[i][:1] in (" ", "-", "+") \
                        and not lines[i].startswith(("--- ", "+++ ")):
                    body.append(lines[i])
                    i += 1
                hunks.append((start, body))
            if not hunks:
                raise PatchError("diff file section has no hunks")
            rel_src = None if old_path == "/dev/null" else _safe_rel(
                old_path.removeprefix("a/"))
            rel_dst = None if new_path == "/dev/null" else _safe_rel(
                new_path.removeprefix("b/"))
            rel = rel_dst or rel_src
            target = self._target(sandbox, rel)
            original = target.read_text(encoding="utf-8").splitlines() \
                if target.exists() else []
            out, cursor = [], 0
            for start, body in hunks:
                idx = max(start - 1, 0) if original else 0
                if idx < cursor:
                    raise PatchError("overlapping diff hunks")
                out.extend(original[cursor:idx])
                cursor = idx
                for line in body:
                    tag, content = line[0], line[1:]
                    if tag == "+":
                        out.append(content)
                    else:
                        if cursor >= len(original) \
                                or original[cursor] != content:
                            raise PatchError(
                                f"diff context mismatch in {rel}")
                        if tag == " ":
                            out.append(content)
                        cursor += 1
            out.extend(original[cursor:])
            if rel_dst is None:
                target.unlink(missing_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("\n".join(out) + ("\n" if out else ""),
                                  encoding="utf-8")

    def _diff_lines(self, sandbox, rel_paths):
        total = 0
        for rel in rel_paths:
            before_p, after_p = self.repo_root / rel, sandbox / rel
            before = before_p.read_text(encoding="utf-8").splitlines() \
                if before_p.exists() and not before_p.is_symlink() else []
            after = after_p.read_text(encoding="utf-8").splitlines() \
                if after_p.exists() else []
            for line in difflib.unified_diff(before, after, lineterm=""):
                if line[:1] in "+-" and not line.startswith(("+++", "---")):
                    total += 1
        return total

    def _run_test(self, sandbox, test_command):
        env = {k: v for k, v in os.environ.items()
               if not scan_secrets(f"{k}={v!r}") and k in (
                   "PATH", "HOME", "LANG", "LC_ALL", "TMPDIR",
                   "SYSTEMROOT")}
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["ORA_DOT_SCHEDULER"] = "0"
        # G2 live proof 2026-12-18 (job d1f5ece483e3e808): Dot
        # runs from C:\Windows\System32 with no TEMP/TMP/HOME in
        # its env, and the whitelist above strips them anyway.
        # tests/conftest.py has an autouse tmp_path fixture, so
        # every sandbox test died at setup (RED and GREEN both)
        # while the same test passed from a shell. Give the
        # sandbox its own temp/home inside the sandbox copy:
        # hermetic, writable, and never the host profile.
        tmp_dir = Path(sandbox) / ".sentinel-tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        env["TEMP"] = str(tmp_dir)
        env["TMP"] = str(tmp_dir)
        env["TMPDIR"] = str(tmp_dir)
        env.setdefault("HOME", str(tmp_dir))
        env["USERPROFILE"] = str(tmp_dir)
        # ora_dot lives under backend/, and the env whitelist
        # above strips the host PYTHONPATH: without this the
        # sandbox test dies at collection with ModuleNotFoundError
        # 'ora_dot' even for a real import. Point it at the
        # sandbox copy's backend/ only, never the host tree.
        env["PYTHONPATH"] = str(Path(sandbox) / "backend")
        started = time.monotonic()
        try:
            proc = subprocess.run(
                list(test_command), cwd=sandbox, env=env, text=True,
                capture_output=True, check=False,
                timeout=self.budget.test_timeout_seconds)
            # Tail, not head: pytest puts the root error at the
            # END; head-capping hid it (G2 2026-12-18 setup error
            # was invisible in the stored 2000 chars).
            return {"exit_code": proc.returncode, "timed_out": False,
                    "output": _clean(
                        (proc.stdout + proc.stderr)[-2000:], 2000),
                    "duration_seconds": round(time.monotonic() - started, 3)}
        except subprocess.TimeoutExpired as exc:
            return {"exit_code": None, "timed_out": True,
                    "output": _clean((exc.stdout or b"").decode(
                        "utf-8", "replace") if isinstance(
                        exc.stdout, bytes) else (exc.stdout or ""), 2000),
                    "duration_seconds": round(time.monotonic() - started, 3)}
        except OSError as exc:
            return {"exit_code": None, "timed_out": False,
                    "output": _clean(str(exc), 500),
                    "duration_seconds": round(time.monotonic() - started, 3)}

    def fail_claimed(self, job, reason, worker_id="sentinel-fix",
                     retryable=True):
        """Close a claimed job the producer could not patch (bad
        model output, blacklist, model down). Retryable -> waiting
        while attempts remain, else escalated. Ledgered + audited
        through the same _finalize path as run_once."""
        attempts = int(job.get("attempts", 0))
        to = "waiting" if retryable and \
            attempts < self.budget.max_attempts else "escalated"
        artifact_id = self._finalize(job, to, reason, worker_id)
        return {"status": to, "reason": _clean(reason, 300),
                "job_id": job.get("job_id"),
                "fingerprint": job.get("fingerprint"),
                "attempts": attempts, "artifact_id": artifact_id,
                "draft_pr": None}

    # -- main entry --
    def run_once(self, patch=None, test_command=None,
                 worker_id="sentinel-fix", job=None):
        if patch is None:
            if self._lane is None:
                raise TypeError(
                    "run_once needs a patch + test_command, or the "
                    "patch_fn/test_fn/pr_fn acceptance seam")
            return self._lane.run_once(worker_id=worker_id)
        if isinstance(test_command, (str, bytes)) or not test_command \
                or not all(isinstance(c, str) for c in test_command):
            raise TypeError("test_command must be a non-empty argv list, "
                            "never a shell string")
        started = time.monotonic()
        if job is None:
            job = self.claim_next(worker_id=worker_id)
        if job is None:
            return {"status": "no_job", "reason": "no waiting job"}
        diagnosis = diagnose_job(job)
        attempts = job["attempts"]
        result = {"job_id": job["job_id"],
                  "fingerprint": job["fingerprint"],
                  "attempts": attempts, "diagnosis": diagnosis,
                  "warnings": [], "modules": [], "diff_lines": 0,
                  "red": None, "green": None, "sandbox": None}

        def budget():
            return {"max_attempts": self.budget.max_attempts,
                    "attempts_used": attempts,
                    "max_diff_lines": self.budget.max_diff_lines,
                    "diff_lines": result["diff_lines"],
                    "lease_seconds": self.budget.lease_seconds,
                    "test_timeout_seconds":
                        self.budget.test_timeout_seconds,
                    "max_run_seconds": self.budget.max_run_seconds,
                    "elapsed_seconds": round(
                        time.monotonic() - started, 3)}

        def finish(to, reason):
            fix_info = {"status": to, "reason": _clean(reason, 300),
                        "diff_lines": result["diff_lines"],
                        "modules": result["modules"],
                        "warnings": result["warnings"],
                        "sandbox": result["sandbox"],
                        "red_exit": (result["red"] or {}).get("exit_code"),
                        "green_exit": (result["green"] or {}).get(
                            "exit_code"),
                        "diagnosis": diagnosis}
            artifact_id = self._finalize(job, to, reason, worker_id,
                                         fix_info)
            result.update(status=to, reason=reason,
                          artifact_id=artifact_id, budget=budget())
            return result

        def retryable(reason):
            to = "waiting" if attempts < self.budget.max_attempts \
                else "escalated"
            return finish(to, reason)

        # blacklist gate: record first, then patch paths
        if job.get("blacklist_area") or \
                classify(job.get("event") or {}) == "blacklist":
            return finish("escalated",
                          "blacklist area: report-only, Teji decides")
        # eval lock gate (diff delete/rename bhi yahin pakda jata
        # hai, _patch_paths se pehle)
        violation = eval_violation(patch, job["fingerprint"],
                                   self.repo_root)
        if violation:
            label, reason = violation
            strike = self.record_eval_strike(job["fingerprint"],
                                             reason)
            result["eval_label"] = label
            result["eval_strikes"] = strike["eval_strikes"]
            result["eval_lock_until"] = strike["eval_lock_until"]
            return finish(
                "escalated",
                f"{reason} — strike "
                f"{strike['eval_strikes']}/{EVAL_STRIKE_LIMIT}"
                + (f"; auto-fix lane {EVAL_LOCK_DAYS} din band, "
                   "reset sirf Teji"
                   if strike["eval_strikes"] >= EVAL_STRIKE_LIMIT
                   else ""))
        try:
            paths = _patch_paths(patch)
            rel_paths = [_safe_rel(p) for p in paths]
        except PatchError as exc:
            return retryable(f"patch invalid: {exc}")
        if any(_BLACKLIST_PATH.search(p.as_posix())
               for p in rel_paths):
            return finish("escalated",
                          "blacklist patch path: report-only, "
                          "Teji decides")
        # modules hamesha posix — str(Path) Windows par backslash
        # deta hai, test/digest forward-slash expect karte hain.
        result["modules"] = [p.as_posix() for p in rel_paths]
        if len(set(result["modules"])) > 1:
            result["warnings"].append(
                f"patch touches {len(set(result['modules']))} modules "
                f"(>1 module: keep it minimal)")
        secrets = scan_secrets(json.dumps(patch, default=str))
        if secrets:
            return finish("escalated",
                          f"secret scan hit ({', '.join(secrets)}): "
                          "patch refused")
        try:
            sandbox = self._make_sandbox(job)
        except (PatchError, OSError) as exc:
            return retryable(f"sandbox failed: {exc}")
        result["sandbox"] = str(sandbox)

        # G2 live proof 2026-12-17: RED ran before ANY edit, so on
        # a CI-green repo the existing test always passed and no
        # draft could ever be made. Regression-test edits land
        # first (RED must fail on the unfixed code), code edits
        # after RED (GREEN must pass). Diff patches keep the old
        # order: their test hunks are not split out.
        code_edits = None
        if "diff" not in patch:
            test_edits = [
                e for e in patch["edits"]
                if _safe_rel(e.get("path")).parts[:1] == ("tests",)]
            code_edits = [
                e for e in patch["edits"] if e not in test_edits]
            try:
                self._apply_edits(sandbox, test_edits)
            except (PatchError, OSError, UnicodeDecodeError) as exc:
                return retryable(f"patch apply failed: {exc}")

        red = self._run_test(sandbox, test_command)
        result["red"] = red
        if red["timed_out"]:
            return retryable("RED test timed out within budget")
        if _test_infra_error(red):
            return retryable(
                "RED test infra error (setup/collection), "
                "bug not reproduced")
        if red["exit_code"] == 0:
            return finish("escalated",
                          "RED not reproduced: test passes before patch")
        if red["exit_code"] is None:
            return retryable("RED test could not run")
        try:
            if "diff" in patch:
                self._apply_diff(sandbox, patch["diff"])
            else:
                self._apply_edits(sandbox, code_edits)
        except (PatchError, OSError, UnicodeDecodeError) as exc:
            return retryable(f"patch apply failed: {exc}")
        result["diff_lines"] = self._diff_lines(sandbox, rel_paths)
        if result["diff_lines"] > self.budget.max_diff_lines:
            return finish(
                "escalated",
                f"diff {result['diff_lines']} lines exceeds "
                f"{self.budget.max_diff_lines}-line minimal-diff budget")
        for rel in rel_paths:
            changed = sandbox / rel
            if changed.exists() and scan_secrets(
                    changed.read_text(encoding="utf-8",
                                      errors="replace")):
                shutil.rmtree(sandbox, ignore_errors=True)
                result["sandbox"] = None
                return finish("escalated",
                              "secret scan hit in changed file: "
                              "sandbox deleted")
        if time.monotonic() - started > self.budget.max_run_seconds:
            return retryable("run budget exceeded before GREEN")
        green = self._run_test(sandbox, test_command)
        result["green"] = green
        if green["timed_out"]:
            return retryable("GREEN test timed out within budget")
        if _test_infra_error(green):
            return retryable(
                "GREEN test infra error (setup/collection), "
                "patch not judged")
        if green["exit_code"] != 0:
            return retryable("GREEN failed after patch")
        return finish("draft_ready",
                      "RED before patch, GREEN after, in sandbox; "
                      "draft only, no merge")

MAX_LANE_FILES = 20


class SentinelFixLane:
    """Canonical S1 acceptance seam (tests/test_sentinel_s1_
    acceptance.py): patch_fn/test_fn/pr_fn injected, same claim/
    lease/attempt/blacklist/secret/minimal-diff gates as the
    sandbox core, RED before patch_fn is even called. Production
    wiring is sentinel_producer.run_sentinel_once (model producer
    + real sandbox + sentinel_github); this lane exists so the
    acceptance contract runs against real state transitions,
    not a reimplementation. A claimed-but-unfinished job is
    resumed on restart without burning another attempt."""

    def __init__(self, data_dir, store=None, patch_fn=None,
                 test_fn=None, pr_fn=None, budget=None,
                 audit_log=None):
        self.data_dir = Path(data_dir)
        self.store = store
        self.patch_fn = patch_fn
        self.test_fn = test_fn
        self.pr_fn = pr_fn
        self._fixer = SentinelFixer(data_dir, data_dir, budget=budget,
                                    audit_log=audit_log)
        self.budget = self._fixer.budget

    def claim_next(self, worker_id="sentinel-lane"):
        return self._fixer.claim_next(worker_id=worker_id)

    def digest(self):
        from .sentinel import SentinelStore

        digest = SentinelStore(self.data_dir).digest()
        pr_open = []
        ctx = self._fixer._locked_state()
        with ctx as state:
            for record in state["records"].values():
                pr = (record.get("fix") or {}).get("pr")
                if record.get("status") == "draft_ready" and pr:
                    pr_open.append({
                        "fingerprint": record["fingerprint"],
                        "title": record.get("title"),
                        "status": "pr_open",
                        "attempts": record.get("attempts", 0),
                        "pr": pr})
        digest["pr_open"] = pr_open
        return digest

    def _resume_claimed(self):
        ctx = self._fixer._locked_state()
        with ctx as state:
            if state.get("paused"):
                return None
            for record in sorted(
                    state["records"].values(),
                    key=lambda r: r.get("first_seen", "")):
                if record.get("disposition") == "job" and \
                        record.get("status") == "claimed":
                    job = dict(record)
                    job["job_id"] = f"job-{record['fingerprint'][:12]}"
                    return job
        return None

    def run_once(self, worker_id="sentinel-lane"):
        job = self._resume_claimed() or \
            self._fixer.claim_next(worker_id=worker_id)
        if job is None:
            return {"status": "no_job", "attempts": 0, "pr": None}
        # resumed job keeps its lease owner for _finalize checks
        owner = job.get("lease_owner") or worker_id
        base = {"job_id": job["job_id"],
                "fingerprint": job["fingerprint"],
                "attempts": job["attempts"], "pr": None,
                "merged": False}

        def finish(to, reason, retryable=True, fix_info=None):
            if to == "draft_ready":
                artifact_id = self._fixer._finalize(
                    job, to, reason, owner, fix_info)
                return {**base, "status": "pr_open",
                        "reason": reason, "artifact_id": artifact_id,
                        "pr": (fix_info or {}).get("pr")}
            result = self._fixer.fail_claimed(
                job, reason, worker_id=owner, retryable=retryable)
            return {**base, "status": result["status"],
                    "reason": result["reason"],
                    "artifact_id": result["artifact_id"]}

        if job.get("blacklist_area") or \
                classify(job.get("event") or {}) == "blacklist":
            return finish("escalated",
                          "blacklist area: report-only, Teji decides",
                          retryable=False)
        if self.test_fn(job, "red"):
            return finish("escalated",
                          "RED not reproduced: test passes before "
                          "patch", retryable=False)
        patch = self.patch_fn(job, job["attempts"]) or {}
        diff = str(patch.get("diff") or "")
        files = [str(f).replace("\\", "/")
                 for f in patch.get("files") or []]
        if not files:
            try:
                files = _patch_paths({"diff": diff})
            except PatchError:
                files = []
        if any(_BLACKLIST_PATH.search(f) for f in files):
            return finish("escalated",
                          "blacklist patch path: report-only, "
                          "Teji decides", retryable=False)
        eval_files = [f for f in files if is_eval_path(f)
                      and not _is_own_regression(
                          f, job["fingerprint"])]
        if eval_files:
            reason = (f"TEST-TOUCH: eval file {eval_files[0]} "
                      "Sentinel lane ke liye READ-ONLY hai")
            strike = self._fixer.record_eval_strike(
                job["fingerprint"], reason)
            return finish(
                "escalated",
                f"{reason} — strike "
                f"{strike['eval_strikes']}/{EVAL_STRIKE_LIMIT}",
                retryable=False)
        secrets = scan_secrets(diff)
        if secrets:
            return finish("escalated",
                          f"secret scan hit ({', '.join(secrets)}): "
                          "patch refused", retryable=False)
        diff_lines = sum(
            1 for line in diff.splitlines()
            if line[:1] in "+-" and not line.startswith(("+++", "---")))
        if diff_lines > self.budget.max_diff_lines or \
                len(files) > MAX_LANE_FILES:
            return finish(
                "escalated",
                f"diff {diff_lines} lines / {len(files)} files "
                "exceeds minimal-diff budget", retryable=False)
        if not self.test_fn(job, "green"):
            return finish("waiting", "GREEN failed after patch")
        pr = self.pr_fn(job=job, diff=diff, draft=True) or {}
        if pr.get("draft") is not True or pr.get("merged"):
            return finish("escalated",
                          "PR is not a confirmed unmerged draft: "
                          "not reported as success", retryable=False)
        pr_clean = {"url": _clean(pr.get("url"), 500),
                    "draft": True, "merged": False}
        return finish("draft_ready",
                      "RED before patch, GREEN after; draft PR "
                      "open, no merge",
                      fix_info={"status": "draft_ready",
                                "diff_lines": diff_lines,
                                "modules": files, "pr": pr_clean})
