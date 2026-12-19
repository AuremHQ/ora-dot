"""G9 speed lane: queue position, duplicate dedupe, stale expiry.

Incident 2026-12-17: a 7-minute task blocked hi/?/hi/hlo behind it;
every repeat queued a new run and nobody could see how many jobs were
ahead. These tests pin the three fixes.
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.runs import RunRegistry, is_trivial_message


def test_queue_position_counts_jobs_ahead():
    reg = RunRegistry()
    first = reg.create("bada scan karo", "c1", None, "owner")
    second = reg.create("dusra kaam", "c1", None, "owner")
    third = reg.create("teesra kaam", "c1", None, "owner")
    assert first.public()["queue_ahead"] == 0
    assert second.public()["queue_ahead"] == 1
    assert third.public()["queue_ahead"] == 2
    assert third.public()["queue_position"] == 3
    assert "2 kaam aage" in third.public()["stage_label"]
    first.mark_done({"reply": "ok"})
    assert third.public()["queue_ahead"] == 1


def test_duplicate_pending_message_returns_same_run():
    reg = RunRegistry()
    a = reg.create("hi", "c1", None, "owner")
    b = reg.create("  Hi ", "c1", None, "owner")
    assert b is a
    assert b.public()["deduped"] is True
    # Different conversation or finished run = a real new run.
    c = reg.create("hi", "c2", None, "owner")
    assert c is not a
    a.mark_done({"reply": "hello"})
    d = reg.create("hi", "c1", None, "owner")
    assert d is not a


def test_start_twice_never_double_executes():
    async def main():
        reg = RunRegistry()
        run = reg.create("hi", "c1", None, "owner")
        ran = []

        async def work():
            ran.append(1)
            await asyncio.sleep(0.05)

        t1 = reg.start(run, work())
        dup = reg.create("hi", "c1", None, "owner")
        t2 = reg.start(dup, work())
        assert t1 is t2
        await t1
        assert ran == [1]

    asyncio.run(main())


def test_stale_trivial_queued_run_expires_real_work_never():
    reg = RunRegistry()
    reg.create("bada scan karo", "c1", None, "owner")
    hi = reg.create("hi", "c1", None, "owner")
    real = reg.create("repo scan karke report do", "c1", None, "owner")
    hi.started_monotonic_ms -= 10 * 60 * 1000
    real.started_monotonic_ms -= 10 * 60 * 1000
    expired = reg.expire_stale()
    assert expired == [hi.id]
    assert hi.status == "cancelled"
    assert hi.stop_reason == "stale_expired"
    assert real.status == "queued"


def test_trivial_detection():
    for msg in ("hi", "?", "hlo", "Hello!", "ok"):
        assert is_trivial_message(msg), msg
    for msg in ("hi, repo scan karo", "scan karo?", "report do"):
        assert not is_trivial_message(msg), msg


# --- G9 on top of the per-model slots (second chat window, 2b2d37b) ---

def test_other_model_run_is_not_counted_as_ahead():
    """A fast-model run in the second window runs in parallel with the main
    model, so it must not show up as a job 'ahead' in the main queue."""
    reg = RunRegistry()
    big = reg.create("bada scan karo", "c1", None, "owner")
    big.model = "qwen4-35b"
    fast = reg.create("chhota sawal", "c2", None, "owner")
    fast.model = "small-fast"
    later = reg.create("agla kaam", "c1", None, "owner")
    later.model = "qwen4-35b"
    assert fast.public()["queue_ahead"] == 0
    assert later.public()["queue_ahead"] == 1
    assert "aage" not in fast.public()["stage_label"]


def test_same_model_still_counts_ahead():
    reg = RunRegistry()
    a = reg.create("kaam ek", "c1", None, "owner")
    a.model = "m"
    b = reg.create("kaam do", "c2", None, "owner")
    b.model = "m"
    assert b.public()["queue_ahead"] == 1


def test_stale_expiry_ignores_runs_on_other_models():
    """hi queued behind nothing on its own model must not expire just because
    a run on a different model is older."""
    reg = RunRegistry()
    other = reg.create("bada scan karo", "c1", None, "owner")
    other.model = "big"
    hi = reg.create("hi", "c2", None, "owner")
    hi.model = "small"
    hi.started_monotonic_ms -= 10 * 60 * 1000
    assert reg.expire_stale() == []
    assert hi.status == "queued"


def test_per_model_slots_still_separate():
    reg = RunRegistry()

    async def main():
        return reg.slot("a") is not reg.slot("b") and reg.slot("a") is reg.slot("a")

    assert asyncio.run(main())
