"""Phase 4: browser snapshot v2 (numbered elements, hard cap, stale refs)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ora_dot import snapshot as sn


def els(count, label="Item"):
    return [{"n": i, "role": "link", "label": f"{label} {i}",
             "href": f"/path/{i}"} for i in range(1, count + 1)]


# --- unit: lines --------------------------------------------------------
def test_line_has_number_role_label_and_href():
    line = sn.element_line({"n": 12, "role": "input", "label": "Search"})
    assert line == '[12] input "Search"'
    line = sn.element_line({"n": 3, "role": "link", "label": "Pulls",
                            "href": "/pulls"})
    assert line == '[3] link "Pulls" -> /pulls'


def test_line_edge_cases():
    assert sn.element_line({"n": 1}) == "[1] element"
    long = sn.element_line({"n": 1, "role": "button", "label": "x" * 500})
    assert len(long) < 130 and long.endswith('…"')
    assert "\n" not in sn.element_line({"n": 1, "label": "a\nb\tc"})
    assert "ü日本" in sn.element_line({"n": 1, "label": "ü日本"})
    assert "(password)" in sn.element_line(
        {"n": 2, "role": "input", "label": "Pw", "type": "password"})


# --- unit: the cap ------------------------------------------------------
def test_small_page_is_complete():
    r = sn.format_snapshot("https://a.test/", "T", "s1", els(5))
    assert r["shown"] == 5 and r["total"] == 5 and not r["truncated"]
    assert "snapshot s1" in r["text"]


def test_huge_page_stays_under_4000_tokens():
    r = sn.format_snapshot("https://github.com/x/y", "x/y", "s1", els(5000))
    assert r["truncated"] is True
    assert r["tokens"] <= sn.SNAPSHOT_TOKEN_CAP
    assert sn.est_tokens(r["text"]) <= sn.SNAPSHOT_TOKEN_CAP
    assert r["shown"] < r["total"] == 5000
    assert "left out" in r["text"]
    assert r["text"].count("\n[") >= 100  # still useful, not empty


def test_cap_is_hard_even_with_nasty_input():
    nasty = [{"n": i, "role": "r" * 999, "label": "L" * 9999,
              "href": "h" * 9999, "type": "t" * 999} for i in range(300)]
    r = sn.format_snapshot("u" * 5000, "t" * 5000, "s1", nasty)
    assert sn.est_tokens(r["text"]) <= sn.SNAPSHOT_TOKEN_CAP


def test_custom_small_cap_and_floor():
    r = sn.format_snapshot("https://a.test/", "T", "s1", els(500), cap_tokens=200)
    assert r["tokens"] <= 200
    r0 = sn.format_snapshot("https://a.test/", "T", "s1", els(500), cap_tokens=0)
    assert r0["tokens"] <= 50 or r0["shown"] == 0


def test_empty_page_says_so():
    r = sn.format_snapshot("https://a.test/", "", "s1", [])
    assert "no clickable" in r["text"] and r["total"] == 0
    assert "(no title)" in r["text"]


# --- unit: stale refs ---------------------------------------------------
SNAP = {"id": "s2", "url": "https://a.test/p", "refs": {1: "a|Home", 2: "button|Go"}}


def test_fresh_ref_is_allowed():
    assert sn.check_ref(SNAP, 2, "s2", "https://a.test/p", "button|Go") is None
    assert sn.check_ref(SNAP, "2", None, "https://a.test/p", "button|Go") is None


@pytest.mark.parametrize("n,sid,url,live", [
    (2, "s1", "https://a.test/p", "button|Go"),        # old snapshot id
    (2, "s2", "https://a.test/other", "button|Go"),    # page navigated
    (2, "s2", "https://a.test/p", "link|Buy now"),     # same number, new element
    (2, "s2", "https://a.test/p", None),               # element gone
])
def test_stale_ref_is_blocked(n, sid, url, live):
    assert sn.check_ref(SNAP, n, sid, url, live) == sn.STALE_MESSAGE


@pytest.mark.parametrize("n", [99, 0, -1, None, "abc", 2.5e9])
def test_bad_numbers_are_refused(n):
    assert sn.check_ref(SNAP, n, "s2", "https://a.test/p", "x") is not None


def test_no_snapshot_yet():
    assert "No snapshot" in sn.check_ref(None, 1, None, "u", "x")
