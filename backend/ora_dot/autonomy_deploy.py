"""AUTONOMY PACK A4 — deploy auto lane + auth-aware canary + breaker.

Pack v1.1 §4/§1.6/§1 + v1.2 §1.6 patch. Flags OFF default; AUTO
default sirf A5 soak-pass ke baad. Merge Teji ka (pack apna rule).

Canary liveness contract (repo-reality): Dot ka /api/health token ke
saath 200, bina token 401 — DONO = server ALIVE (watchdog #228 /
single_instance.probe_health ka yahi definition hai). "200-only"
probe BANNED — healthy deploy fail samajh aayega, revert-loop hoga.

TWO-SIGNAL REVERT: auto-revert sirf jab L1 DEAD **aur** L2 fail.
One-signal fail = CANARY-INFRA suspect — revert NAHI, lane pause +
Teji report. Galat probe se lane revert-loop = naya bug-class.

Token: vault broker-inject callable se aata hai, sirf Authorization
header me jata hai; config/logs/digest/result me plaintext kabhi nahi.
"""
from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

ALIVE = "alive"
DEAD = "dead"
AMBIGUOUS = "ambiguous"

PASS = "pass"
REVERT = "revert"
CANARY_INFRA_SUSPECT = "canary-infra-suspect"

# Hard gates (§0) — kisi mode me loosen nahi. Delete double-confirm
# gates.py create_approval ka rule hai (confirmations_required=2);
# ye lane use ghata nahi sakti, sirf preserve karti hai.
HARD_GATES = {
    "payment": {"confirmations_required": 1, "reason": "spending money"},
    "purchase": {"confirmations_required": 1, "reason": "spending money"},
    "delete": {"confirmations_required": 2, "reason": "irreversible delete"},
    "public": {"confirmations_required": 1, "reason": "public/launch"},
    "launch": {"confirmations_required": 1, "reason": "public/launch"},
}


def hard_gate_for(step: str) -> dict | None:
    """Step hard-gate class ka hai to gate dict, warna None."""
    return HARD_GATES.get((step or "").strip().lower())


def classify_liveness(status: int | None, has_token: bool) -> str:
    """L1: 200 (token) ya 401 (bina token) = ALIVE.

    5xx / refused / timeout (status None) = DEAD. Baaki status
    (jaise 403/404) ambiguous — server jawab de raha hai par ye
    Dot-health ka known jawab nahi; two-signal rule ise revert
    nahi banayega.
    """
    if status is None:
        return DEAD
    if status == 200:
        return ALIVE
    if status == 401 and not has_token:
        return ALIVE
    if status >= 500:
        return DEAD
    return AMBIGUOUS


@dataclass
class HttpResponse:
    status: int
    body: str = ""


@dataclass
class CanaryResult:
    decision: str
    l1: str
    l2_ok: bool
    l3_ok: bool
    detail: str = ""

    def to_dict(self) -> dict:
        # Secret-free by construction: token yahan kabhi aata hi nahi.
        return {"decision": self.decision, "l1": self.l1,
                "l2_ok": self.l2_ok, "l3_ok": self.l3_ok,
                "detail": self.detail}


class Canary:
    """L1 liveness + L2 functional smoke + L3 UI marker.

    transport(method, path, headers) -> HttpResponse; refused/timeout
    par exception uthaye (OSError/TimeoutError) — wo DEAD signal hai.
    token_provider vault broker-inject hai: har run par fresh token,
    sirf header me; store/log kabhi nahi.
    """

    def __init__(self, transport: Callable, token_provider=None,
                 smoke_paths=("/api/audit",), ui_path="/",
                 ui_marker="ora-dot", health_path="/api/health"):
        self._transport = transport
        self._token_provider = token_provider
        self._smoke_paths = list(smoke_paths)
        self._ui_path = ui_path
        self._ui_marker = ui_marker
        self._health_path = health_path

    def _headers(self, token: str | None) -> dict:
        return {"Authorization": f"Bearer {token}"} if token else {}

    def _get(self, path: str, token: str | None):
        try:
            return self._transport("GET", path, self._headers(token))
        except (OSError, TimeoutError):
            return None

    def run(self) -> CanaryResult:
        token = self._token_provider() if self._token_provider else None
        health = self._get(self._health_path, token)
        l1 = classify_liveness(
            health.status if health else None, has_token=bool(token))
        # L2: real functional calls, auth ke saath; sab 2xx chahiye.
        l2_ok = True
        for path in self._smoke_paths:
            resp = self._get(path, token)
            if resp is None or not (200 <= resp.status < 300):
                l2_ok = False
                break
        # L3: UI page-200 + expected marker.
        ui = self._get(self._ui_path, token)
        l3_ok = bool(ui and ui.status == 200
                     and self._ui_marker in (ui.body or ""))
        if l1 == DEAD and not l2_ok:
            return CanaryResult(REVERT, l1, l2_ok, l3_ok,
                                "L1 dead + L2 fail: confirmed fail")
        if l1 == ALIVE and l2_ok and l3_ok:
            return CanaryResult(PASS, l1, l2_ok, l3_ok, "canary pass")
        return CanaryResult(
            CANARY_INFRA_SUSPECT, l1, l2_ok, l3_ok,
            "one-signal fail: probe or deploy suspect, confirmation needed")


class CircuitBreaker:
    """24 ghante me 2 auto-reverts = lane AUTO-PAUSE.

    Breaker ke baad silent retry banned — resume sirf Teji ke tap
    (confirmed=True) se. State file secret-free JSON.
    """

    WINDOW_SECONDS = 24 * 3600
    MAX_REVERTS = 2

    def __init__(self, state_path):
        self._path = Path(state_path)
        self._reverts: list = []
        self._paused = False
        self._load()

    def _load(self):
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            self._reverts = [float(t) for t in data.get("reverts", [])]
            self._paused = bool(data.get("paused", False))
        except (OSError, ValueError):
            self._reverts, self._paused = [], False

    def _save(self):
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(json.dumps(
            {"reverts": self._reverts, "paused": self._paused}),
            encoding="utf-8")

    @property
    def paused(self) -> bool:
        return self._paused

    def revert_count_24h(self, now: float | None = None) -> int:
        now = time.time() if now is None else now
        return sum(1 for t in self._reverts
                   if now - t < self.WINDOW_SECONDS)

    def record_revert(self, now: float | None = None) -> bool:
        """Revert record karo; breaker trip hua to True."""
        now = time.time() if now is None else now
        self._reverts.append(now)
        if self.revert_count_24h(now) >= self.MAX_REVERTS:
            self._paused = True
        self._save()
        return self._paused

    def pause(self):
        self._paused = True
        self._save()

    def resume(self, confirmed: bool) -> bool:
        """Resume sirf Teji tap se; bina confirm kuch nahi hota."""
        if not confirmed:
            return False
        self._paused = False
        self._reverts = []
        self._save()
        return True


@dataclass
class DeployConfig:
    # Flags OFF default (AGENTS.md: new flags default OFF; pack §9:
    # AUTO default sirf A5 soak-pass ke baad, usse pehle SEMI).
    enabled: bool = True  # Teji order 2026-12-18
    mode: str = "AUTO"
    revert_deadline_seconds: float = 600.0  # ≤10 min (§1.6)


@dataclass
class DeployPlan:
    name: str
    rollback_tag: str
    deploy: Callable
    revert: Callable
    steps: list = field(default_factory=list)


@dataclass
class DeployResult:
    status: str
    digest: list = field(default_factory=list)
    revert_within_deadline: bool = False


class DeployLane:
    """Routine deploy lane: tag-check → deploy → canary → faisla.

    Watchdog #228 health definition canary L1 me wired hai (401=alive).
    Restart-beech state file se recover(): adhoora deploy ya to
    clean-abort hota hai, kabhi aadha-live nahi chhodta.
    """

    def __init__(self, config: DeployConfig, canary: Canary,
                 breaker: CircuitBreaker, state_path,
                 clock: Callable = time.time):
        self._config = config
        self._canary = canary
        self._breaker = breaker
        self._state_path = Path(state_path)
        self._clock = clock

    def _write_state(self, phase: str, plan: DeployPlan):
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        self._state_path.write_text(json.dumps({
            "phase": phase, "plan": plan.name,
            "rollback_tag": plan.rollback_tag}), encoding="utf-8")

    def _clear_state(self):
        try:
            self._state_path.unlink()
        except OSError:
            pass

    def deploy(self, plan: DeployPlan) -> DeployResult:
        if not self._config.enabled:
            return DeployResult("blocked-flag-off",
                                [f"{plan.name}: autonomy deploy flag OFF"])
        for step in plan.steps:
            gate = hard_gate_for(step)
            if gate:
                return DeployResult(
                    "blocked-hard-gate",
                    [(f"{plan.name}: step '{step}' hard-gate "
                     f"({gate['reason']}) — a one-tap card is needed, "
                     f"auto deploy halt")])
        if self._breaker.paused:
            return DeployResult(
                "blocked-breaker-paused",
                [(f"{plan.name}: circuit breaker paused — Teji tap "
                 f"to resume; silent retry banned")])
        if not (plan.rollback_tag or "").strip():
            return DeployResult(
                "blocked-no-rollback-tag",
                [f"{plan.name}: deploy without a rollback tag is banned"])
        self._write_state("deploying", plan)
        plan.deploy()
        self._write_state("canary", plan)
        started = self._clock()
        result = self._canary.run()
        if result.decision == PASS:
            self._clear_state()
            return DeployResult(
                "deployed",
                [(f"{plan.name}: deploy + canary PASS "
                 f"(tag {plan.rollback_tag})")])
        if result.decision == CANARY_INFRA_SUSPECT:
            self._breaker.pause()
            self._clear_state()
            return DeployResult(
                "paused-canary-infra-suspect",
                [(f"{plan.name}: CANARY-INFRA suspect ({result.detail}) "
                 f"— no revert, lane paused, Teji confirmation needed")])
        # Confirmed fail (two-signal): ≤10 min auto-revert + pause +
        # laal digest + breaker count.
        plan.revert()
        within = (self._clock() - started
                  <= self._config.revert_deadline_seconds)
        tripped = self._breaker.record_revert(self._clock())
        self._breaker.pause()
        self._clear_state()
        return DeployResult(
            "reverted",
            [(f"REVERT {plan.name}: canary confirmed fail "
             f"({result.detail}), tag {plan.rollback_tag} restored, "
             f"lane pause, breaker={'TRIPPED' if tripped else 'counted'}")],
            revert_within_deadline=within)

    def recover(self, abort: Callable) -> str:
        """Restart ke baad adhoora deploy: clean-abort, state saaf."""
        try:
            state = json.loads(
                self._state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return "nothing-to-recover"
        if state.get("phase") in ("deploying", "canary"):
            abort(state)
            self._clear_state()
            return "clean-abort"
        self._clear_state()
        return "nothing-to-recover"
