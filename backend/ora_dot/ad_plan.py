"""Skill E: an ad plan as a checked DRAFT.

This module never spends and never launches anything. It checks copy
limits and risky claims, builds a tracking link, and tells you whether the
total would fit the Phase B caps (a dry run: nothing is reserved).

CLI: ``python -m ora_dot.ad_plan <plan.json>`` prints PLAN_OK only for a
plan with no errors (exit 0)."""

from __future__ import annotations

import ipaddress
import json
import math
import re
import sys
from pathlib import Path
from urllib.parse import urlencode, urlsplit, urlunsplit

from . import guardrails

PLATFORMS = {
    # headline max, description max, min headlines, min descriptions
    "google": (30, 90, 3, 2),
    "meta": (40, 125, 1, 1),
}
MAX_DAILY_CENTS = 10_000_000          # $100k/day is a typo or an attack
MAX_DAYS = 90
MAX_FILE = 200_000
_RISKY = re.compile(
    r"(?i)(guarantee|100\s?%|#\s?1\b|\bno\.?\s?1\b|\bcures?\b|get rich|"
    r"risk[- ]free|free money|miracle|instant results|double your)")


def _in_range(v, lo: int, hi: int) -> bool:
    """A whole number (not a bool, not a float) within lo..hi."""
    return isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


def _public_url_ok(url) -> bool:
    try:
        u = urlsplit(str(url))
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    if u.scheme not in ("http", "https") or not host:
        return False
    if host == "localhost" or host.endswith((".local", ".internal")):
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return "." in host


def validate(plan) -> dict:
    errs: list[str] = []
    if not isinstance(plan, dict):
        return {"ok": False, "errors": ["the plan must be an object"]}
    platform = plan.get("platform")
    if platform not in PLATFORMS:
        errs.append("platform must be google or meta")
        h_max, d_max, h_min, d_min = PLATFORMS["google"]
    else:
        h_max, d_max, h_min, d_min = PLATFORMS[platform]
    if not isinstance(plan.get("name"), str) or not plan["name"].strip():
        errs.append("name is required")
    if not _public_url_ok(plan.get("url")):
        errs.append("url must be a public http(s) address")
    for key, mx, mn in (("headlines", h_max, h_min),
                        ("descriptions", d_max, d_min)):
        items = plan.get(key)
        if not isinstance(items, list) or not all(
                isinstance(i, str) and i.strip() for i in items):
            errs.append(f"{key} must be a list of text")
            continue
        if len(items) < mn:
            errs.append(f"{key}: at least {mn} needed")
        for i in items:
            if len(i) > mx:
                errs.append(f"{key}: '{i[:20]}…' is over {mx} characters")
            if _RISKY.search(i):
                errs.append(f"risky claim in {key}: '{i[:30]}'")
    b = plan.get("daily_budget_cents")
    if not _in_range(b, 1, MAX_DAILY_CENTS):
        errs.append("daily budget must be a whole number of cents above 0")
    d = plan.get("days")
    if not _in_range(d, 1, MAX_DAYS):
        errs.append(f"days must be 1 to {MAX_DAYS}")
    if not isinstance(plan.get("audience"), str) or not plan[
            "audience"].strip():
        errs.append("audience is required")
    return {"ok": not errs, "errors": errs}


def total_cents(plan: dict) -> int:
    return int(plan["daily_budget_cents"]) * int(plan["days"])


def utm_url(url: str, source: str, campaign: str) -> str:
    u = urlsplit(str(url))
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError("not a web address")
    slug = re.sub(r"[^a-z0-9]+", "-", str(campaign).lower()).strip("-")[:60]
    src = re.sub(r"[^a-z0-9]+", "-", str(source).lower()).strip("-")[:30]
    tag = urlencode({"utm_source": src, "utm_medium": "paid",
                     "utm_campaign": slug})
    q = f"{u.query}&{tag}" if u.query else tag
    return urlunsplit((u.scheme, u.netloc, u.path, q, u.fragment))


def budget_check(settings, goal_id, cents) -> dict:
    """Would ``cents`` fit both Phase B caps? Reserves nothing."""
    if isinstance(cents, float) and math.isfinite(cents) \
            and cents == int(cents):
        cents = int(cents)
    if not _in_range(cents, 1, guardrails.MAX_CENTS):
        return {"fits": False, "why": "amount must be whole cents above 0"}
    st = guardrails.get_state(settings)
    lim = st["limits"]
    if lim["per_goal_cents"] <= 0 or lim["daily_cents"] <= 0:
        return {"fits": False, "remaining_cents": 0,
                "why": "no spending cap is set (set it in guardrails first)"}
    spent_goal = st["goals"].get(str(goal_id or "_no_goal"), {}).get(
        "spend_cents", 0)
    rem = min(lim["per_goal_cents"] - spent_goal,
              st["remaining"]["daily_cents"])
    rem = max(0, rem)
    if cents > rem:
        return {"fits": False, "remaining_cents": rem,
                "why": "it would cross a spending cap"}
    return {"fits": True, "remaining_cents": rem, "why": ""}


def check_file(path) -> dict:
    p = Path(str(path))
    try:
        if not p.is_file() or p.stat().st_size > MAX_FILE:
            return {"ok": False, "errors": ["plan file missing or too big"]}
        plan = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"ok": False, "errors": ["plan file is not valid JSON"]}
    v = validate(plan)
    if not v["ok"]:
        return v
    return {"ok": True, "errors": [], "summary": {
        "platform": plan["platform"], "name": plan["name"],
        "total_cents": total_cents(plan),
        "link": utm_url(plan["url"], plan["platform"], plan["name"])}}


def main(argv: list[str]) -> int:
    if not argv:
        print("usage: ad_plan <plan.json>")
        return 2
    r = check_file(argv[0])
    if r["ok"]:
        s = r["summary"]
        print(f"{s['platform']} '{s['name']}' total {s['total_cents']} cents")
        print("PLAN_OK")
        return 0
    print("PLAN_FAIL: " + "; ".join(r["errors"])[:500])
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
