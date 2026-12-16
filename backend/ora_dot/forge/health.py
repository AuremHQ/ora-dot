"""Router scale poora (Self-Ability Plan v3, F3, P8).

Two-stage top-5 router F1 me ban gaya tha; F3 usey poora karta hai:
- 90 din unused skill = archive: routing se bahar, registry se hati
  nahi, ek click me wapas (restore).
- Monthly skill-health report: kaunsi skills use huin, fail rate,
  kaunsi archive hone wali hain, forge cost total.
"""

from datetime import datetime, timedelta, timezone

ARCHIVE_AFTER_DAYS = 90


def _parse(ts):
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts)
    except ValueError:
        return None


def _last_activity(entry: dict):
    return _parse(entry.get("last_used_at")) or _parse(entry.get("created_at"))


def archive_candidates(registry, now=None,
                       days: int = ARCHIVE_AFTER_DAYS) -> list:
    """90 din se unused, abhi archived nahi — woh skills."""
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=days)
    out = []
    for entry in registry.list():
        if entry.get("archived"):
            continue
        last = _last_activity(entry)
        if last is not None and last < cutoff:
            out.append(entry["name"])
    return sorted(out)


def archive_unused(registry, now=None,
                   days: int = ARCHIVE_AFTER_DAYS) -> list:
    """Candidates ko archive karo. Returns archived naam."""
    names = archive_candidates(registry, now=now, days=days)
    for name in names:
        registry.set_archived(name, True)
    return names


def restore(registry, name: str) -> dict:
    """Archive se wapas — ek click (P8)."""
    return registry.set_archived(name, False)


def monthly_health_report(registry, now=None) -> dict:
    """Mahine ki skill-health report (P8): use, fail rate, archive
    candidates, forge cost total — sab registry ke asal numbers se."""
    now = now or datetime.now(timezone.utc)
    entries = registry.list()
    uses = sum(e["use_count"] for e in entries)
    fails = sum(e["fail_count"] for e in entries)
    total_calls = uses + fails
    return {
        "generated_at": now.isoformat(),
        "total_skills": len(entries),
        "enabled": sum(1 for e in entries if e["enabled"]
                       and not e.get("archived")),
        "archived": sum(1 for e in entries if e.get("archived")),
        "use_count": uses,
        "fail_count": fails,
        "fail_rate": (fails / total_calls) if total_calls else 0.0,
        "forge_cost_total": round(
            sum(e["forge_cost"] for e in entries), 4),
        "archive_candidates": archive_candidates(registry, now=now),
        "skills": [{
            "name": e["name"], "version": e["version"],
            "use_count": e["use_count"], "fail_count": e["fail_count"],
            "last_used_at": e["last_used_at"],
            "enabled": e["enabled"], "archived": bool(e.get("archived")),
            "forge_cost": e["forge_cost"],
        } for e in entries],
    }
