"""Forge popup regression (Teji 2026-12-16 17:16): job running tha
(forge-bc5fa0085741, 50%) par popup nahi dikha.

Root cause: do ForgeLoop instance the — popup poll wala API loop
(app.state.forge_loop, page khulte hi ban jata hai) aur chat bridge
wala singleton (forge_bridge._loops). State sirf __init__ me load
hota hai, status() memory padhta hai. Bridge ne job submit karke
file me likha, API loop ki memory khali rahi -> GET /api/forge/jobs
200 par jobs=[] -> popup kabhi nahi aaya.

Fix ka chain test: pehle popup poll (API loop bane), phir chat
bridge se job submit, phir API status me wahi job dikhna chahiye.
Ek hi shared instance hona chahiye.
"""

import sys
import threading
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import forge_bridge
from ora_dot.forge import api as forge_api
from ora_dot.forge import generator as forge_generator


def test_popup_poll_sees_chat_submitted_job(tmp_path, monkeypatch):
    release = threading.Event()

    def blocking_generator(prompt):
        release.wait(timeout=10)
        return {}

    monkeypatch.setattr(forge_generator, "make_ollama_generator",
                        lambda adapter: blocking_generator)
    settings = SimpleNamespace(data_dir=tmp_path)
    state = SimpleNamespace(settings=settings, adapter=None,
                            forge_generator=blocking_generator)
    request = SimpleNamespace(app=SimpleNamespace(state=state))

    # 1. Page khula -> popup poll -> API loop pehle ban gaya.
    api_loop = forge_api._loop(request)
    assert api_loop.status()["jobs"] == []

    # 2. Chat gap -> bridge job submit karta hai.
    bridge_loop = forge_bridge.get_loop(settings, None)
    job = bridge_loop.submit("gap-vision", "vision ability chahiye",
                             source="user")
    try:
        # 3. Popup poll dobara -> wahi job dikhna chahiye.
        jobs = forge_api._loop(request).status()["jobs"]
        assert [j["id"] for j in jobs] == [job["id"]], (
            "popup ko chat wala job nahi dikha — do alag ForgeLoop "
            f"instance hain (api jobs={jobs})")
        assert forge_api._loop(request) is bridge_loop
    finally:
        release.set()
        bridge_loop.stop()
        if api_loop is not bridge_loop:
            api_loop.stop()
        forge_bridge._loops.pop(str(tmp_path), None)
