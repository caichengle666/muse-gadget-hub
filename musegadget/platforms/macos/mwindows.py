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

import time

from musegadget import focusguard, outcome, winalias
from musegadget.platforms.macos import macsession
from musegadget.platforms.macos.macsession import MacError

TARGET = focusguard.Target()
ACTIONS = ("focus", "minimize", "maximize", "restore", "close", "move", "topmost", "untopmost")
SETTLE_S = 0.25

SPECS = {
    "ui.windows": {
        "description": ("List app windows on the Mac desktop, front-most first: id, title, pid, exe "
                        "(program name), class_name (bundle id), state, visible rect in points, "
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
            "exe": {"type": "string", "description": "Program name as ui.windows shows it (Safari); "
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

def _front_pid() -> int | None:
    try:
        app = macsession.appkit().NSWorkspace.sharedWorkspace().frontmostApplication()
        return int(app.processIdentifier()) if app is not None else None
    except MacError:
        raise
    except Exception:
        return None


def _bundle_ids() -> dict:
    """pid -> bundle id of every running program (one AppKit call)."""
    try:
        apps = macsession.appkit().NSWorkspace.sharedWorkspace().runningApplications()
        return {int(a.processIdentifier()): str(a.bundleIdentifier() or "") for a in apps}
    except Exception:
        return {}


def describe(info: dict, front_pid: int | None, seen_front: set, bundles: dict) -> dict | None:
    """One CGWindowList entry as the item every platform's ui.windows returns."""
    if int(info.get("kCGWindowLayer", 0) or 0) != 0:
        return None                     # menu bar, Dock, overlays
    if float(info.get("kCGWindowAlpha", 1) or 0) <= 0:
        return None
    bounds = info.get("kCGWindowBounds") or {}
    width, height = int(bounds.get("Width", 0)), int(bounds.get("Height", 0))
    if width < 2 or height < 2:
        return None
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
        "class_name": bundles.get(pid, ""),
        "state": "normal",
        "rect": {"left": int(bounds.get("X", 0)), "top": int(bounds.get("Y", 0)),
                 "width": width, "height": height},
        "topmost": False,
        "foreground": foreground,
        "owner": pid,
    }


def _list() -> list[dict]:
    q = macsession.quartz()
    infos = q.CGWindowListCopyWindowInfo(
        q.kCGWindowListOptionOnScreenOnly | q.kCGWindowListExcludeDesktopElements, q.kCGNullWindowID) or []
    front, seen, bundles = _front_pid(), set(), _bundle_ids()
    out = []
    for info in infos:
        item = describe(dict(info), front, seen, bundles)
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
        stem = _stem(exe)
        matches = [i for i in items if stem and stem in (_stem(i.get("exe")), _stem(i.get("class_name")))]
        if has_title:
            matches = winalias.select(title, matches)
        if not matches:
            titled = f" titled like {title!r}" if has_title else ""
            raise MacError(f"no window of program {exe!r}{titled}; ui.windows lists them")
    else:
        if not has_title:
            raise MacError("give title or id (hwnd), or exe")
        matches = winalias.select(title, items)
        if not matches:
            stem = _stem(title)
            matches = [i for i in items if stem and _stem(i.get("exe")) == stem]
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

# argv: pid, title ("" = the program's first window), action, x, y, width, height ("" = keep).
ACT_SCRIPT = r'''
on run argv
    set thePid to (item 1 of argv) as integer
    set theTitle to item 2 of argv
    set theAction to item 3 of argv
    tell application "System Events"
        set p to first process whose unix id is thePid
        set w to missing value
        if theTitle is not "" then
            repeat with cand in (windows of p)
                if (name of cand as text) is theTitle then
                    set w to contents of cand
                    exit repeat
                end if
            end repeat
        end if
        if w is missing value then
            if (count of windows of p) is 0 then error "the program has no window"
            set w to window 1 of p
        end if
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


def _visible_frame(item: dict) -> dict:
    """The visible area (no menu bar or Dock) of the screen the window is on, in points."""
    ak = macsession.appkit()
    screens = list(ak.NSScreen.screens() or [])
    if not screens:
        raise MacError("no screen found")
    main_height = screens[0].frame().size.height
    rect = item.get("rect") or {"left": 0, "top": 0, "width": 1, "height": 1}
    cx, cy = rect["left"] + rect["width"] / 2, rect["top"] + rect["height"] / 2
    best = screens[0]
    for s in screens:
        f = s.frame()
        top = main_height - (f.origin.y + f.size.height)
        if f.origin.x <= cx < f.origin.x + f.size.width and top <= cy < top + f.size.height:
            best = s
            break
    v = best.visibleFrame()
    return {"left": int(v.origin.x), "top": int(main_height - (v.origin.y + v.size.height)),
            "width": int(v.size.width), "height": int(v.size.height)}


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
    run(ACT_SCRIPT, [item["pid"], item.get("title") or "", action, *keep])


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
