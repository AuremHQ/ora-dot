"""Leak-matrix automated regression: every cell must match."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.admin45.leak_matrix import MATRIX, run_matrix  # noqa: E402


def test_leak_matrix_all_cells():
    results = run_matrix()
    assert len(results) == len(MATRIX) >= 35
    failures = [r for r in results if not r["pass"]]
    assert failures == [], f"leak matrix failures: {failures}"


def test_leak_matrix_covers_chat_and_delete():
    actions = {(a, act) for a, act, _t, _e in MATRIX}
    for actor in ("member", "admin", "owner", "suspended_admin"):
        assert any(a == actor for a, _ in actions)
    assert ("admin", "chat_no_reason") in actions
    assert ("admin", "chat_no_ack") in actions
    assert ("member", "delete") in actions
