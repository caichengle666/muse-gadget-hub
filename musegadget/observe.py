"""``observe``: what the screen shows once the steps' effect has settled.

Acting and then calling ``screen.capture`` costs a second round trip and
may catch the screen mid-animation. With ``observe`` the step runner takes
a picture of the area before the steps, waits after them until the area
holds still, and returns only the part that changed (its rect, a JPEG
and, on request, its OCR lines), in the same reply.
"""

from __future__ import annotations

import base64
import time

from musegadget import pixels, raw_input, screen
from musegadget.raw_input import InputError

DEFAULT_SETTLE_MS = 250
DEFAULT_TIMEOUT_MS = 3000
MAX_TIMEOUT_MS = 30_000
POLL_S = 0.03
STILL_TOLERANCE = 1.0       # mean difference below this counts as still
PIXEL_THRESHOLD = 24        # a pixel changed when a channel moved more than this
PAD = 8
MAX_AREA = 16_000_000
_KEYS = {"x", "y", "width", "height", "window", "settle_ms", "timeout_ms",
         "image", "text", "language", "max_width", "full"}


def _whole(value, key: str, low: int, high: int, default: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value):
        raise InputError(f"observe.{key} must be a whole number")
    if not low <= int(value) <= high:
        raise InputError(f"observe.{key} must be {low}..{high}")
    return int(value)


def parse(raw, scale=None, origin_x=0, origin_y=0, find_window=None) -> dict | None:
    """Checked observe options, or None when not asked for."""
    if raw in (None, False):
        return None
    if raw is True:
        raw = {}
    if not isinstance(raw, dict):
        raise InputError("observe must be an object (or true)")
    unknown = set(raw) - _KEYS
    if unknown:
        raise InputError(f"observe does not take {', '.join(sorted(unknown))}")
    from musegadget import triggers
    area_params = {k: raw[k] for k in ("x", "y", "width", "height", "window") if k in raw}
    area_params.update(scale=scale, origin_x=origin_x, origin_y=origin_y)
    try:
        area = triggers.area_of(area_params, find_window)
    except triggers.TriggerError as exc:
        raise InputError(f"observe: {exc}") from None
    if area is None:
        rect = raw_input._virtual_rect()
        area = {k: rect[k] for k in ("left", "top", "width", "height")}
    if area["width"] * area["height"] > MAX_AREA:
        raise InputError("observe area too large; give a smaller area or a window")
    return {
        "area": area,
        "settle_s": _whole(raw.get("settle_ms"), "settle_ms", 0, 5000, DEFAULT_SETTLE_MS) / 1000,
        "timeout_s": _whole(raw.get("timeout_ms"), "timeout_ms", 0, MAX_TIMEOUT_MS,
                            DEFAULT_TIMEOUT_MS) / 1000,
        "image": raw.get("image", True) is not False,
        "text": bool(raw.get("text")),
        "full": bool(raw.get("full")),
        "language": raw.get("language") or None,
        "max_width": _whole(raw.get("max_width"), "max_width", 64, screen.MAX_MAX_WIDTH,
                            screen.DEFAULT_MAX_WIDTH),
    }


def changed_rect(before: bytes, after: bytes, width: int, height: int) -> dict | None:
    """Bounding box (area-relative, padded) of the pixels that changed, or None."""
    import numpy as np
    a = np.frombuffer(before, dtype=np.uint8).reshape(height, width, 4)[:, :, :3]
    b = np.frombuffer(after, dtype=np.uint8).reshape(height, width, 4)[:, :, :3]
    moved = (np.abs(a.astype(np.int16) - b.astype(np.int16)).max(axis=2) > PIXEL_THRESHOLD)
    rows, cols = np.flatnonzero(moved.any(axis=1)), np.flatnonzero(moved.any(axis=0))
    if not rows.size:
        return None
    left, top = max(0, int(cols[0]) - PAD), max(0, int(rows[0]) - PAD)
    right, bottom = min(width, int(cols[-1]) + 1 + PAD), min(height, int(rows[-1]) + 1 + PAD)
    return {"left": left, "top": top, "width": right - left, "height": bottom - top}


class Observer:
    """Takes the 'before' picture; after the steps, waits and reports."""

    def __init__(self, options: dict, grab=None, clock=time.monotonic, sleep=time.sleep) -> None:
        self.options, self.clock, self.sleep = options, clock, sleep
        a = options["area"]
        self.size = (a["width"], a["height"])
        self.grabber = None
        if grab is None:        # one DC and bitmap for every read; same thread throughout
            self.grabber = pixels.Grabber(a["width"], a["height"])
            grab = lambda left, top, _w, _h: self.grabber.grab(left, top)  # noqa: E731
        self.grab = grab
        try:
            self.before = self._shot()
        except Exception:
            self.close()
            raise

    def _shot(self) -> bytes:
        a = self.options["area"]
        return self.grab(a["left"], a["top"], a["width"], a["height"])

    def close(self) -> None:
        if self.grabber is not None:
            self.grabber.close()
            self.grabber = None

    def _settle(self) -> tuple[bytes, bool, float]:
        """(picture, held still, ms waited) after the steps."""
        began = self.clock()
        last, still_since = self._shot(), began
        while True:
            now = self.clock()
            if now - still_since >= self.options["settle_s"]:
                return last, True, (now - began) * 1000
            if now - began >= self.options["timeout_s"]:
                return last, False, (now - began) * 1000
            self.sleep(POLL_S)
            shot = self._shot()
            if pixels.mean_difference(shot, last) > STILL_TOLERANCE:
                still_since = self.clock()
            last = shot

    def report(self) -> dict:
        try:
            after, still, waited = self._settle()
        finally:
            self.close()
        width, height = self.size
        a = self.options["area"]
        rect = changed_rect(self.before, after, width, height)
        out = {"settled": still, "settle_ms": round(waited), "changed": rect is not None}
        if rect is None and not self.options["full"]:
            return out
        crop = {"left": 0, "top": 0, "width": width, "height": height} \
            if self.options["full"] or rect is None else rect
        screen_rect = {"left": a["left"] + crop["left"], "top": a["top"] + crop["top"],
                       "width": crop["width"], "height": crop["height"]}
        if rect is not None:
            out["rect"] = {"left": a["left"] + rect["left"], "top": a["top"] + rect["top"],
                           "width": rect["width"], "height": rect["height"]}
        image = None
        if self.options["image"] or self.options["text"]:
            image = _to_image(after, width, height, crop)
        if self.options["image"]:
            jpeg, w, h, scale, _q = screen.encode_jpeg_capped(
                image, self.options["max_width"], screen.DEFAULT_QUALITY, screen.DEFAULT_MAX_BYTES)
            out["image"] = {"format": "jpeg", "width": w, "height": h, "scale": round(scale, 6),
                            "origin": {"x": screen_rect["left"], "y": screen_rect["top"]},
                            "data_b64": base64.b64encode(jpeg).decode("ascii")}
        if self.options["text"]:
            out["lines"] = _ocr(image, screen_rect, self.options["language"])
        return out


def _to_image(data: bytes, width: int, height: int, crop: dict):
    from PIL import Image
    whole = Image.frombuffer("RGB", (width, height), data, "raw", "BGRX", 0, 1)
    return whole.crop((crop["left"], crop["top"], crop["left"] + crop["width"],
                       crop["top"] + crop["height"]))


def _ocr(image, rect: dict, language) -> list[dict] | dict:
    from musegadget import ocr
    try:
        lines, _used = ocr.recognize(image, rect, language)
    except ocr.OcrError as exc:
        return {"error": str(exc)}
    ocr.add_refs(lines, None)
    return [{k: line[k] for k in ("text", "rect", "center", "ref") if k in line} for line in lines]
