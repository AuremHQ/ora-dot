"""Mandatory schema-template tests for a forged skill (P3).

These assertions ship with every forged skill and may not be removed:
the manifest validates, run() exists once, and a sample payload
round-trips through input_schema -> run -> output_schema.
"""

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _manifest():
    return json.loads((HERE / "skill.json").read_text())


def test_manifest_shape():
    m = _manifest()
    assert m["name"] and "-" in m["name"]  # verb-noun
    assert m["description"].strip()
    assert m["trigger"]["keywords"]
    assert m["risk_class"] in ("low", "medium", "high")
    for field in ("input_schema", "output_schema"):
        assert m[field]["type"] == "object"
        assert m[field]["properties"]
        for req in m[field].get("required", []):
            assert req in m[field]["properties"]


def test_single_entry():
    source = (HERE / "skill.py").read_text()
    assert source.count("def run(") == 1


def test_run_matches_output_schema():
    import skill  # the forged skill beside this test

    m = _manifest()
    sample = {name: _sample(prop)
              for name, prop in m["input_schema"]["properties"].items()}
    result = skill.run(sample, ctx=None)
    assert isinstance(result, dict)
    for req in m["output_schema"].get("required", []):
        assert req in result, f"missing output field {req}"


def _sample(prop):
    return {"string": "sample", "number": 1.0, "integer": 1,
            "boolean": True, "array": [], "object": {}}[prop["type"]]
