"""Linux X11 implementation of ``input.sequence.observe``.

This pairs X11 screen frames with optional AT-SPI text snapshots. It does not
use Windows GDI and keeps AT-SPI failure separate from image observation.
"""
from __future__ import annotations

import base64
import time

from musegadget import observe, screen
from musegadget.platforms.linux import xsession, xwindows, xscreen
from musegadget.raw_input import InputError, to_screen_point
from musegadget.platforms.linux.xsession import XError

_KEYS = {"x", "y", "width", "height", "window", "settle_ms", "timeout_ms",
         "image", "text", "language", "max_width", "full"}
MAX_AREA = 16_000_000
POLL_S = 0.03
STILL_TOLERANCE = 1.0


def _whole(value, key: str, low: int, high: int, default: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value):
        raise InputError(f"observe.{key} must be a whole number")
    value = int(value)
    if not low <= value <= high:
        raise InputError(f"observe.{key} must be {low}..{high}")
    return value


def parse(raw, scale=None, origin_x=0, origin_y=0) -> dict | None:
    if raw in (None, False):
        return None
    if raw is True:
        raw = {}
    if not isinstance(raw, dict):
        raise InputError("observe must be an object (or true)")
    unknown = set(raw) - _KEYS
    if unknown:
        raise InputError(f"observe does not take {', '.join(sorted(unknown))}")

    def select(d):
        whole = _desktop_rect(d)
        if raw.get("window"):
            item = xwindows.pick(_windows(d), {"title": str(raw["window"])})
            if not item["rect"]:
                raise XError(f"window {item['title']!r} is minimized")
            area = dict(item["rect"])
        elif any(raw.get(k) is not None for k in ("x", "y", "width", "height")):
            try:
                left, top = to_screen_point(raw.get("x"), raw.get("y"), scale,
                                            origin_x, origin_y)
                unit = float(scale) if scale else 1.0
                width, height = round(float(raw["width"]) / unit), round(float(raw["height"]) / unit)
                if width != width or height != height:
                    raise ValueError
                area = {"left": left, "top": top, "width": width, "height": height}
            except (KeyError, TypeError, ValueError):
                raise InputError("observe area needs x, y, width and height") from None
        else:
            area = whole
        try:
            return screen.clip_rect(area, whole)
        except screen.ScreenError as exc:
            raise InputError(f"observe: {exc}") from None

    try:
        from musegadget.platforms.linux import wayland
        area = select(_WaylandDesktop()) if wayland.active() else xsession.run(select)
    except XError as exc:
        raise InputError(str(exc)) from None
    if area["width"] <= 0 or area["height"] <= 0 or area["width"] * area["height"] > MAX_AREA:
        raise InputError("observe area must be non-empty and no larger than 16000000 pixels")
    return {
        "area": area,
        "settle_s": _whole(raw.get("settle_ms"), "settle_ms", 0, 5000, observe.DEFAULT_SETTLE_MS) / 1000,
        "timeout_s": _whole(raw.get("timeout_ms"), "timeout_ms", 0, observe.MAX_TIMEOUT_MS,
                            observe.DEFAULT_TIMEOUT_MS) / 1000,
        "image": raw.get("image", True) is not False,
        "text": bool(raw.get("text")),
        "full": bool(raw.get("full")),
        "max_width": _whole(raw.get("max_width"), "max_width", 64, screen.MAX_MAX_WIDTH,
                            screen.DEFAULT_MAX_WIDTH),
    }


class _WaylandDesktop:
    """What select() reads, on Wayland: the desktop rect and the windows."""
    wayland = True


def _desktop_rect(d) -> dict:
    if getattr(d, "wayland", False):
        from musegadget.platforms.linux import wayland
        return wayland.desktop_rect()
    return xscreen._whole(d)


def _windows(d) -> list:
    if getattr(d, "wayland", False):
        from musegadget.platforms.linux import wayland
        return wayland.windows()
    return xwindows._list(d)


def _capture(left, top, width, height):
    from musegadget.platforms.linux import wayland
    if wayland.active():
        try:
            return wayland.grab_rect({"left": left, "top": top, "width": width, "height": height})[0]
        except XError as exc:
            raise InputError(str(exc)) from None

    def grab(d):
        rect = {"left": left, "top": top, "width": width, "height": height}
        image = xscreen._grab_mss(rect)
        return image if image is not None else xscreen._grab_xlib(d, rect)
    try:
        return xsession.run(grab)
    except XError as exc:
        raise InputError(str(exc)) from None


def _mean_difference(a: bytes, b: bytes) -> float:
    if len(a) != len(b):
        return 255.0
    if a == b:
        return 0.0
    import numpy as np
    aa = np.frombuffer(a, dtype=np.uint8).astype(np.int16)
    bb = np.frombuffer(b, dtype=np.uint8).astype(np.int16)
    return float(np.abs(aa - bb).mean())


class Observer:
    def __init__(self, options: dict, grab=None, text_reader=None,
                 clock=time.monotonic, sleep=time.sleep) -> None:
        self.options, self.clock, self.sleep = options, clock, sleep
        self.grab = grab or _capture
        self.text_reader = text_reader
        self.area = dict(options["area"])
        self.width, self.height = self.area["width"], self.area["height"]
        self.before = self._shot()
        self.before_text = self._read_text() if options["text"] else None
        self.text_unavailable = bool(options["text"] and self.before_text is None)

    def _shot(self):
        image = self.grab(self.area["left"], self.area["top"], self.width, self.height)
        return image.convert("RGB")

    def _read_text(self):
        try:
            if self.text_reader is not None:
                return self.text_reader(self.area)
            from musegadget.platforms.linux import xatspi
            return xatspi.text_snapshot(self.area)
        except Exception:
            return None

    def close(self):
        return None

    def _settle(self):
        began = self.clock()
        last = self._shot()
        last_bytes = last.tobytes()
        still_since = began
        while True:
            now = self.clock()
            if now - still_since >= self.options["settle_s"]:
                return last, True, (now - began) * 1000
            if now - began >= self.options["timeout_s"]:
                return last, False, (now - began) * 1000
            self.sleep(POLL_S)
            shot = self._shot()
            data = shot.tobytes()
            if _mean_difference(data, last_bytes) > STILL_TOLERANCE:
                still_since = self.clock()
            last, last_bytes = shot, data

    def report(self) -> dict:
        from PIL import Image
        after, still, waited = self._settle()
        rgba_before = self.before.convert("RGBA").tobytes()
        rgba_after = after.convert("RGBA").tobytes()
        rect = observe.changed_rect(rgba_before, rgba_after, self.width, self.height)
        out = {"settled": still, "settle_ms": round(waited), "changed": rect is not None}
        if rect is None and not self.options["full"]:
            if self.options["text"] and self.text_unavailable:
                out["text_unavailable"] = True
            elif self.options["text"]:
                out["lines"] = []
            return out
        crop = {"left": 0, "top": 0, "width": self.width, "height": self.height} \
            if self.options["full"] or rect is None else rect
        area = self.area
        origin = {"x": area["left"] + crop["left"], "y": area["top"] + crop["top"]}
        if rect is not None:
            out["rect"] = {"left": area["left"] + rect["left"],
                           "top": area["top"] + rect["top"],
                           "width": rect["width"], "height": rect["height"]}
        if self.options["image"]:
            image = after.crop((crop["left"], crop["top"],
                                crop["left"] + crop["width"], crop["top"] + crop["height"]))
            jpeg, width, height, scale, quality = screen.encode_jpeg_capped(
                image, self.options["max_width"], screen.DEFAULT_QUALITY, screen.DEFAULT_MAX_BYTES)
            out["image"] = {"format": "jpeg", "width": width, "height": height,
                            "scale": round(scale, 6), "quality": quality, "origin": origin,
                            "data_b64": base64.b64encode(jpeg).decode("ascii")}
        if self.options["text"]:
            after_text = self._read_text()
            if after_text is None or self.text_unavailable:
                out["text_unavailable"] = True
            else:
                old = {(item.get("text"), tuple(sorted((item.get("rect") or {}).items())))
                       for item in self.before_text or []}
                out["lines"] = [item for item in after_text
                                 if (item.get("text"), tuple(sorted((item.get("rect") or {}).items()))) not in old]
        return out
