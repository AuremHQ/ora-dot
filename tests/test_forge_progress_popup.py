"""Forge progress popup (Teji 2026-12-16): top-middle compact
popup, minimize/maximize toggle, finish par success msg emoji ke
saath, phir popup+msg vanish.

Backend: har job stage + progress_percent deta hai (queued 5 ->
writing -> scan/lint/test/probe -> registering 95 -> registered
100), purane job ko bhi defaults milte hain.
Frontend: component source check (partial tree me frontend runner
nahi) — poll, toggle, success text, vanish timer, top-middle.
"""

import json
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.forge.loop import ForgeLoop
from ora_dot.forge.registry import SkillRegistry

ROOT = Path(__file__).resolve().parents[1]


def _files():
    manifest = {
        "name": "shout-text", "version": "1.0.0",
        "description": "Uppercase a piece of text.",
        "trigger": {"keywords": ["shout text"],
                    "examples": ["shout this"]},
        "input_schema": {"type": "object",
                         "properties": {"text": {"type": "string"}},
                         "required": ["text"]},
        "output_schema": {"type": "object",
                          "properties": {"shouted": {"type": "string"}},
                          "required": ["shouted"]},
        "risk_class": "low",
        "permissions": {"file_roots": [], "domains": [],
                        "shell": False},
        "dependencies": [],
    }
    skill = ('"""Shout."""\n\n\n'
             "def run(payload, ctx):\n"
             '    return {"shouted": '
             'str(payload.get("text", "")).upper()}\n')
    test = ("import json\nfrom pathlib import Path\n"
            "HERE = Path(__file__).resolve().parent\n\n"
            "def test_output_schema():\n"
            "    import skill\n"
            '    m = json.loads((HERE / "skill.json").read_text())\n'
            '    result = skill.run({"text": "hi"}, ctx=None)\n'
            '    for req in m["output_schema"]["required"]:\n'
            "        assert req in result\n")
    return {"skill.json": json.dumps(manifest), "skill.py": skill,
            "test_skill.py": test, "README.md": "# shout-text\n"}


def test_job_progress_reaches_100_registered(tmp_path):
    seen = []
    release = threading.Event()

    def generator(prompt):
        # Writing stage popup ko dikhe, isliye yahan ruko jab tak
        # test status padh na le.
        release.wait(10)
        return _files()

    reg = SkillRegistry(tmp_path / "forge.sqlite3")
    loop = ForgeLoop(reg, tmp_path / "forge-state.json", generator)
    job = loop.submit("gap-1", "shout text chahiye")
    assert job["stage"] == "queued"
    assert job["progress_percent"] == 5
    for _ in range(200):
        cur = loop.get(job["id"])
        if cur["stage"] == "writing":
            seen.append(cur)
            break
        threading.Event().wait(0.02)
    assert seen, "writing stage kabhi dikha hi nahi"
    assert 15 <= seen[0]["progress_percent"] <= 50
    release.set()
    done = loop.wait(job["id"], timeout=30)
    assert done["status"] == "registered", done
    assert done["stage"] == "registered"
    assert done["progress_percent"] == 100
    assert done["skill_name"] == "shout-text"
    loop.stop()


def test_old_job_without_progress_gets_defaults(tmp_path):
    state = tmp_path / "forge-state.json"
    state.write_text(json.dumps({"jobs": [{
        "id": "forge-old", "gap_id": "gap-old",
        "description": "purana", "status": "registered",
        "model_calls": 1, "failure_kind": "", "message": "done",
        "skill_name": "x", "created_at": 0, "updated_at": 0}],
        "consecutive_fails": 0, "cooldown_until": 0,
        "opt_out": False}), encoding="utf-8")
    reg = SkillRegistry(tmp_path / "forge.sqlite3")
    loop = ForgeLoop(reg, state, lambda prompt: _files())
    job = loop.get("forge-old")
    assert job["stage"] == "registered"
    assert job["progress_percent"] == 100
    loop.stop()


def test_popup_component_contract():
    src = (ROOT / "frontend/src/components/"
           "ForgeProgressPopup.tsx").read_text("utf-8")
    # Top-middle compact popup
    assert 'position: "fixed"' in src
    assert "translateX(-50%)" in src
    # Jobs poll — wahi loop jo chat se shuru hota hai
    assert 'fetch("/api/forge/jobs")' in src
    # Minimize / maximize toggle user ke haath me
    assert "minimized" in src and "setMinimized" in src
    assert "aria-expanded" in src
    # Kitna hua, kitna baki
    assert "progress_percent" in src and "baki" in src
    # Finish msg emoji ke saath, phir vanish
    assert "✅ Successfully finished · tested · production ready" in src
    assert "SUCCESS_VANISH_MS" in src and "vanished" in src
    # App root par mounted
    app = (ROOT / "frontend/src/App.tsx").read_text("utf-8")
    assert "<ForgeProgressPopup />" in app
