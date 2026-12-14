"""What happens on the PC, for event triggers: processes starting and
ending, files changing, the clipboard changing, windows appearing or
coming to the front.

Each source collects events on its own and a trigger takes them with
``drain``, so nothing that happens between two checks is lost:

- processes: a process snapshot (Toolhelp) compared with the last one;
  a few milliseconds each
- files: ReadDirectoryChangesW on a background thread; the system
  queues changes, an overflow is reported as such
- clipboard: the clipboard sequence number, read with what is on it
- windows: a WinEvent hook (foreground and shown), on one shared thread
  with its own message loop

Pure parsing and matching are unit-tested; the Windows calls are lazy.
"""

from __future__ import annotations

import collections
import fnmatch
import logging
import os
import struct
import threading
import time

log = logging.getLogger(__name__)

MAX_QUEUE = 1000
MAX_CLIP_TEXT = 2000
MAX_FILES = 50
FILE_ACTIONS = {1: "added", 2: "removed", 3: "modified", 4: "renamed_from", 5: "renamed_to"}


class EventError(Exception):
    """An event source could not be set up."""


class Queue:
    """Events from a source thread, oldest dropped past MAX_QUEUE (counted)."""

    def __init__(self) -> None:
        self.items: collections.deque = collections.deque()
        self.lock = threading.Lock()
        self.ready = threading.Event()
        self.dropped = 0

    def put(self, item) -> None:
        with self.lock:
            if len(self.items) >= MAX_QUEUE:
                self.items.popleft()
                self.dropped += 1
            self.items.append(item)
            self.ready.set()

    def drain(self, wait: float = 0.0) -> list:
        if wait > 0 and not self.items:
            self.ready.wait(wait)
        with self.lock:
            items = list(self.items)
            self.items.clear()
            self.ready.clear()
        return items


# ---------------------------------------------------------------------------
# Processes
# ---------------------------------------------------------------------------

def process_diff(before: dict[int, str], after: dict[int, str]) -> tuple[list[dict], list[dict]]:
    """(started, exited) between two {pid: exe name} snapshots."""
    started = [{"pid": pid, "name": name} for pid, name in after.items()
               if before.get(pid) != name]
    exited = [{"pid": pid, "name": name} for pid, name in before.items()
              if after.get(pid) != name]
    return started, exited


def name_matches(name: str, wanted: str | None) -> bool:
    """Process names match by substring or wildcard, case-insensitively."""
    if not wanted:
        return True
    name, wanted = name.casefold(), wanted.casefold()
    if any(c in wanted for c in "*?["):
        return fnmatch.fnmatch(name, wanted)
    return wanted in name


def process_snapshot() -> dict[int, str]:
    """{pid: exe name} of every running process."""
    if os.name != "nt":
        raise EventError("process events need Windows")
    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_void_p),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    snap = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)     # TH32CS_SNAPPROCESS
    if not snap or snap == wintypes.HANDLE(-1).value:
        raise EventError(f"process snapshot failed (error {ctypes.get_last_error()})")
    out = {}
    try:
        entry = PROCESSENTRY32W(dwSize=ctypes.sizeof(PROCESSENTRY32W))
        ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            out[entry.th32ProcessID] = entry.szExeFile
            ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snap)
    return out


class ProcessWatch:
    def __init__(self, snapshot=None) -> None:
        self.snapshot = snapshot or process_snapshot
        self.last = self.snapshot()

    def drain(self) -> tuple[list[dict], list[dict]]:
        now = self.snapshot()
        started, exited = process_diff(self.last, now)
        self.last = now
        return started, exited


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------

def parse_notify(buffer: bytes) -> list[tuple[str, str]]:
    """FILE_NOTIFY_INFORMATION records -> [(action, relative path)]."""
    out, offset = [], 0
    while offset + 12 <= len(buffer):
        next_offset, action, length = struct.unpack_from("<III", buffer, offset)
        name = buffer[offset + 12:offset + 12 + length].decode("utf-16-le", "replace")
        out.append((FILE_ACTIONS.get(action, str(action)), name))
        if not next_offset:
            break
        offset += next_offset
    return out


def file_filter(path: str, pattern: str | None, kinds: set[str] | None, only: str | None):
    """A function (action, relative path) -> bool for what the trigger wants."""
    def wanted(action: str, relative: str) -> bool:
        if only and os.path.normcase(relative) != os.path.normcase(only):
            return False
        if kinds and action not in kinds and not (action.startswith("renamed") and "renamed" in kinds):
            return False
        if pattern and not fnmatch.fnmatch(os.path.basename(relative).casefold(), pattern.casefold()):
            return False
        return True
    return wanted


def merge_file_events(events: list[tuple[str, str]], root: str) -> list[dict]:
    """Collapse repeats (a save is several 'modified') keeping order; full paths."""
    seen, out = set(), []
    for action, relative in events:
        key = (action, relative)
        if key in seen:
            continue
        seen.add(key)
        out.append({"action": action, "path": os.path.join(root, relative)})
    return out


class FileWatch:
    """ReadDirectoryChangesW on one directory, on its own thread."""

    BUFFER = 64 * 1024

    def __init__(self, directory: str, recursive: bool) -> None:
        if os.name != "nt":
            raise EventError("file events need Windows")
        import ctypes
        from ctypes import wintypes
        self.ctypes, self.wintypes = ctypes, wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateFileW.restype = wintypes.HANDLE
        k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                  wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        k.ReadDirectoryChangesW.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                                            wintypes.BOOL, wintypes.DWORD,
                                            ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
                                            ctypes.c_void_p]
        k.CancelIoEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        self.k = k
        # FILE_LIST_DIRECTORY, share all, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS
        self.handle = k.CreateFileW(directory, 0x0001, 0x7, None, 3, 0x02000000, None)
        if self.handle in (None, wintypes.HANDLE(-1).value):
            raise EventError(f"cannot watch {directory} (error {ctypes.get_last_error()})")
        self.recursive = recursive
        self.queue = Queue()
        self.closed = False
        self.error: str | None = None
        self.thread = threading.Thread(target=self._run, name="file-watch", daemon=True)
        self.thread.start()

    def _run(self) -> None:
        ctypes, wintypes = self.ctypes, self.wintypes
        buffer = ctypes.create_string_buffer(self.BUFFER)
        got = wintypes.DWORD()
        # FILE_NAME | DIR_NAME | SIZE | LAST_WRITE | CREATION
        flags = 0x1 | 0x2 | 0x8 | 0x10 | 0x40
        while not self.closed:
            ok = self.k.ReadDirectoryChangesW(self.handle, buffer, self.BUFFER, self.recursive,
                                              flags, ctypes.byref(got), None, None)
            if self.closed:
                return
            if not ok:
                error = ctypes.get_last_error()
                if error == 995:            # ERROR_OPERATION_ABORTED: closing
                    return
                self.error = f"watching stopped (error {error}); the folder may be gone"
                self.queue.put(("error", self.error))
                return
            if got.value == 0:
                self.queue.put(("overflow", ""))
                continue
            for item in parse_notify(buffer.raw[:got.value]):
                self.queue.put(item)

    def drain(self, wait: float = 0.0) -> list[tuple[str, str]]:
        return self.queue.drain(wait)

    def close(self) -> None:
        self.closed = True
        try:
            self.k.CancelIoEx(self.handle, None)
        finally:
            self.k.CloseHandle(self.handle)
        self.thread.join(1.0)


# ---------------------------------------------------------------------------
# Clipboard
# ---------------------------------------------------------------------------

def _clipboard_api():
    if os.name != "nt":
        raise EventError("clipboard events need Windows")
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    user32.GetClipboardData.restype = wintypes.HANDLE
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    shell32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
    return ctypes, user32, kernel32, shell32


def clipboard_sequence() -> int:
    _ctypes, user32, _k, _s = _clipboard_api()
    return int(user32.GetClipboardSequenceNumber())


def read_clipboard(tries: int = 10) -> dict:
    """What is on the clipboard: text (cut), file paths, whether an image."""
    ctypes, user32, kernel32, shell32 = _clipboard_api()
    for attempt in range(tries):            # another program may hold it a moment
        if user32.OpenClipboard(None):
            break
        time.sleep(0.02 * (attempt + 1))
    else:
        return {"error": "the clipboard is held by another program"}
    try:
        out: dict = {}
        if user32.IsClipboardFormatAvailable(13):           # CF_UNICODETEXT
            handle = user32.GetClipboardData(13)
            pointer = kernel32.GlobalLock(handle) if handle else None
            if pointer:
                try:
                    text = ctypes.wstring_at(pointer)
                finally:
                    kernel32.GlobalUnlock(handle)
                out["text"] = text[:MAX_CLIP_TEXT]
                if len(text) > MAX_CLIP_TEXT:
                    out["text_length"] = len(text)
        if user32.IsClipboardFormatAvailable(15):           # CF_HDROP
            handle = user32.GetClipboardData(15)
            count = shell32.DragQueryFileW(handle, 0xFFFFFFFF, None, 0) if handle else 0
            files = []
            for i in range(min(count, MAX_FILES)):
                size = shell32.DragQueryFileW(handle, i, None, 0) + 1
                buffer = ctypes.create_unicode_buffer(size)
                shell32.DragQueryFileW(handle, i, buffer, size)
                files.append(buffer.value)
            out["files"] = files
        if user32.IsClipboardFormatAvailable(8) or user32.IsClipboardFormatAvailable(17):  # DIB
            out["image"] = True
        return out
    finally:
        user32.CloseClipboard()


class ClipboardWatch:
    def __init__(self, sequence=None, read=None) -> None:
        self.sequence = sequence or clipboard_sequence
        self.read = read or read_clipboard
        self.last = self.sequence()

    def drain(self) -> dict | None:
        now = self.sequence()
        if now == self.last:
            return None
        self.last = now
        return self.read()


# ---------------------------------------------------------------------------
# Windows: one WinEvent hook thread shared by every trigger
# ---------------------------------------------------------------------------

EVENT_SYSTEM_FOREGROUND = 0x0003
EVENT_OBJECT_SHOW = 0x8002
WINDOW_EVENTS = {EVENT_SYSTEM_FOREGROUND: "foreground", EVENT_OBJECT_SHOW: "shown"}


class WindowHub:
    """Hooks foreground and show events once; subscribers get (kind, hwnd).
    The hook thread lives as long as the daemon once started (it costs
    nothing while idle), so subscribing never races its shutdown."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.subscribers: set[Queue] = set()
        self.thread: threading.Thread | None = None
        self.started = threading.Event()
        self.error: str | None = None

    def subscribe(self) -> Queue:
        with self.lock:
            if self.thread is None or not self.thread.is_alive():
                self.error = None
                self.started.clear()
                self.thread = threading.Thread(target=self._run, name="winevent-hook", daemon=True)
                self.thread.start()
        self.started.wait(3.0)
        if self.error:
            raise EventError(self.error)
        queue = Queue()
        with self.lock:
            self.subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: Queue) -> None:
        with self.lock:
            self.subscribers.discard(queue)

    def _deliver(self, kind: str, hwnd: int) -> None:
        with self.lock:
            targets = list(self.subscribers)
        for queue in targets:
            queue.put((kind, hwnd, time.monotonic()))

    def _run(self) -> None:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        proc_type = ctypes.WINFUNCTYPE(None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND,
                                       wintypes.LONG, wintypes.LONG, wintypes.DWORD, wintypes.DWORD)
        user32.SetWinEventHook.restype = wintypes.HANDLE
        user32.SetWinEventHook.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.HMODULE,
                                           proc_type, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD]
        user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetAncestor.restype = wintypes.HWND
        user32.UnhookWinEvent.argtypes = [wintypes.HANDLE]

        def callback(_hook, event, hwnd, id_object, id_child, _thread, _time):
            try:
                if not hwnd or id_object != 0 or id_child != 0:     # OBJID_WINDOW, the window itself
                    return
                if event == EVENT_OBJECT_SHOW and user32.GetAncestor(hwnd, 2) != hwnd:
                    return                                          # a child control, not a window
                self._deliver(WINDOW_EVENTS[event], int(hwnd))
            except Exception:
                log.exception("winevent callback failed")

        proc = proc_type(callback)          # kept alive by this frame for the loop's life
        hooks = [user32.SetWinEventHook(event, event, None, proc, 0, 0, 0x0000 | 0x0002)
                 for event in WINDOW_EVENTS]  # WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS
        if not all(hooks):
            self.error = f"SetWinEventHook failed (error {ctypes.get_last_error()})"
            for hook in hooks:
                if hook:
                    user32.UnhookWinEvent(hook)
            self.started.set()
            return
        self.started.set()
        message = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(message))
                user32.DispatchMessageW(ctypes.byref(message))
        finally:
            for hook in hooks:
                user32.UnhookWinEvent(hook)


HUB = WindowHub()
