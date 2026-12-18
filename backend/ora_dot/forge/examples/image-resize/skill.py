"""resize-image — Darja 2 example forged skill (F4).

Write/transform skill: ek image file padhkar naye size ki file
likhti hai, isiliye medium risk aur code-diff card (P2) + Teji GO
(P9) ke bina register nahi hoti.

Pillow (whitelist dependency, pinned) ho to PNG/JPG sab chalta
hai; na ho to stdlib PPM (P6) path — koi chhupa download nahi.
"""

from pathlib import Path


def _resize_ppm(data: bytes, width: int, height: int) -> bytes:
    parts = data.split(None, 4)
    if len(parts) < 5 or parts[0] != b"P6":
        raise ValueError("not a P6 PPM image (Pillow is needed for this format)")
    src_w, src_h, maxval = int(parts[1]), int(parts[2]), int(parts[3])
    pixels = parts[4]
    if maxval != 255 or len(pixels) < src_w * src_h * 3:
        raise ValueError("unsupported PPM (maxval 255 and full pixel data required)")
    out = bytearray()
    for y in range(height):
        src_y = min(src_h - 1, y * src_h // height)
        for x in range(width):
            src_x = min(src_w - 1, x * src_w // width)
            i = (src_y * src_w + src_x) * 3
            out += pixels[i:i + 3]
    return b"P6\n%d %d\n255\n" % (width, height) + bytes(out)


def run(payload, ctx):
    src = Path(payload["path"])
    width, height = int(payload["width"]), int(payload["height"])
    if width <= 0 or height <= 0:
        raise ValueError("width/height must be positive")
    out_path = Path(payload.get("out_path")
                    or src.with_name(f"{src.stem}-{width}x{height}{src.suffix}"))
    try:
        from PIL import Image
    except ImportError:
        Image = None
    if Image is not None and src.suffix.lower() != ".ppm":
        with Image.open(src) as img:
            img.resize((width, height)).save(out_path)
    else:
        out_path.write_bytes(_resize_ppm(src.read_bytes(), width, height))
    return {"path": str(out_path)}
