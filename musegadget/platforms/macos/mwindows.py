"""ui.windows / ui.window on macOS.

The list comes from CGWindowListCopyWindowInfo (front-most first, normal layer
only); titles need the Screen Recording permission (without it macOS leaves them
empty and the program name stands in). Actions go through System Events
(Accessibility): raise, minimize, restore, close button, position and size.
macOS has no "always on top" for another program's window, so topmost is refused.

The window being worked on (TARGET) is kept the same way as on Windows and Linux,
so input.keyboard refuses to type into a window that came to the front by itself.
"""

from __future__ import annotations

import os
import time

from musegadget import focusguard, outcome, winalias
from musegadget.platforms.macos import macsession
from musegadget.platforms.macos.macsession import MacError

TARGET = focusguard.Target()
ACTIONS = ("focus", "minimize", "maximize", "restore", "close", "move", "topmost", "untopmost")
SETTLE_S = 0.15            # as winmgr on Windows: the window has moved or come forward

SPECS = {
    "ui.windows": {
        "description": ("List app windows on the Mac desktop, front-most first: id, title, pid, exe "
                        "(program name as the Mac shows it, maybe localized), app (the program's own bundle "
                        "name, e.g. TextEdit), class_name (bundle id), state, visible rect in points, "
                        "foreground. Minimized windows and other Spaces are not listed."),
        "required": {},
        "optional": {},
    },
    "ui.window": {
        "description": (
            "Change a window found by title substring (or exe = program name, or id): focus "
            "(bring to front), minimize, maximize (fill the screen's visible area, not full "
            "screen), restore (un-minimize; a minimized window is found by title), close "
            "(its close button), move (x/y and/or width/height, points)."),
        "required": {
            "action": {"type": "string", "description": "focus/minimize/maximize/restore/close/move."},
        },
        "optional": {
            "title": {"type": "string", "description": "Window title substring (case-insensitive); "
                      "when no title contains it, the program name (Safari, TextEdit), then an alias "
                      "(记事本 = TextEdit; 浏览器 = any browser)."},
            "exe": {"type": "string", "description": "Program name as ui.windows shows it (Safari), its "
                    "app name or bundle id; "
                    "with title, the window of that program whose title contains it."},
            "hwnd": {"type": "integer", "description": "Exact window id from ui.windows."},
            "id": {"type": "integer", "description": "Exact window id from ui.windows (same as hwnd)."},
            "x": {"type": "integer", "description": "move: new left edge."},
            "y": {"type": "integer", "description": "move: new top edge."},
            "width": {"type": "integer", "description": "move: new width."},
            "height": {"type": "integer", "description": "move: new height."},
        },
    },
}


# --- listing --------------------------------------------------------------------

def _is_app_window(info: dict) -> bool:
    if int(info.get("kCGWindowLayer", 0) or 0) != 0:
        return False                    # menu bar, Dock, overlays
    if float(info.get("kCGWindowAlpha", 1) or 0) <= 0:
        return False
    bounds = info.get("kCGWindowBounds") or {}
    return int(bounds.get("Width", 0)) >= 2 and int(bounds.get("Height", 0)) >= 2


def front_pid(infos=None) -> int | None:
    """The pid of the program in front: the owner of the top-most normal window.

    NSWorkspace.frontmostApplication is only refreshed by notifications delivered on
    a running NSRunLoop; the daemon has none, so it keeps answering with whatever was
    in front when it started. CGWindowList is read from the window server on every
    call and lists windows front to back, so its first normal window is the front."""
    if infos is None:
        q = macsession.quartz()
        infos = q.CGWindowListCopyWindowInfo(
            q.kCGWindowListOptionOnScreenOnly | q.kCGWindowListExcludeDesktopElements,
            q.kCGNullWindowID) or []
    own = os.getpid()
    for raw in infos:
        info = dict(raw)
        pid = int(info.get("kCGWindowOwnerPID", 0) or 0)
        if pid and pid != own and _is_app_window(info):
            return pid
    return None


_front_pid = front_pid


@macsession.pooled
def _bundle_ids(pids=()) -> dict:
    """pid -> bundle id of every running program.

    runningApplications is, like frontmostApplication, only refreshed on a run loop,
    so a program started after the daemon is looked up by its pid instead."""
    ak = None
    out = {}
    try:
        ak = macsession.appkit()
        for a in ak.NSWorkspace.sharedWorkspace().runningApplications() or []:
            out[int(a.processIdentifier())] = str(a.bundleIdentifier() or "")
    except Exception:
        pass
    for pid in pids:
        if pid in out or ak is None:
            continue
        try:
            app = ak.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
            out[pid] = str(app.bundleIdentifier() or "") if app is not None else ""
        except Exception:
            out[pid] = ""
    return out


_APP_NAMES: dict[int, tuple[float, str, str]] = {}      # pid -> (when read, name, bundle path)
APP_NAME_TTL_S = 60.0


def _bundle_names(pids=(), clock=time.monotonic) -> dict:
    """pid -> the program's own (not localized) name: its bundle's file name without
    .app ("TextEdit", "Google Chrome"), "" when it has no bundle. The window list names
    programs in the Mac's language (文本编辑, 访达), which the aliases do not know."""
    out = {}
    now = clock()
    ak = None
    for pid in pids:
        cached = _APP_NAMES.get(pid)
        if cached and now - cached[0] < APP_NAME_TTL_S:
            out[pid] = cached[1]
            continue
        name = path = ""
        try:
            ak = ak or macsession.appkit()
            app = ak.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
            url = app.bundleURL() if app is not None else None
            if url is not None:
                path = str(url.path() or "")
                name = str(url.lastPathComponent() or "")
                if name.lower().endswith(".app"):
                    name = name[:-4]
        except Exception:
            pass
        if len(_APP_NAMES) > 500:
            _APP_NAMES.clear()
        _APP_NAMES[pid] = (now, name, path)
        out[pid] = name
    return out


def bundle_path(pid: int) -> str:
    """The program's .app path ("" when unknown), read with its name."""
    if pid not in _APP_NAMES:
        _bundle_names({pid})
    return (_APP_NAMES.get(pid) or (0, "", ""))[2]


def describe(info: dict, front_pid: int | None, seen_front: set, bundles: dict,
             names: dict | None = None) -> dict | None:
    """One CGWindowList entry as the item every platform's ui.windows returns."""
    if not _is_app_window(info):
        return None
    bounds = info.get("kCGWindowBounds") or {}
    width, height = int(bounds.get("Width", 0)), int(bounds.get("Height", 0))
    pid = int(info.get("kCGWindowOwnerPID", 0) or 0)
    owner = str(info.get("kCGWindowOwnerName") or "")
    foreground = pid == front_pid and pid not in seen_front
    if foreground:
        seen_front.add(pid)
    return {
        "id": int(info.get("kCGWindowNumber", 0) or 0),
        "title": str(info.get("kCGWindowName") or ""),
        "pid": pid,
        "exe": owner,
        "app": (names or {}).get(pid, "") or owner,
        "class_name": bundles.get(pid, ""),
        "state": "normal",
        "rect": {"left": int(bounds.get("X", 0)), "top": int(bounds.get("Y", 0)),
                 "width": width, "height": height},
        "topmost": False,
        "foreground": foreground,
        "owner": pid,
    }


@macsession.pooled
def _list() -> list[dict]:
    q = macsession.quartz()
    infos = q.CGWindowListCopyWindowInfo(
        q.kCGWindowListOptionOnScreenOnly | q.kCGWindowListExcludeDesktopElements, q.kCGNullWindowID) or []
    infos = [dict(i) for i in infos]
    own = os.getpid()
    infos = [i for i in infos if int(i.get("kCGWindowOwnerPID", 0) or 0) != own]
    front, seen = front_pid(infos), set()
    pids = {int(i.get("kCGWindowOwnerPID", 0) or 0) for i in infos}
    bundles = _bundle_ids(pids)
    names = _bundle_names(pids)
    out = []
    for info in infos:
        item = describe(dict(info), front, seen, bundles, names)
        if item is not None:
            out.append(item)
    return out


def _brief(item: dict) -> dict:
    return {k: v for k, v in item.items() if k != "owner"}


def windows(_params: dict) -> dict:
    items = _list()
    result = {"windows": [_brief(i) for i in items], "count": len(items)}
    if items and not any(i["title"] for i in items) and macsession.screen_recording() is False:
        result["note"] = ("window titles are hidden until Screen Recording is allowed: "
                          + macsession.SCREEN_HINT)
    return result


# --- picking --------------------------------------------------------------------

def _stem(exe) -> str:
    name = str(exe or "").strip().casefold().rsplit("/", 1)[-1]
    return name[:-4] if name.endswith(".app") else name


PROGRAM_KEYS = ("exe", "app", "class_name")     # localized name, bundle name, bundle id


def program_stems(item: dict) -> set:
    """Every name the window's program goes by: the localized one the window list
    shows (文本编辑), its bundle's (TextEdit) and its bundle id (com.apple.TextEdit)."""
    return {_stem(item.get(k)) for k in PROGRAM_KEYS} - {""}


def same_program(item: dict, name) -> bool:
    stem = _stem(name)
    return bool(stem) and stem in program_stems(item)


def select(query: str, items: list[dict]) -> list[dict]:
    """winalias.select's steps (title, then program name, then alias) with every name of
    the window's program: the localized one the window list shows, its bundle name and
    its bundle id. A title match is refused when any of them is a rival program."""
    wanted = str(query or "").strip()
    if not wanted:
        return []

    def names(item):
        return [str(item.get(k) or "") for k in PROGRAM_KEYS if item.get(k)] or [""]
    found = [i for i in items if all(winalias.plain(wanted, i.get("title") or "", p) for p in names(i))]
    if found:
        return found
    found = [i for i in items if same_program(i, wanted)]
    if found:
        return found
    return [i for i in items if any(winalias.matches(wanted, i.get("title") or "", p) for p in names(i))]


def match(query: str, items: list[dict]) -> list[dict]:
    """Windows ``query`` names (an id, a title, a program or an alias), front-most first."""
    wid = winalias.as_hwnd(query)
    if wid:
        return [i for i in items if i["id"] == wid]
    found = select(str(query or ""), items)
    return sorted(found, key=lambda i: not i.get("foreground"))


def pick(items: list[dict], params: dict) -> dict:
    """The window params name by id/hwnd, exe (and title) or title (front-most first)."""
    wid, title, exe = params.get("id"), params.get("title"), params.get("exe")
    if wid is None:
        wid = params.get("hwnd")
    if wid is None and not exe and isinstance(title, str) and title.strip().isdigit():
        wid = int(title)
    if wid is not None:
        try:
            wid = int(wid)
        except (TypeError, ValueError):
            raise MacError("id must be a number") from None
        for item in items:
            if item["id"] == wid:
                return item
        raise MacError(f"no window with id {wid}")
    has_title = isinstance(title, str) and bool(title.strip())
    if exe not in (None, ""):
        matches = [i for i in items if same_program(i, exe)]
        if has_title:
            matches = select(title, matches)
        if not matches:
            titled = f" titled like {title!r}" if has_title else ""
            raise MacError(f"no window of program {exe!r}{titled}; ui.windows lists them")
    else:
        if not has_title:
            raise MacError("give title or id (hwnd), or exe")
        matches = select(title, items)
        if not matches:
            matches = [i for i in items if same_program(i, title)]
        if not matches:
            raise MacError(f"no window titled like {title!r}; ui.windows lists them")
    matches.sort(key=lambda i: not i["foreground"])
    return matches[0]


def find_window(params: dict) -> dict:
    return pick(_list(), params)


# --- the window being worked on -------------------------------------------------

def guard_state(x: int | None = None, y: int | None = None, window=None) -> dict:
    items = _list()
    front = next((i for i in items if i["foreground"]), None)
    target_id = TARGET.get().get("id")
    state = {"front": front,
             "target": next((i for i in items if i["id"] == target_id), None),
             "under": focusguard.window_at(items, x, y) if x is not None else None}
    if window:
        state["wanted"] = pick(items, {"title": window})
    return state


def check_click(x: int, y: int, window=None) -> dict | None:
    try:
        state = guard_state(x, y, window)
    except MacError:
        if window:
            raise
        return None
    if window:
        why = focusguard.wrong_window(x, y, state["under"], state["wanted"])
    else:
        why = focusguard.click_refusal(x, y, state["under"], state["target"] or {}, state["front"])
    if why:
        raise MacError(why)
    return state["under"]


def check_typing(window=None) -> dict | None:
    state = guard_state(window=window)
    front = state["front"]
    if window:
        if not focusguard.same_program(front, state["wanted"]):
            raise MacError(f"{state['wanted']['title']!r} is not in front ({focusguard.name(front)} "
                           "is); bring it to front with ui.window action=focus first")
        TARGET.remember(state["wanted"])
        return front
    why = focusguard.typing_refusal(front, state["target"] or {})
    if why:
        raise MacError(why)
    return front


def remember_front() -> dict | None:
    try:
        front = guard_state()["front"]
    except MacError:
        return None
    TARGET.remember(front)
    return front


def remember_at(x: int, y: int) -> None:
    try:
        TARGET.remember(guard_state(x, y)["under"])
    except MacError:
        pass


# --- actions (System Events) ----------------------------------------------------

# argv: pid, title, action, x, y, width, height ("" = keep), then the window's
# left, top, width, height as CGWindowList reported them. The window acted on is
# the one at that place and size (the title must match too when both are known);
# when none is, the script refuses: acting on "the program's first window" could
# close a different document.
ACT_SCRIPT = r'''
on near(a, b)
    return ((a - b) <= 2) and ((b - a) <= 2)
end near

on run argv
    set thePid to (item 1 of argv) as integer
    set theTitle to item 2 of argv
    set theAction to item 3 of argv
    set wantX to (item 8 of argv) as integer
    set wantY to (item 9 of argv) as integer
    set wantW to (item 10 of argv) as integer
    set wantH to (item 11 of argv) as integer
    tell application "System Events"
        set p to first process whose unix id is thePid
        set w to missing value
        set placed to missing value
        repeat with cand in (windows of p)
            try
                set {cx, cy} to position of cand
                set {cw, ch} to size of cand
                if my near(cx, wantX) and my near(cy, wantY) and my near(cw, wantW) and my near(ch, wantH) then
                    if theTitle is "" or (name of cand as text) is theTitle then
                        set w to contents of cand
                        exit repeat
                    end if
                    if placed is missing value then set placed to contents of cand
                end if
            end try
        end repeat
        if w is missing value and placed is not missing value and theTitle is not "" then
            -- same place and size, title changed since the listing (a page loaded): still that window
            set w to placed
        end if
        if w is missing value then error "the window is gone or has moved since it was listed; ui.windows again"
        if theAction is "focus" then
            set frontmost of p to true
            perform action "AXRaise" of w
        else if theAction is "minimize" then
            set value of attribute "AXMinimized" of w to true
        else if theAction is "restore" then
            set value of attribute "AXMinimized" of w to false
            set frontmost of p to true
            perform action "AXRaise" of w
        else if theAction is "close" then
            click (first button of w whose subrole is "AXCloseButton")
        else if theAction is "move" then
            set {px, py} to position of w
            set {sw, sh} to size of w
            if item 4 of argv is not "" then set px to (item 4 of argv) as integer
            if item 5 of argv is not "" then set py to (item 5 of argv) as integer
            if item 6 of argv is not "" then set sw to (item 6 of argv) as integer
            if item 7 of argv is not "" then set sh to (item 7 of argv) as integer
            set position of w to {px, py}
            set size of w to {sw, sh}
        end if
    end tell
    return "ok"
end run
'''

# A minimized window is not in the on-screen list: find it by title in every program.
# argv: title substring. Returns "pid<TAB>title" of the window restored.
RESTORE_SCRIPT = r'''
on run argv
    set wanted to item 1 of argv
    tell application "System Events"
        repeat with p in (processes whose background only is false)
            repeat with w in (windows of p)
                try
                    if (value of attribute "AXMinimized" of w) is true then
                        set t to name of w as text
                        ignoring case
                            set hit to (t contains wanted) or ((name of p as text) contains wanted)
                        end ignoring
                        if hit then
                            set value of attribute "AXMinimized" of w to false
                            set frontmost of p to true
                            perform action "AXRaise" of w
                            return ((unix id of p) as text) & tab & t
                        end if
                    end if
                end try
            end repeat
        end repeat
    end tell
    error "no minimized window titled like " & wanted
end run
'''


MENU_BAR_PT = 25         # when no NSScreen describes the main display (fallback only)


@macsession.pooled
def _visible_frame(item: dict) -> dict:
    """The visible area (no menu bar or Dock) of the display the window is on, in points.
    The displays come from CoreGraphics (macsession.displays): NSScreen's list is only
    refreshed by AppKit's run loop, which the daemon does not run, so it goes stale when a
    display is plugged in, removed or rearranged. The matching NSScreen gives only the menu
    bar and Dock insets, when it still describes that display."""
    displays = macsession.displays()
    if not displays:
        raise MacError("no screen found")
    rect = item.get("rect") or {"left": 0, "top": 0, "width": 1, "height": 1}
    cx, cy = rect["left"] + rect["width"] / 2, rect["top"] + rect["height"] / 2
    best = next((d for d in displays if d["left"] <= cx < d["left"] + d["width"]
                 and d["top"] <= cy < d["top"] + d["height"]), displays[0])
    left, top, right, bottom = _insets(best, main=best is displays[0])
    return {"left": int(best["left"] + left), "top": int(best["top"] + top),
            "width": int(best["width"] - left - right), "height": int(best["height"] - top - bottom)}


def _screen_number(screen) -> int | None:
    try:
        number = screen.deviceDescription().get("NSScreenNumber")
        return None if number is None else int(number)
    except Exception:
        return None


def _insets(display: dict, main: bool) -> tuple[float, float, float, float]:
    """(left, top, right, bottom) the menu bar and Dock take on ``display``."""
    try:
        for screen in list(macsession.appkit().NSScreen.screens() or []):
            f, v = screen.frame(), screen.visibleFrame()
            number = _screen_number(screen)
            if (number is None or number == display.get("id")) and \
                    int(f.size.width) == display["width"] and int(f.size.height) == display["height"]:
                return (v.origin.x - f.origin.x,
                        (f.origin.y + f.size.height) - (v.origin.y + v.size.height),
                        (f.origin.x + f.size.width) - (v.origin.x + v.size.width),
                        v.origin.y - f.origin.y)
    except Exception:
        pass
    return (0, MENU_BAR_PT if main else 0, 0, 0)


@macsession.pooled
def _activate(pid: int) -> None:
    try:
        ak = macsession.appkit()
        app = ak.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if app is not None:
            app.activateWithOptions_(ak.NSApplicationActivateIgnoringOtherApps)
    except Exception:
        pass


def act(item: dict, action: str, params: dict, osascript=None) -> None:
    run = osascript or macsession.osascript
    keep = ["", "", "", ""]
    if action == "maximize":
        frame = _visible_frame(item)
        action, keep = "move", [frame["left"], frame["top"], frame["width"], frame["height"]]
    elif action == "move":
        keep = ["" if params.get(k) is None else int(params[k]) for k in ("x", "y", "width", "height")]
        if keep == ["", "", "", ""]:
            raise MacError("move needs x/y and/or width/height")
    outcome.sending()
    if action == "focus":
        _activate(item["pid"])
    rect = item.get("rect") or {}
    if not rect:
        raise MacError("the window has no place on screen (minimized?); restore it first")
    run(ACT_SCRIPT, [item["pid"], item.get("title") or "", action, *keep,
                     rect["left"], rect["top"], rect["width"], rect["height"]])


def window(params: dict, osascript=None) -> dict:
    action = str(params.get("action") or "").lower()
    if action not in ACTIONS:
        raise MacError(f"action must be one of: {', '.join(ACTIONS[:6])}")
    if action in ("topmost", "untopmost"):
        raise MacError("macOS cannot keep another program's window on top")
    macsession.need_accessibility("ui.window")
    try:
        item = find_window(params)
    except MacError:
        if action != "restore" or not params.get("title"):
            raise
        outcome.sending()
        found = (osascript or macsession.osascript)(RESTORE_SCRIPT, [str(params["title"])])
        pid, _, title = found.partition("\t")
        time.sleep(SETTLE_S)
        front = remember_front()
        return {"action": action, "window": {"title": title, "pid": int(pid or 0)},
                "foreground": _brief(front) if front else None}
    act(item, action, params, osascript)
    time.sleep(SETTLE_S)
    result = {"action": action, "window": _brief(item)}
    if action in ("focus", "restore", "maximize", "move"):
        front = remember_front()
        if front:
            result["foreground"] = _brief(front)
    return result


OPERATIONS = {"ui.windows": windows, "ui.window": window}
