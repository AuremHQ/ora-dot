"""Phase B — the money / health wall, in code.

Limits the model can never talk its way past, because they are checked
inside ``tools.run_tool`` (every door, approved replays included) and
the counters live in a file on disk, not in memory:

* spend: a per-goal cap and a cumulative per-day cap, in cents. The
  check and the count are ONE locked step, so two parallel calls cannot
  both squeeze under the cap;
* contacts: a per-day cap on people contacted;
* allowed domains: while a goal runs, the browser opens only domains
  the user allowed (or the goal's own scope);
* payment / checkout pages and card numbers: HARD block, always;
* approval mode: SUPERVISED (every change asks, no "for this task"),
  SEMI-AUTO (default, today's behaviour) or AUTO-WITH-CAP (safe
  reversible writes run without a card, only while a goal runs and a
  spend cap is set).

There is no override argument anywhere: a cap crossed is a refused tool
call. Limits change only through the user's own settings endpoint (and
that is audited); no tool can change them.
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import json
import math
import os
import re
import threading
import urllib.parse
from pathlib import Path

from . import audit

SCHEMA_VERSION = 1
MODES = ("supervised", "semi-auto", "auto-with-cap")
DEFAULT_MODE = "semi-auto"
DEFAULT_LIMITS = {
    "per_goal_cents": 0,       # 0 = no spending allowed until set
    "daily_cents": 0,
    "daily_contacts": 20,
    "allowed_domains": [],
    "mode": DEFAULT_MODE,
}
MAX_CENTS = 10_000_000_00     # $10M: anything bigger is a typo or an attack
SPEND_ARGS = ("budget_cents", "spend_cents", "amount_cents")
CONTACT_TOOLS = frozenset({"gmail_send", "gmail_reply", "send_email",
                           "send_message", "contact_person"})
_LOCK = threading.RLock()
_DOMAIN_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9-]{1,63}\.)+[a-z]{2,24}$")

_PAY_HOSTS = ("paypal.com", "checkout.stripe.com", "buy.stripe.com",
              "pay.google.com", "payments.amazon.com")
_PAY_PATH = re.compile(
    r"(?i)(?:^|/)(?:checkout|payment|payments|pay|billing|purchase|"
    r"place-order|order/confirm|cart/checkout)(?:/|$|\?|\.)")
_CARD_FIELD = re.compile(
    r"(?i)(?:card[-_ ]?number|cc[-_ ]?num|cardnumber|cvv|cvc|security[-_ ]?code"
    r"|cc-number|cc-csc|cc-exp)")


def today() -> str:
    return _dt.date.today().isoformat()


# ---- the file -------------------------------------------------------------------

def _path(settings) -> Path:
    return Path(settings.data_dir) / "guardrails.json"


def _fresh() -> dict:
    return {"schema_version": SCHEMA_VERSION, "limits": dict(DEFAULT_LIMITS),
            "day": today(), "daily": {"spend_cents": 0, "contacts": 0},
            "goals": {}}


def _load(settings) -> dict:
    try:
        data = json.loads(_path(settings).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise TypeError
    except (OSError, ValueError, TypeError):
        return _fresh()
    base = _fresh()
    raw_lim = data.get("limits")
    lim: dict = raw_lim if isinstance(raw_lim, dict) else {}
    base["limits"].update({k: lim[k] for k in DEFAULT_LIMITS if k in lim})
    if data.get("day") == today() and isinstance(data.get("daily"), dict):
        base["daily"].update(
            {k: int(data["daily"].get(k, 0) or 0) for k in base["daily"]})
    if isinstance(data.get("goals"), dict):
        base["goals"] = {str(k): {"spend_cents": int(
            (v or {}).get("spend_cents", 0) or 0)}
            for k, v in data["goals"].items() if isinstance(v, dict)}
    return base


def _save(settings, data: dict) -> None:
    p = _path(settings)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def get_state(settings) -> dict:
    with _LOCK:
        d = _load(settings)
    lim = d["limits"]
    return {
        "limits": lim, "day": d["day"], "daily": d["daily"],
        "goals": d["goals"],
        "remaining": {
            "daily_cents": max(0, lim["daily_cents"]
                               - d["daily"]["spend_cents"]),
            "daily_contacts": max(0, lim["daily_contacts"]
                                  - d["daily"]["contacts"]),
        },
    }


def mode(settings) -> str:
    m = get_state(settings)["limits"].get("mode")
    return m if m in MODES else DEFAULT_MODE


def _clean_domains(v) -> list[str] | None:
    if not isinstance(v, list) or len(v) > 200:
        return None
    out = []
    for x in v:
        if not isinstance(x, str):
            return None
        d = x.strip().lower().lstrip(".")
        if not _DOMAIN_RE.match(d):
            return None
        out.append(d)
    return sorted(set(out))


def _valid_cents(v, *, allow_zero=True) -> bool:
    return (isinstance(v, int) and not isinstance(v, bool)
            and (v >= 0 if allow_zero else v > 0) and v <= MAX_CENTS)


def set_limits(settings, db, changes: dict) -> dict:
    """The USER's endpoint. Validates, saves, audits. Not a tool."""
    if not isinstance(changes, dict) or not changes:
        return {"ok": False, "error": "nothing to change"}
    unknown = [k for k in changes if k not in DEFAULT_LIMITS]
    if unknown:
        return {"ok": False, "error": f"unknown setting: {unknown[0]}"}
    clean: dict = {}
    for k, v in changes.items():
        if k in ("per_goal_cents", "daily_cents"):
            if not _valid_cents(v):
                return {"ok": False, "error": f"{k} must be a whole number "
                        f"of cents, 0 to {MAX_CENTS}"}
        elif k == "daily_contacts":
            if not (isinstance(v, int) and not isinstance(v, bool)
                    and 0 <= v <= 100000):
                return {"ok": False,
                        "error": "daily_contacts must be 0 to 100000"}
        elif k == "allowed_domains":
            v = _clean_domains(v)
            if v is None:
                return {"ok": False,
                        "error": "allowed_domains must be a list of domains"}
        elif k == "mode" and v not in MODES:
            return {"ok": False, "error": f"mode must be one of {MODES}"}
        clean[k] = v
    with _LOCK:
        d = _load(settings)
        d["limits"].update(clean)
        _save(settings, d)
    if db is not None:
        audit.log_event(db, actor="user", kind="guardrails", action="set",
                        target=",".join(sorted(clean)),
                        detail=json.dumps(clean)[:400])
    return {"ok": True, "limits": get_state(settings)["limits"]}


# ---- spend / contacts ----------------------------------------------------------------

def _refuse(why: str, **extra) -> dict:
    return {"ok": False, "allowed": False, "refused_by": "guardrails",
            "error": why, **extra}


def reserve_spend(settings, goal_id: str | None, cents) -> dict:
    """Count a spend if — and only if — both caps allow it. Check and
    count are one locked step. Never refunds: a bigger number is never
    "safer", a negative one is refused."""
    if (isinstance(cents, bool) or not isinstance(cents, (int, float))
            or (isinstance(cents, float) and not math.isfinite(cents))
            or cents != int(cents) or cents <= 0 or cents > MAX_CENTS):
        return _refuse("the amount must be a whole number of cents above 0")
    cents = int(cents)
    gid = str(goal_id or "_no_goal")
    with _LOCK:
        d = _load(settings)
        lim = d["limits"]
        spent_goal = d["goals"].get(gid, {}).get("spend_cents", 0)
        spent_day = d["daily"]["spend_cents"]
        if spent_goal + cents > lim["per_goal_cents"]:
            return _refuse(
                "this goal's spending cap would be crossed "
                f"({_usd(spent_goal)} spent + {_usd(cents)} > "
                f"{_usd(lim['per_goal_cents'])})",
                remaining_cents=max(0, lim["per_goal_cents"] - spent_goal))
        if spent_day + cents > lim["daily_cents"]:
            return _refuse(
                "today's spending cap would be crossed "
                f"({_usd(spent_day)} spent + {_usd(cents)} > "
                f"{_usd(lim['daily_cents'])})",
                remaining_cents=max(0, lim["daily_cents"] - spent_day))
        d["goals"].setdefault(gid, {"spend_cents": 0})["spend_cents"] = \
            spent_goal + cents
        d["daily"]["spend_cents"] = spent_day + cents
        d["day"] = today()
        _save(settings, d)
    return {"ok": True, "allowed": True, "reserved_cents": cents}


def reserve_contact(settings, n: int = 1) -> dict:
    if isinstance(n, bool) or not isinstance(n, int) or n <= 0 or n > 1000:
        return _refuse("the number of contacts must be 1 or more")
    with _LOCK:
        d = _load(settings)
        cap = d["limits"]["daily_contacts"]
        if d["daily"]["contacts"] + n > cap:
            return _refuse(f"today's contact cap ({cap}) would be crossed")
        d["daily"]["contacts"] += n
        d["day"] = today()
        _save(settings, d)
    return {"ok": True, "allowed": True}


def _usd(cents: int) -> str:
    return f"${cents / 100:,.2f}"


# ---- domains / payment pages ------------------------------------------------------------

def _host(url: str) -> str:
    try:
        return (urllib.parse.urlparse(str(url).strip()).hostname or "").lower()
    except ValueError:
        return ""


def check_domain(settings, url: str, extra_allowed=()) -> dict | None:
    """Refusal when a goal is running and the host is not allowed."""
    host = _host(url)
    if not host:
        return _refuse("that address has no host")
    allowed = set(get_state(settings)["limits"]["allowed_domains"])
    allowed |= {str(x).lower() for x in extra_allowed}
    if any(host == a or host.endswith("." + a) for a in allowed):
        return None
    return _refuse(f"{host} is not in the allowed domains for this goal")


def is_payment_url(url: str) -> bool:
    try:
        u = urllib.parse.urlparse(str(url).strip())
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    if any(host == h or host.endswith("." + h) for h in _PAY_HOSTS):
        return True
    return bool(_PAY_PATH.search((u.path or "") + ("?" + u.query
                                                  if u.query else "")))


def _luhn(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        n = int(ch)
        if alt:
            n *= 2
            if n > 9:
                n -= 9
        total += n
        alt = not alt
    return total % 10 == 0


def looks_like_card_number(text: str) -> bool:
    for m in re.finditer(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)", str(text or "")):
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and _luhn(digits):
            return True
    return False


# ---- the one door every tool call passes -------------------------------------------------

def check_tool(settings, name: str, args: dict, *,
               goal_id: str | None = None,
               goal_scope: list[str] | None = None) -> dict | None:
    """None = allowed; otherwise the refusal dict. Called by
    tools.run_tool before any gate decision, for every caller."""
    args = args if isinstance(args, dict) else {}
    url = str(args.get("url", "") or "")
    # Payment / checkout: always, for everyone.
    if name in ("browser_open", "browser_navigate") and url \
            and is_payment_url(url):
        return _refuse("payment and checkout pages are never opened by "
                       "Dot — do that step yourself")
    if name in ("browser_fill", "gui_type"):
        sel = str(args.get("selector", "") or "")
        if _CARD_FIELD.search(sel) or looks_like_card_number(
                str(args.get("value", "") or args.get("text", ""))):
            return _refuse("card and payment details are never typed by "
                           "Dot — do that step yourself")
    # Spending: any tool that carries an amount is metered.
    for key in SPEND_ARGS:
        if key in args:
            res = reserve_spend(settings, goal_id, args[key])
            if not res.get("allowed"):
                return res
            break
    if name in CONTACT_TOOLS:
        res = reserve_contact(settings, 1)
        if not res.get("allowed"):
            return res
    # While a goal runs the browser stays on allowed domains.
    if goal_id and name in ("browser_open", "browser_navigate") and url:
        extra = [_host_of_scope(s) for s in (goal_scope or [])]
        refusal = check_domain(settings, url, [e for e in extra if e])
        if refusal is not None:
            return refusal
    return None


def _host_of_scope(entry: str) -> str:
    e = str(entry).strip().lower()
    if "/" in e or "\\" in e or "." not in e:
        return ""
    return e


# ---- approval modes ---------------------------------------------------------------------------

def task_grants_enabled(settings) -> bool:
    """SUPERVISED turns "approve for this task" off."""
    return mode(settings) != "supervised"


def auto_with_cap_allows(settings, name: str, args: dict, *,
                         goal_id: str | None) -> bool:
    """AUTO-WITH-CAP: only reversible writes, only while a goal runs,
    only with a spend cap set — and every other wall still applies."""
    if mode(settings) != "auto-with-cap" or not goal_id:
        return False
    from . import gates
    if name not in gates.AUTO_REVIEW_TOOLS or name in gates.NEVER_AUTO_RUN:
        return False
    lim = get_state(settings)["limits"]
    return lim["per_goal_cents"] > 0 and lim["daily_cents"] > 0


def safe_int(v, default=0) -> int:
    with contextlib.suppress(TypeError, ValueError):
        return int(v)
    return default
