"""The indicator's picture, shared by the Windows and Linux X11 overlays (pure, no OS calls).

A one-line pill "Muse 正在操作 · <what>" at the bottom centre of the work area and a
rainbow glow flowing around the edges of the monitor; premultiplied BGRA arrays the
platform backends put on screen (platforms/windows/indicator_win, platforms/linux/xindicator).
"""

from __future__ import annotations

import os

# Noto Sans SC Bold (SIL OFL 1.1, fonts/OFL.txt), kept in the repository's fonts/
# (pinned sha256 in tools/make_release.py) and shipped in both zips.
FONT_FILE = "NotoSansSC-Bold.otf"
FONT_FACE = "Noto Sans SC"


def bundled_font() -> str | None:
    """fonts/NotoSansSC-Bold.otf next to the package, when the release shipped it (zips,
    checkout); else musegadget/fonts/, where a pip install puts it (pyproject package-dir)."""
    here = os.path.dirname(os.path.abspath(__file__))
    for path in (os.path.join(os.path.dirname(here), "fonts", FONT_FILE),
                 os.path.join(here, "fonts", FONT_FILE)):
        if os.path.isfile(path):
            return path
    return None

# look (logical pixels at 96 dpi; scaled by the monitor's DPI)
BG_RGB = (24, 24, 28)
BG_ALPHA = 0.86
DOT_RGB = (229, 83, 45)         # the Android pill's accent
# one line, "Muse 正在操作 · 点击「确定」", in a pill at the bottom centre (like Android)
PAD, DOT, GAP, MARGIN = 14, 8, 8, 64
TEXT_PX = 15
MIN_W, MAX_W = 160, 760
SEP = " · "
# the full-screen frame: a rainbow glow along every edge of the monitor, flowing around it
FRAME_SOLID, FRAME_GLOW, FRAME_ALPHA = 3, 18, 0.9
RAINBOW_PERIOD_S = 4.0          # one full turn of the colours around the screen


# --- the picture (pure, tested off Windows) ----------------------------------------------

def compose(text_cov, radius: float, dot=None, bg_rgb=BG_RGB, bg_alpha=BG_ALPHA,
            dot_rgb=DOT_RGB):
    """Premultiplied BGRA (h, w, 4 uint8) for the overlay.

    ``text_cov`` is the text's coverage, 0..1 per pixel (h, w), from GDI white-on-black;
    the plate is a rounded rectangle with anti-aliased edges, ``dot`` (cx, cy, r) a
    filled circle. Outside the plate everything is fully transparent."""
    import numpy as np
    cov = np.clip(np.asarray(text_cov, dtype=np.float32), 0.0, 1.0)
    h, w = cov.shape
    ys, xs = np.mgrid[0:h, 0:w].astype(np.float32)
    px, py = xs + 0.5, ys + 0.5
    r = float(min(radius, w / 2, h / 2))
    qx = np.abs(px - w / 2) - (w / 2 - r)
    qy = np.abs(py - h / 2) - (h / 2 - r)
    outside = np.hypot(np.maximum(qx, 0), np.maximum(qy, 0))
    dist = outside + np.minimum(np.maximum(qx, qy), 0) - r
    shape = np.clip(0.5 - dist, 0.0, 1.0)

    a = shape * bg_alpha
    color = np.stack([a * c for c in bg_rgb], axis=-1)
    if dot is not None:
        cx, cy, dr = dot
        d = np.clip(dr - np.hypot(px - cx, py - cy) + 0.5, 0.0, 1.0) * shape
        color = np.stack([dot_rgb[i] * d for i in range(3)], axis=-1) + color * (1 - d)[..., None]
        a = d + a * (1 - d)
    t = cov * shape
    color = 255.0 * t[..., None] + color * (1 - t)[..., None]
    a = t + a * (1 - t)
    out = np.empty((h, w, 4), dtype=np.uint8)
    alpha = np.clip(np.rint(a * 255), 0, 255)
    for i, channel in enumerate((2, 1, 0)):        # BGR from RGB
        out[..., i] = np.minimum(np.clip(np.rint(color[..., channel]), 0, 255), alpha)
    out[..., 3] = alpha
    return out


def label(title: str, text: str) -> str:
    """The pill's one line: "Muse 正在操作 · 点击「确定」"."""
    return SEP.join(part for part in (title, text) if part)


def layout(text_size, scale: float) -> dict:
    """Pill size and where things go, in device pixels, from the line's extent."""
    s = max(scale, 0.5)
    pad, dot, gap = (round(v * s) for v in (PAD, DOT, GAP))
    vpad = round(pad * 0.7)
    width = max(round(MIN_W * s), min(round(MAX_W * s), pad * 2 + dot + gap + text_size[0]))
    height = vpad * 2 + text_size[1]
    return {"width": width, "height": height, "pad": pad,
            "text_x": pad + dot + gap, "text_y": vpad,
            "dot": (pad + dot / 2, height / 2, dot / 2),
            "radius": height / 2}


def _edge_profile(scale: float, limit: int):
    import numpy as np
    s = max(scale, 0.5)
    solid = max(1, round(FRAME_SOLID * s))
    glow = max(solid + 1, round(FRAME_GLOW * s))
    glow = max(1, min(glow, limit))
    d = np.arange(glow, dtype=np.float32)
    profile = np.where(d < solid, 1.0, (1.0 - (d - solid) / max(1, glow - solid)) ** 2) * FRAME_ALPHA
    return profile.astype(np.float32)


def edge_strips(width: int, height: int, scale: float) -> list[dict]:
    """The four edge windows of a ``width`` x ``height`` monitor, relative to its corner.

    Each: ``x, y, w, h``, ``alpha`` (h, w) of the glow (solid at the edge, fading
    inwards, the corners covered once by the top and bottom strips), and ``u`` (h, w),
    where the pixel sits around the screen, 0..1 clockwise from the top-left."""
    import numpy as np
    profile = _edge_profile(scale, max(1, min(width, height) // 2))
    g = len(profile)
    perimeter = float(2 * (width + height))
    xs = np.arange(width, dtype=np.float32)
    side_h = max(0, height - 2 * g)
    ys = np.arange(g, g + side_h, dtype=np.float32)
    left_a = np.zeros(width, np.float32)
    left_a[:g] = profile
    right_a = left_a[::-1]
    across = np.maximum(left_a, right_a)                 # the glow of the left/right edges
    top_alpha = np.maximum(profile[:, None], across[None, :])
    bottom_alpha = top_alpha[::-1]
    strips = [
        {"x": 0, "y": 0, "w": width, "h": g, "alpha": top_alpha,
         "u": np.broadcast_to(xs[None, :] / perimeter, (g, width))},
        {"x": 0, "y": height - g, "w": width, "h": g, "alpha": bottom_alpha,
         "u": np.broadcast_to(((width + height) + (width - xs))[None, :] / perimeter, (g, width))},
    ]
    if side_h:
        side = np.broadcast_to(profile[None, :], (side_h, g))
        strips.append({"x": width - g, "y": g, "w": g, "h": side_h, "alpha": side[:, ::-1],
                       "u": np.broadcast_to(((width + ys) / perimeter)[:, None], (side_h, g))})
        strips.append({"x": 0, "y": g, "w": g, "h": side_h, "alpha": side,
                       "u": np.broadcast_to(((2 * width + height + (height - ys)) / perimeter)[:, None],
                                            (side_h, g))})
    return strips


def _hue_rgb(h):
    """Fully saturated colours for hues ``h`` (0..1 wraps): (..., 3) float RGB 0..1."""
    import numpy as np
    h6 = (np.asarray(h, dtype=np.float32) % 1.0) * 6.0
    return np.stack([np.clip(np.abs((h6 + k) % 6.0 - 3.0) - 1.0, 0.0, 1.0) for k in (0.0, 4.0, 2.0)],
                    axis=-1)


def rainbow_strip(strip: dict, phase: float, out=None):
    """``rainbow_pixels`` for one of ``edge_strips``, its hue worked out once per line."""
    import numpy as np
    alpha = strip["alpha"]
    u = strip["u"]
    line = u[0, :] if strip["w"] >= strip["h"] else u[:, 0]
    bgr = (_hue_rgb(line + phase)[:, ::-1] * 255.0).astype(np.float32)
    bgr = bgr[None, :, :] if strip["w"] >= strip["h"] else bgr[:, None, :]
    if out is None:
        out = np.empty(alpha.shape + (4,), dtype=np.uint8)
    np.multiply(alpha[..., None], bgr, out=strip.setdefault("_buf", np.empty(alpha.shape + (3,), np.float32)))
    out[..., :3] = strip["_buf"]
    out[..., 3] = strip.setdefault("_a8", np.rint(alpha * 255).astype(np.uint8))
    return out


def rainbow_pixels(alpha, u, phase: float):
    """Premultiplied BGRA (h, w, 4 uint8): fully saturated hue ``u + phase`` (0..1 wraps)."""
    import numpy as np
    a = np.asarray(alpha, dtype=np.float32)
    h6 = ((np.asarray(u, dtype=np.float32) + phase) % 1.0) * 6.0
    rgb = [np.clip(np.abs((h6 + k) % 6.0 - 3.0) - 1.0, 0.0, 1.0) for k in (0.0, 4.0, 2.0)]
    out = np.empty(a.shape + (4,), dtype=np.uint8)
    for i, c in enumerate((rgb[2], rgb[1], rgb[0])):      # BGR
        out[..., i] = np.rint(c * a * 255)
    out[..., 3] = np.rint(a * 255)
    return out


def place(size, work_area, scale: float) -> tuple[int, int]:
    """Bottom centre of the work area (left, top, right, bottom), ``MARGIN`` up."""
    margin = round(MARGIN * max(scale, 0.5))
    left, top, right, bottom = work_area
    x = max(left, left + (right - left - size[0]) // 2)
    y = max(top, bottom - size[1] - margin)
    return x, y
