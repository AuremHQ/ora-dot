"""README drift guard (Fix Pack v2, Fix4).

README jhooth na bole: jo skill count README me likha hai, wahi
backend/ora_dot/skills/*.json ki asal ginti honi chahiye.
Match na ho to ye test FAIL hota hai, aur CI full pytest chalata
hai (.github/workflows/ci.yml) — matlab galat number = CI FAIL.

README me count ek hi canonical jagah likho, is exact shape me:
    **24-skill starter pack**
Test wahi number uthata hai. Shape gayab ho to bhi FAIL (chup-chaap
pass nahi), taaki count hatakar guard bypass na ho.
"""

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
README = REPO_ROOT / "README.md"
SKILLS_DIR = REPO_ROOT / "backend" / "ora_dot" / "skills"

COUNT_RE = re.compile(r"\*\*(\d+)-skill starter pack\*\*")


def _readme_skill_count() -> int:
    text = README.read_text(encoding="utf-8")
    matches = COUNT_RE.findall(text)
    assert matches, (
        "No canonical skill count found in README "
        "(shape: **<number>-skill starter pack**). "
        "Removing the count bypasses the guard — write the correct number."
    )
    assert len(matches) == 1, (
        f"README skill count appears in {len(matches)} places {matches}; "
        "keep one canonical place, or drift hides."
    )
    return int(matches[0])


def _code_skill_count() -> int:
    assert SKILLS_DIR.is_dir(), f"skills dir missing: {SKILLS_DIR}"
    return len(sorted(SKILLS_DIR.glob("*.json")))


def test_readme_skill_count_matches_code():
    readme_count = _readme_skill_count()
    code_count = _code_skill_count()
    assert readme_count == code_count, (
        f"README is wrong: README says {readme_count} skills, "
        f"code has backend/ora_dot/skills/*.json = {code_count}. "
        "Make the README number true (or write why a skill was added/removed)."
    )
