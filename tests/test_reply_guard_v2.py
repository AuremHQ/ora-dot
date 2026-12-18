"""Reply Guard v2 (Teji paste 2026-12-17 18:30).

Caps: item 10, listing lines 15, reply 40 lines, single line
500+ chars truncate 200, raw tool header/footer banned,
thresholds 10 / 11-50 / >50, override paginate 20.
"""
from ora_dot.house_rules import HOUSE_RULES
from ora_dot.reply_quality import apply_reply_quality


def test_house_rule_14_reply_guard_v2():
    for needle in ("14.", "REPLY GUARD", "10 items", "15",
                   "40 lines", "500", "paginate", "20"):
        assert needle in HOUSE_RULES


def test_single_long_line_truncated():
    reply = "Result: " + "x" * 900
    clean, info = apply_reply_quality(reply)
    assert len(clean) < 350
    assert "+700 chars" in clean or "chars)" in clean
    assert info and info.get("dump_trimmed")


def test_listing_lines_capped_15():
    reply = "Files:\n" + "\n".join(f"- file{i}.py" for i in range(40))
    clean, info = apply_reply_quality(reply)
    assert "file39.py" not in clean
    assert clean.count("\n") <= 20
    assert info and info.get("dump_trimmed")


def test_reply_cap_40_lines():
    reply = "\n".join(f"Line {i} kuch baat hai yahan." for i in range(80))
    clean, _info = apply_reply_quality(reply)
    assert len(clean.splitlines()) <= 42
    assert "detail" in clean.lower()


def test_item_block_over_10_truncated():
    reply = "Items: " + ", ".join(f"item{i}.txt" for i in range(30))
    clean, _info = apply_reply_quality(reply)
    assert "item29.txt" not in clean
    assert "aur" in clean


def test_raw_header_footer_banned():
    names = " ".join(f"f{i}.ps1" for i in range(80))
    reply = f"Ho gaya.\nC:\\Users\\tejis (80 items): {names}\nDone."
    clean, _info = apply_reply_quality(reply)
    assert "f79.ps1" not in clean
    assert "(80 items):" not in clean


def test_normal_short_reply_untouched():
    reply = "Ho gaya ✅\n- ek\n- do\nBas."
    clean, _info = apply_reply_quality(reply)
    assert clean == reply
