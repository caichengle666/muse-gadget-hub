"""What trigger.*, expect, screen.find_image and screen.ocr read on a Mac, with the
same surface as the Linux xwatch: screen areas as BGRA bytes or pictures (in
points, Retina scaled down), the window list, window open/close events and
clipboard changes (both polled: macOS gives a plain process no global events
without extra permissions)."""

from __future__ import annotations

import time

from musegadget import focusguard
from musegadget.platforms.macos import macsession, mscreen, mwindows
from musegadget.platforms.macos.macsession import MacError

POLL_S = 0.3


class AreaReader:
    """Top-down BGRA bytes of one screen area (points), as pixels.AreaReader gives."""

    def __init__(self, left: int, top: int, width: int, height: int, grab=None) -> None:
        self.left, self.top, self.width, self.height = left, top, width, height
        self.grab = grab or mscreen._grab
        self.backend, self.note = "mss-quartz", None

    def read(self) -> bytes:
        image = self.grab({"left": self.left, "top": self.top, "width": self.width, "height": self.height})
        return image.convert("RGBA").tobytes("raw", "BGRA")

    def close(self) -> None:
        pass


def grab_picture(rect: dict):
    """A Pillow picture of {x, y, width, height} (image templates cut now)."""
    return mscreen._grab({"left": rect["x"], "top": rect["y"], "width": rect["width"], "height": rect["height"]})


def grab_area(params: dict):
    """(picture, rect) of the area screen.find_image / screen.ocr params name."""
    return mscreen.grab_image(params)


def screen_rect() -> dict:
    return macsession.whole()


def shaped(item: dict) -> dict:
    """A window as triggers want it: rect with right/bottom, hwnd = id."""
    r = item.get("rect")
    rect = None if r is None else {"left": r["left"], "top": r["top"],
                                   "right": r["left"] + r["width"], "bottom": r["top"] + r["height"]}
    return {**item, "rect": rect, "hwnd": item["id"]}


def list_windows() -> list[dict]:
    return [shaped(i) for i in mwindows._list()]


def find_window(params: dict) -> dict:
    """For a trigger's window area: the window (front-most title match)."""
    return shaped(mwindows.find_window({"title": str(params.get("title") or params.get("window") or "")}))


def check_in_front(title: str) -> None:
    items = mwindows._list()
    wanted = mwindows.pick(items, {"title": title})
    front = next((i for i in items if i["foreground"]), None)
    if not focusguard.same_program(front, wanted):
        raise MacError(f"{wanted['title']!r} is not in front ({focusguard.name(front)} is)")


class WindowFinder:
    """title -> matching windows (front-most first), for the window condition."""

    def __call__(self, title: str) -> list[dict]:
        from musegadget import winalias
        try:
            return list(winalias.match_windows(list_windows(), title))
        except MacError:
            return []

    def close(self) -> None:
        pass


class WindowEvents:
    """foreground / shown: windows that came to the front or appeared, found by
    comparing window lists on each drain. Same interface as a subscribed
    events.WindowHub queue (subscribe returns itself)."""

    def __init__(self, lister=None, sleep=time.sleep) -> None:
        self.lister = lister or mwindows._list
        self.sleep = sleep
        self.items: dict[int, dict] = {}
        self.active = None
        self._look([], time.monotonic())        # what is open now is not news

    def _look(self, found: list, when: float) -> None:
        items = {i["id"]: i for i in self.lister()}
        active = next((wid for wid, i in items.items() if i["foreground"]), None)
        if active is not None and active != self.active:
            found.append(("foreground", active, when))
        self.active = active
        found.extend(("shown", wid, when) for wid in sorted(set(items) - set(self.items)))
        self.items = items

    def drain(self, wait: float = 0.0) -> list:
        if wait > 0:
            self.sleep(min(wait, POLL_S))
        found: list = []
        try:
            self._look(found, time.monotonic())
        except MacError:
            pass
        return found

    def describe(self, wid: int) -> dict | None:
        item = self.items.get(wid)
        return shaped(item) if item else None

    def subscribe(self):
        return self

    def unsubscribe(self, _queue) -> None:
        pass


class ClipboardWatch:
    """Clipboard changes (NSPasteboard changeCount, polled on drain): its text."""

    def __init__(self, pasteboard=None, read_text=None) -> None:
        self.pb = pasteboard
        self.read_text = read_text
        self.count = self._count()

    def _board(self):
        if self.pb is None:
            self.pb = macsession.appkit().NSPasteboard.generalPasteboard()
        return self.pb

    def _count(self) -> int:
        try:
            return int(self._board().changeCount())
        except Exception:
            return -1

    def drain(self) -> dict | None:
        count = self._count()
        if count == self.count:
            return None
        self.count = count
        if self.read_text is not None:
            return {"text": self.read_text()}
        from musegadget import clipboard
        try:
            return clipboard._mac_get()
        except Exception:
            return {"text": ""}

    def close(self) -> None:
        pass
