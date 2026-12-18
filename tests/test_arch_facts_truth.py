"""ARCH_FACTS truth pack F1: Dot apni architecture live sources se bole.

Generator hi sach hai — haath se likhi ginti/naam banned. Snapshot
committed hai; drift test fresh generation se milata hai, taaki
registry badle aur snapshot purana rahe to test laal ho.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import arch_facts


def _fake_data():
    return {
        "bots": [
            {"id": "main", "name": "Dot", "job": "everyday",
             "model": "", "skills": []},
            {"id": "coder", "name": "Coder", "job": "code",
             "model": "m1", "skills": ["code-write"]},
        ],
        "default_model": "qwen3:8b",
        "main_bot_id": "main",
        "skills": {"code-write": ["write_file", "shell"],
                   "general-assistant": ["read_file"]},
        "tools": ["read_file", "write_file", "shell"],
        "mutating_tools": ["write_file", "shell"],
        "read_tools": ["read_file"],
        "connectors": [
            {"name": "gmail", "status": "connected"},
            {"name": "facebook", "status": "planned"},
        ],
        "forge": {"opt_out": False, "active_jobs": 1},
    }


def test_agents_kaun_key_strings():
    blob = arch_facts.build_arch_facts(_fake_data())
    assert "Agents (bots) kul 2" in blob
    assert "Dot" in blob and "Coder" in blob
    assert "default" in blob
    # Selection: manual / @mention / default — auto-routing NAHI.
    assert "@mention" in blob
    assert "auto bot-routing NAHI" in blob


def test_parallel_kitne_key_string():
    blob = arch_facts.build_arch_facts(_fake_data())
    assert "ek active run" in blob
    assert "queue" in blob


def test_tool_connected_key_strings():
    blob = arch_facts.build_arch_facts(_fake_data())
    assert "gmail=connected" in blob
    assert "facebook=planned" in blob
    assert "Tools kul 3" in blob
    assert "Skills kul 2" in blob
    assert "ek turn ek skill" in blob


def test_approvals_forge_external_rules():
    blob = arch_facts.build_arch_facts(_fake_data())
    assert "approval card" in blob
    assert "read" in blob
    assert "Forge" in blob
    assert "Muse" in blob and "Claude" in blob
    assert "Dot ke bahar" in blob


def test_blob_token_budget():
    blob = arch_facts.code_snapshot_text()
    # ~600 tokens ka budget; 4 chars/token ka hisaab.
    assert len(blob) <= 600 * 4, len(blob)


def test_snapshot_drift():
    committed = arch_facts.SNAPSHOT_PATH.read_text(encoding="utf-8")
    assert committed == arch_facts.code_snapshot_text()


def test_no_hardcoded_bot_count_in_generator():
    src = Path(arch_facts.__file__).read_text(encoding="utf-8")
    # Ginti len() se aaye, haath se nahi.
    assert "len(bots)" in src or "len(data" in src
