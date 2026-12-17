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
