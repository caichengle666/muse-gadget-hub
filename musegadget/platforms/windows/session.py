"""The Windows session the daemon runs in, for ``device.health``, and
keeping that session's display awake.

GUI commands need an unlocked, connected desktop. When they fail (black
captures, SendInput blocked, empty UIA trees) the cause is usually here:
a locked screen, a disconnected remote-desktop session, or a DPI setup
that scales coordinates. ``facts()`` reports all of it so Muse can tell
which, and ``keep_awake()`` stops the display from sleeping (and the
idle lock that follows it) while the daemon runs, without sending keys.
"""

from __future__ import annotations

import logging
import os

log = logging.getLogger(__name__)

KEEP_AWAKE_ENV = "MUSE_GADGET_KEEP_AWAKE"
ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_DISPLAY_REQUIRED = 0x80000000, 0x1, 0x2
WTS_CONNECT_STATES = {0: "active", 1: "connected", 2: "connect_query", 3: "shadow",
                      4: "disconnected", 5: "idle", 6: "listen", 7: "reset",
                      8: "down", 9: "init"}
WTS_WINSTATION_NAME, WTS_CONNECT_STATE, WTS_CLIENT_PROTOCOL = 6, 8, 16
AWARENESS = {-1: "invalid", 0: "unaware", 1: "system", 2: "per_monitor"}


def session_kind(session_id: int, console_id: int, protocol: int | None,
                 remote_metric: bool) -> str:
    """console (the physical screen), rdp, or other (e.g. a vendor's remote session)."""
    if session_id == console_id and not remote_metric:
        return "console"
    if protocol == 2 or remote_metric:
        return "rdp"
    return "other"


def session_note(kind: str, state: str, locked: bool | None) -> str | None:
    """What a session's facts mean for GUI commands, if anything."""
    if state == "disconnected":
        return ("the session is disconnected: no desktop is drawn, so screen.capture is "
                "black and input does nothing until someone connects again")
    if locked:
        return ("the screen is locked (or a UAC prompt is up): GUI commands (capture, "
                "input, ui.*) do not work until it is cleared")
    if kind == "rdp":
        return ("a Remote Desktop session: closing the RDP window disconnects it and GUI "
                "commands stop working; to leave it running, use the menu item that hands "
                "the session to the console instead")
    return None


def keep_awake_wanted(environ=os.environ) -> bool:
    return str(environ.get(KEEP_AWAKE_ENV, "1")).strip().lower() not in ("0", "false", "no", "off")


_awake = False


def awake() -> bool:
    """Is keep_awake() holding the display on?"""
    return _awake


def keep_awake(on: bool = True) -> bool:
    """Keep the display (and system) awake from this thread until it ends or
    ``keep_awake(False)``; the state belongs to the calling thread."""
    global _awake
    if os.name != "nt":
        return False
    import ctypes
    flags = ES_CONTINUOUS | ((ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED) if on else 0)
    function = ctypes.windll.kernel32.SetThreadExecutionState
    function.argtypes = [ctypes.c_uint]
    function.restype = ctypes.c_uint
    ok = bool(function(flags))
    if not ok:
        log.warning("SetThreadExecutionState failed; the display may sleep")
    _awake = ok and on
    return _awake


def _wts_query(ctypes, wtsapi32, session_id: int, info_class: int):
    wtsapi32.WTSQuerySessionInformationW.argtypes = [
        ctypes.c_void_p, ctypes.c_uint, ctypes.c_int,
        ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint)]
    wtsapi32.WTSFreeMemory.argtypes = [ctypes.c_void_p]
    buffer = ctypes.c_void_p()
    size = ctypes.c_uint()
    if not wtsapi32.WTSQuerySessionInformationW(None, session_id, info_class,
                                                ctypes.byref(buffer), ctypes.byref(size)):
        return None
    try:
        if info_class == WTS_WINSTATION_NAME:
            return ctypes.wstring_at(buffer.value)
        if info_class == WTS_CLIENT_PROTOCOL:
            return ctypes.c_ushort.from_address(buffer.value).value
        return ctypes.c_int.from_address(buffer.value).value
    finally:
        wtsapi32.WTSFreeMemory(buffer)


def _input_desktop(ctypes) -> str | None:
    """Name of the desktop receiving input: Default when unlocked; None when
    it cannot be opened (lock screen, UAC prompt, disconnected session)."""
    user32 = ctypes.windll.user32
    user32.OpenInputDesktop.restype = ctypes.c_void_p
    user32.GetUserObjectInformationW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p,
                                                 ctypes.c_uint, ctypes.POINTER(ctypes.c_uint)]
    user32.CloseDesktop.argtypes = [ctypes.c_void_p]
    desktop = user32.OpenInputDesktop(0, False, 0x0001)     # DESKTOP_READOBJECTS
    if not desktop:
        return None
    try:
        name = ctypes.create_unicode_buffer(64)
        needed = ctypes.c_uint()
        if not user32.GetUserObjectInformationW(desktop, 2, name, ctypes.sizeof(name),
                                                ctypes.byref(needed)):   # UOI_NAME
            return None
        return name.value
    finally:
        user32.CloseDesktop(desktop)


def session_facts() -> dict:
    import ctypes
    kernel32, user32 = ctypes.windll.kernel32, ctypes.windll.user32
    session_id = ctypes.c_uint()
    kernel32.ProcessIdToSessionId(kernel32.GetCurrentProcessId(), ctypes.byref(session_id))
    session_id = session_id.value
    console_id = kernel32.WTSGetActiveConsoleSessionId()
    remote = bool(user32.GetSystemMetrics(0x1000))          # SM_REMOTESESSION
    name = protocol = state = None
    try:
        wtsapi32 = ctypes.windll.wtsapi32
        name = _wts_query(ctypes, wtsapi32, session_id, WTS_WINSTATION_NAME)
        protocol = _wts_query(ctypes, wtsapi32, session_id, WTS_CLIENT_PROTOCOL)
        state = _wts_query(ctypes, wtsapi32, session_id, WTS_CONNECT_STATE)
    except Exception as exc:
        log.debug("WTS query failed: %s", exc)
    kind = session_kind(session_id, console_id, protocol, remote)
    desktop = _input_desktop(ctypes)
    facts = {"id": session_id, "kind": kind, "name": name or "",
             "state": WTS_CONNECT_STATES.get(state, "unknown"),
             "input_desktop": desktop, "locked": desktop is None or desktop.lower() != "default"}
    note = session_note(kind, facts["state"], facts["locked"])
    if note:
        facts["note"] = note
    return facts


def dpi_facts() -> dict:
    import ctypes
    user32 = ctypes.windll.user32
    out: dict = {}
    try:
        dpi = user32.GetDpiForSystem()
        out = {"system_dpi": dpi, "scale_percent": round(dpi * 100 / 96)}
    except AttributeError:          # before Windows 10 1607
        pass
    try:
        user32.GetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        user32.GetAwarenessFromDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        context = user32.GetThreadDpiAwarenessContext()
        out["awareness"] = AWARENESS.get(user32.GetAwarenessFromDpiAwarenessContext(context), "unknown")
    except AttributeError:
        pass
    return out


def facts(uia_windows=None) -> dict:
    """session, dpi and uia facts for device.health; each part best effort."""
    out: dict = {}
    if os.name != "nt":
        return out
    for key, read in (("session", session_facts), ("dpi", dpi_facts)):
        try:
            out[key] = read()
        except Exception as exc:
            out[key] = {"error": f"{type(exc).__name__}: {exc}"}
    if uia_windows is not None:
        try:
            out["uia"] = {"top_level_windows": uia_windows()}
        except Exception as exc:
            out["uia"] = {"error": str(exc)}
    return out
