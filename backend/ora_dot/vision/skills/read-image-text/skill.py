"""read-image-text entry: def run(payload, ctx)."""
from ora_dot.vision.ocr import read_text


def run(payload, ctx=None):
    return read_text(payload["path"])
