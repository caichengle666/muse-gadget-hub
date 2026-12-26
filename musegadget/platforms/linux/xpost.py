"""``input.post`` on a Linux X11 desktop: input to a window without bringing it
to the front or moving the real pointer, as on Windows (background.py).

The events go straight to the window with XSendEvent: button and motion
events to the deepest child under the point, key events to the window.
The real pointer, keyboard focus and stacking order are untouched.

Honest limits: the X server marks such events as synthetic (send_event),
and many programs ignore them: GTK 3/4, Qt 5/6 and browsers read input
through XInput2 and drop core events sent this way; xterm drops them unless
allowSendEvents is on. Old Xt/Motif/Tk programs, many games' launchers, Wine
windows and SDL/GLFW programs often take them. ``window_changed`` says
whether the window looked different afterwards, so the caller knows.
Wayland has no equivalent (the command is not offered there).
"""

from __future__ import annotations

import time

from musegadget import raw_input
from musegadget.platforms.linux import xinput, xsession, xwindows
from musegadget.platforms.linux.xsession import XError

ACTIONS = ("click", "double", "right", "middle", "move", "down", "up", "scroll", "text", "keys")
MAX_TEXT_CHARS = 5000
MAX_SCROLL = 50
VERIFY_WAIT_S = 0.15
CHANGED_DIFF = 0.5
CLICK_GAP_S = 0.03

# X core masks
SHIFT, LOCK, CONTROL, MOD1, MOD4 = 1, 2, 4, 8, 64
BUTTON_MASKS = {1: 1 << 8, 2: 1 << 9, 3: 1 << 10, 4: 1 << 11, 5: 1 << 12}
MODIFIER_MASKS = {0xFFE1: SHIFT, 0xFFE2: SHIFT, 0xFFE3: CONTROL, 0xFFE4: CONTROL,
                  0xFFE9: MOD1, 0xFFEA: MOD1, 0xFFEB: MOD4, 0xFFEC: MOD4, 0xFFE7: MOD4, 0xFFE8: MOD4}

SPECS = {
    "input.post": {
        "description": (
            "Input to a window without bringing it to the front or moving the real "
            "mouse/keyboard (X11 synthetic events, XSendEvent). Actions: click, double, right, "
            "middle, move, down, up, scroll, text, keys. x/y are desktop pixels (the window may "
            "be covered). Many programs (GTK3/4, Qt5/6, browsers) ignore synthetic events; "
            "window_changed tells whether the window changed."
        ),
        "required": {"action": {"type": "string", "description": "click/double/right/middle/move/down/up/scroll/text/keys."}},
        "optional": {
            "window": {"type": "string", "description": "Target window (title substring, program or id). Required unless ref or x/y is given."},
            "x": {"type": "integer", "description": "Desktop x."},
            "y": {"type": "integer", "description": "Desktop y."},
            "ref": {"type": "integer", "description": "A ref from ui.find/ui.tree/screen.ocr/screen.find_image instead of x/y."},
            "text": {"type": "string", "description": "text: characters to send (any language)."},
            "keys": {"type": "string", "description": "keys: key or combo, e.g. enter, ctrl+s."},
            "notches": {"type": "integer", "description": "scroll: + up, - down. Default -3."},
            "verify": {"type": "boolean", "description": "Compare the window before and after (window_changed). Default true."},
            "scale": {"type": "number", "description": "screen.capture scale, if x/y are image pixels."},
            "origin_x": {"type": "integer", "description": "screen.capture origin.x."},
            "origin_y": {"type": "integer", "description": "screen.capture origin.y."},
        },
    },
}

NOTE = ("sent as synthetic X events: GTK3/4, Qt5/6 and browser windows usually ignore them "
        "(window_changed=false); use input.mouse/input.keyboard (brings the window to front) "
        "or ui.act for those")


# ---------------------------------------------------------------------------
# Pure event planning (tested without an X server)
# ---------------------------------------------------------------------------

def mouse_plan(action: str, notches: int = -3) -> list[tuple[str, int]]:
    """[(kind, button)] for a mouse action: kind is press/release/motion."""
    if action == "move":
        return [("motion", 0)]
    button = {"right": 3, "middle": 2}.get(action, 1)
    if action == "scroll":
        wheel = 4 if notches > 0 else 5
        count = max(1, min(abs(int(notches)), MAX_SCROLL))
        return [("motion", 0)] + [step for _ in range(count)
                                  for step in (("press", wheel), ("release", wheel))]
    if action == "down":
        return [("motion", 0), ("press", button)]
    if action == "up":
        return [("motion", 0), ("release", button)]
    clicks = 2 if action == "double" else 1
    return [("motion", 0)] + [step for _ in range(clicks)
                              for step in (("press", button), ("release", button))]


def state_for(kind: str, button: int, held: int = 0) -> int:
    """The state field: buttons already down (a release carries its own button)."""
    state = held
    if kind == "release" and button in BUTTON_MASKS:
        state |= BUTTON_MASKS[button]
    return state


def combo_plan(keysyms: list[int]) -> tuple[int, list[int]]:
    """(modifier mask, the non-modifier keysyms) for a combo like ctrl+shift+s."""
    mask, rest = 0, []
    for keysym in keysyms:
        if keysym in MODIFIER_MASKS:
            mask |= MODIFIER_MASKS[keysym]
        else:
            rest.append(keysym)
    return mask, rest


def mean_change(before, after) -> float:
    if before is None or after is None or before.size != after.size:
        return 255.0
    from PIL import ImageChops, ImageStat
    return float(ImageStat.Stat(ImageChops.difference(before.convert("L"), after.convert("L"))).mean[0])


# ---------------------------------------------------------------------------
# X side
# ---------------------------------------------------------------------------

def deepest_child(d, top, x: int, y: int):
    """(window, (x, y) inside it) for the deepest mapped child of ``top`` under the root point."""
    root = d.screen().root
    window = top
    for _ in range(32):
        reply = window.translate_coords(root, x, y)
        child = reply.child
        if not child or int(getattr(child, "id", child) or 0) == 0:
            return window, (reply.x, reply.y)
        window = child if hasattr(child, "id") else d.create_resource_object("window", int(child))
    reply = window.translate_coords(root, x, y)
    return window, (reply.x, reply.y)


def _button_event(d, kind: str, window, button: int, local, root_xy, state: int):
    from Xlib import X
    from Xlib.protocol import event
    cls = {"press": event.ButtonPress, "release": event.ButtonRelease,
           "motion": event.MotionNotify}[kind]
    return cls(time=X.CurrentTime, root=d.screen().root, window=window, same_screen=1,
               child=X.NONE, root_x=int(root_xy[0]), root_y=int(root_xy[1]),
               event_x=int(local[0]), event_y=int(local[1]), state=state,
               detail=button if kind != "motion" else 0)


def _crossing_event(d, window, local, root_xy):
    """EnterNotify: many toolkits (Tk, Xt/Motif) act on a release only over a widget
    the pointer entered."""
    from Xlib import X
    from Xlib.protocol import event
    return event.EnterNotify(time=X.CurrentTime, root=d.screen().root, window=window,
                             child=X.NONE, root_x=int(root_xy[0]), root_y=int(root_xy[1]),
                             event_x=int(local[0]), event_y=int(local[1]), state=0,
                             detail=X.NotifyAncestor, mode=X.NotifyNormal, flags=0x03)


def _focus_event(window):
    """FocusIn for the window: a toolkit that drops keys while it thinks it has no
    focus (Tk) takes them. The real input focus does not move."""
    from Xlib import X
    from Xlib.protocol import event
    return event.FocusIn(window=window, detail=X.NotifyNonlinear, mode=X.NotifyNormal)


def _key_event(d, down: bool, window, keycode: int, state: int):
    from Xlib import X
    from Xlib.protocol import event
    cls = event.KeyPress if down else event.KeyRelease
    return cls(time=X.CurrentTime, root=d.screen().root, window=window, same_screen=1,
               child=X.NONE, root_x=1, root_y=1, event_x=1, event_y=1, state=state, detail=keycode)


def _send(window, ev, mask: int) -> None:
    from musegadget import outcome
    outcome.sending()
    window.send_event(ev, event_mask=mask, propagate=True)


def _snapshot(d, window):
    """The window's own pixels (None when X cannot give them: unmapped, off screen)."""
    try:
        from PIL import Image
        from Xlib import X
        geo = window.get_geometry()
        raw = window.get_image(0, 0, geo.width, geo.height, X.ZPixmap, 0xFFFFFFFF)
        return Image.frombytes("RGB", (geo.width, geo.height), raw.data, "raw", "BGRX")
    except Exception:
        return None


def _target(params: dict, point):
    """The top-level window to post to: window=, else the ref's window, else the one under the point."""
    if params.get("window"):
        return xwindows.find_window({"title": str(params["window"])})
    if point is None:
        raise XError("give window (and x/y or ref for mouse actions)")
    from musegadget import focusguard
    items, _front = xsession.run(xwindows.guard_list)
    under = focusguard.window_at(items, *point)
    if under is None:
        raise XError("no window there; give window")
    return under


def post(params: dict) -> dict:
    """``input.post``: X11 synthetic events to a window in the background."""
    from musegadget.platforms.linux import wayland
    if wayland.active():
        raise XError("input.post is not available on Wayland (no route to a window in the "
                     "background); use input.mouse/input.keyboard or ui.act")
    action = str(params.get("action") or "").lower()
    if action not in ACTIONS:
        raise XError(f"action must be one of {', '.join(ACTIONS)}")
    point = None
    if params.get("ref") not in (None, ""):
        if params.get("x") is not None or params.get("y") is not None:
            raise XError("give x/y or ref, not both")
        from musegadget.platforms.linux import xatspi
        point = xatspi.ref_point(params["ref"], bool(params.get("stale_ok")))
    elif params.get("x") is not None or params.get("y") is not None:
        try:
            point = raw_input.to_screen_point(params.get("x"), params.get("y"), params.get("scale"),
                                              params.get("origin_x") or 0, params.get("origin_y") or 0)
        except (raw_input.InputError, TypeError, ValueError) as exc:
            raise XError(f"bad x/y: {exc}") from None
    mouse = action not in ("text", "keys")
    if mouse and point is None:
        raise XError(f"{action} needs x/y or ref")
    text = params.get("text")
    if action == "text" and (not isinstance(text, str) or not text):
        raise XError("text needs text")
    if action == "text" and len(text) > MAX_TEXT_CHARS:
        raise XError(f"text too long (max {MAX_TEXT_CHARS} chars)")
    combo = []
    if action == "keys":
        if not params.get("keys"):
            raise XError("keys needs keys, e.g. enter or ctrl+s")
        combo = xinput.parse_combo(str(params["keys"]))
    item = _target(params, point)
    verify = params.get("verify") is not False
    notches = params.get("notches")
    notches = -3 if notches in (None, "") else int(notches)

    def go(d):
        from Xlib import X
        top = d.create_resource_object("window", int(item["id"]))
        before = _snapshot(d, top) if verify else None
        result = {"window": int(item["id"]), "title": item.get("title", ""), "synthetic": True}
        if mouse:
            target, local = deepest_child(d, top, *point)
            held = 0
            masks = {"press": X.ButtonPressMask, "release": X.ButtonReleaseMask,
                     "motion": X.PointerMotionMask | X.ButtonMotionMask}
            _send(target, _crossing_event(d, target, local, point), X.EnterWindowMask)
            for i, (kind, button) in enumerate(mouse_plan(action, notches)):
                _send(target, _button_event(d, kind, target, button, local, point,
                                            state_for(kind, button, held)), masks[kind])
                if kind == "press" and button in BUTTON_MASKS:
                    held |= BUTTON_MASKS[button]
                elif kind == "release" and button in BUTTON_MASKS:
                    held &= ~BUTTON_MASKS[button]
                d.flush()
                time.sleep(CLICK_GAP_S if i else 0.02)
            result.update(target=int(target.id), client_point={"x": local[0], "y": local[1]})
        else:
            _send(top, _focus_event(top), X.FocusChangeMask)
            d.sync()
            kb = xinput._Keyboard(d)
            sent = 0
            try:
                if action == "text":
                    for ch in text.replace("\r\n", "\n"):
                        if ch == "\r":
                            continue
                        borrowed = len(kb.borrowed)
                        keycode, shifted = kb.locate(xinput.char_keysym(ch))
                        state = SHIFT if shifted else 0
                        _send(top, _key_event(d, True, top, keycode, state), X.KeyPressMask)
                        _send(top, _key_event(d, False, top, keycode, state), X.KeyReleaseMask)
                        d.sync()
                        if len(kb.borrowed) != borrowed or keycode in kb.borrowed:
                            # The client reads a borrowed keycode with the mapping it has
                            # when the event arrives: let it before the code is remapped.
                            time.sleep(xinput.REMAP_SETTLE_S)
                        sent += 1
                    result["sent"] = sent
                else:
                    mask, rest = combo_plan(combo)
                    if not rest:            # a modifier alone (e.g. "shift")
                        rest, mask = combo[-1:], 0
                    for keysym in rest:
                        keycode, shifted = kb.locate(keysym)
                        state = mask | (SHIFT if shifted and not mask else 0)
                        _send(top, _key_event(d, True, top, keycode, state), X.KeyPressMask)
                        _send(top, _key_event(d, False, top, keycode, state), X.KeyReleaseMask)
                    d.sync()
                    result["pressed"] = params.get("keys")
            finally:
                kb.restore()
            result["target"] = int(top.id)
        if verify:
            time.sleep(VERIFY_WAIT_S)
            after = _snapshot(d, top)
            if before is not None and after is not None:
                result["window_changed"] = mean_change(before, after) > CHANGED_DIFF
        if not result.get("window_changed"):
            result["note"] = NOTE
        return result

    return xsession.run(go)


OPERATIONS = {"input.post": post}
