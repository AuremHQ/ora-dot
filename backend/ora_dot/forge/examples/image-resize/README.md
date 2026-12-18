# resize-image (Darja 2 example, F4)

Example of a write/transform forged skill: it resizes an image file to a new
width/height and writes a new file. It is medium risk,
so before registering it needs a code-diff approval card (P2)
and Teji's GO (P9) — description-only approval will not do.

With Pillow (pinned whitelist dependency) PNG/JPG work; otherwise
the stdlib PPM path. Venv/disk limit P18: per-skill 200 MB, global 5 GB.
