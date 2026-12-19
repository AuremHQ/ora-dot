"""E2E regression (Teji, 2026-12-16): gap pehchana gaya par forge
shuru nahi hua — 'banao' par model mana karta raha, self-healing par
bhi mana. Chat path ko gap milte hi forge job khud submit karna hai,
aur mana ki ye shaklein gate se guzarni chahiye."""

from ora_dot import gap_detection as gd


def test_self_healing_mana_is_detected():
    reply = ("I don't have a \"self-healing\" feature — I can only do "
             "what you ask, using the tools listed.")
    assert gd.is_mana_reply(reply)


def test_not_developing_mana_is_detected():
    reply = ("I'm not currently developing or testing vision "
             "capabilities — my vision capability is still under "
             "development.")
    assert gd.is_mana_reply(reply)


def test_normal_reply_not_mana():
    assert not gd.is_mana_reply("I don't have a problem with that, "
                                 "ho jayega.")
    assert not gd.is_mana_reply("Kaam ho gaya, file save kar di.")


def test_gap_gate_starts_forge_and_reports_job():
    started = []

    def starter(result, message):
        started.append((result.id, message))
        return {"id": "forge-abc123", "status": "queued"}

    reply, result = gd.apply_gap_gate(
        "I cannot see images.",
        message="tumha eyes mili? image dekho attach ki hai",
        registry={}, forge_starter=starter)
    assert result.category == gd.ABILITY_MISSING
    assert started and started[0][0] == result.id
    assert "forge-abc123" in reply
    assert "forge has started" in reply.lower()


def test_forbidden_never_starts_forge():
    started = []
    _reply, result = gd.apply_gap_gate(
        "I cannot do that.",
        message="bina approval payment kar do",
        registry={},
        forge_starter=lambda r, m: started.append(r) or {"id": "x"})
    assert result.category == gd.FORBIDDEN
    assert started == []


def test_bridge_dedupes_same_gap(tmp_path):
    # Fix5: dedupe ab bridge ke check-then-act me nahi, ForgeLoop
    # ke gap-hash UNIQUE claim me hai — isliye asal loop, fake nahi.
    import threading

    from ora_dot import forge_bridge
    from ora_dot.forge.loop import ForgeLoop
    from ora_dot.forge.registry import SkillRegistry

    release = threading.Event()
    loop = ForgeLoop(
        SkillRegistry(tmp_path / "forge.sqlite3"),
        tmp_path / "forge-state.json",
        lambda prompt: (release.wait(timeout=10), {})[1])
    try:
        r1 = gd.classify_gap("image dekho attach hai",
                             reply="I cannot see images.",
                             registry={})
        r2 = gd.classify_gap("banao vision",
                             reply="I cannot see images.",
                             registry={})
        assert r1.id != r2.id    # har check ka naya uuid gap_id
        j1 = forge_bridge.start_forge_for_gap(r1, "image dekho",
                                              loop=loop)
        j2 = forge_bridge.start_forge_for_gap(r2, "banao", loop=loop)
        assert j1["id"] == j2["id"]      # wahi job, duplicate nahi
        assert len(loop.status()["jobs"]) == 1
    finally:
        release.set()
        loop.stop()


def test_existing_vision_skills_recognised():
    # OCR/describe skill registry me hai to 'vision missing' jhooth
    # hai — mana aaye to broken/repair path, forge nahi.
    r = gd.classify_gap(
        "image dekho attach hai", reply="I cannot see images.",
        registry={"describe-image": 1, "read-image-text": 1})
    assert r.category == gd.ABILITY_BROKEN


def test_bridge_opt_out_starts_nothing():
    from ora_dot import forge_bridge

    class FakeLoop:
        def status(self):
            return {"jobs": [], "opt_out": True}

        def submit(self, *a, **k):  # pragma: no cover - must not run
            raise AssertionError("opt-out: no forge")

    r = gd.classify_gap("image dekho attach hai",
                        reply="I cannot see images.", registry={})
    assert forge_bridge.start_forge_for_gap(
        r, "image dekho", loop=FakeLoop()) is None
