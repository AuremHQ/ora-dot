"""Fix5 (Teji Fix Pack v2): forge duplicate race.

Root cause: har gap-check ka naya uuid gap_id banta hai
(gap_detection._result), isliye ForgeLoop.submit ka gap_id-lock
duplicate kabhi pakadta hi nahi. Bridge ka dedupe check-then-act
tha (status() padho, phir submit) — 2 simultaneous message dono
check pass karke 2 job bana dete the.

Fix: jobs claim table me gap-hash UNIQUE + INSERT OR IGNORE —
atomic, process ke andar bhi aur do instance ke beech bhi.
Duplicate par naya job nahi, wahi job wapas + audit entry
"forge_duplicate_skipped".

#230 verify: popup poll (API) aur chat bridge ek hi ForgeLoop
instance + ek hi lock use karte hain.
"""

import sys
import threading
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import forge_bridge
from ora_dot import gap_detection as gd
from ora_dot.forge import api as forge_api
from ora_dot.forge import generator as forge_generator
from ora_dot.forge.loop import ForgeLoop
from ora_dot.forge.registry import SkillRegistry


def _blocking_loop(tmp_path):
    release = threading.Event()

    def gen(prompt):
        release.wait(timeout=10)
        return {}

    reg = SkillRegistry(tmp_path / "forge.sqlite3")
    loop = ForgeLoop(reg, tmp_path / "forge-state.json", gen)
    return loop, release


def _vision_result():
    return gd.classify_gap("image dekho attach hai",
                           reply="I cannot see images.", registry={})


def test_two_simultaneous_same_gap_exactly_one_job(tmp_path):
    loop, release = _blocking_loop(tmp_path)
    barrier = threading.Barrier(2)
    results = []

    def send(msg):
        barrier.wait(timeout=10)
        results.append(forge_bridge.start_forge_for_gap(
            _vision_result(), msg, loop=loop))

    threads = [threading.Thread(target=send, args=(m,))
               for m in ("image dekho", "banao vision")]
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15)
        jobs = loop.status()["jobs"]
        assert len(jobs) == 1, f"2 simultaneous = {len(jobs)} job"
        assert results[0]["id"] == results[1]["id"] == jobs[0]["id"]
    finally:
        release.set()
        loop.stop()


def test_five_msgs_one_job_four_duplicate_skipped_audit(tmp_path):
    loop, release = _blocking_loop(tmp_path)
    try:
        ids = [forge_bridge.start_forge_for_gap(
            _vision_result(), f"msg {i}", loop=loop)["id"]
            for i in range(5)]
        assert len(set(ids)) == 1
        assert len(loop.status()["jobs"]) == 1
        audit = [a for a in loop.status().get("audit", [])
                 if a.get("kind") == "forge_duplicate_skipped"]
        assert len(audit) == 4, audit
        assert all(a["job_id"] == ids[0] for a in audit)
    finally:
        release.set()
        loop.stop()


def test_alag_gap_alag_job(tmp_path):
    loop, release = _blocking_loop(tmp_path)
    try:
        j1 = loop.submit("gap-a", "vision ability chahiye")
        j2 = loop.submit("gap-b", "pdf padhne ki ability chahiye")
        assert j1["id"] != j2["id"]
        assert len(loop.status()["jobs"]) == 2
    finally:
        release.set()
        loop.stop()


def test_same_gap_id_api_submit_dedupes(tmp_path):
    # API path: wahi gap_id, description alag shabdon me — phir bhi
    # ek hi job (purana gap-lock wala vaada).
    loop, release = _blocking_loop(tmp_path)
    try:
        j1 = loop.submit("gap-1", "pehla")
        dup = loop.submit("gap-1", "pehla phir se")
        assert dup["id"] == j1["id"]
        assert len(loop.status()["jobs"]) == 1
    finally:
        release.set()
        loop.stop()


def test_popup_and_bridge_share_one_loop_and_lock(tmp_path,
                                                   monkeypatch):
    # #230: popup poll aur chat bridge — ek instance, ek lock.
    release = threading.Event()

    def gen(prompt):
        release.wait(timeout=10)
        return {}

    monkeypatch.setattr(forge_generator, "make_ollama_generator",
                        lambda adapter: gen)
    settings = SimpleNamespace(data_dir=tmp_path)
    state = SimpleNamespace(settings=settings, adapter=None,
                            forge_generator=gen)
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    try:
        api_loop = forge_api._loop(request)          # popup poll
        bridge_loop = forge_bridge.get_loop(settings, None)
        assert api_loop is bridge_loop
        assert api_loop._lock is bridge_loop._lock
        job = forge_bridge.start_forge_for_gap(
            _vision_result(), "image dekho", settings=settings,
            adapter=object())
        jobs = forge_api._loop(request).status()["jobs"]
        assert [j["id"] for j in jobs] == [job["id"]]
    finally:
        release.set()
        forge_bridge._loops.pop(str(tmp_path), None)
