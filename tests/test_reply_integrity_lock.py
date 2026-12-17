"""Reply Integrity Lock v1 (Teji 2026-12-17 18:55)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.house_rules import HOUSE_RULES  # noqa: E402
from ora_dot.reply_quality import commit_reply, pre_send_check  # noqa: E402

STREAMED = ("## SCANNER v2\n\n- Har finding evidence ke saath.\n"
            "- Raw tool output dump nahi hoga.\n") * 3
DUMP = "C:\\Users\\tejis (2567 items): " + " ".join(
    f"file{i}.py" for i in range(300))


def test_stale_final_discarded_draft_committed_with_guard_line():
    stale = "Purana jawab jo is turn me likha hi nahi gaya tha, " * 4
    out, info = commit_reply(STREAMED, stale)
    assert out.startswith(STREAMED.strip())
    assert "guard: final replace ho raha tha" in out
    assert stale.strip() not in out
    assert info["violation"] == "final_replace"


def test_dump_final_discarded():
    out, info = commit_reply(STREAMED, DUMP)
    assert "file299.py" not in out
    assert info["violation"] == "final_replace"


def test_exact_stream_final_commits_unchanged():
    out, info = commit_reply(STREAMED, STREAMED)
    assert out == STREAMED
    assert info["violation"] is None


def test_stream_prefix_final_continuation_commits():
    final = STREAMED + "\nHo gaya."
    out, info = commit_reply(STREAMED, final)
    assert out == final
    assert info["violation"] is None


def test_pre_send_three_checks():
    ok = pre_send_check(True, STREAMED, STREAMED)
    assert ok == {"persona": True, "stream_eq_final": True,
                  "no_raw_artifact": True, "pass": True}
    bad = pre_send_check(False, STREAMED, DUMP)
    assert bad["pass"] is False
    assert bad["persona"] is False
    assert bad["no_raw_artifact"] is False


def test_house_rule_15_lock_and_honesty():
    for needle in ("15.", "REPLY INTEGRITY LOCK", "persona",
                   "STREAM == FINAL", "commit",
                   "prompt-layer guard pass, leak renderer/commit "
                   "layer me hai"):
        assert needle in HOUSE_RULES, needle
