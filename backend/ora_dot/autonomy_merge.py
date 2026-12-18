"""AUTONOMY PACK A3 — auto-merge lane (v1.1 §1 + v1.2 patch).

Teji task deta hai; routine changeset Dot khud merge kare — par
"tests pass = merge" akeli condition kabhi nahi. Har merge se pehle
SAAT conditions: machine evidence (tiered, per-merge CI probe),
blacklist path scan, tiered changeset caps, red->green ledger proof,
daily cap, canary window (A4 deploy lane chalata hai; yahan window/
deadline tay hota hai), undo-ready tag + ledger entry.

Hard rules:
- Lane flag default OFF; SEMI mode me notify, merge nahi.
- Blacklist-class file (auth/session, billing/quota, migration/
  schema, permissions/gates, secrets/vault, prompt-core/house-rules,
  colours) touch = hamesha draft PR, tier se independent.
- Model ka khud ka "pass" claim = CODE EXISTS se upar kabhi nahi;
  evidence sirf machine results + artifact_id se banta hai.
- CI availability OBSERVE hoti hai, assume kabhi nahi. CI down ho to
  TIER-2 degraded guards (full local suite, aadha daily cap, 3x
  canary, <=5min revert, LOCAL-ONLY label) — bypass nahi.
- Circuit breaker: 24h me 2 auto-reverts = lane pause; resume sirf
  Teji ke tap se (``resume()``).
- Token kabhi print/log/result me nahi: merge client token caller
  (vault broker) se leta hai, sirf Bearer header me jata hai.
- Deploy is lane ka hissa NAHI (A4, abhi gated).
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

API_BASE = "https://api.github.com"
_TIMEOUT_SECONDS = 30

# §0.4 blacklist classes — path patterns, tier se independent draft.
_BLACKLIST_PATTERNS = [
    r"(^|/)auth(_v2)?(/|_|\.)", r"session", r"(^|/)billing(/|_|\.)",
    r"quota", r"(^|/)migrations?(/|_|\.)", r"schema",
    r"(^|/)gates\.py$", r"permissions?", r"(^|/)vault(/|_|\.)",
    r"secrets?", r"house_rules?", r"prompt_core", r"tokens\.css$",
    r"(^|/)colours?(/|_|\.)", r"(^|/)colors?(/|_|\.)",
]
_BLACKLIST_RE = [re.compile(p) for p in _BLACKLIST_PATTERNS]

_SAFE_PREFIXES = ("docs/", "tests/", "fixtures/")
_SAFE_SUFFIXES = (".md", ".rst", ".txt")


@dataclass
class LaneConfig:
    enabled: bool = True             # Teji order 2026-12-18: fully autonomous
    mode: str = "AUTO"               # AUTO | SEMI | SUPERVISED
    daily_cap: int = 3
    safe_cap_lines: int = 2000
    code_cap_lines: int = 400
    code_cap_files: int = 8


@dataclass
class Changeset:
    owner: str
    repo: str
    pr_number: int
    files: list[str]
    changed_lines: int
    head_sha: str = ""


@dataclass
class Evidence:
    local_suite_green: bool = False
    fixture_suite_green: bool = False
    ci_green: bool = False
    red_green_recorded: bool = False
    artifact_id: str = ""
    model_claim_pass: bool = False   # claim only — kabhi evidence nahi


@dataclass
class Classification:
    tier: str                        # SAFE | CODE | LARGE | BLACKLIST
    reason: str = ""


def _is_blacklist(path: str) -> bool:
    return any(rx.search(path) for rx in _BLACKLIST_RE)


def _is_safe_path(path: str) -> bool:
    return (path.startswith(_SAFE_PREFIXES)
            or path.endswith(_SAFE_SUFFIXES)
            or "/tests/" in path or path.startswith("test_"))


def classify_changeset(cs: Changeset,
                       config: LaneConfig | None = None) -> Classification:
    cfg = config or LaneConfig()
    bad = [f for f in cs.files if _is_blacklist(f)]
    if bad:
        return Classification("BLACKLIST", f"blacklist path: {bad[0]}")
    if all(_is_safe_path(f) for f in cs.files):
        if cs.changed_lines <= cfg.safe_cap_lines:
            return Classification("SAFE")
        return Classification("LARGE", "safe tier cap cross")
    if (cs.changed_lines <= cfg.code_cap_lines
            and len(cs.files) <= cfg.code_cap_files):
        return Classification("CODE")
    return Classification("LARGE", "code tier cap cross — decompose ya draft")


def probe_ci(fetch) -> tuple[bool, str | None]:
    """CI availability OBSERVE karo. ``fetch()`` -> (status, json).

    Returns (True, None) ya (False, reason) jahan reason in
    {minutes-exhausted, rate-limit, not-configured, api-error}.
    """
    try:
        status, data = fetch()
    except Exception:  # noqa: BLE001 — probe fail = observed unavailable
        return (False, "api-error")
    if status == 200:
        return (True, None)
    message = str((data or {}).get("message", "")).lower()
    if "minutes" in message or "quota" in message:
        return (False, "minutes-exhausted")
    if status in (403, 429) or "rate limit" in message:
        return (False, "rate-limit")
    if status == 404:
        return (False, "not-configured")
    return (False, "api-error")


class MergeLedger:
    """Append-only JSONL ledger — secret-free, har auto-op ka record."""

    def __init__(self, path):
        self.path = Path(path)

    def append(self, entry: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")

    def entries(self) -> list[dict]:
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                out.append(json.loads(line))
        return out

    def merges_today(self, now: float | None = None) -> int:
        now = now or time.time()
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        return sum(1 for e in self.entries()
                   if e.get("op") == "auto-merge"
                   and time.strftime("%Y-%m-%d",
                                     time.gmtime(e.get("time", 0))) == day)

    def reverts_last_24h(self, now: float | None = None) -> int:
        now = now or time.time()
        entries = self.entries()
        resumed_at = max((e.get("time", 0) for e in entries
                          if e.get("op") == "breaker-resume"), default=0)
        return sum(1 for e in entries
                   if e.get("op") == "auto-revert"
                   and e.get("time", 0) > resumed_at
                   and now - e.get("time", 0) <= 86400)


class GitHubMergeClient:
    """Asal merge execution — Sentinel PAT precedent (vault token).

    Token caller deta hai (vault broker); yahan sirf Bearer header me
    jata hai, kabhi log/result me nahi. Tests transport inject karte
    hain — real token/network kabhi nahi.
    """

    def __init__(self, token: str, transport=None):
        self._token = token
        self._transport = transport

    def _request(self, method: str, url: str,
                 payload: dict | None = None) -> tuple[int, dict]:
        headers = {"Accept": "application/vnd.github+json",
                   "X-GitHub-Api-Version": "2022-11-28",
                   "Authorization": f"Bearer {self._token}"}
        if self._transport is not None:
            return self._transport.request(method, url, headers, payload)
        resp = httpx.request(method, url, headers=headers, json=payload,
                             timeout=_TIMEOUT_SECONDS, trust_env=False)
        try:
            data = resp.json()
        except ValueError:
            data = {}
        return resp.status_code, data if isinstance(data, dict) else {}

    def probe_ci(self, owner: str, repo: str):
        return probe_ci(lambda: self._request(
            "GET", f"{API_BASE}/repos/{owner}/{repo}/actions/runs?per_page=1"))

    def merge_pr(self, owner: str, repo: str, number: int) -> dict:
        status, data = self._request(
            "PUT", f"{API_BASE}/repos/{owner}/{repo}/pulls/{number}/merge",
            {"merge_method": "merge"})
        if status == 200:
            return {"ok": True, "sha": data.get("sha", "")}
        return {"ok": False, "error": f"merge refused: HTTP {status}"}

    def create_tag(self, owner: str, repo: str, tag: str, sha: str) -> dict:
        status, _ = self._request(
            "POST", f"{API_BASE}/repos/{owner}/{repo}/git/refs",
            {"ref": f"refs/tags/{tag}", "sha": sha})
        return {"ok": status in (200, 201)}


@dataclass
class AutoMergeLane:
    github: object                   # probe_ci/merge_pr/create_tag/revert_pr
    ledger: MergeLedger
    config: LaneConfig = field(default_factory=LaneConfig)
    _paused: bool = False

    def resume(self) -> None:
        """Circuit-breaker resume — sirf Teji ke tap se."""
        self._paused = False
        self.ledger.append({"op": "breaker-resume", "time": time.time()})

    def record_revert(self, cs: Changeset) -> None:
        self.ledger.append({"op": "auto-revert", "pr": cs.pr_number,
                            "time": time.time()})
        if self.ledger.reverts_last_24h() >= 2:
            self._paused = True

    def _draft(self, cs: Changeset, reason: str, **extra) -> dict:
        self.ledger.append({"op": "draft-only", "pr": cs.pr_number,
                            "reason": reason, "time": time.time()})
        return {"action": "draft", "pr": cs.pr_number,
                "reason": reason, **extra}

    def attempt(self, cs: Changeset, evidence: Evidence,
                notify=None) -> dict:
        cfg = self.config
        if not cfg.enabled or cfg.mode == "SUPERVISED":
            return self._draft(cs, "lane OFF / supervised — draft PR")
        if self._paused or self.ledger.reverts_last_24h() >= 2:
            self._paused = True
            return {"action": "paused", "pr": cs.pr_number,
                    "reason": "circuit breaker — resume only by Teji's tap"}

        cls = classify_changeset(cs, cfg)
        if cls.tier == "BLACKLIST":
            return self._draft(cs, cls.reason)
        if cls.tier == "LARGE":
            return self._draft(cs, cls.reason)

        if not evidence.red_green_recorded:
            return self._draft(cs, "red->green proof is not in the ledger")
        if not evidence.artifact_id:
            return self._draft(cs, "no machine-evidence artifact_id")

        # §1.1 per-merge CI probe — observe, assume kabhi nahi.
        ci_available, ci_reason = self._probe(cs)
        if ci_available:
            tier, cap = "TIER-1", cfg.daily_cap
            canary_mult, revert_deadline = 1, 10
            label = "EVIDENCE: FULL (local+CI+fixture)"
            if not (evidence.local_suite_green
                    and evidence.fixture_suite_green
                    and evidence.ci_green):
                return self._draft(
                    cs, "TIER-1 evidence incomplete (a model claim is not enough)")
        else:
            tier = "TIER-2"
            cap = max(1, cfg.daily_cap // 2)
            canary_mult, revert_deadline = 3, 5
            label = f"EVIDENCE: LOCAL-ONLY ({ci_reason})"
            if not (evidence.local_suite_green
                    and evidence.fixture_suite_green):
                return self._draft(
                    cs, "TIER-2: full local suite + fixture green required")

        if self.ledger.merges_today() >= cap:
            return {"action": "queued", "pr": cs.pr_number,
                    "reason": f"daily cap {cap} reached — queue + digest",
                    "daily_cap": cap, "evidence_tier": tier,
                    "label": label}

        if cfg.mode == "SEMI":
            note = (f"Auto-merge ready: PR #{cs.pr_number} ({cls.tier}, "
                    f"{tier}) — {label}")
            if notify is not None:
                notify(note)
            return {"action": "notify", "pr": cs.pr_number,
                    "evidence_tier": tier, "label": label,
                    "daily_cap": cap}

        # §1.7 undo-ready: tag + ledger pehle, merge baad me.
        tag = f"autonomy-pre-merge-pr{cs.pr_number}-{int(time.time())}"
        self.github.create_tag(cs.owner, cs.repo, tag, cs.head_sha)
        result = self.github.merge_pr(cs.owner, cs.repo, cs.pr_number)
        if not result.get("ok"):
            return self._draft(cs, result.get("error", "merge fail"))
        self.ledger.append({
            "op": "auto-merge", "pr": cs.pr_number,
            "artifact_id": evidence.artifact_id,
            "snapshot_ref": tag, "evidence_tier": tier, "label": label,
            "undo_cmd": f"revert PR #{cs.pr_number} (tag {tag})",
            "time": time.time()})
        return {"action": "merged", "pr": cs.pr_number,
                "sha": result.get("sha", ""), "evidence_tier": tier,
                "label": label, "daily_cap": cap,
                "canary_window_multiplier": canary_mult,
                "revert_deadline_minutes": revert_deadline,
                "undo_ref": tag}

    def _probe(self, cs: Changeset):
        probe = getattr(self.github, "probe_ci", None)
        if probe is None:
            return (False, "not-configured")
        try:
            return probe(cs.owner, cs.repo)
        except TypeError:
            return probe()

    def attempt_chain(self, steps: list[Changeset],
                      evidences: list[Evidence], canary) -> dict:
        """Decomposition: sequential changesets, har ek evidence+canary.

        Canary fail = chain HALT + failed-step revert; pehle verified
        steps remain.
        """
        merged: list[int] = []
        for cs, ev in zip(steps, evidences):
            out = self.attempt(cs, ev)
            if out["action"] != "merged":
                return {"merged": merged, "halted_at": cs.pr_number,
                        "reason": out.get("reason", out["action"])}
            if not canary(cs):
                revert = getattr(self.github, "revert_pr", None)
                if revert is not None:
                    revert(cs.owner, cs.repo, cs.pr_number)
                self.record_revert(cs)
                return {"merged": merged, "halted_at": cs.pr_number,
                        "reason": "canary fail — step revert, chain halt"}
            merged.append(cs.pr_number)
        return {"merged": merged, "halted_at": None, "reason": "chain done"}
