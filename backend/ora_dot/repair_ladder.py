"""Mission Phase 5 — Sentinel repair ladder (2026-12-18).

Failure aaye to andha retry loop nahi. Har failure ka signature
``hash(step_id + error_class + message)`` banta hai; same signature
dobara aaye to wahi action repeat NAHI hota, ladder ek kadam aage
badhta hai. Bounded order, hamesha yahi:

    1. retry              (max 1 baar, per signature)
    2. different_approach
    3. replan_subtask     (sub-task todo re-plan)
    4. environment_fix
    5. blocked            (+ exact question user ko)

Purane faisle AS-IS, ye module unhe badalta nahi:
- Sentinel auto-fix switch khud ON nahi karta. Default OFF hai
  (``sentinel_autofix_enabled`` config / ``ORA_DOT_SENTINEL_AUTOFIX``
  env, dono default band). Switch OFF ho to sach report: repair
  attempt hua hi nahi, jhootha "fix kar diya" kabhi nahi. Switch ON
  karna Teji ka alag GO hai.
- Kill-switch rakha hai, hataya nahi: kill-switch tripped ho to koi
  rung nahi chalta. Uske saath per-step circuit breaker: ek step ki
  ladder khatam (blocked) ho jaye to breaker open, us step par aage
  koi auto action nahi — pehle user ka jawab.
- Hard gates har mode me: delete / save-note / save-document /
  remember / credential / public / payment wala step auto-repair
  nahi hota, switch ON ho tab bhi nahi — approval card / exact
  question hi raasta hai.

Stdlib only. Phase 0-4 modules se koi import nahi, takrao kam.
Colours / downloads / model (Qwen4) untouched.
"""

from __future__ import annotations

import hashlib
import os
import re
import time

LADDER = ("retry", "different_approach", "replan_subtask",
          "environment_fix", "blocked")
RETRY_MAX = 1  # per signature, isse zyada kabhi nahi

# Har mode me approval card wale kaam — auto-repair in par kabhi nahi.
HARD_GATE_KINDS = frozenset({
    "delete", "save-note", "save-document", "remember",
    "credential", "public", "payment",
})

_TRUTHY = {"1", "true", "yes", "on"}


def sentinel_autofix_enabled(settings=None) -> bool:
    """Switch ka sach. Default OFF; ye function kabhi ON nahi karta.

    ``settings`` diya ho to uska ``sentinel_autofix_enabled`` padhta
    hai (config.py ka purana field), warna env
    ``ORA_DOT_SENTINEL_AUTOFIX``. Dono na hon to False.
    """
    if settings is not None:
        return bool(getattr(settings, "sentinel_autofix_enabled", False))
    return os.environ.get("ORA_DOT_SENTINEL_AUTOFIX", "").strip().lower() \
        in _TRUTHY


def failure_signature(step_id: str, error_class: str, message: str) -> str:
    """hash(step_id + error_class + message), whitespace-normalized.

    Same step + same error + same message = same signature, chahe
    message me extra spaces/newlines hon. Alag step ya alag message
    = alag signature, uski ladder alag chalegi.
    """
    norm = re.sub(r"\s+", " ", str(message or "")).strip()
    raw = f"{step_id}\x00{error_class}\x00{norm}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


class RepairLadder:
    """Ek mission run ki repair state: signatures, rungs, breakers.

    ``switch``: bool ya callable -> bool (test me mock ON, asal me
    ``lambda: sentinel_autofix_enabled(settings)``). Default None =
    env/config sach, jo default OFF hai.
    ``kill_switch``: bool ya callable -> bool; True = sab band.
    """

    def __init__(self, switch=None, kill_switch=None):
        self._switch = switch
        self._kill_switch = kill_switch
        self._rung_index: dict[str, int] = {}   # signature -> agla rung
        self._used: dict[str, list[str]] = {}   # signature -> hue rungs
        self._open_breakers: set[str] = set()   # step_id, breaker open
        self.history: list[dict] = []

    # -- sach wale checks -------------------------------------------------
    def switch_on(self) -> bool:
        if self._switch is None:
            return sentinel_autofix_enabled()
        return bool(self._switch() if callable(self._switch)
                    else self._switch)

    def kill_switch_tripped(self) -> bool:
        ks = self._kill_switch
        return bool(ks() if callable(ks) else ks)

    def breaker_open(self, step_id: str) -> bool:
        return step_id in self._open_breakers

    def reset_breaker(self, step_id: str) -> None:
        """User ke jawab ke baad hi caller ye bulaye; khud nahi khulta."""
        self._open_breakers.discard(step_id)

    # -- main entry -------------------------------------------------------
    def attempt(self, step_id: str, error_class: str, message: str,
                actions: dict | None = None,
                gate_kind: str | None = None) -> dict:
        """Ek failure occurrence par ladder ka EK kadam.

        ``actions``: rung naam -> callable() -> bool | (bool, detail).
        Callable True de to repaired. False/exception de to ye rung
        kharch, agli same-signature failure par agla rung chalega —
        wahi action repeat kabhi nahi.
        """
        actions = actions or {}
        sig = failure_signature(step_id, error_class, message)
        base = {"step_id": step_id, "signature": sig,
                "error_class": error_class, "message": message,
                "repaired": False, "rung": None, "ts": time.time()}

        def done(report):
            self.history.append(report)
            return report

        if gate_kind in HARD_GATE_KINDS:
            return done({**base, "status": "hard_gate",
                         "question": self._question(step_id, error_class,
                                                     message),
                         "report": (f"Step {step_id} hard-gate kaam hai "
                                    f"({gate_kind}) — auto-repair nahi, "
                                    "approval card lagega, har mode me.")})
        if self.kill_switch_tripped():
            return done({**base, "status": "kill_switch",
                         "question": self._question(step_id, error_class,
                                                     message),
                         "report": ("Kill-switch ON hai — koi repair "
                                    "attempt nahi kiya.")})
        if not self.switch_on():
            return done({**base, "status": "switch_off",
                         "question": self._question(step_id, error_class,
                                                     message),
                         "report": ("Sentinel auto-fix switch OFF hai — "
                                    "repair attempt nahi kiya, sirf "
                                    "failure report kar raha hoon. "
                                    "Switch ON karna Teji ka alag GO hai.")})
        if self.breaker_open(step_id):
            return done({**base, "status": "circuit_open",
                         "question": self._question(step_id, error_class,
                                                     message),
                         "report": (f"Step {step_id} ka circuit breaker "
                                    "open hai (ladder pehle khatam ho "
                                    "chuki) — auto action band, pehle "
                                    "user ka jawab chahiye.")})

        idx = self._rung_index.get(sig, 0)
        rung = LADDER[min(idx, len(LADDER) - 1)]
        # retry max 1: rung list me retry ek hi baar hai aur index
        # sirf aage badhta hai, isliye repeat mumkin hi nahi.
        self._used.setdefault(sig, []).append(rung)
        self._rung_index[sig] = idx + 1
        base = {**base, "rung": rung,
                "rungs_used": list(self._used[sig])}

        if rung == "blocked":
            self._open_breakers.add(step_id)
            return done({**base, "status": "blocked",
                         "question": self._question(step_id, error_class,
                                                     message),
                         "report": (f"Ladder khatam (retry, different "
                                    f"approach, re-plan, environment "
                                    f"fix — sab try hue), step {step_id} "
                                    "blocked hai. Circuit breaker open.")})

        action = actions.get(rung)
        if action is None:
            return done({**base, "status": "no_action",
                         "report": (f"Rung {rung} ke liye koi action "
                                    "nahi diya gaya — rung kharch, "
                                    "agli failure par agla rung.")})
        try:
            result = action()
        except Exception as exc:  # noqa: BLE001 — action khud fail = rung kharch
            return done({**base, "status": "rung_failed",
                         "detail": f"{type(exc).__name__}: {exc}",
                         "report": (f"Rung {rung} chala, fail hua "
                                    f"({type(exc).__name__}). Agli same "
                                    "failure par agla rung, ye wala "
                                    "repeat nahi hoga.")})
        ok, detail = result if isinstance(result, tuple) \
            else (bool(result), "")
        if ok:
            return done({**base, "status": "repaired", "repaired": True,
                         "detail": detail,
                         "report": f"Rung {rung} se step {step_id} repair ho gaya."})
        return done({**base, "status": "rung_failed", "detail": detail,
                     "report": (f"Rung {rung} chala, repair nahi hua. "
                                "Agli same failure par agla rung, ye "
                                "wala repeat nahi hoga.")})

    @staticmethod
    def _question(step_id: str, error_class: str, message: str) -> str:
        return (f"Step {step_id} par {error_class} aaya: {message} — "
                "main aage kya karu? (exact jawab do: kaunsa tareeka, "
                "ya step chhod du?)")
