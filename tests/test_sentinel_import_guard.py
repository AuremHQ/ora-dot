import json

import pytest
from ora_dot.sentinel_producer import ProducerError, parse_proposal

FP = "997e38ffb0bbfe86"

def _proposal(content):
    return json.dumps({
        "diagnosis": "x",
        "test_path": f"tests/test_regression_{FP}.py",
        "edits": [{"path": f"tests/test_regression_{FP}.py",
                   "content": content}],
    })

def test_fake_import_refused(tmp_path):
    (tmp_path / "tests").mkdir()
    with pytest.raises(ProducerError, match="langchain"):
        parse_proposal(_proposal(
            "from langchain.agents import AgentExecutor\n"
            "def test_x():\n    assert False\n"),
            tmp_path, fingerprint=FP)

def test_real_imports_allowed(tmp_path):
    (tmp_path / "tests").mkdir()
    out = parse_proposal(_proposal(
        "import json\nimport pytest\n"
        "from ora_dot.sentinel import classify\n"
        "def test_x():\n    assert classify\n"),
        tmp_path, fingerprint=FP)
    assert out["test_path"].endswith(f"{FP}.py")

def _repo(tmp_path):
    (tmp_path / "tests").mkdir()
    pkg = tmp_path / "backend" / "ora_dot"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text('__version__ = "0.1.0"\n')
    (pkg / "sentinel.py").write_text(
        "def classify(event):\n    return 'job'\n")
    return tmp_path

@pytest.mark.parametrize("content", [
    ("import ora_dot.no_such_module_xyz\n"
     "def test_x():\n    assert False\n"),
    ("from ora_dot.no_such_module_xyz import thing\n"
     "def test_x():\n    assert False\n"),
    ("from ora_dot.sentinel import no_such_name_xyz\n"
     "def test_x():\n    assert False\n"),
    ("from ora_dot import no_such_name_xyz\n"
     "def test_x():\n    assert False\n"),
])
def test_fake_ora_dot_import_refused(tmp_path, content):
    with pytest.raises(ProducerError, match="no_such"):
        parse_proposal(_proposal(content), _repo(tmp_path),
                       fingerprint=FP)

def test_fake_relative_ora_dot_import_refused(tmp_path):
    repo = _repo(tmp_path)
    proposal = json.dumps({
        "diagnosis": "x",
        "test_path": f"tests/test_regression_{FP}.py",
        "edits": [
            {"path": f"tests/test_regression_{FP}.py",
             "content": "def test_x():\n    assert False\n"},
            {"path": "backend/ora_dot/sentinel.py",
             "old": "def classify(event):",
             "new": "from .no_such_module_xyz import thing\n"
                    "def classify(event):"},
        ],
    })
    with pytest.raises(ProducerError, match="no_such"):
        parse_proposal(proposal, repo, fingerprint=FP)

def test_real_ora_dot_names_allowed(tmp_path):
    out = parse_proposal(_proposal(
        "import ora_dot.sentinel\n"
        "from ora_dot import sentinel\n"
        "from ora_dot.sentinel import classify\n"
        "def test_x():\n    assert classify\n"),
        _repo(tmp_path), fingerprint=FP)
    assert out["test_path"].endswith(f"{FP}.py")

def test_name_added_by_same_proposal_allowed(tmp_path):
    repo = _repo(tmp_path)
    proposal = json.dumps({
        "diagnosis": "x",
        "test_path": f"tests/test_regression_{FP}.py",
        "edits": [
            {"path": f"tests/test_regression_{FP}.py",
             "content":
                 "from ora_dot.sentinel import brand_new_helper_xyz\n"
                 "def test_x():\n"
                 "    assert brand_new_helper_xyz() == 1\n"},
            {"path": "backend/ora_dot/sentinel.py",
             "old": "def classify(event):",
             "new": "def brand_new_helper_xyz():\n    return 1\n\n"
                    "def classify(event):"},
        ],
    })
    out = parse_proposal(proposal, repo, fingerprint=FP)
    assert out["test_path"].endswith(f"{FP}.py")

def test_sandbox_run_resolves_ora_dot_via_backend(tmp_path):
    import sys

    from ora_dot.sentinel_fix import SentinelFixer
    sandbox = tmp_path / "sandbox"
    pkg = sandbox / "backend" / "ora_dot"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "probe_xyz.py").write_text("VALUE = 42\n")
    fixer = SentinelFixer(tmp_path / "data", tmp_path)
    result = fixer._run_test(sandbox, [
        sys.executable, "-c",
        "import ora_dot.probe_xyz; print(ora_dot.probe_xyz.VALUE)"])
    assert result["exit_code"] == 0, result
    assert "42" in result["output"]
