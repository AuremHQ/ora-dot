"""describe-image entry: def run(payload, ctx)."""
from ora_dot.vision.vlm import describe


def run(payload, ctx=None):
    return describe(payload["path"], question=payload.get("question"))
