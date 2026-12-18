"""Autonomy Pack A0 — policy reconciliation + settings/kill-switch.

Teji, 2026-12-18 (pack v1.1 + v1.2 patch). A0 sirf infra hai:
modes, hard gates (machine-readable), caps, global kill switch,
ledger-entry base. KOI behaviour change nahi — lanes band hain
(Teji order 2026-12-18: fully autonomous, lanes ON, AUTO default). Hard gates kisi mode me loosen nahi hote; caps
sirf tighten ho sakte hain, kabhi loosen nahi.
"""

import json
import re
from datetime import UTC, datetime

from .database import Database
from .profile import get_preference, set_preference

MODES = ("AUTO", "SEMI", "SUPERVISED")
DEFAULT_MODE = "AUTO"  # Teji order 2026-12-18: fully autonomous, soak wait hataya

# A0: flags OFF. A1+ isse on karenge apne phase me, soak ke baad.
LANES_ENABLED = True  # Teji order 2026-12-18: fully autonomous

# Hard gates — ek jagah, machine-readable (pack §0). Tighten ho
# sakte hain, loosen kabhi nahi; teeno modes me lagu.
HARD_GATES = {
    "money": "spending money (payment/purchase/paid API spend)",
    "irreversible_delete": "data/file that cannot be recovered",
    "public_launch": "public repo push / live launch / sending to a third party",
    "blacklist": "blacklist-class file touch (draft PR + one tap)",
}

# Blacklist classes (§0.4) — path patterns. Inme se koi file chhui
# to auto-merge blocked, sirf draft PR + tap card ("signature").
BLACKLIST_PATTERNS = (
    r"(^|/)auth(_v2)?(/|_|\.)",          # auth/session
    r"session",
    r"billing|quota",                    # billing/quota
    r"migration|schema",                 # migration/schema
    r"(^|/)guard\.py$|permissions?|gates?\.py$",  # permissions/gates
    r"vault|secret",                     # secrets/vault
    r"house[_-]?rules|prompt[_-]?core|system[_-]?prompt",
    r"tokens\.css$|colours?\.css$",      # colours
)
_BLACKLIST_RE = [re.compile(p, re.IGNORECASE) for p in BLACKLIST_PATTERNS]

# Caps defaults (pack §1.3 v1.2 tiers + §7). Ye MAXIMUM hain —
# settings se sirf kam (tighten) ho sakte hain, zyada kabhi nahi.
CAP_DEFAULTS = {
    "daily_merge_cap": 3,
    "safe_diff_cap_lines": 2000,
    "code_diff_cap_lines": 400,
    "code_diff_cap_files": 8,
    "budget_max_steps": 50,
    "budget_max_minutes": 120,
    "budget_max_calls": 200,
    "undo_window_hours": 24,
    "retention_days": 7,
}

_PREFIX = "autonomy."


def is_blacklisted(path: str) -> bool:
    return any(rx.search(path or "") for rx in _BLACKLIST_RE)


def decide(action: dict, mode: str = DEFAULT_MODE) -> dict:
    """Fixture-14 policy: routine = auto, gate = card, har mode me.

    Pure function — kuch execute nahi karta. Lanes band hain to
    asal execution ``lane_allowed`` se rukta hai; ye sirf policy
    sach hai (contradiction-zero)."""
    kind = (action or {}).get("kind", "")
    paths = (action or {}).get("paths") or []
    if kind in HARD_GATES and kind != "blacklist":
        return {"decision": "gate", "gate": kind,
                "reason": HARD_GATES[kind]}
    if any(is_blacklisted(p) for p in paths):
        return {"decision": "gate", "gate": "blacklist",
                "reason": HARD_GATES["blacklist"]}
    if mode == "SUPERVISED":
        return {"decision": "gate", "gate": "supervised",
                "reason": "SUPERVISED mode: old behaviour, every action needs a card"}
    return {"decision": "auto", "gate": None,
            "reason": "routine class, no hard gate"}


def get_settings(db: Database) -> dict:
    mode = get_preference(db, _PREFIX + "mode", DEFAULT_MODE)
    if mode not in MODES:
        mode = DEFAULT_MODE
    kill = get_preference(db, _PREFIX + "kill_switch", "false") == "true"
    caps = dict(CAP_DEFAULTS)
    raw = get_preference(db, _PREFIX + "caps", None)
    if raw:
        try:
            stored = json.loads(raw)
        except (ValueError, TypeError):
            stored = {}
        for k, v in stored.items():
            # Stored value bhi max se upar kabhi nahi (tighten-only).
            if k in caps and isinstance(v, int) and 0 <= v <= caps[k]:
                caps[k] = v
    return {"mode": mode, "kill_switch": kill,
            "lanes_enabled": LANES_ENABLED, "caps": caps}


def update_settings(db: Database, patch: dict) -> dict:
    """Allow-listed patch. Unknown key / galat mode / loosen-cap =
    refuse, kuch store nahi hota (half-apply kabhi nahi)."""
    unknown = sorted(k for k in patch
                     if k not in ("mode", "kill_switch", "caps"))
    if unknown:
        return {"ok": False,
                "error": f"unknown autonomy setting(s): {', '.join(unknown)}"}
    if "mode" in patch and patch["mode"] not in MODES:
        return {"ok": False, "error": f"mode in {MODES} is required"}
    if "kill_switch" in patch and not isinstance(patch["kill_switch"], bool):
        return {"ok": False, "error": "kill_switch must be true/false"}
    caps_patch = patch.get("caps") or {}
    if not isinstance(caps_patch, dict):
        return {"ok": False, "error": "caps must be an object"}
    for k, v in caps_patch.items():
        if k not in CAP_DEFAULTS:
            return {"ok": False, "error": f"unknown cap: {k}"}
        if not isinstance(v, int) or isinstance(v, bool) or v < 0:
            return {"ok": False, "error": f"cap {k} must be a non-negative number"}
        if v > CAP_DEFAULTS[k]:
            return {"ok": False,
                    "error": f"cap {k} cannot be loosened "
                             f"(max {CAP_DEFAULTS[k]}) — gates sirf "
                             f"only tightened"}
    if "mode" in patch:
        set_preference(db, _PREFIX + "mode", patch["mode"])
    if "kill_switch" in patch:
        set_preference(db, _PREFIX + "kill_switch",
                       "true" if patch["kill_switch"] else "false")
    if caps_patch:
        current = get_settings(db)["caps"]
        current.update(caps_patch)
        set_preference(db, _PREFIX + "caps", json.dumps(current))
    return {"ok": True, "settings": get_settings(db)}


def lane_allowed(db: Database) -> bool:
    """A1+ lanes ka check-helper: kill switch on ya lanes band =
    allowed nahi. A0 me lanes band hain, isliye hamesha False."""
    if not LANES_ENABLED:
        return False
    return not get_settings(db)["kill_switch"]


_SECRET_RE = re.compile(
    r"(token|secret|password|api[_-]?key|bearer)\s*[:=]\s*\S+",
    re.IGNORECASE)


def ledger_entry(*, op: str, artifact_id: str, snapshot_ref: str,
                 undo_cmd: str) -> dict:
    """§5 ledger base (A1 use karegi): har auto-op ka record,
    secret-free. Secret jaisi value aayi to refuse."""
    entry = {
        "op": op,
        "artifact_id": artifact_id,
        "snapshot_ref": snapshot_ref,
        "time": datetime.now(UTC).isoformat(),
        "undo_cmd": undo_cmd,
    }
    for value in entry.values():
        if _SECRET_RE.search(str(value)):
            raise ValueError("ledger entry must be secret-free")
    return entry
