# Usage: python windows/make-icon.py windows/muse-gadget.ico   (needs Pillow)
# Renders windows/muse-gadget.ico from the Android adaptive icon vectors
# (ic_launcher_background.xml + ic_launcher_foreground.xml).
import sys
from PIL import Image, ImageDraw
S = 1024
k = S / 108
def render(size):
    a = (0x4F, 0x46, 0xE5); b = (0xA8, 0x55, 0xF7)
    g = Image.linear_gradient('L').rotate(45, expand=True).resize((S * 2, S * 2)).crop((S // 2, S // 2, S // 2 + S, S // 2 + S))
    bg = Image.composite(Image.new('RGBA', (S, S), b + (255,)), Image.new('RGBA', (S, S), a + (255,)), g)
    halo = Image.new('RGBA', (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(halo).ellipse([14 * k, 14 * k, 94 * k, 94 * k], fill=(255, 255, 255, 20))
    bg = Image.alpha_composite(bg, halo)
    fg = Image.new('RGBA', (S, S), (0, 0, 0, 0)); d = ImageDraw.Draw(fg)
    P = [(x * k, y * k) for x, y in [(34, 72), (34, 44), (54, 62), (74, 44), (74, 72)]]
    w = int(8 * k)
    d.line(P, fill=(255, 255, 255, 255), width=w, joint='curve')
    for x, y in P:
        d.ellipse([x - w / 2, y - w / 2, x + w / 2, y + w / 2], fill=(255, 255, 255, 255))
    d.ellipse([48 * k, 30 * k, 60 * k, 42 * k], fill=(0x67, 0xE8, 0xF9, 255))
    bg = Image.alpha_composite(bg, fg)
    m = int(14 * k)  # visible area of an adaptive icon
    bg = bg.crop((m, m, S - m, S - m)).resize((S, S), Image.LANCZOS)
    mask = Image.new('L', (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, S - 1, S - 1], radius=int(S * 0.23), fill=255)
    out = Image.new('RGBA', (S, S), (0, 0, 0, 0)); out.paste(bg, (0, 0), mask)
    return out.resize((size, size), Image.LANCZOS)
sizes = [16, 20, 24, 32, 40, 48, 64, 96, 128, 256]
imgs = [render(s) for s in sizes]
imgs[-1].save(sys.argv[1], sizes=[(s, s) for s in sizes], append_images=imgs[:-1])
