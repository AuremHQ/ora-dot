"""Streaming = final (Teji video 2026-12-17 18:44, 1:06-1:09).

Stream me readable Scanner jawab dikha, final par poora reply raw
directory dump se replace ho gaya. Final kabhi streamed readable
jawab ko dump se nahi badlega.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.reply_quality import finalize_streamed_reply  # noqa: E402

STREAMED = (
    "## SCANNER v2\n\n- Har finding evidence ke saath milegi.\n"
    "- Raw tool output chat me dump nahi hoga, sirf summary.\n"
    "- Jo scan nahi hua wo NOT SCANNED me likha jayega.\n"
) * 3

DUMP = "C:\\Users\\tejis (2567 items): " + " ".join(
    f"file{i}.py" for i in range(300))


def test_final_dump_never_replaces_streamed_readable():
    out = finalize_streamed_reply(STREAMED, DUMP)
    assert out.strip() == STREAMED.strip()
    assert "file299.py" not in out


def test_streamed_with_dump_tail_keeps_readable_head():
    out = finalize_streamed_reply(STREAMED + "\n\n" + DUMP, DUMP)
    assert "SCANNER v2" in out
    assert "file299.py" not in out


def test_normal_final_unchanged_exact():
    final = "Ho gaya. **3 files** check hue, koi bug nahi mila."
    assert finalize_streamed_reply("Ho gaya. **3 files**", final) == final


def test_empty_final_keeps_streamed():
    assert finalize_streamed_reply(STREAMED, "") == STREAMED
