"""Forged skill entry — exactly one function: run(payload, ctx).

payload matches input_schema in skill.json; the return value must
match output_schema. ctx carries only what permissions allow
(file roots, domains, shell) — nothing else is reachable.
"""


def run(payload, ctx):
    raise NotImplementedError("forge fills this in")
