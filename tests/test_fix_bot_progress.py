"""Fix Bot live progress (Teji 2026-12-18 18:15): popup ko asal
backend state se stage + % mile, fake % kabhi nahi.

Stage map (asal status se): caught=1/3 (0% done),
fixing/retrying/needs_approval=2/3 (33% + retry pieces ka asal
done/total hissa), fixed/could_not_fix=3/3 (100%).
updated_ts har update par badle taaki elapsed/freshness sach ho.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import fix_bot


@pytest.fixture(autouse=True)
def _clean():
    fix_bot.clear_for_tests()
    yield
    fix_bot.clear_for_tests()


def test_caught_is_stage_1_of_3_zero_percent():
    ev = fix_bot.record(tool="browser", title="x", status="caught")
    assert ev["stage_index"] == 1
    assert ev["stage_total"] == 3
    assert ev["progress_percent"] == 0


def test_fixing_is_stage_2_of_3():
    ev = fix_bot.record(tool="browser", title="x", status="caught")
    ev = fix_bot.update(ev["id"], status="fixing", step="fixing")
    assert ev["stage_index"] == 2
    assert ev["progress_percent"] == 33


def test_retry_pieces_real_fraction():
    ev = fix_bot.record(tool="shell", title="x", status="retrying",
                        progress_done=2, progress_total=4)
    # stage 2 ka aadha hissa asal me ho gaya: (1 + 2/4) / 3 = 50%
    assert ev["progress_percent"] == 50
    assert ev["progress_done"] == 2
    assert ev["progress_total"] == 4


def test_terminal_is_stage_3_100_percent():
    ev = fix_bot.record(tool="browser", title="x", status="fixed")
    assert ev["stage_index"] == 3
    assert ev["progress_percent"] == 100


def test_updated_ts_moves_on_update_ts_kept():
    ev = fix_bot.record(tool="browser", title="x", status="caught",
                        ts=1000.0)
    assert ev["updated_ts"] >= ev["ts"]
    ev2 = fix_bot.update(ev["id"], status="fixing")
    assert ev2["ts"] == 1000.0
    assert ev2["updated_ts"] > 1000.0


def test_junk_progress_fields_clamped_not_invented():
    ev = fix_bot.record(tool="shell", title="x", status="retrying",
                        progress_done=99, progress_total=4)
    assert ev["progress_done"] == 4
    assert ev["progress_percent"] == 67
    ev = fix_bot.record(tool="shell", title="x", status="retrying",
                        progress_done="junk", progress_total=-1)
    assert ev["progress_total"] == 0
    assert ev["progress_percent"] == 33
