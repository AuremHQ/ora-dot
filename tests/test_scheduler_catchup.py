"""G4+G12: missed-run catch-up + scheduler loop survival.

Dot band tha jab time aaya (PC sleep / restart / deploy) to cron ka
minute aur weekly ka din hamesha ke liye kho jata tha — task chup-chaap
skip. Muse ke cron missed run ko wapas aane par ek baar chalate hain;
Dot bhi wahi karega, bounded grace ke andar, ek hi baar.
"""

import asyncio
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import scheduler

TORONTO = ZoneInfo("America/Toronto")


def _at(day, hour, minute=0):
    # 2026-12-14 is a Monday.
    return datetime(2026, 12, day, hour, minute, tzinfo=TORONTO)


def _row(kind, value, last=None, created=None):
    return {"enabled": True, "last_run_at": last,
            "schedule_kind": kind, "schedule_value": value,
            "created_at": created, "trigger_kind": "schedule"}


def test_cron_missed_minute_catches_up_once():
    # "0 9 * * *" — Dot 09:00 par band tha, 15:00 par wapas aaya.
    row = _row("cron", "0 9 * * *",
               last=_at(13, 9, 1).isoformat(),
               created=_at(1, 0).isoformat())
    assert scheduler.is_due(row, _at(14, 15)) is True
    # Chal gaya to dobara nahi (last occurrence ke baad hai).
    row["last_run_at"] = _at(14, 15, 1).isoformat()
    assert scheduler.is_due(row, _at(14, 15, 2)) is False


def test_cron_created_after_occurrence_not_due():
    # Aaj 10:00 par banaya 09:00 wala cron turant nahi chalega.
    row = _row("cron", "0 9 * * *", created=_at(14, 10).isoformat())
    assert scheduler.is_due(row, _at(14, 15)) is False


def test_cron_stale_miss_beyond_grace_skipped():
    # 3 din purana miss grace (24h) ke bahar — skip, flood nahi.
    row = _row("cron", "0 9 * * 1",  # sirf Monday 09:00
               last=_at(7, 9, 1).isoformat(),
               created=_at(1, 0).isoformat())
    # Thursday: Monday ka occurrence 3 din purana.
    assert scheduler.is_due(row, _at(17, 15)) is False


def test_weekly_missed_day_catches_up():
    # Monday 09:00 weekly, Dot Monday band, Wednesday wapas.
    row = _row("weekly", "Mon 09:00",
               last=_at(7, 9, 1).isoformat(),
               created=_at(1, 0).isoformat())
    assert scheduler.is_due(row, _at(16, 10)) is True
    row["last_run_at"] = _at(16, 10, 1).isoformat()
    assert scheduler.is_due(row, _at(16, 11)) is False


def test_daily_missed_yesterday_catches_up_within_grace():
    row = _row("daily", "09:00",
               last=_at(12, 9, 1).isoformat(),
               created=_at(1, 0).isoformat())
    # Aaj 08:00 — kal ka 09:00 miss hua tha, grace me hai.
    assert scheduler.is_due(row, _at(14, 8)) is True


def test_scheduler_loop_survives_unexpected_error(monkeypatch):
    calls = {"n": 0}

    async def flaky(db, settings, adapter, skills):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("boom — pehle loop mar jata tha")
        raise asyncio.CancelledError

    monkeypatch.setattr(scheduler, "run_due_tasks", flaky)

    class _State:
        db = settings = adapter = skills = None

    class _App:
        state = _State()

    async def drive():
        task = asyncio.create_task(
            scheduler.scheduler_loop(_App(), poll_seconds=0))
        try:
            await asyncio.wait_for(task, timeout=5)
        except asyncio.CancelledError:
            pass

    asyncio.run(drive())
    assert calls["n"] == 2  # error ke baad dusra sweep chala
