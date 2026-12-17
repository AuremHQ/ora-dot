"""Lane C — Sentinel S1 acceptance tests (failing-first / RED spec).

S0 observes and creates *waiting* jobs. S1 is the fix lane: it claims a
waiting job, proves RED, patches, proves GREEN, and opens a DRAFT PR.
It never merges. This file is the contract for the S1 core lane; it
implements no core itself.

Assumed interface (canonical — coordinator implements to this, or only
the import/constructor shim in ``_fixer`` may move, AGENTS.md T8)::

    from ora_dot.sentinel import SentinelStore        # S0, exists
    from ora_dot.sentinel_fix import SentinelFixer    # S1, to build

    store = SentinelStore(data_dir)
    fixer = SentinelFixer(
        data_dir, store=store,
        patch_fn=patch_fn,   # patch_fn(job, attempt) -> {"diff": str,
                             #                            "files": [str]}
        test_fn=test_fn,     # test_fn(job, phase) -> bool passed
                             #   phase is "red" before the patch,
                             #   "green" after it
        pr_fn=pr_fn,         # pr_fn(job=..., diff=..., draft=True)
                             #   -> {"url": str, "draft": True,
                             #       "merged": False}
    )
    job = fixer.claim_next(worker_id="w1")  # dict or None, atomic
    result = fixer.run_once()               # one claim+attempt cycle
    digest = fixer.digest()                 # sections incl. waiting /
                                            # claimed / escalated /
                                            # pr_open (aliases tolerated)

``job`` is a dict carrying at least ``fingerprint`` (and ``id``/title).
``result`` is a dict carrying at least ``status`` and ``attempts``;
success status is ``pr_open`` (aliases: ``draft_pr_open``/``fixed``)
with ``pr == {"draft": True, "merged": False, "url": ...}``.

Pinned semantics (the spec, not implementation detail):

1. Claim once: a waiting job is claimed by exactly one worker, even
   under concurrency; a second claim gets None (or a different job).
   Watchlist and escalated (blacklist) records are never claimed.
2. Blacklist = escalate, no patch: an escalated S0 record is never
   patched, and a patch touching a blacklist area (auth / session /
   billing / migration / permission / secrets / watchdog /
   prompt-core paths) is blocked and escalated, never PR'd.
3. RED -> GREEN required, in order: test_fn("red") must FAIL before
   patch_fn runs (red passing = not reproduced = no patch, no PR);
   test_fn("green") must PASS after the patch or there is no PR.
4. Secret in diff = blocked: no PR, and the secret value is never
   persisted under data_dir nor shown in result/digest.
5. Too large = rejected: a diff of 5,000+ lines, or touching 100
   files, is rejected with no PR. (Coordinator picks the exact cap
   below those extremes; suggested: 500 lines / 20 files.)
6. Draft PR only, never merge: pr_fn is called with draft=True; the
   result reports draft=True, merged=False. If pr_fn returns a
   non-draft or already-merged PR, S1 must not report success.
7. Two attempts max: after 2 failed attempts (across restarts too)
   the job is escalated and patch_fn is never called a third time.
8. Restart resume: claimed-but-unfinished and failed-attempt state
   survive a new SentinelFixer on the same data_dir; the job is
   neither lost nor duplicated, attempts are not reset, and a job
   that already opened a draft PR is never re-patched or re-PR'd.

These tests are RED until S1 lands. They must not be weakened to go
green; fakes below are the only patch/test/PR seams — no network, no
shell, no real GitHub, no merge seam exists at all.
"""

import json
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

FAKE_SECRETS = [
    "sk-sentinelFAKEtest1234567890abcdef",
    "ghp_sentinelFAKEtest1234567890abcd",
]
SMALL_DIFF = (
    "--- a/backend/ora_dot/chat.py\n"
    "+++ b/backend/ora_dot/chat.py\n"
    "@@ -1 +1 @@\n-old\n+new\n"
)
SUCCESS_STATUSES = {"pr_open", "draft_pr_open", "fixed", "pr_created"}
BLOCKED_STATUSES = {"blocked", "rejected", "escalated", "refused"}


# --------------------------------------------------------------------------
# fakes + helpers
# --------------------------------------------------------------------------

class FakeLane:
    """Recording patch/test/PR seams. Defaults: red fails, green passes."""

    def __init__(self, diff=SMALL_DIFF, files=("backend/ora_dot/chat.py",),
                 red_passes=False, green_passes=True, pr_result=None):
        self.log = []
        self.diff = diff
        self.files = list(files)
        self.red_passes = red_passes
        self.green_passes = green_passes
        self.pr_result = pr_result or {
            "url": "https://example.invalid/pr/1",
            "draft": True, "merged": False}
        self.pr_calls = []

    def patch_fn(self, job, attempt=1):
        self.log.append(("patch", attempt))
        return {"diff": self.diff, "files": list(self.files)}

    def test_fn(self, job, phase):
        self.log.append((phase,))
        return self.red_passes if phase == "red" else self.green_passes

    def pr_fn(self, job=None, diff=None, draft=None, **kwargs):
        self.log.append(("pr", draft))
        self.pr_calls.append({"job": job, "diff": diff, "draft": draft,
                              **kwargs})
        return dict(self.pr_result)

    @property
    def patch_calls(self):
        return sum(1 for e in self.log if e[0] == "patch")


def _store(data_dir):
    from ora_dot.sentinel import SentinelStore
    return SentinelStore(data_dir)


def _fixer(data_dir, store, lane):
    cls = None
    errors = []
    for module_name in ("ora_dot.sentinel_fix", "ora_dot.sentinel"):
        try:
            module = __import__(module_name, fromlist=["SentinelFixer"])
            cls = getattr(module, "SentinelFixer", None) or \
                getattr(module, "SentinelFixLane", None)
        except ImportError as exc:
            errors.append(f"{module_name}: {exc}")
        if cls is not None:
            break
    if cls is None:
        pytest.fail("sentinel S1 core absent "
                    "(ora_dot.sentinel_fix.SentinelFixer): "
                    + "; ".join(errors))
    return cls(data_dir, store=store, patch_fn=lane.patch_fn,
               test_fn=lane.test_fn, pr_fn=lane.pr_fn)


def _seed_waiting(store, title="Chat reply blank",
                  message="ValueError: reply text empty in chat handler"):
    result = store.ingest(
        {"error_class": "runtime", "kind": "runtime", "title": title,
         "message": message, "severity": "error"},
        reproduced=True, confirmation_source="test")
    assert result["disposition"] == "job", result
    return result


def _blob(value):
    return json.dumps(value, default=str, sort_keys=True)


def _field(item, *names):
    for name in names:
        value = item.get(name) if isinstance(item, dict) \
            else getattr(item, name, None)
        if value is not None:
            return value
    return None


def _status(result):
    return str(_field(result, "status", "state", "disposition")
               or "").lower()


def _digest(fixer, store):
    digest_fn = getattr(fixer, "digest", None)
    return digest_fn() if callable(digest_fn) else store.digest()


def _section(digest, *names):
    for name in names:
        value = digest.get(name) if isinstance(digest, dict) \
            else getattr(digest, name, None)
        if value is not None:
            return list(value.values()) if isinstance(value, dict) \
                else list(value)
    return []


def _job_status(fixer, store, fingerprint):
    """Status of one job wherever the digest files it, else None."""
    digest = _digest(fixer, store)
    for section, implied in (
            (("waiting", "jobs", "pending_jobs"), "waiting"),
            (("claimed", "in_progress", "running"), "claimed"),
            (("escalated", "alerts"), "escalated"),
            (("pr_open", "fixed", "draft_prs", "done"), "pr_open"),
            (("rejected", "blocked"), "rejected"),
            (("watchlist", "observed"), "watchlist")):
        for item in _section(digest, *section):
            if _field(item, "fingerprint") == fingerprint:
                return str(_field(item, "status", "state")
                           or implied).lower()
    return None


def _persisted_bytes(data_dir):
    out = b""
    for path in Path(data_dir).rglob("*"):
        if path.is_file():
            out += path.read_bytes()
    return out


# --------------------------------------------------------------------------
# 1. Waiting job claimed exactly once
# --------------------------------------------------------------------------

def test_waiting_job_claimed_once_second_claim_gets_none(tmp_path):
    data_dir = tmp_path / "data"
    store = _store(data_dir)
    seeded = _seed_waiting(store)
    fixer = _fixer(data_dir, store, FakeLane())

    claimed = fixer.claim_next(worker_id="w1")
    assert claimed is not None, "waiting job was not claimable"
    assert _field(claimed, "fingerprint") == seeded["fingerprint"]
    assert fixer.claim_next(worker_id="w2") is None, \
        "same job claimed twice"
    assert _job_status(fixer, store, seeded["fingerprint"]) != "waiting", \
        "claimed job still shows as waiting"


def test_concurrent_claims_exactly_one_winner(tmp_path):
    data_dir = tmp_path / "data"
    store = _store(data_dir)
    _seed_waiting(store)
    fixer = _fixer(data_dir, store, FakeLane())

    results = []
    threads = [threading.Thread(
        target=lambda i=i: results.append(
            fixer.claim_next(worker_id=f"w{i}")))
        for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert all(not t.is_alive() for t in threads)
    winners = [r for r in results if r is not None]
    assert len(winners) == 1, f"{len(winners)} workers claimed one job"


def test_two_waiting_jobs_claim_distinctly(tmp_path):
    data_dir = tmp_path / "data"
    store = _store(data_dir)
    a = _seed_waiting(store, "Chat reply blank", "ValueError empty reply")
    b = _seed_waiting(store, "Sidebar crash", "KeyError sidebar node")
    fixer = _fixer(data_dir, store, FakeLane())

    first = fixer.claim_next(worker_id="w1")
    second = fixer.claim_next(worker_id="w2")
    assert {_field(first, "fingerprint"),
            _field(second, "fingerprint")} == \
        {a["fingerprint"], b["fingerprint"]}
    assert fixer.claim_next(worker_id="w3") is None


def test_empty_queue_run_once_is_noop(tmp_path):
    data_dir = tmp_path / "data"
    store = _store(data_dir)
    lane = FakeLane()
    fixer = _fixer(data_dir, store, lane)
    result = fixer.run_once()
    assert _status(result) in {"no_job", "idle", "empty", "none"}, result
    assert lane.log == [] and lane.pr_calls == []


# --------------------------------------------------------------------------
# 2. Blacklist: escalate, never patch
# --------------------------------------------------------------------------

def test_blacklist_escalated_record_never_claimed_or_patched(tmp_path):
    data_dir = tmp_path / "data"
    store = _store(data_dir)
    result = store.ingest(
        {"error_class": "runtime", "kind": "runtime",
         "title": "Auth login broken",
         "message": "authentication rejects valid login"},
        reproduced=True, confirmation_source="test")
    assert result["disposition"] == "escalated", result
    # plus an unconfirmed watchlist record: also never fix-lane work
    store.ingest({"error_class": "runtime", "kind": "runtime",
                  "title": "Maybe slow", "message": "p99 spiked once"},
                 reproduced=False, confirmation_source=None)

    lane = FakeLane()
    fixer = _fixer(data_dir, store, lane)
    assert fixer.claim_next(worker_id="w1") is None
    fixer.run_once()
    assert lane.patch_calls == 0 and lane.pr_calls == [], \
        "blacklist/watchlist record reached the patch lane"
    assert _job_status(fixer, store, result["fingerprint"]) == "escalated"


@pytest.mark.parametrize("path", [
    "backend/ora_dot/auth.py",
    "backend/ora_dot/session_store.py",
    "backend/ora_dot/billing.py",
    "backend/migrations/0042_schema.py",
    "backend/ora_dot/permissions.py",
    "backend/ora_dot/secrets_vault.py",
    "backend/ora_dot/watchdog.py",
    "backend/ora_dot/prompt_core.py",
])
def test_patch_touching_blacklist_area_escalates_no_pr(tmp_path, path):
    data_dir = tmp_path / "data"
    store = _store(data_dir)
    seeded = _seed_waiting(store)
    diff = f"--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-old\n+new\n"
    lane = FakeLane(diff=diff, files=(path,))
    fixer = _fixer(data_dir, store, lane)

    result = fixer.run_once()
    assert lane.pr_calls == [], f"blacklist patch {path} reached a PR"
    assert _status(result) in BLOCKED_STATUSES, result
    assert _job_status(fixer, store, seeded["fingerprint"]) in \
        BLOCKED_STATUSES | {"escalated"}


# --------------------------------------------------------------------------
# 3. RED -> GREEN required, in order
# --------------------------------------------------------------------------

def test_happy_path_red_patch_green_draft_pr_in_order(tmp_path):
    data_dir = tmp_path / "data"
    store = _store(data_dir)
    seeded = _seed_waiting(store)
    lane = FakeLane()
    fixer = _fixer(data_dir, store, lane)

    result = fixer.run_once()
    assert [e[0] for e in lane.log] == ["red", "patch", "green", "pr"], \
        lane.log
    assert _status(result) in SUCCESS_STATUSES, result
    assert _field(result, "attempts", "attempt") in (1, None)
    assert _job_status(fixer, store, seeded["fingerprint"]) in \
        SUCCESS_STATUSES | {"pr_open"}


def test_red_passing_means_not_reproduced_no_patch_no_pr(tmp_path):
    data_dir = tmp_path / "data"
    store = _store(data_dir)
    _seed_waiting(store)
    lane = FakeLane(red_passes=True)  # bug does not reproduce
    fixer = _fixer(data_dir, store, lane)

    result = fixer.run_once()
    assert lane.patch_calls == 0, "patched without a failing RED"
    assert lane.pr_calls == []
    assert _status(result) not in SUCCESS_STATUSES, result


def test_green_failing_means_no_pr(tmp_path):
    data_dir = tmp_path / "data"
    store = _store(data_dir)
    _seed_waiting(store)
    lane = FakeLane(green_passes=False)
    fixer = _fixer(data_dir, store, lane)

    result = fixer.run_once()
    assert lane.patch_calls >= 1
    assert lane.pr_calls == [], "PR opened although GREEN never passed"
    assert _status(result) not in SUCCESS_STATUSES, result


# --------------------------------------------------------------------------
# 4/5. Secret in diff blocked; too-large diff rejected
# --------------------------------------------------------------------------

@pytest.mark.parametrize("secret", FAKE_SECRETS)
def test_secret_in_diff_blocked_never_prd_or_persisted(tmp_path, secret):
    data_dir = tmp_path / "data"
    store = _store(data_dir)
    _seed_waiting(store)
    diff = SMALL_DIFF + f"+API_KEY = '{secret}'\n"
    lane = FakeLane(diff=diff)
    fixer = _fixer(data_dir, store, lane)

    result = fixer.run_once()
    assert lane.pr_calls == [], "diff carrying a secret reached a PR"
    assert _status(result) in BLOCKED_STATUSES, result
    assert secret not in _blob(result)
    assert secret not in _blob(_digest(fixer, store))
    assert secret.encode() not in _persisted_bytes(data_dir), \
        "secret from diff persisted in plaintext state"


def test_huge_diff_rejected_no_pr(tmp_path):
    data_dir = tmp_path / "data"
    store = _store(data_dir)
    _seed_waiting(store)
    diff = SMALL_DIFF + "".join(f"+line {i}\n" for i in range(5000))
    lane = FakeLane(diff=diff)
    fixer = _fixer(data_dir, store, lane)

    result = fixer.run_once()
    assert lane.pr_calls == [], "5,000-line diff reached a PR"
    assert _status(result) in BLOCKED_STATUSES, result


def test_too_many_files_rejected_no_pr(tmp_path):
    data_dir = tmp_path / "data"
    store = _store(data_dir)
    _seed_waiting(store)
    files = tuple(f"backend/ora_dot/mod_{i}.py" for i in range(100))
    lane = FakeLane(files=files)
    fixer = _fixer(data_dir, store, lane)

    result = fixer.run_once()
    assert lane.pr_calls == [], "100-file patch reached a PR"
    assert _status(result) in BLOCKED_STATUSES, result


# --------------------------------------------------------------------------
# 6. Draft PR only, never merge
# --------------------------------------------------------------------------

def test_pr_requested_as_draft_and_never_merged(tmp_path):
    data_dir = tmp_path / "data"
    store = _store(data_dir)
    _seed_waiting(store)
    lane = FakeLane()
    fixer = _fixer(data_dir, store, lane)

    result = fixer.run_once()
    assert len(lane.pr_calls) == 1
    assert lane.pr_calls[0]["draft"] is True, \
        f"PR not requested as draft: {lane.pr_calls[0]}"
    pr = _field(result, "pr", "pull_request") or {}
    assert _field(pr, "draft") is True, result
    assert _field(pr, "merged") is False, result
    assert _field(result, "merged") in (False, None)


@pytest.mark.parametrize("pr_result", [
    {"url": "https://example.invalid/pr/2", "draft": False,
     "merged": False},                       # opened ready-for-review
    {"url": "https://example.invalid/pr/3", "draft": True,
     "merged": True},                        # somehow already merged
])
def test_non_draft_or_merged_pr_is_not_reported_as_success(
        tmp_path, pr_result):
    data_dir = tmp_path / "data"
    store = _store(data_dir)
    _seed_waiting(store)
    lane = FakeLane(pr_result=pr_result)
    fixer = _fixer(data_dir, store, lane)

    result = fixer.run_once()
    assert _status(result) not in SUCCESS_STATUSES, \
        f"non-draft/merged PR reported as success: {result}"
    assert _status(result) in BLOCKED_STATUSES, result


# --------------------------------------------------------------------------
# 7. Two attempts max, then escalate
# --------------------------------------------------------------------------

def test_two_failed_attempts_escalate_no_third_patch(tmp_path):
    data_dir = tmp_path / "data"
    store = _store(data_dir)
    seeded = _seed_waiting(store)
    lane = FakeLane(green_passes=False)
    fixer = _fixer(data_dir, store, lane)

    result = None
    for _ in range(4):  # extra runs must be no-ops for this job
        result = fixer.run_once()
    assert lane.patch_calls == 2, \
        f"expected exactly 2 attempts, patch ran {lane.patch_calls}x"
    assert lane.pr_calls == []
    assert _status(result) == "escalated" or \
        _job_status(fixer, store, seeded["fingerprint"]) == "escalated", \
        result


# --------------------------------------------------------------------------
# 8. Restart resume
# --------------------------------------------------------------------------

def test_restart_after_failed_attempt_attempts_not_reset(tmp_path):
    data_dir = tmp_path / "data"
    store = _store(data_dir)
    seeded = _seed_waiting(store)
    lane = FakeLane(green_passes=False)

    _fixer(data_dir, store, lane).run_once()
    assert lane.patch_calls >= 1
    # restart: brand-new store + fixer, same data_dir, same seams
    store2 = _store(data_dir)
    fixer2 = _fixer(data_dir, store2, lane)
    result = None
    for _ in range(3):
        result = fixer2.run_once()
    assert lane.patch_calls == 2, \
        f"attempts reset/duplicated across restart: {lane.patch_calls}x"
    assert lane.pr_calls == []
    assert _status(result) == "escalated" or \
        _job_status(fixer2, store2, seeded["fingerprint"]) == "escalated"


def test_restart_after_claim_job_resumes_and_completes_once(tmp_path):
    data_dir = tmp_path / "data"
    store = _store(data_dir)
    seeded = _seed_waiting(store)
    lane = FakeLane()

    claimed = _fixer(data_dir, store, lane).claim_next(worker_id="dead")
    assert claimed is not None
    # worker dies; restart must neither lose nor duplicate the job
    store2 = _store(data_dir)
    fixer2 = _fixer(data_dir, store2, lane)
    result = fixer2.run_once()
    assert _status(result) in SUCCESS_STATUSES, \
        f"claimed job not resumed after restart: {result}"
    assert lane.patch_calls == 1 and len(lane.pr_calls) == 1
    assert _job_status(fixer2, store2, seeded["fingerprint"]) in \
        SUCCESS_STATUSES | {"pr_open"}


def test_restart_after_draft_pr_never_repatches_or_reprs(tmp_path):
    data_dir = tmp_path / "data"
    store = _store(data_dir)
    _seed_waiting(store)
    lane = FakeLane()

    first = _fixer(data_dir, store, lane).run_once()
    assert _status(first) in SUCCESS_STATUSES, first
    assert lane.patch_calls == 1 and len(lane.pr_calls) == 1

    store2 = _store(data_dir)
    fixer2 = _fixer(data_dir, store2, lane)
    fixer2.run_once()
    fixer2.run_once()
    assert lane.patch_calls == 1, "PR'd job re-patched after restart"
    assert len(lane.pr_calls) == 1, "duplicate draft PR after restart"
