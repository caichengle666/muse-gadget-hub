"""This PC's live state, returned with ``device.guide`` as ``capabilities``.

protocols/DEVICE.md lets a guide carry a structured ``capabilities`` object
generated at request time. The guide's Markdown says what the device is;
this says what it is like right now: the session, the screens, the window
in front, the keyboard input language, which OCR languages exist and how
many triggers run. Facts only, read fresh on every call, each part best
effort: a part that cannot be read is left out, never guessed.
"""

from __future__ import annotations

import datetime
import logging
import os

log = logging.getLogger(__name__)

_WM_IME_CONTROL = 0x283
_IMC_GETCONVERSIONMODE, _IMC_GETOPENSTATUS = 0x1, 0x5
_IME_CMODE_NATIVE = 0x1
_SMTO_ABORTIFHUNG = 0x2


def read() -> dict:
    out: dict = {"local_time": datetime.datetime.now().astimezone().isoformat(timespec="seconds")}
    try:        # file.download jobs still running (file.download_status lists them)
        from musegadget import download
        running = download.running_count()
        if running:
            out["downloads_running"] = running
    except Exception as exc:
        log.debug("capabilities.downloads: %s", exc)
    from musegadget import host
    if host.ANDROID:
        from musegadget.platforms.android import droid
        try:
            out.update(droid.call("state"))     # screen on/locked, app in front, permissions
        except Exception as exc:
            log.debug("capabilities: %s", exc)
        return out
    if os.name != "nt":
        try:
            from musegadget.platforms.linux import xsession
            if xsession.desktop():
                from musegadget.platforms.linux import xatspi
                out["accessibility"] = xatspi.availability()    # ui.* through AT-SPI
                from musegadget import ocr
                out["ocr"] = ocr.status()
        except Exception as exc:
            log.debug("capabilities.accessibility: %s", exc)
        return out
    from musegadget import executor, ocr, triggers
    from musegadget.platforms.windows import session
    parts = {
        "elevated": executor.is_elevated,
        "session": _session,
        "displays": _displays,
        "foreground": _foreground,
        "keyboard": _keyboard,
        "ocr": ocr.status,
        "triggers_running": lambda: triggers.list_triggers({})["running"],
        "keep_awake": session.awake,
    }
    for key, part in parts.items():
        try:
            value = part()
        except Exception as exc:
            log.debug("capabilities.%s: %s", key, exc)
            continue
        if value is not None:
            out[key] = value
    return out


def _session() -> dict:
    from musegadget.platforms.windows import session
    facts = session.session_facts()
    return {k: facts[k] for k in ("kind", "state", "locked", "note") if k in facts}


def _displays() -> dict:
    import ctypes
    from ctypes import wintypes
    from musegadget.platforms.windows import session
    user32 = ctypes.windll.user32
    virtual = {"x": user32.GetSystemMetrics(76), "y": user32.GetSystemMetrics(77),
               "width": user32.GetSystemMetrics(78), "height": user32.GetSystemMetrics(79)}

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

    monitors = []
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
                              ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

    def each(handle, _hdc, _rect, _lparam):
        info = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
        if user32.GetMonitorInfoW(handle, ctypes.byref(info)):
            r = info.rcMonitor
            monitors.append({"x": r.left, "y": r.top, "width": r.right - r.left,
                             "height": r.bottom - r.top, "primary": bool(info.dwFlags & 1)})
        return True

    user32.EnumDisplayMonitors(None, None, proc(each), 0)
    out = {"virtual_desktop": virtual, "monitors": monitors}
    dpi = session.dpi_facts()
    if "scale_percent" in dpi:
        out["scale_percent"] = dpi["scale_percent"]
    return out


def _foreground() -> dict | None:
    from musegadget.platforms.windows import winmgr
    import ctypes
    user32 = ctypes.WinDLL("user32")
    user32.GetForegroundWindow.restype = ctypes.c_void_p
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    window = winmgr.describe(int(hwnd))
    if window is None:
        return None
    return {k: window[k] for k in ("hwnd", "title", "exe", "class_name", "state")}


def locale_name(langid: int) -> str:
    """0x0804 -> zh-CN; the hex id when Windows has no name for it."""
    import ctypes
    buffer = ctypes.create_unicode_buffer(85)
    if ctypes.windll.kernel32.LCIDToLocaleName(langid, buffer, 85, 0):
        return buffer.value
    return f"{langid:04x}"


def _keyboard() -> dict | None:
    """The foreground window's input language, and its IME's state when it has one."""
    import ctypes
    from ctypes import wintypes
    # Own DLL objects: the argtypes set here never leak into other modules' calls.
    user32, imm32 = ctypes.WinDLL("user32"), ctypes.WinDLL("imm32")
    user32.GetForegroundWindow.restype = wintypes.HWND
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    thread = user32.GetWindowThreadProcessId(hwnd, None)
    user32.GetKeyboardLayout.restype = ctypes.c_void_p
    layout = (user32.GetKeyboardLayout(thread) or 0) & 0xFFFF
    out: dict = {"input_language": locale_name(layout)}
    imm32.ImmGetDefaultIMEWnd.argtypes = [wintypes.HWND]
    imm32.ImmGetDefaultIMEWnd.restype = wintypes.HWND
    ime = imm32.ImmGetDefaultIMEWnd(hwnd)
    if ime:
        status = _ime_query(ctypes, wintypes, user32, ime, _IMC_GETOPENSTATUS)
        mode = _ime_query(ctypes, wintypes, user32, ime, _IMC_GETCONVERSIONMODE)
        if status is not None:
            out["ime_open"] = bool(status)
        if mode is not None:
            out["ime_native_mode"] = bool(mode & _IME_CMODE_NATIVE)
    return out


def _ime_query(ctypes, wintypes, user32, ime, which: int) -> int | None:
    result = ctypes.c_size_t()
    user32.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                           wintypes.LPARAM, wintypes.UINT, wintypes.UINT,
                                           ctypes.POINTER(ctypes.c_size_t)]
    if not user32.SendMessageTimeoutW(ime, _WM_IME_CONTROL, which, 0, _SMTO_ABORTIFHUNG,
                                      200, ctypes.byref(result)):
        return None
    return int(result.value)
