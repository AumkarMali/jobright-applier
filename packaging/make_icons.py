"""Draw the app icon (a green rounded square with a white check mark).

    python packaging/make_icons.py <output-folder>

Writes icon.png, icon.ico (Windows) and icon.icns (macOS). Needs Pillow.
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw


def draw(size: int = 1024) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    pad = size // 16
    d.rounded_rectangle((pad, pad, size - pad, size - pad), radius=size // 5,
                        fill=(47, 111, 94, 255))
    # a document sheet
    sx0, sy0, sx1, sy1 = size * 0.27, size * 0.20, size * 0.73, size * 0.80
    d.rounded_rectangle((sx0, sy0, sx1, sy1), radius=size // 24, fill=(255, 255, 255, 255))
    # text lines on the sheet
    for i, w in enumerate((0.34, 0.34, 0.22)):
        y = size * (0.30 + i * 0.07)
        d.rounded_rectangle((size * 0.32, y, size * (0.32 + w), y + size * 0.028),
                            radius=size // 80, fill=(47, 111, 94, 150))
    # check mark
    pts = [(size * 0.38, size * 0.62), (size * 0.47, size * 0.71), (size * 0.65, size * 0.50)]
    d.line(pts, fill=(47, 111, 94, 255), width=size // 20, joint="curve")
    for x, y in (pts[0], pts[-1]):
        r = size // 40
        d.ellipse((x - r, y - r, x + r, y + r), fill=(47, 111, 94, 255))
    return img


def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    big = draw(1024)
    big.resize((512, 512), Image.LANCZOS).save(out / "icon.png")
    big.save(out / "icon.ico", sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])
    big.save(out / "icon.icns")


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "build/icons"))
