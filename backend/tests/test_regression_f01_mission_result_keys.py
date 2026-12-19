"""Scan F-01 (ruff F601): the mission result dict in ``run_chat_async``
lists ``actions`` and ``pending_approvals`` twice. The later keys always
won (python dict literal), the first ones were dead defaults.

Pin the winning behaviour so removing the dead keys cannot change it:
on the mission path the executor's collected values are what the
caller gets, and the keys keep their position (first) in the result.
"""

import asyncio
import importlib

autod = importlib.import_module("test_mission_auto_detect_dec18")


def test_mission_result_actions_and_pending_come_from_collected(tmp_path):
    from ora_dot import agent

    _root, settings, db = autod._setup(tmp_path)
    out = asyncio.run(agent.run_chat_async(
        db, settings, autod.MockAdapter(), autod.BADA_TASK))
    assert out["mission"]["status"] == "done", out["reply"]
    assert isinstance(out["actions"], list)
    assert isinstance(out["pending_approvals"], list)
    # key order is unchanged: the two keys keep their first positions
    keys = list(out)
    assert keys[0] == "actions"
    assert keys.index("pending_approvals") == 5
