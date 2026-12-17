"""Repo-root pytest config.

backend/ora_dot/forge/template/ is the template copied into every
forged skill; its test_skill.py runs inside the forged skill (where
skill.py is real), not in this repo, where skill.py is the
NotImplementedError stub. Collecting it here can only fail, and its
``import skill`` also poisons sys.modules for the example-skill test.
"""

collect_ignore = ["backend/ora_dot/forge/template"]
