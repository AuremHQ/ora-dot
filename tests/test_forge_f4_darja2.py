"""F4: Darja 2 write/transform skills (Self-Ability v3, Phase F4 only).

Acceptance v3 #10 pinned here: Darja 2 skill ka card code diff dikhaye,
diff ke bina approve NA ho (P2). Plus P9 (Darja 2/3 = Teji GO hamesha),
P18 venv/disk quota (per-skill 200MB, global 5GB, delete = cleanup,
quota full = fail report), aur example image-resize skill card se
approve hokar chale.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.forge import darja2, quota
from ora_dot.forge import registry as reg_mod


def manifest(**over):
    m = {
        "name": "resize-image",
        "version": "1.0.0",
        "description": "Resize an image file to a new width and height.",
        "trigger": {"keywords": ["resize image", "image resize"],
                    "examples": ["resize this image to 100x100"]},
        "input_schema": {"type": "object",
                         "properties": {"path": {"type": "string"},
                                        "width": {"type": "integer"},
                                        "height": {"type": "integer"}},
                         "required": ["path", "width", "height"]},
        "output_schema": {"type": "object",
                          "properties": {"path": {"type": "string"}},
                          "required": ["path"]},
        "risk_class": "medium",
        "permissions": {"file_roots": ["workspace"], "domains": [],
                        "shell": False},
        "dependencies": [{"name": "pillow", "version": "10.2.0"}],
    }
    m.update(over)
    return m


CODE = "def run(payload, ctx):\n    return {'path': payload['path']}\n"
PASS = {"status": "pass", "output": "3 passed"}


def card(**over):
    kw = dict(manifest_data=manifest(), code=CODE, previous_code="",
              scan=PASS, test=PASS, lint=PASS)
    kw.update(over)
    return darja2.build_approval_card(**kw)


# --- P9: Darja 2/3 = Teji GO hamesha ----------------------------------

def test_darja_mapping_and_go_rule():
    assert darja2.darja_of("low") == 1
    assert darja2.darja_of("medium") == 2
    assert darja2.darja_of("high") == 3
    assert darja2.requires_teji_go("low") is False
    assert darja2.requires_teji_go("medium") is True
    assert darja2.requires_teji_go("high") is True


# --- P2 / acceptance #10: diff bina approve nahi -----------------------

def test_card_carries_description_diff_scan_test_lint():
    c = card()
    assert c["description"]
    assert "+def run(" in c["diff"]  # asal code diff, sirf description nahi
    assert c["scan_report"]["status"] == "pass"
    assert c["test_output"]["output"] == "3 passed"
    assert c["lint_output"]["status"] == "pass"
    assert c["darja"] == 2 and c["requires_teji_go"] is True
    assert c["can_approve"] is True


def test_no_diff_no_approve():
    c = card(code="", previous_code="")
    assert c["diff"] == ""
    assert c["can_approve"] is False
    with pytest.raises(darja2.ApprovalError, match="diff"):
        darja2.approve(c, approver="teji")


def test_unchanged_code_no_diff_no_approve():
    c = card(code=CODE, previous_code=CODE)
    assert c["can_approve"] is False
    with pytest.raises(darja2.ApprovalError):
        darja2.approve(c, approver="teji")


@pytest.mark.parametrize("field", ["scan", "test", "lint"])
def test_failed_or_missing_check_blocks_approve(field):
    for bad in ({"status": "fail", "output": "boom"}, None, {}):
        c = card(**{field: bad})
        assert c["can_approve"] is False, (field, bad)
        with pytest.raises(darja2.ApprovalError):
            darja2.approve(c, approver="teji")


def test_only_teji_go_approves_darja2():
    with pytest.raises(darja2.ApprovalError, match="Teji"):
        darja2.approve(card(), approver="dot")
    ok = darja2.approve(card(), approver="teji")
    assert ok["approved"] is True and ok["approved_by"] == "teji"


def test_register_only_after_approve(tmp_path):
    registry = reg_mod.SkillRegistry(tmp_path / "forge.sqlite3")
    with pytest.raises(darja2.ApprovalError):
        darja2.register_approved(registry, card())  # approve hi nahi hua
    assert registry.list() == []
    approved = darja2.approve(card(), approver="teji")
    entry = darja2.register_approved(registry, approved)
    assert entry["name"] == "resize-image"
    assert entry["risk_class"] == "medium"


def test_scan_and_lint_catch_bad_code():
    assert darja2.scan_code(CODE)["status"] == "pass"
    bad = "import subprocess\ndef run(p, c):\n    subprocess.run(['x'])\n"
    assert darja2.scan_code(bad)["status"] == "fail"
    assert darja2.scan_code("def run(p, c):\n    return eval('1')\n"
                            )["status"] == "fail"
    assert darja2.lint_code(CODE)["status"] == "pass"
    assert darja2.lint_code("def run(:\n")["status"] == "fail"
    assert darja2.lint_code("x = 1\n")["status"] == "fail"  # no run()


# --- P18: venv / disk quota --------------------------------------------

def test_quota_limits_are_the_spec_numbers():
    assert quota.PER_SKILL_LIMIT_BYTES == 200 * 1024 * 1024
    assert quota.GLOBAL_LIMIT_BYTES == 5 * 1024 * 1024 * 1024


def test_quota_full_is_fail_report_not_partial(tmp_path):
    root = tmp_path / "skills-forged"
    (root / "resize-image" / ".venv").mkdir(parents=True)
    (root / "resize-image" / ".venv" / "blob.bin").write_bytes(b"x" * 900)
    report = quota.check_quota(root, "resize-image", add_bytes=200,
                               per_skill_limit=1000, global_limit=100000)
    assert report["ok"] is False
    assert report["reason"] == "per_skill_quota_full"
    assert report["skill_bytes"] == 900
    # global quota
    report = quota.check_quota(root, "other-skill", add_bytes=200,
                               per_skill_limit=100000, global_limit=1000)
    assert report["ok"] is False
    assert report["reason"] == "global_quota_full"
    # andar hai to ok
    assert quota.check_quota(root, "resize-image", add_bytes=50,
                             per_skill_limit=1000,
                             global_limit=100000)["ok"] is True


def test_delete_is_cleanup(tmp_path):
    root = tmp_path / "skills-forged"
    skill_dir = root / "resize-image" / ".venv" / "lib"
    skill_dir.mkdir(parents=True)
    (skill_dir / "blob.bin").write_bytes(b"x" * 500)
    (root / "resize-image" / "skill.py").write_text(CODE)
    freed = quota.cleanup_skill(root, "resize-image")
    assert freed >= 500
    assert not (root / "resize-image").exists()
    assert quota.skill_bytes(root, "resize-image") == 0
    # dobara cleanup = 0, crash nahi
    assert quota.cleanup_skill(root, "resize-image") == 0
    with pytest.raises(quota.QuotaError):
        quota.cleanup_skill(root, "../escape")


# --- example image-resize skill, card se --------------------------------

def _example_dir():
    return (Path(darja2.__file__).resolve().parent
            / "examples" / "image-resize")


def test_example_image_resize_card_then_runs(tmp_path):
    edir = _example_dir()
    m = json.loads((edir / "skill.json").read_text())
    code = (edir / "skill.py").read_text()
    assert m["name"] == "resize-image" and m["risk_class"] == "medium"
    c = darja2.build_approval_card(
        manifest_data=m, code=code, previous_code="",
        scan=darja2.scan_code(code), test=PASS, lint=darja2.lint_code(code))
    assert c["can_approve"] is True, c
    assert "+def run(" in c["diff"]

    # asal transform: 4x4 PPM -> 2x2 PPM (stdlib path, Pillow ho to wahi)
    src = tmp_path / "in.ppm"
    pixels = bytes([255, 0, 0] * 16)
    src.write_bytes(b"P6\n4 4\n255\n" + pixels)
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "forge_example_resize_skill", edir / "skill.py")
    resize_skill = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(resize_skill)
    out = resize_skill.run(
        {"path": str(src), "width": 2, "height": 2,
         "out_path": str(tmp_path / "out.ppm")}, ctx=None)
    data = Path(out["path"]).read_bytes()
    assert data.startswith(b"P6\n2 2\n255\n")
    assert len(data) == len(b"P6\n2 2\n255\n") + 2 * 2 * 3
