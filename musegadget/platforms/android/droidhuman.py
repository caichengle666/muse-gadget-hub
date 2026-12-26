"""A person using the phone, for ``humaninput``: an approximation.

An accessibility service never sees raw touches. The app counts what a touch
leaves behind (a click, a long click, a text edit, the app in front changing)
when it does not come while Muse acts or just after (``HumanInput.kt``); this
thread reads that through the bridge (op ``human``): every ``FAST_S`` while
Muse is acting on the phone, else every ``SLOW_S``. The health report says
``source: accessibility_events`` so nobody takes it for a touch sensor.

Not seen: a scroll or a swipe that clicks nothing, typing with no text field,
touches on the lock screen. An app that switches to another app by itself
looks like a person switching.
"""

from __future__ import annotations

import logging
import threading
import time

from musegadget.platforms.android import droid

log = logging.getLogger(__name__)

FAST_S = 0.25
SLOW_S = 1.0
SOURCE = "accessibility_events"


class Source:
    def __init__(self, note_human, set_source, call=None, busy=None) -> None:
        self.note_human, self.set_source = note_human, set_source
        self.call = call or droid.call
        self.busy = busy or _muse_acting
        self.stopped = threading.Event()
        self.seen_at: int | None = None
        self.thread = threading.Thread(target=self._run, name="human-input", daemon=True)

    def start(self) -> "Source":
        self.thread.start()
        return self

    def stop(self) -> None:
        self.stopped.set()

    def _run(self) -> None:
        while not self.stopped.wait(FAST_S if self.busy() else SLOW_S):
            self.poll()

    def poll(self) -> None:
        try:
            state = self.call("human")
        except droid.DroidError as exc:
            self.set_source("unavailable", False, str(exc)[:200])
            return
        except Exception as exc:        # never ends the thread
            log.debug("human input poll failed: %s", exc)
            return
        available = bool(state.get("available"))
        self.set_source(SOURCE, available,
                        "" if available else "accessibility service off: no touches seen")
        at_ms, ago = state.get("at_ms"), state.get("last_ms_ago")
        if not isinstance(at_ms, int) or at_ms < 0 or not isinstance(ago, int) or ago < 0:
            return
        if at_ms == self.seen_at:
            return
        first = self.seen_at is None
        self.seen_at = at_ms
        if first and ago > 60_000:
            return                      # long before this daemon started
        self.note_human(str(state.get("kind") or "touch"), time.monotonic() - ago / 1000)


def _muse_acting() -> bool:
    from musegadget import humaninput
    last = humaninput._last_action
    return last is not None and time.monotonic() - last < humaninput.ENGAGED_S


def start(note_human, set_source) -> Source:
    set_source(SOURCE, False, "starting")
    return Source(note_human, set_source).start()
