"""P0: the scheduler is ON by default for desktop launches, but it
must never run during the test suite — a background loop sweeping
tasks while tests use throwaway databases is noise at best. Forced
off here, before any test module imports ora_dot (conftest loads
first, and config.py reads this variable at import time)."""

import os

import pytest

os.environ["ORA_DOT_SCHEDULER"] = "0"
os.environ["ORA_DOT_WARM_MODEL"] = "0"   # tests never call a real Ollama


@pytest.fixture(autouse=True)
def _sim_hermetic_log(tmp_path, monkeypatch):
    """SIM writes go to a per-test temp log, never the repo's SIM.md.

    The wired retry/pull paths write real entries on real attempts
    (a refusal retry, a failed pull), so without this the suite
    would pollute the shipped log — and one test's reverted entry
    would block another test's retry of the same approach. An
    explicit sim_path argument still wins over this default.
    """
    monkeypatch.setenv("ORA_DOT_SIM_PATH", str(tmp_path / "SIM.md"))

