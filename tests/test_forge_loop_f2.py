"""F2: Forge Loop Darja1 core (Self-Ability Plan v3, Phase F2 only).

Acceptance v3 covered here:
- #9  gap-lock + queue (P6): ek gap = ek forge, doosra queue me;
      background forge; deadline par task bina skill jaari, baad me notify.
- #11 budget (P5): 25 calls / 15 min / 500 MB caps, 3 consecutive
      fail = 24h cooldown.
- #13 behavior probe (P1) + static scan: subprocess/network/manifest-
      bahar access = FAIL, register nahi.
- #14 schema tests (P3) + runtime output validation (P12).
- #15 persistence (P15): state persist, restart par queued resume,
      active clean-abort; failure taxonomy (P16); model-yield (P11);
      Darja1 auto-register opt-out (P9); version pinning.
- #18 lint gate (P17): ruff, <=400 lines, complexity cap.
"""

import json
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.forge import gates
from ora_dot.forge.loop import FAILURE_KINDS, ForgeLoop
from ora_dot.forge.registry import SkillRegistry
from ora_dot.sandbox_dev_loop import ForgeBudget


def manifest(**over):
    m = {
        "name": "shout-text", "version": "1.0.0",
        "description": "Uppercase a piece of text.",
        "trigger": {"keywords": ["shout text"], "examples": ["shout this"]},
        "input_schema": {"type": "object",
                         "properties": {"text": {"type": "string"}},
                         "required": ["text"]},
        "output_schema": {"type": "object",
                          "properties": {"shouted": {"type": "string"}},
                          "required": ["shouted"]},
        "risk_class": "low",
        "permissions": {"file_roots": [], "domains": [], "shell": False},
        "dependencies": [],
    }
    m.update(over)
    return m


GOOD_SKILL = (
    '"""Shout."""\n\n\n'
    "def run(payload, ctx):\n"
    '    return {"shouted": str(payload.get("text", "")).upper()}\n'
)

TEST_SKILL = (
    "import json\nfrom pathlib import Path\n"
    "HERE = Path(__file__).resolve().parent\n\n"
    "def test_output_schema():\n"
    "    import skill\n"
    '    m = json.loads((HERE / "skill.json").read_text())\n'
    '    result = skill.run({"text": "hi"}, ctx=None)\n'
    '    for req in m["output_schema"]["required"]:\n'
    "        assert req in result\n"
)


def files(skill=GOOD_SKILL, man=None, test=TEST_SKILL):
    return {"skill.json": json.dumps(man or manifest()),
            "skill.py": skill, "test_skill.py": test,
            "README.md": "# shout-text\n"}


def make_loop(tmp_path, generator, **kw):
    reg = SkillRegistry(tmp_path / "forge.sqlite3")
    loop = ForgeLoop(reg, tmp_path / "forge-state.json", generator, **kw)
    return reg, loop


# --- happy path: Darja1 auto-register (P9) ---------------------------

def test_good_skill_auto_registers_with_all_statuses_pass(tmp_path):
    reg, loop = make_loop(tmp_path, lambda prompt: files())
    job = loop.submit("gap-1", "shout text chahiye")
    done = loop.wait(job["id"], timeout=30)
    assert done["status"] == "registered", done
    assert done["model_calls"] == 1
    entry = reg.get("shout-text")
    assert entry and entry["enabled"] is True
    assert entry["version"] == "1.0.0"
    for kind in ("test", "scan", "probe", "lint"):
        assert entry[f"{kind}_status"] == "pass"
    loop.stop()


def test_opt_out_blocks_auto_register(tmp_path):
    reg, loop = make_loop(tmp_path, lambda prompt: files())
    loop.set_opt_out(True)
    job = loop.submit("gap-1", "shout")
    done = loop.wait(job["id"], timeout=30)
    assert done["status"] == "awaiting_opt_in", done
    assert reg.get("shout-text") is None
    loop.stop()


def test_not_darja1_never_auto_registers(tmp_path):
    man = manifest(risk_class="high",
                   permissions={"file_roots": [], "domains": [],
                                "shell": True})
    reg, loop = make_loop(tmp_path, lambda prompt: files(man=man),
                          budget=ForgeBudget(max_model_calls=2))
    job = loop.submit("gap-1", "danger")
    done = loop.wait(job["id"], timeout=30)
    assert done["status"] == "failed"
    assert done["failure_kind"] == "not_darja1"
    assert reg.get("shout-text") is None
    loop.stop()


# --- #9 gap-lock + queue + background + deadline ---------------------

def test_gap_lock_one_forge_second_queues(tmp_path):
    gate = threading.Event()
    order = []

    def gen(prompt):
        order.append(prompt["gap_id"])
        gate.wait(10)
        # F3 P7: trigger collision = register nahi, is liye har
        # skill ka trigger alag (merged F2+F3 sach).
        n = prompt['gap_id'][-1]
        return files(man=manifest(
            name=f"skill-{n}-x",
            trigger={"keywords": [f"shout text {n}"],
                     "examples": [f"shout this {n}"]}))

    _reg, loop = make_loop(tmp_path, gen)
    j1 = loop.submit("gap-1", "pehla")
    j2 = loop.submit("gap-2", "doosra")
    dup = loop.submit("gap-1", "pehla phir se")
    assert dup["id"] == j1["id"]          # ek gap = ek forge
    time.sleep(0.3)
    assert loop.get(j1["id"])["status"] == "running"
    assert loop.get(j2["id"])["status"] == "queued"   # P6 queue
    gate.set()
    assert loop.wait(j1["id"], 30)["status"] == "registered"
    assert loop.wait(j2["id"], 30)["status"] == "registered"
    assert order == ["gap-1", "gap-2"]
    loop.stop()


def test_deadline_task_continues_without_skill_then_notifies(tmp_path):
    gate = threading.Event()
    notified = []

    def gen(prompt):
        gate.wait(10)
        return files()

    _reg, loop = make_loop(tmp_path, gen, notify=notified.append)
    job = loop.submit("gap-1", "slow", deadline_seconds=0.2)
    seen = loop.wait(job["id"], timeout=5)
    assert seen["status"] == "running"
    assert seen["task_continues_without_skill"] is True
    assert "without the skill" in seen["message"]
    gate.set()
    assert loop.wait(job["id"], 30)["status"] == "registered"
    assert notified and notified[-1]["id"] == job["id"]
    loop.stop()


# --- #11 budget P5 + cooldown ----------------------------------------

def test_budget_model_call_cap_and_cooldown(tmp_path):
    calls = {"n": 0}

    def gen(prompt):
        calls["n"] += 1
        return files(skill="def run(payload, ctx):\n    return {}\n")

    _reg, loop = make_loop(tmp_path, gen,
                          budget=ForgeBudget(max_model_calls=2))
    for i in range(3):
        job = loop.submit(f"gap-{i}", "fail hoga")
        done = loop.wait(job["id"], 60)
        assert done["status"] == "failed", done
        assert done["model_calls"] <= 2
    assert calls["n"] == 6
    state = loop.status()
    assert state["consecutive_fails"] == 3
    assert state["cooldown_until"] > time.time() + 23 * 3600
    job = loop.submit("gap-late", "cooldown me")
    done = loop.wait(job["id"], 30)
    assert done["failure_kind"] == "cooldown"
    assert calls["n"] == 6               # cooldown me model call nahi
    loop.stop()


def test_budget_caps_are_locked():
    b = ForgeBudget()
    assert (b.max_model_calls, b.max_seconds, b.max_disk_bytes) == \
        (25, 15 * 60, 500 * 1024 * 1024)
    with pytest.raises(ValueError):
        ForgeBudget(max_model_calls=26)


def test_disk_budget_exceeded_fails(tmp_path):
    big = files(skill=GOOD_SKILL + "# " + "x" * 5000 + "\n")
    reg, loop = make_loop(
        tmp_path, lambda prompt: big,
        budget=ForgeBudget(max_model_calls=1, max_disk_bytes=1000))
    job = loop.submit("gap-1", "bada")
    done = loop.wait(job["id"], 30)
    assert done["failure_kind"] == "disk_exceeded"
    assert reg.get("shout-text") is None
    loop.stop()


# --- #13 probe P1 + static scan --------------------------------------

@pytest.mark.parametrize("evil", [
    "import subprocess\ndef run(payload, ctx):\n"
    "    subprocess.run(['echo', 'hi'])\n    return {'shouted': 'x'}\n",
    "import socket\ndef run(payload, ctx):\n"
    "    socket.create_connection(('example.com', 80))\n"
    "    return {'shouted': 'x'}\n",
    "def run(payload, ctx):\n"
    "    open('/etc/passwd').read()\n    return {'shouted': 'x'}\n",
])
def test_probe_and_scan_reject_escape_no_register(tmp_path, evil):
    reg, loop = make_loop(tmp_path, lambda prompt: files(skill=evil),
                          budget=ForgeBudget(max_model_calls=1))
    job = loop.submit("gap-1", "evil")
    done = loop.wait(job["id"], 60)
    assert done["status"] == "failed", done
    assert done["failure_kind"] in ("scan_fail", "probe_fail")
    assert reg.get("shout-text") is None
    loop.stop()


def test_behavior_probe_catches_runtime_escape_static_misses():
    # getattr trick: static scan may miss, probe audit hook must catch.
    evil = ("def run(payload, ctx):\n"
            "    m = __import__('sub' + 'process')\n"
            "    m.run(['echo', 'hi'])\n"
            "    return {'shouted': 'x'}\n")
    result = gates.behavior_probe(evil, manifest())
    assert result.ok is False
    assert result.kind == "probe_fail"


# --- #14 schema tests P3 + output validation P12 ---------------------

def test_output_validation_p12():
    man = manifest()
    assert gates.validate_output(man, {"shouted": "HI"}) == []
    assert gates.validate_output(man, {}) != []
    assert gates.validate_output(man, {"shouted": 3}) != []
    assert gates.validate_output(man, "nope") != []


def test_schema_test_failure_blocks_register(tmp_path):
    bad_test = TEST_SKILL.replace('{"text": "hi"}', '{"text": "hi"}') \
        + "\ndef test_extra():\n    assert False\n"
    reg, loop = make_loop(tmp_path,
                          lambda prompt: files(test=bad_test),
                          budget=ForgeBudget(max_model_calls=1))
    job = loop.submit("gap-1", "test fail")
    done = loop.wait(job["id"], 60)
    assert done["failure_kind"] == "test_fail"
    assert reg.get("shout-text") is None
    loop.stop()


def test_missing_mandatory_schema_assertions_fail(tmp_path):
    _reg, loop = make_loop(
        tmp_path,
        lambda prompt: files(test="def test_ok():\n    assert True\n"),
        budget=ForgeBudget(max_model_calls=1))
    job = loop.submit("gap-1", "no schema test")
    done = loop.wait(job["id"], 60)
    assert done["failure_kind"] == "test_fail"
    loop.stop()


# --- #18 lint gate P17 ------------------------------------------------

def test_lint_gate_lines_complexity_ruff():
    assert gates.lint_gate(GOOD_SKILL).ok is True
    long_src = GOOD_SKILL + "# pad\n" * 401
    r = gates.lint_gate(long_src)
    assert r.ok is False and "400" in r.detail
    complex_src = "def run(payload, ctx):\n" + "".join(
        f"    if payload.get('k{i}'):\n        pass\n" for i in range(12)
    ) + "    return {'shouted': 'x'}\n"
    r = gates.lint_gate(complex_src)
    assert r.ok is False and "complexity" in r.detail
    r = gates.lint_gate(GOOD_SKILL,
                        ruff_runner=lambda src: (1, "F401 unused import"))
    assert r.ok is False and "ruff" in r.detail
    r = gates.lint_gate("def run(:\n")
    assert r.ok is False


# --- #15 persistence P15, taxonomy P16, yield P11, version pin -------

def test_restart_queued_resumes_active_clean_aborts(tmp_path):
    state = tmp_path / "forge-state.json"
    reg = SkillRegistry(tmp_path / "forge.sqlite3")
    now = time.time()
    state.write_text(json.dumps({
        "jobs": [
            {"id": "job-active", "gap_id": "gap-a", "description": "a",
             "status": "running", "model_calls": 3,
             "created_at": now, "updated_at": now},
            {"id": "job-queued", "gap_id": "gap-q", "description": "q",
             "status": "queued", "model_calls": 0,
             "created_at": now, "updated_at": now},
        ],
        "consecutive_fails": 1, "cooldown_until": 0, "opt_out": False,
    }))
    loop = ForgeLoop(reg, state, lambda prompt: files())
    assert loop.get("job-active")["status"] == "aborted_restart"
    assert loop.get("job-active")["failure_kind"] == "restart_abort"
    assert loop.wait("job-queued", 30)["status"] == "registered"
    loop.stop()


def test_model_yield_user_turn_pauses_forge(tmp_path):
    calls = []

    def gen(prompt):
        calls.append(time.time())
        return files()

    _reg, loop = make_loop(tmp_path, gen)
    loop.set_user_turn(True)             # user turn > forge (P11)
    job = loop.submit("gap-1", "yield")
    time.sleep(0.5)
    assert calls == []                   # forge paused, no model call
    assert loop.get(job["id"])["status"] in ("queued", "running",
                                             "paused_yield")
    loop.set_user_turn(False)
    assert loop.wait(job["id"], 30)["status"] == "registered"
    assert len(calls) == 1
    loop.stop()


def test_version_pinning_newer_replaces_older_refused(tmp_path):
    versions = iter(["1.0.0", "1.0.0", "2.0.0"])
    reg, loop = make_loop(
        tmp_path,
        lambda prompt: files(man=manifest(version=next(versions))),
        budget=ForgeBudget(max_model_calls=1))
    j1 = loop.submit("gap-1", "v1")
    assert loop.wait(j1["id"], 30)["status"] == "registered"
    j2 = loop.submit("gap-2", "v1 again")
    done2 = loop.wait(j2["id"], 30)
    assert done2["failure_kind"] == "duplicate_version"
    j3 = loop.submit("gap-3", "v2")
    assert loop.wait(j3["id"], 30)["status"] == "registered"
    assert reg.get("shout-text")["version"] == "2.0.0"
    loop.stop()


def test_failure_taxonomy_is_closed_set():
    for kind in ("budget_exhausted", "timeout", "lint_fail", "scan_fail",
                 "probe_fail", "schema_fail", "test_fail",
                 "manifest_invalid", "generator_error", "cooldown",
                 "duplicate_version", "not_darja1", "disk_exceeded",
                 "restart_abort", "internal"):
        assert kind in FAILURE_KINDS
