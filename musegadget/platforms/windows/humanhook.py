"""A person's mouse and keyboard on Windows, for ``humaninput``.

Low-level hooks (WH_MOUSE_LL, WH_KEYBOARD_LL) on a thread of their own with
its own message loop: the hook procedures only compare a field and store a
timestamp, so the system's input never waits on Python for long. Muse's own
SendInput events carry ``uia.MUSE_INPUT_MAGIC`` in dwExtraInfo and are skipped;
injected events without it (SetCursorPos, keybd_event) count as Muse's only
while Muse is sending (``muse_sending``). A timer compares GetLastInputInfo
with what the hooks saw: input they missed (Windows drops a hook that once
answered too slowly) is counted and the hooks are set again.

Without hooks (no interactive desktop) the thread polls GetLastInputInfo and
counts input that did not come while Muse was sending.

The secure desktop (lock screen, UAC prompt) is not hooked: typing a password
there is not seen by the hooks; the timer may count it once, so after an unlock
actions wait at most ``humaninput.WINDOW_S``.
"""

from __future__ import annotations

import logging
import threading
import time

log = logging.getLogger(__name__)

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
LLKHF_INJECTED = 0x10
LLMHF_INJECTED = 0x01
WM_TIMER = 0x0113
WM_QUIT = 0x0012
WM_MOUSEMOVE = 0x0200
WATCH_MS = 1000             # the timer comparing GetLastInputInfo with the hooks
MISSED_MS = 1500            # input this much newer than anything the hooks saw: missed
POLL_S = 0.25               # without hooks


def classify(extra_info: int, injected: bool, magic: int, muse_sending) -> bool:
    """True when the event is a person's (pure: the hook's decision)."""
    if extra_info == magic:
        return False
    if injected and muse_sending():
        return False
    return True


class Source:
    def __init__(self, note_human, set_source, muse_sending) -> None:
        self.note_human, self.set_source, self.muse_sending = note_human, set_source, muse_sending
        self.thread_id = 0
        self.stopped = threading.Event()
        self.last_tick = 0          # GetTickCount time of the newest event the hooks saw
        self.hooks: list = []
        self._procs: list = []      # keep the ctypes callbacks alive
        self.thread = threading.Thread(target=self._run, name="human-input-hooks", daemon=True)

    def start(self) -> "Source":
        self.thread.start()
        return self

    def stop(self) -> None:
        self.stopped.set()
        if self.thread_id:
            try:
                import ctypes
                ctypes.windll.user32.PostThreadMessageW(self.thread_id, WM_QUIT, 0, 0)
            except Exception:
                pass

    # --- the thread ---------------------------------------------------------------
    def _run(self) -> None:
        try:
            import ctypes
            self.thread_id = ctypes.windll.kernel32.GetCurrentThreadId()
            if self._install():
                self.set_source("windows_ll_hooks", True)
                self._loop()
            else:
                self.set_source("windows_last_input_info", True,
                                "low-level hooks unavailable; GetLastInputInfo minus Muse's own input")
                self._poll()
        except Exception as exc:
            log.warning("human input hooks stopped: %s", exc)
            self.set_source("unavailable", False, str(exc)[:200])
        finally:
            self._uninstall()

    def _api(self):
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.windll.kernel32
        proc_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, proc_type, wintypes.HINSTANCE, wintypes.DWORD]
        user32.SetWindowsHookExW.restype = wintypes.HHOOK
        user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        user32.CallNextHookEx.restype = ctypes.c_ssize_t
        user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE
        return ctypes, wintypes, user32, kernel32, proc_type

    def _install(self) -> bool:
        ctypes, wintypes, user32, kernel32, proc_type = self._api()
        from musegadget.platforms.windows import uia
        magic = uia.MUSE_INPUT_MAGIC

        class MSLL(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long), ("mouseData", wintypes.DWORD),
                        ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                        ("dwExtraInfo", ctypes.c_size_t)]

        class KBDLL(ctypes.Structure):
            _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD),
                        ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                        ("dwExtraInfo", ctypes.c_size_t)]

        mouse_ptr, key_ptr = ctypes.POINTER(MSLL), ctypes.POINTER(KBDLL)
        note, sending = self.note_human, self.muse_sending

        def on_mouse(code, wparam, lparam):
            if code >= 0:
                try:
                    e = ctypes.cast(lparam, mouse_ptr).contents
                    self.last_tick = e.time
                    if classify(e.dwExtraInfo, bool(e.flags & LLMHF_INJECTED), magic, sending):
                        note("mouse_move" if wparam == WM_MOUSEMOVE else "mouse")
                except Exception:
                    pass
            return user32.CallNextHookEx(None, code, wparam, lparam)

        def on_key(code, wparam, lparam):
            if code >= 0:
                try:
                    e = ctypes.cast(lparam, key_ptr).contents
                    self.last_tick = e.time
                    if classify(e.dwExtraInfo, bool(e.flags & LLKHF_INJECTED), magic, sending):
                        note("keyboard")
                except Exception:
                    pass
            return user32.CallNextHookEx(None, code, wparam, lparam)

        self._procs = [proc_type(on_mouse), proc_type(on_key)]
        module = kernel32.GetModuleHandleW(None)
        for kind, proc in ((WH_MOUSE_LL, self._procs[0]), (WH_KEYBOARD_LL, self._procs[1])):
            hook = user32.SetWindowsHookExW(kind, proc, module, 0)
            if hook:
                self.hooks.append(hook)
        if not self.hooks:
            return False
        self.last_tick = self._last_input()[0] or 0
        return True

    def _uninstall(self) -> None:
        if not self.hooks:
            return
        try:
            _ctypes, _w, user32, _k, _p = self._api()
            for hook in self.hooks:
                user32.UnhookWindowsHookEx(hook)
        except Exception:
            pass
        self.hooks = []

    def _loop(self) -> None:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        user32.SetTimer(None, 0, WATCH_MS, None)
        msg = wintypes.MSG()
        while not self.stopped.is_set():
            got = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if got in (0, -1):
                break
            if msg.message == WM_TIMER:
                self._watch()
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def _last_input(self) -> tuple[int, int]:
        """(GetLastInputInfo dwTime, GetTickCount) in ms; (0, 0) when unknown."""
        import ctypes
        from ctypes import wintypes

        class LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]
        info = LASTINPUTINFO(cbSize=ctypes.sizeof(LASTINPUTINFO))
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
            return 0, 0
        return int(info.dwTime), int(ctypes.windll.kernel32.GetTickCount()) & 0xFFFFFFFF

    def _watch(self) -> None:
        """Input newer than the hooks saw: they missed it (dropped): count it, hook again."""
        last, now = self._last_input()
        if not last:
            return
        missed = (last - self.last_tick) & 0xFFFFFFFF
        if missed < MISSED_MS or missed > 0x7FFFFFFF:
            return
        age = ((now - last) & 0xFFFFFFFF) / 1000
        self.last_tick = last
        at = time.monotonic() - age
        if not self.muse_sending(at):
            self.note_human("input", at)
        log.info("human input hooks missed input; setting them again")
        self._uninstall()
        if not self._install():
            self.set_source("windows_last_input_info", True, "hooks lost; GetLastInputInfo")
            self._poll()

    def _poll(self) -> None:
        seen = self._last_input()[0]
        while not self.stopped.wait(POLL_S):
            last, now = self._last_input()
            if not last or last == seen:
                continue
            seen = last
            at = time.monotonic() - ((now - last) & 0xFFFFFFFF) / 1000
            if not self.muse_sending(at):
                self.note_human("input", at)


def start(note_human, set_source, muse_sending) -> Source:
    return Source(note_human, set_source, muse_sending).start()
