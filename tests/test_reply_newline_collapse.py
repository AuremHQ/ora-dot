"""Newline collapse (Dot asal flow FAIL link2, 2026-12-17).

Stream screen par 71 lines tha, final 3052 chars ki EK line ban
gaya — Integrity Lock ne pakda nahi. Do source:
1. commit_reply ke BAAD chalne wala apply_reply_quality ka
   repetition-cut kept parts ko " ".join karta tha — saare
   newline khatam, poora reply ek line. Lock pehle chalta hai,
   isliye use collapse dikha hi nahi.
2. Streamed draft sirf prefix ho to final.startswith(streamed)
   stream==final PASS kar deta tha, chahe final 1-line collapse
   hi kyo na ho.
Rule: final 1-line collapse ho aur draft multi-line ho to
draft restore; repetition-cut line structure kabhi na tode.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot.reply_quality import apply_reply_quality, commit_reply, pre_send_check


def _stream_71():
    lines = ["Ye raha Scanner prompt, copy karke paste kar do:"]
    for i in range(1, 36):
        lines.append(
            f"Rule {i}: har file dhyaan se padho, evidence do.")
        lines.append(
            f"Category {i} me guess banned hai, sirf sach likho.")
    assert len(lines) == 71
    return "\n".join(lines)


def test_final_one_line_collapse_restores_draft():
    stream = _stream_71()
    final = " ".join(stream.split())  # asal flow: 1 line
    assert len(final.splitlines()) == 1 and len(final) > 3000
    committed, info = commit_reply(stream, final)
    assert len(committed.splitlines()) > 10
    assert info["violation"] in ("newline_collapse",
                                 "final_replace")


def test_prefix_stream_does_not_pass_collapsed_final():
    stream = _stream_71()
    final = " ".join(stream.split())
    # Draft sirf pehli line (partial) — startswith PASS nahi hona
    # chahiye jab final 1-line collapse hai.
    checks = pre_send_check(True, stream.splitlines()[0], final)
    assert checks["stream_eq_final"] is False
    assert checks["pass"] is False


def test_repetition_cut_never_collapses_newlines():
    reply = "\n".join(
        ["Sun raha hoon, bolo."] * 5
        + [f"Line {i} alag baat hai yahan par." for i in range(20)])
    clean, info = apply_reply_quality(reply)
    assert info and info["count"] == 5
    assert clean.count("Sun raha hoon") == 1
    # Loop kata, par baaki lines apni-apni line par rahi.
    assert len(clean.splitlines()) >= 20
    assert "Line 19 alag baat hai yahan par." in clean.splitlines()


def test_normal_multiline_final_untouched():
    stream = _stream_71()
    committed, info = commit_reply(stream, stream)
    assert committed == stream or \
        len(committed.splitlines()) > 10
    assert info["violation"] != "newline_collapse"
