"""ui.windows / ui.window on a Linux X11 desktop (EWMH, as every common
window manager speaks it; a bare X server without one still lists and
moves windows). On Wayland the compositor's own interface lists and
arranges them (wayland/compositor.py); picking and guarding stay here."""

from __future__ import annotations

import os
import time

from musegadget import focusguard, outcome, winalias
from musegadget.platforms.linux import xsession
from musegadget.platforms.linux.xsession import XError

TARGET = focusguard.Target()     # the window being worked on (input.* checks it)

ACTIONS = ("focus", "minimize", "maximize", "restore", "close", "move", "topmost", "untopmost")

SPECS = {
    "ui.windows": {
        "description": "List app windows on the desktop: id, title, pid, exe, class_name, state, visible rect (null when minimized), topmost, foreground.",
        "required": {},
        "optional": {},
    },
    "ui.window": {
        "description": (
            "Change a window found by title substring (or exe, or id/hwnd): focus (bring to "
            "front), minimize, maximize, restore, close (asks politely, like the "
            "X button), move (x/y and/or width/height of the visible frame, "
            "desktop pixels), topmost, untopmost."
        ),
        "required": {
            "action": {"type": "string", "description": "focus/minimize/maximize/restore/close/move/topmost/untopmost."},
        },
        "optional": {
            "title": {"type": "string", "description": "Window title substring (case-insensitive); "
                      "when no title contains it, the program's exe name, then an alias "
                      "(记事本 = a text editor; 浏览器 = any browser)."},
            "exe": {"type": "string", "description": "Program exe name (from /proc/<pid>/exe, e.g. thunar); "
                    "with title, the window of that program whose title contains it."},
            "hwnd": {"type": "integer", "description": "Exact window handle (the X window id), e.g. from ui.windows."},
            "id": {"type": "integer", "description": "Exact window id, e.g. from ui.windows (same as hwnd)."},
            "x": {"type": "integer", "description": "move: new left edge."},
            "y": {"type": "integer", "description": "move: new top edge."},
            "width": {"type": "integer", "description": "move: new width."},
            "height": {"type": "integer", "description": "move: new height."},
        },
    },
}

_SOURCE_PAGER = 2           # EWMH: requests from a pager/tool are obeyed, not second-guessed
_ADD, _REMOVE = 1, 0
_ICONIC = 3
_SETTLE_S = 0.15            # the window manager acts asynchronously


def _atom(d, name: str) -> int:
    return d.intern_atom(name)


def _prop(d, window, name: str):
    from Xlib import X
    try:
        p = window.get_full_property(_atom(d, name), X.AnyPropertyType)
    except Exception:
        return None
    return None if p is None else p.value


_WIDE = {b"A": "gb2312", b"B": "euc_jp", b"C": "euc_kr"}


def _decode_half(chunk: bytes, charset: str) -> str:
    if charset in _WIDE.values():
        return bytes(b | 0x80 for b in chunk).decode(charset, "replace")
    return chunk.decode("latin-1")


def decode_compound(data: bytes) -> str:
    """COMPOUND_TEXT (old X apps' WM_NAME: ISO 2022 switching between ASCII,
    Latin-1, GB2312, JIS, KSC and UTF-8 runs) as a str."""
    out, pos, left, right = [], 0, "latin-1", "latin-1"
    while pos < len(data):
        if data[pos] != 0x1B:
            end = data.find(b"\x1b", pos)
            end = len(data) if end < 0 else end
            run = data[pos:end]
            if left == "utf-8":
                out.append(run.decode("utf-8", "replace"))
            else:
                i = 0
                while i < len(run):         # alternate GL (left set) and GR (right set) stretches
                    high = run[i] >= 0x80
                    j = i
                    while j < len(run) and (run[j] >= 0x80) == high:
                        j += 1
                    out.append(_decode_half(run[i:j], right if high else left))
                    i = j
            pos = end
            continue
        seq = data[pos + 1:pos + 4]
        if seq[:2] == b"%G":
            left, pos = "utf-8", pos + 3
        elif seq[:2] == b"%@":
            left, pos = "latin-1", pos + 3
        elif seq[:1] == b"$" and seq[1:2] in (b"(", b")") and seq[2:3] in _WIDE:
            if seq[1:2] == b"(":
                left = _WIDE[seq[2:3]]
            else:
                right = _WIDE[seq[2:3]]
            pos += 4
        elif seq[:1] in (b"(", b"-") and len(seq) >= 2:
            if seq[:1] == b"(":
                left = "latin-1"
            else:
                right = "latin-1"
            pos += 3
        else:
            pos += 1
    return "".join(out)


def _title(d, window) -> str:
    for name in ("_NET_WM_VISIBLE_NAME", "_NET_WM_NAME"):
        value = _prop(d, window, name)
        if value:
            return value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)
    from Xlib import X
    try:
        p = window.get_full_property(_atom(d, "WM_NAME"), X.AnyPropertyType)
    except Exception:
        return ""
    if p is None:
        return ""
    value = p.value if isinstance(p.value, bytes) else str(p.value or "").encode("latin-1", "replace")
    if p.property_type == _atom(d, "COMPOUND_TEXT"):
        return decode_compound(value)
    if p.property_type == _atom(d, "UTF8_STRING"):
        return value.decode("utf-8", "replace")
    return value.decode("latin-1")


def _client_windows(d) -> list:
    root = d.screen().root
    ids = _prop(d, root, "_NET_CLIENT_LIST")
    if ids is not None:
        return [d.create_resource_object("window", int(i)) for i in ids]
    # No window manager: the mapped top-level windows with a name (override-redirect
    # ones are popups and the indicator's own overlay, never application windows).
    from Xlib import X
    out = []
    for child in root.query_tree().children:
        try:
            attrs = child.get_attributes()
            if attrs.map_state == X.IsViewable and not attrs.override_redirect and _title(d, child):
                out.append(child)
        except Exception:
            continue
    return out


def _active(d) -> int:
    value = _prop(d, d.screen().root, "_NET_ACTIVE_WINDOW")
    if value is not None and len(value):
        return int(value[0])
    focus = d.get_input_focus().focus
    return int(getattr(focus, "id", 0) or 0)


def _states(d, window) -> set:
    value = _prop(d, window, "_NET_WM_STATE")
    return {d.get_atom_name(int(a)) for a in value} if value is not None else set()


def frame_rect(x: int, y: int, width: int, height: int, extents) -> dict:
    """The visible frame from the client area and _NET_FRAME_EXTENTS (l, r, t, b)."""
    left, right, top, bottom = (list(extents) + [0, 0, 0, 0])[:4] if extents is not None else (0, 0, 0, 0)
    return {"left": x - left, "top": y - top,
            "width": width + left + right, "height": height + top + bottom}


def _rect(d, window) -> dict:
    geo = window.get_geometry()
    pos = window.translate_coords(d.screen().root, 0, 0)
    # translate_coords gives where the root is inside the window: negate it.
    return frame_rect(-pos.x, -pos.y, geo.width, geo.height,
                      _prop(d, window, "_NET_FRAME_EXTENTS"))


def _exe(pid: int | None) -> str:
    if not pid:
        return ""
    try:
        return os.path.basename(os.readlink(f"/proc/{pid}/exe"))
    except OSError:
        return ""


def describe(d, window, active: int) -> dict:
    states = _states(d, window)
    pid = _prop(d, window, "_NET_WM_PID")
    pid = int(pid[0]) if pid is not None and len(pid) else None
    try:
        wm_class = window.get_wm_class() or ("", "")
    except Exception:
        wm_class = ("", "")
    minimized = "_NET_WM_STATE_HIDDEN" in states
    maximized = {"_NET_WM_STATE_MAXIMIZED_VERT", "_NET_WM_STATE_MAXIMIZED_HORZ"} <= states
    return {
        "id": int(window.id),
        "title": _title(d, window),
        "pid": pid,
        "exe": _exe(pid),
        "class_name": wm_class[1] or "",
        "state": "minimized" if minimized else "maximized" if maximized else "normal",
        "rect": None if minimized else _rect(d, window),
        "topmost": "_NET_WM_STATE_ABOVE" in states,
        "foreground": int(window.id) == active,
    }


def _list(d) -> list[dict]:
    active = _active(d)
    out = []
    for w in _client_windows(d):
        try:
            item = describe(d, w, active)
        except Exception:
            continue        # closed while we looked
        if "_NET_WM_WINDOW_TYPE_DESKTOP" in {d.get_atom_name(int(a)) for a in
                                             (_prop(d, w, "_NET_WM_WINDOW_TYPE") or [])}:
            continue
        out.append(item)
    return out


def _wayland():
    from musegadget.platforms.linux import wayland
    return wayland if wayland.active() else None


def windows(params: dict) -> dict:
    wl = _wayland()
    if wl is not None:
        return {"windows": wl.windows()}
    return {"windows": xsession.run(_list)}


def _owner(d, window) -> int:
    """The window a dialog/popup is transient for, followed to the top (itself if none)."""
    current, seen = window, set()
    while len(seen) < 8:
        seen.add(int(current.id))
        try:
            parent = current.get_wm_transient_for()
        except Exception:
            parent = None
        if parent is None or int(parent.id) in seen or int(parent.id) == d.screen().root.id:
            break
        current = parent
    return int(current.id)


def guard_list(d) -> tuple[list[dict], dict | None]:
    """(windows front-most first, each with its owner; the active one)."""
    root = d.screen().root
    ids = _prop(d, root, "_NET_CLIENT_LIST_STACKING")
    stack = ([d.create_resource_object("window", int(i)) for i in ids]
             if ids is not None else _client_windows(d))
    active = _active(d)
    out, front = [], None
    for w in reversed(stack):            # stacking order is bottom to top
        try:
            item = describe(d, w, active)
            item["owner"] = _owner(d, w)
        except Exception:
            continue
        out.append(item)
        if item["foreground"]:
            front = item
    return out, front


def guard_state(x: int | None = None, y: int | None = None, window=None) -> dict:
    """What input.*'s check needs, read in one X round: the window in front, the window
    at (x, y), the target as it is now, and the window ``window`` names."""
    wl = _wayland()
    if wl is not None:
        items = [dict(i, owner=i["id"]) for i in wl.windows()]      # front-most first
        front = next((i for i in items if i["foreground"]), None)
        target_id = TARGET.get().get("id")
        state = {"front": front,
                 "target": next((i for i in items if i["id"] == target_id), None),
                 "under": focusguard.window_at(items, x, y) if x is not None else None}
        if window:
            state["wanted"] = pick(items, {"title": window})
        return state

    def go(d):
        items, front = guard_list(d)
        target_id = TARGET.get().get("id")
        state = {"front": front,
                 "target": next((i for i in items if i["id"] == target_id), None),
                 "under": focusguard.window_at(items, x, y) if x is not None else None}
        if window:
            state["wanted"] = pick(items, {"title": window})
        return state
    return xsession.run(go)


def check_click(x: int, y: int, window=None) -> dict | None:
    """focusguard's click rule on this desktop: XError when the point is not on the
    window being worked on (or ``window``); the window under the point otherwise."""
    try:
        state = guard_state(x, y, window)
    except XError:
        if window:
            raise
        return None
    if window:
        why = focusguard.wrong_window(x, y, state["under"], state["wanted"])
    else:
        why = focusguard.click_refusal(x, y, state["under"], state["target"] or {}, state["front"])
    if why:
        raise XError(why)
    return state["under"]


def check_typing(window=None) -> dict | None:
    """focusguard's typing rule: XError unless the window in front is the target
    (or ``window``); the window in front."""
    wl = _wayland()
    if wl is not None and not wl.can_list_windows():
        if window:
            raise XError(f"window={window!r} cannot be checked: {wl.backend().unavailable()}")
        return None                 # GNOME without a window list: nothing to check against
    state = guard_state(window=window)
    front = state["front"]
    if window:
        if not focusguard.same_program(front, state["wanted"]):
            raise XError(f"{state['wanted']['title']!r} is not in front ({focusguard.name(front)} "
                         "is); bring it to front with ui.window action=focus first")
        TARGET.remember(state["wanted"])
        return front
    why = focusguard.typing_refusal(front, state["target"] or {})
    if why:
        raise XError(why)
    return front


def remember_front() -> dict | None:
    """After a switch (alt+tab, super): the window now in front becomes the target."""
    try:
        front = guard_state()["front"]
    except XError:
        return None
    TARGET.remember(front)
    return front


def remember_at(x: int, y: int) -> None:
    try:
        TARGET.remember(guard_state(x, y)["under"])
    except XError:
        pass


def _exe_stem(exe) -> str:
    name = str(exe or "").strip().casefold().replace("\\", "/").rsplit("/", 1)[-1]
    return name[:-4] if name.endswith(".exe") else name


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
            raise XError("id must be a number") from None
        for item in items:
            if item["id"] == wid:
                return item
        raise XError(f"no window with id {wid}")
    has_title = isinstance(title, str) and bool(title.strip())
    if exe not in (None, ""):
        stem = _exe_stem(exe)       # as on Windows: Telegram.exe = telegram
        matches = [i for i in items if stem and _exe_stem(i.get("exe", "")) == stem]
        if has_title:
            matches = winalias.select(title, matches)
        if not matches:
            titled = f" titled like {title!r}" if has_title else ""
            raise XError(f"no window of program {exe!r}{titled}; ui.windows lists them")
    else:
        if not has_title:
            raise XError("give title or id (hwnd), or exe")
        matches = winalias.select(title, items)     # title substring, else 记事本 = Notepad
        if not matches:                             # else the program, as on Windows (evince)
            stem = _exe_stem(title)
            matches = [i for i in items if stem and _exe_stem(i.get("exe", "")) == stem]
        if not matches:
            raise XError(f"no window titled like {title!r}; ui.windows lists them")
    matches.sort(key=lambda i: (not i["foreground"], i["state"] == "minimized"))
    return matches[0]


def find_window(params: dict) -> dict:
    """For screen.capture window=: the window's description."""
    wl = _wayland()
    if wl is not None:
        return pick(wl.windows(), params)
    return xsession.run(lambda d: pick(_list(d), params))


def _message(d, window, name: str, data: list) -> None:
    from Xlib import X
    from Xlib.protocol import event
    ev = event.ClientMessage(window=window, client_type=_atom(d, name),
                             data=(32, (list(data) + [0] * 5)[:5]))
    d.screen().root.send_event(ev, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)


def _state(d, window, action: int, *names: str) -> None:
    first = _atom(d, names[0])
    second = _atom(d, names[1]) if len(names) > 1 else 0
    _message(d, window, "_NET_WM_STATE", [action, first, second, _SOURCE_PAGER])


def _focus(d, window) -> None:
    from Xlib import X
    _message(d, window, "_NET_ACTIVE_WINDOW", [_SOURCE_PAGER, X.CurrentTime, 0])
    if _prop(d, d.screen().root, "_NET_SUPPORTED") is None:
        window.map()
        window.configure(stack_mode=X.Above)
        window.set_input_focus(X.RevertToParent, X.CurrentTime)


def _close(d, window) -> None:
    if _prop(d, d.screen().root, "_NET_SUPPORTED") is not None:
        _message(d, window, "_NET_CLOSE_WINDOW", [0, _SOURCE_PAGER])
        return
    from Xlib import X
    from Xlib.protocol import event
    protocols = _prop(d, window, "WM_PROTOCOLS")
    delete = _atom(d, "WM_DELETE_WINDOW")
    if protocols is None or delete not in list(protocols):
        raise XError("this window cannot be asked to close (no window manager, no WM_DELETE_WINDOW)")
    ev = event.ClientMessage(window=window, client_type=_atom(d, "WM_PROTOCOLS"),
                             data=(32, [delete, X.CurrentTime, 0, 0, 0]))
    window.send_event(ev)


def _move(d, window, item: dict, params: dict) -> None:
    keys = ("x", "y", "width", "height")
    if all(params.get(k) is None for k in keys):
        raise XError("move needs x/y and/or width/height")
    if item["state"] == "maximized":
        _state(d, window, _REMOVE, "_NET_WM_STATE_MAXIMIZED_VERT", "_NET_WM_STATE_MAXIMIZED_HORZ")
    frame = item["rect"] or {"left": 0, "top": 0, "width": 0, "height": 0}
    extents = _prop(d, window, "_NET_FRAME_EXTENTS")
    left, right, top, bottom = (list(extents) + [0] * 4)[:4] if extents is not None else (0, 0, 0, 0)
    x = int(params["x"]) if params.get("x") is not None else frame["left"]
    y = int(params["y"]) if params.get("y") is not None else frame["top"]
    w = int(params["width"]) if params.get("width") is not None else frame["width"]
    h = int(params["height"]) if params.get("height") is not None else frame["height"]
    if w <= left + right or h <= top + bottom:
        raise XError("width/height too small")
    if _prop(d, d.screen().root, "_NET_SUPPORTED") is not None:
        flags = 1 | (0xF << 8) | (_SOURCE_PAGER << 12)      # NorthWest gravity: x/y are the frame's
        _message(d, window, "_NET_MOVERESIZE_WINDOW", [flags, x, y, w - left - right, h - top - bottom])
    else:
        window.configure(x=x, y=y, width=w, height=h)


_NEEDS_WM = ("minimize", "maximize", "restore", "topmost", "untopmost")


def act(d, item: dict, action: str, params: dict) -> None:
    if action in _NEEDS_WM and _prop(d, d.screen().root, "_NET_SUPPORTED") is None:
        error = XError(f"no window manager is running, so {action} has no effect; "
                       "focus, move and close still work")
        error.outcome_state = outcome.NOT_SENT      # nothing was asked of the desktop
        raise error
    window = d.create_resource_object("window", item["id"])
    if action == "focus":
        _focus(d, window)
    elif action == "minimize":
        _message(d, window, "WM_CHANGE_STATE", [_ICONIC])
    elif action == "maximize":
        _state(d, window, _ADD, "_NET_WM_STATE_MAXIMIZED_VERT", "_NET_WM_STATE_MAXIMIZED_HORZ")
    elif action == "restore":
        _state(d, window, _REMOVE, "_NET_WM_STATE_MAXIMIZED_VERT", "_NET_WM_STATE_MAXIMIZED_HORZ")
        if item["state"] == "minimized":
            _focus(d, window)
    elif action == "close":
        _close(d, window)
    elif action == "move":
        _move(d, window, item, params)
    elif action == "topmost":
        _state(d, window, _ADD, "_NET_WM_STATE_ABOVE")
    elif action == "untopmost":
        _state(d, window, _REMOVE, "_NET_WM_STATE_ABOVE")
    d.flush()


def window(params: dict) -> dict:
    action = str(params.get("action") or "").lower()
    if action not in ACTIONS:
        raise XError(f"action must be one of: {', '.join(ACTIONS)}")
    wl = _wayland()
    if wl is not None:
        item = pick(wl.windows(), params)
        outcome.sending()
        wl.act(item, action, params)
        return _after(item, action)

    def go(d):
        item = pick(_list(d), params)
        outcome.sending()
        act(d, item, action, params)
        return item

    item = xsession.run(go)
    return _after(item, action)


def _after(item: dict, action: str) -> dict:
    """ui.window's reply: the window as it is once the window manager acted."""
    if action in ("focus", "restore", "maximize"):
        TARGET.remember(item)
    time.sleep(_SETTLE_S)
    after = None
    if action != "close":
        after = next((w for w in windows({})["windows"] if w["id"] == item["id"]), None)
    result = {"action": action, "id": item["id"], "hwnd": item["id"], "title": item["title"],
              "exe": item.get("exe", "")}
    if action == "close":
        time.sleep(_SETTLE_S)
        result["closed"] = not any(w["id"] == item["id"] for w in windows({})["windows"])
    elif after is not None:
        result.update(state=after["state"], rect=after["rect"], foreground=after["foreground"],
                      topmost=after["topmost"])
    return result


OPERATIONS = {"ui.windows": windows, "ui.window": window}
