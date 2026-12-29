"""Draw the app icon (a ring on a dark tile) and build MuseGadget.icns with iconutil."""
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
iconset = HERE / "MuseGadget.iconset"
iconset.mkdir(exist_ok=True)


def draw(size: int) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, size - 1, size - 1], radius=size * 0.22, fill=(24, 26, 38, 255))
    m, w = size * 0.24, max(1, int(size * 0.09))
    d.ellipse([m, m, size - m, size - m], outline=(120, 200, 255, 255), width=w)
    c, dot = size / 2, size * 0.07
    d.ellipse([c - dot, c - dot, c + dot, c + dot], fill=(120, 200, 255, 255))
    return img


for base in (16, 32, 128, 256, 512):
    draw(base).save(iconset / f"icon_{base}x{base}.png")
    draw(base * 2).save(iconset / f"icon_{base}x{base}@2x.png")
if sys.platform == "darwin":
    subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(HERE / "MuseGadget.icns")], check=True)
