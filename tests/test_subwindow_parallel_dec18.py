"""Second chat window (Teji 2026-12-18): two windows, two models,
both generate at once — no queue. Same model still serialises
(Ollama serves one request per loaded model)."""

import asyncio

from ora_dot.runs import RunRegistry


def test_different_models_get_different_slots():
    async def go():
        reg = RunRegistry()
        a = reg.slot("Qwen4-35B")
        b = reg.slot("qwen3:4b-instruct")
        assert a is not b
        await a.acquire()
        # The other model's slot is free while the first generates.
        await asyncio.wait_for(b.acquire(), timeout=1)
        b.release()
        a.release()

    asyncio.run(go())


def test_same_model_serialises():
    async def go():
        reg = RunRegistry()
        a = reg.slot("qwen3:8b")
        b = reg.slot("qwen3:8b")
        assert a is b
        await a.acquire()
        try:
            await asyncio.wait_for(b.acquire(), timeout=0.2)
            raise AssertionError("same-model slot must wait")
        except asyncio.TimeoutError:
            pass
        a.release()

    asyncio.run(go())


def test_default_slot_unchanged():
    reg = RunRegistry()
    assert reg.slot() is reg.slot(None)
    assert reg.slot() is not reg.slot("qwen3:4b-instruct")
