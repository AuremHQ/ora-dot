"""Teji screenshot 2026-12-18 11:19: chat me guard note DO baar
duplicate dikha — "guard: final replace ho raha tha — draft restore
kiya, bug report me likha." x2.

Root cause: commit_reply guard line bina check append karta tha.
Draft me pehle se guard line ho (pehle commit se) to dusri jud
jati thi. Fix: append idempotent — purani (Hinglish ya English)
guard lines hata kar English line sirf ek baar.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.reply_quality import commit_reply

DRAFT = ("Here is the readable answer that was streamed to the "
         "screen, long enough to be a real draft worth keeping "
         "exactly as the user already saw it.")
OLD_GUARD = ("guard: final replace ho raha tha — draft restore "
             "kiya, bug report me likha.")
FINAL_REPLACE = "A completely different final text that replaces it."


def test_guard_line_english_and_once():
    committed, info = commit_reply(DRAFT, FINAL_REPLACE)
    assert info["violation"] == "final_replace"
    assert committed.count("guard:") == 1
    assert "ho raha tha" not in committed
    assert "draft restored" in committed


def test_guard_line_not_duplicated_when_draft_already_has_it():
    draft_with_guard = DRAFT + "\n\n" + OLD_GUARD
    committed, info = commit_reply(draft_with_guard, FINAL_REPLACE)
    assert info["violation"] == "final_replace"
    assert committed.count("guard:") == 1
    assert OLD_GUARD not in committed


def test_guard_line_not_duplicated_on_double_commit():
    once, _ = commit_reply(DRAFT, FINAL_REPLACE)
    twice, _ = commit_reply(once, FINAL_REPLACE)
    assert twice.count("guard:") == 1
