"""CI broke on 2026-12-16 when `tokenizers` 1.0.0 was released: the
unpinned `tokenizers>=0.21` pulled it in, and 1.0.0 has no
`Tokenizer.encode` / `trainers`. The chat context counter and 4 tests
failed. The requirement must keep an upper bound below 1.0 until the
code is ported and tested against 1.x."""

import re
from pathlib import Path

REQ = Path(__file__).resolve().parents[1] / "requirements.txt"


def _line(name: str) -> str:
    for raw in REQ.read_text(encoding="utf-8").splitlines():
        s = raw.strip()
        if s and not s.startswith("#") and re.match(rf"{name}\b", s):
            return s
    raise AssertionError(f"{name} not in requirements.txt")


def test_tokenizers_has_an_upper_bound_below_one():
    line = _line("tokenizers")
    m = re.search(r"<\s*(\d+)(?:\.(\d+))?", line)
    assert m, f"tokenizers is unbounded above: {line!r}"
    assert (int(m.group(1)), int(m.group(2) or 0)) <= (1, 0), line


def test_tokenizers_keeps_its_lower_bound():
    assert ">=0.21" in _line("tokenizers").replace(" ", "")
