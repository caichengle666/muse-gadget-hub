"""A person's mouse/keyboard on the Mac (humaninput's source): the HID system's
idle time (CGEventSourceSecondsSinceLastEventType), polled. When it drops, someone
(or Muse) just used an input device; input within Muse's own send window is
Muse's and ignored (humaninput.muse_sending)."""

from __future__ import annotations

import logging
import threading
import time

log = logging.getLogger(__name__)

POLL_S = 0.25
RETRY_S = 5.0
ANY_INPUT = 0xFFFFFFFF          # kCGAnyInputEventType


def idle_seconds() -> float:
    from musegadget.platforms.macos import macsession
    q = macsession.quartz()
    return float(q.CGEventSourceSecondsSinceLastEventType(q.kCGEventSourceStateHIDSystemState, ANY_INPUT))


class IdleSource:
    name = "macos_idle"

    def __init__(self, note_human, set_source, muse_sending, idle=None, clock=time.monotonic) -> None:
        self.note_human, self.set_source, self.muse_sending = note_human, set_source, muse_sending
        self.idle = idle or idle_seconds
        self.clock = clock
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self._run, name="human-input", daemon=True)
        self.last_event: float | None = None

    def start(self):
        self.thread.start()
        return self

    def stop(self) -> None:
        self.stopped.set()

    def poll_once(self) -> bool:
        """One look; True when a person's input was noted."""
        now = self.clock()
        at = now - self.idle()
        previous, self.last_event = self.last_event, at
        if previous is None or at <= previous + 0.05:
            return False
        if self.muse_sending(at):
            return False
        self.note_human("input", at)
        return True

    def _run(self) -> None:
        while not self.stopped.is_set():
            try:
                self.idle()
                self.set_source(self.name, True)
                while not self.stopped.wait(POLL_S):
                    self.poll_once()
                return
            except Exception as exc:
                log.info("human input: %s; trying again in %g s", exc, RETRY_S)
                self.set_source(self.name, False, str(exc)[:200])
            if self.stopped.wait(RETRY_S):
                return


def start(note_human, set_source, muse_sending):
    set_source("macos_idle", False, "starting")
    return IdleSource(note_human, set_source, muse_sending).start()
