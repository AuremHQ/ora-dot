"""F-25: fire-and-forget tasks must be strongly referenced.

asyncio only keeps a weak reference to a running task, so a bare
``asyncio.create_task(...)`` can be garbage-collected before it runs and
the stale-"hi" expiry timer (G9) is silently skipped.
"""

import asyncio
import gc
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import runs
from ora_dot.runs import RunRegistry


def test_spawn_background_holds_a_reference_until_done():
    async def main():
        gate = asyncio.Event()

        async def work():
            await gate.wait()
            return 7

        task = runs.spawn_background(work())
        assert task in runs._BACKGROUND_TASKS
        gate.set()
        assert await task == 7
        await asyncio.sleep(0)
        assert task not in runs._BACKGROUND_TASKS

    asyncio.run(main())


def test_spawn_background_failure_is_dropped_not_leaked():
    async def main():
        async def boom():
            raise RuntimeError("x")

        task = runs.spawn_background(boom())
        await asyncio.sleep(0.01)
        assert task.done()
        assert task not in runs._BACKGROUND_TASKS
        task.exception()  # retrieved: no "never retrieved" warning

    asyncio.run(main())


def test_stale_hi_timer_survives_gc_and_expires_the_run(monkeypatch):
    monkeypatch.setattr(runs, "STALE_TRIVIAL_TTL_MS", 60)

    async def main():
        reg = RunRegistry()
        reg.create("bada scan karo", "c1", None, "owner")  # job ahead
        hi = reg.create("hi", "c1", None, "owner")
        gate = asyncio.Event()

        async def work():
            await gate.wait()

        task = reg.start(hi, work())
        hi.started_monotonic_ms -= 10 * 60 * 1000
        for _ in range(3):
            gc.collect()
        await asyncio.sleep(0.2)
        assert hi.stop_reason == "stale_expired"
        assert task.cancelled()

    asyncio.run(main())


def test_timer_task_is_referenced_while_pending(monkeypatch):
    monkeypatch.setattr(runs, "STALE_TRIVIAL_TTL_MS", 5_000)

    async def main():
        reg = RunRegistry()
        hi = reg.create("hi", "c1", None, "owner")
        before = len(runs._BACKGROUND_TASKS)

        async def work():
            await asyncio.sleep(0.01)

        reg.start(hi, work())
        assert len(runs._BACKGROUND_TASKS) == before + 1
        for t in list(runs._BACKGROUND_TASKS):
            t.cancel()

    asyncio.run(main())
