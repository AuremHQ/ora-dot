"""T1 red-first tests for tools/ci/check_standards.py."""
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_standards as cs

SCRIPT = Path(__file__).resolve().parents[1] / "check_standards.py"
ROLES = ["design", "arch", "dev", "qa", "deploy"]

CONFIG = """
[required_files]
paths = ["AGENTS.md", "MEMORY.md"]
[agents]
roles = ["design", "arch", "dev", "qa", "deploy"]
dir = ".claude/agents"
[ci]
workflow = ".github/workflows/ci.yml"
required_jobs = ["lint", "test"]
[owasp]
secret_scan_exclude = ["tests/"]
[accessibility]
html_globs = ["**/*.html"]
"""


def _repo(tmp_path, config=CONFIG):
    (tmp_path / "standards.config").write_text(config)
    (tmp_path / "AGENTS.md").write_text("a")
    (tmp_path / "MEMORY.md").write_text("m")
    ad = tmp_path / ".claude/agents"
    ad.mkdir(parents=True)
    for r in ROLES:
        (ad / f"{r}.md").write_text(f"---\nname: {r}\ndescription: d\n---\nbody\n")
    wf = tmp_path / ".github/workflows"
    wf.mkdir(parents=True)
    (wf / "ci.yml").write_text("jobs:\n  lint:\n    steps: []\n  test:\n    steps: []\n")
    return tmp_path


def test_clean_repo_has_no_violations(tmp_path):
    assert cs.run(_repo(tmp_path)) == []


def test_missing_required_file(tmp_path):
    r = _repo(tmp_path)
    (r / "MEMORY.md").unlink()
    assert any("MEMORY.md" in v for v in cs.run(r))


def test_missing_agent_role(tmp_path):
    r = _repo(tmp_path)
    (r / ".claude/agents/qa.md").unlink()
    assert any("qa" in v for v in cs.run(r))


def test_agent_without_frontmatter_name(tmp_path):
    r = _repo(tmp_path)
    (r / ".claude/agents/dev.md").write_text("no frontmatter")
    assert any("dev" in v for v in cs.run(r))


def test_soft_ci_step_rejected(tmp_path):
    r = _repo(tmp_path)
    (r / ".github/workflows/ci.yml").write_text(
        "jobs:\n  lint:\n    steps:\n      - run: x\n        continue-on-error: true\n  test:\n    steps: []\n")
    assert any("continue-on-error" in v for v in cs.run(r))


def test_missing_ci_job(tmp_path):
    r = _repo(tmp_path)
    (r / ".github/workflows/ci.yml").write_text("jobs:\n  lint:\n    steps: []\n")
    assert any("test" in v for v in cs.run(r))


def test_missing_workflow_file(tmp_path):
    r = _repo(tmp_path)
    (r / ".github/workflows/ci.yml").unlink()
    assert any("ci.yml" in v for v in cs.run(r))


def test_secret_in_source_flagged_but_tests_excluded(tmp_path):
    r = _repo(tmp_path)
    (r / "app.py").write_text('KEY = "AKIA' + "ABCDEFGHIJKLMNOP" + '"\n')
    assert any("app.py" in v for v in cs.run(r))
    (r / "app.py").unlink()
    (r / "tests").mkdir()
    (r / "tests/t.py").write_text('KEY = "AKIA' + "ABCDEFGHIJKLMNOP" + '"\n')
    assert cs.run(r) == []


def test_private_key_block_flagged(tmp_path):
    r = _repo(tmp_path)
    (r / "k.txt").write_text("-----BEGIN " + "RSA PRIVATE KEY-----\nx\n")
    assert any("k.txt" in v for v in cs.run(r))


def test_html_page_without_lang_and_img_without_alt(tmp_path):
    r = _repo(tmp_path)
    (r / "p.html").write_text("<html><body><img src=x.png></body></html>")
    v = cs.run(r)
    assert any("lang" in x for x in v) and any("alt" in x for x in v)


def test_html_fragment_and_good_page_ok(tmp_path):
    r = _repo(tmp_path)
    (r / "frag.html").write_text("<div><img src=x alt=''></div>")
    (r / "ok.html").write_text('<html lang="en"><body><img src=x alt="x"></body></html>')
    assert cs.run(r) == []


def test_override_marker_rejected(tmp_path):
    r = _repo(tmp_path)
    (r / "x.py").write_text("x = 1  # noqa-override: [coverage-approved]\n")
    assert any("override" in v.lower() for v in cs.run(r))


def test_missing_config_fails(tmp_path):
    with pytest.raises(FileNotFoundError):
        cs.run(tmp_path)


def test_cli_exit_code(tmp_path):
    r = _repo(tmp_path)
    ok = subprocess.run([sys.executable, "-I", str(SCRIPT), str(r)], capture_output=True, text=True, check=False)
    assert ok.returncode == 0
    (r / "AGENTS.md").unlink()
    bad = subprocess.run([sys.executable, "-I", str(SCRIPT), str(r)], capture_output=True, text=True, check=False)
    assert bad.returncode == 1 and "AGENTS.md" in bad.stdout


def _two_workflows(r, soft_in_second=True):
    wf = r / ".github/workflows"
    (wf / "extra.yml").write_text(
        "jobs:\n  other:\n    steps:\n      - run: x\n"
        + ("        continue-on-error: true\n" if soft_in_second else ""))


def test_max_soft_steps_allows_up_to_budget_across_workflows(tmp_path):
    cfg = CONFIG.replace('workflow = ".github/workflows/ci.yml"',
                         'workflows_glob = ".github/workflows/*.yml"\nmax_soft_steps = 1')
    r = _repo(tmp_path, cfg)
    _two_workflows(r)
    assert cs.run(r) == []


def test_soft_steps_over_budget_fail(tmp_path):
    cfg = CONFIG.replace('workflow = ".github/workflows/ci.yml"',
                         'workflows_glob = ".github/workflows/*.yml"\nmax_soft_steps = 0')
    r = _repo(tmp_path, cfg)
    _two_workflows(r)
    v = cs.run(r)
    assert any("soft" in x.lower() and "budget" in x.lower() for x in v)


def test_required_job_found_in_any_workflow(tmp_path):
    cfg = CONFIG.replace('workflow = ".github/workflows/ci.yml"',
                         'workflows_glob = ".github/workflows/*.yml"')
    r = _repo(tmp_path, cfg)
    (r / ".github/workflows/ci.yml").write_text("jobs:\n  lint:\n    steps: []\n")
    (r / ".github/workflows/more.yml").write_text("jobs:\n  test:\n    steps: []\n")
    assert cs.run(r) == []


def test_glob_matching_no_workflow_fails(tmp_path):
    cfg = CONFIG.replace('workflow = ".github/workflows/ci.yml"',
                         'workflows_glob = ".nowhere/*.yml"')
    r = _repo(tmp_path, cfg)
    assert any("workflow" in x.lower() for x in cs.run(r))


def _idx_cfg(files='["MEMORY.md"]'):
    return CONFIG + f'\n[index_links]\nfiles = {files}\n'


def test_index_links_existing_paths_pass(tmp_path):
    r = _repo(tmp_path, _idx_cfg())
    (r / "docs").mkdir()
    (r / "docs/a.md").write_text("x")
    (r / "MEMORY.md").write_text("see `docs/a.md` and `docs/` and `AGENTS.md`")
    assert cs.run(r) == []


def test_index_links_dead_path_fails(tmp_path):
    r = _repo(tmp_path, _idx_cfg())
    (r / "MEMORY.md").write_text("see `docs/gone.md`")
    assert any("docs/gone.md" in v for v in cs.run(r))


def test_index_links_ignore_wildcards_commands_and_urls(tmp_path):
    r = _repo(tmp_path, _idx_cfg())
    (r / "MEMORY.md").write_text(
        "`deploy/backup-*.sh` `ruff check .` `https://x.y/z.md` `<slug>.md` `KEY=val` `a/b c.md`")
    assert cs.run(r) == []


def test_index_links_blocks_traversal_outside_root(tmp_path):
    r = _repo(tmp_path, _idx_cfg())
    (r / "MEMORY.md").write_text("see `../outside/secret.md`")
    assert any("outside" in v for v in cs.run(r))


def test_index_links_missing_index_file_fails(tmp_path):
    r = _repo(tmp_path, _idx_cfg('["NOPE.md"]'))
    assert any("NOPE.md" in v for v in cs.run(r))


def test_override_marker_excluded_path_allowed(tmp_path):
    cfg = CONFIG + '\n[overrides]\nexclude = ["gates/"]\n'
    r = _repo(tmp_path, cfg)
    (r / "gates").mkdir()
    (r / "gates/g.py").write_text("# implements [bloat-approved] label\n")
    assert cs.run(r) == []
    (r / "other.py").write_text("# [bloat-approved]\n")
    assert any("other.py" in v for v in cs.run(r))


def test_index_links_ignore_absolute_url_routes(tmp_path):
    r = _repo(tmp_path, _idx_cfg())
    (r / "MEMORY.md").write_text("hit `/api/health` and `/etc/passwd.md`")
    assert cs.run(r) == []


def test_a11y_ignores_img_mentioned_inside_html_comments(tmp_path):
    r = _repo(tmp_path)
    (r / "c.html").write_text('<html lang="en"><!-- an <img> goes in body --><body></body></html>')
    assert cs.run(r) == []
