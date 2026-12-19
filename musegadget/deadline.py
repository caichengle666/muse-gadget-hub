"""Calls that can hang (PrintWindow on a hung window, an OCR engine that
never returns, UI Automation Invoke on a button that opens a modal dialog)
run on a helper thread with a deadline. Past it the command gets an error
and its slot is free again; the stuck thread is left behind (Python cannot
kill a thread blocked in native code) and counted, so a pile-up shows.
"""

from __future__ import annotations

import threading
import time

_stuck: list[dict] = []
_stuck_lock = threading.Lock()


class Stuck(Exception):
    """The call did not return within its deadline; it is still running."""

    def __init__(self, what: str, seconds: float, thread: threading.Thread) -> None:
        super().__init__(f"{what} did not return within {seconds:g} s")
        self.what, self.seconds, self.thread = what, seconds, thread


def call(fn, timeout_s: float, what: str, setup=None):
    """fn() on a daemon thread; its value or exception, or Stuck past ``timeout_s``.

    ``setup`` runs first on the helper thread (COM initialisation)."""
    box: dict = {}
    done = threading.Event()

    def work():
        try:
            if setup is not None:
                setup()
            box["value"] = fn()
        except BaseException as exc:      # handed to the caller
            box["error"] = exc
        finally:
            done.set()

    thread = threading.Thread(target=work, name=f"deadline:{what}", daemon=True)
    thread.start()
    if not done.wait(timeout_s):
        with _stuck_lock:
            _stuck.append({"what": what, "since": time.monotonic(), "thread": thread})
        raise Stuck(what, timeout_s, thread)
    if "error" in box:
        raise box["error"]
    return box.get("value")


def stuck() -> list[dict]:
    """Helper threads still blocked: what and for how long (finished ones dropped)."""
    with _stuck_lock:
        _stuck[:] = [s for s in _stuck if s["thread"].is_alive()]
        now = time.monotonic()
        return [{"what": s["what"], "seconds": round(now - s["since"], 1)} for s in _stuck]
