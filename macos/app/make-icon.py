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


def draw_menubar(size: int, running: bool) -> Image.Image:
    """The menu bar icon: black on clear, drawn by macOS as a template image (white in a
    dark menu bar, black in a light one). A ring with a dot while the daemon runs, an
    empty ring while it is stopped."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    m, w = size * 0.14, max(1, round(size * 0.1))
    d.ellipse([m, m, size - m, size - m], outline=(0, 0, 0, 255), width=w)
    if running:
        c, dot = size / 2, size * 0.17
        d.ellipse([c - dot, c - dot, c + dot, c + dot], fill=(0, 0, 0, 255))
    return img


def menubar_icons(folder: Path = HERE) -> None:
    for running, name in ((True, "menubar-running.png"), (False, "menubar-stopped.png")):
        draw_menubar(36, running).save(folder / name)      # 18 pt at 2x


menubar_icons()
for base in (16, 32, 128, 256, 512):
    draw(base).save(iconset / f"icon_{base}x{base}.png")
    draw(base * 2).save(iconset / f"icon_{base}x{base}@2x.png")
if sys.platform == "darwin":
    subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(HERE / "MuseGadget.icns")], check=True)
