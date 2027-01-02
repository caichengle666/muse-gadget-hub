"""``ui.act``, ``ui.wait`` and ``ui.element_at``: doing things with elements.

``ui.act`` drives a control through its own UI Automation pattern (the
``actions`` ui.tree/ui.find report for it), so nothing depends on screen
coordinates; ``click`` and ``type`` fall back to real input.
``ui.wait`` polls until an element (or a window) appears or goes away.
``ui.element_at`` names the element under a point, e.g. one read off a
``screen.capture``.
"""

from __future__ import annotations

import threading
import time

from musegadget import deadline, ocr, outcome, raw_input, winalias
from musegadget import treelines
from musegadget.platforms.windows import uia, winmgr
from musegadget.platforms.windows.uia import UiaError

match_window = winalias.matches

ACTIONS = ("click", "invoke", "type", "get_text", "set_value", "toggle", "select",
           "expand", "collapse", "scroll_into_view", "focus", "hover")
HOVER_MS, MAX_HOVER_MS = 800, 5000
DEFAULT_WAIT_MS = 10_000
MAX_WAIT_MS = 60_000
POLL_S = 0.3
OCR_POLL_S = 1.0            # an OCR read of the screen is slow: at most once a second
TEXT_TYPE = 50020          # UIA_TextControlTypeId
MAX_CANDIDATES = 5          # find_text: how many matches an ambiguous error lists
MAX_ANCESTORS = 6

_CRITERIA = {
    "ref": {"type": "integer", "description": "The element's ref from ui.find/ui.tree/ui.element_at/screen.ocr."},
    **uia._ELEMENT,
    "index": {"type": "integer", "description": "Which match, 0-based. Default 0."},
}

SPECS = {
    "ui.act": {
        "description": (
            "Do something with an element, by ref (add name to have it checked) or "
            "found like ui.find: click, invoke, type, get_text, set_value, toggle, "
            "select, expand, collapse, scroll_into_view, focus, hover. type and set_value "
            "report verified (read back, by OCR when the control has no readable text; null "
            "when neither works); get_text on a control with no text reads it by OCR. hover "
            "leaves the pointer on the element and returns what appeared (menus, popups), with refs. "
            "A ref whose element changed since its ui.find/ui.tree (text, role, moved or resized "
            "over 8 px) is refused as stale unless stale_ok; get_text never refuses. find_text "
            "instead of ref acts on the one visible element with that text. Result has the ref's snapshot."
        ),
        "required": {},
        "optional": {
            "action": {"type": "string", "description": "One of: " + "/".join(ACTIONS) + ". Required, except with find_text (default click)."},
            **_CRITERIA,
            "stale_ok": {"type": "boolean", "description": "Act on the ref's live element even if it changed since it was found. Default false."},
            "find_text": {"type": "string", "description": (
                "Instead of ref: name substring (case-insensitive; one exact match wins) of a visible "
                "element, narrowed by window/control_type (role). None or several: error listing them.")},
            "role": {"type": "string", "description": "find_text: same as control_type."},
            "value": {"type": "string", "description": "set_value: the new value."},
            "text": {"type": "string", "description": "type: the text to type."},
            "state": {"type": "string", "description": "toggle: on or off (default: flip)."},
            "button": {"type": "string", "description": "click: mouse button when it falls back to the mouse. Default left."},
            "double": {"type": "boolean", "description": "click: double-click with the mouse. Default false."},
            "hover_ms": {"type": "integer", "description": f"hover: how long to rest before looking. Default {HOVER_MS}, max {MAX_HOVER_MS}."},
        },
    },
    "ui.wait": {
        "description": (
            "Wait until one condition holds: an element matching name/automation_id/control_type/"
            "class_name (window, inside_class, not_inside_class narrow it), a top-level window (window alone: title substring, hwnd, exe or "
            "Chinese alias), or ocr_text on screen. gone=true waits for it to disappear. "
            "Returns ok, waited_ms, matched."
        ),
        "required": {},
        "optional": {
            **{k: v for k, v in _CRITERIA.items() if k not in ("index", "ref")},
            "ocr_text": {"type": "string", "description": (
                "Wait for OCR to read this text (case/space-insensitive) on the screen or in "
                "x/y/width/height; checked about once a second.")},
            "x": {"type": "integer", "description": "ocr_text: area left (screen pixels)."},
            "y": {"type": "integer", "description": "ocr_text: area top."},
            "width": {"type": "integer", "description": "ocr_text: area width."},
            "height": {"type": "integer", "description": "ocr_text: area height."},
            "gone": {"type": "boolean", "description": "Wait for it to disappear instead. Default false."},
            "timeout_ms": {"type": "integer", "description": "Default 10000, max 60000."},
        },
        # ocr_text: the last read may start at the wait's end and take a whole
        # OCR read budget (model load included), so the command allows for it.
        "timeout_ms": MAX_WAIT_MS + int((ocr.READ_BUDGET_S + 5) * 1000),
    },
    "ui.element_at": {
        "description": (
            "The UI element at a screen point and its ancestors (window first). "
            "x/y are virtual-desktop pixels, or screen.capture image pixels with "
            "that capture's scale/origin_x/origin_y."
        ),
        "required": {
            "x": {"type": "number", "description": "X coordinate."},
            "y": {"type": "number", "description": "Y coordinate."},
        },
        "optional": {
            "scale": {"type": "number", "description": "screen.capture scale, if x/y are image pixels."},
            "origin_x": {"type": "integer", "description": "screen.capture origin.x."},
            "origin_y": {"type": "integer", "description": "screen.capture origin.y."},
        },
    },
}
treelines.add_specs(SPECS)


def wait_seconds(value) -> float:
    if value in (None, ""):
        return DEFAULT_WAIT_MS / 1000
    return max(0.0, min(float(value), MAX_WAIT_MS)) / 1000


def toggle_target(state) -> int | None:
    """Wanted ToggleState for a state param; None means flip once."""
    if state in (None, ""):
        return None
    if isinstance(state, bool):
        return int(state)
    key = str(state).strip().lower()
    if key in ("true", "1", "checked"):
        key = "on"
    if key in ("false", "0", "unchecked"):
        key = "off"
    if key not in ("on", "off"):
        raise UiaError("state must be on or off")
    return 1 if key == "on" else 0


def poll_until(check, timeout_s: float, sleep=None, clock=time.monotonic,
               interval: float = POLL_S):
    """Call check() until it returns something truthy or time runs out."""
    sleep = sleep or time.sleep
    deadline = clock() + timeout_s
    while True:
        result = check()
        if result:
            return result
        if clock() >= deadline:
            return None
        sleep(interval)


def _need(element, pattern_id, interface, action):
    pattern = uia._pattern(element, pattern_id, interface)
    if pattern is None:
        raise UiaError(f"element does not support {action}")
    return pattern


def ui_act(params: dict) -> dict:
    find_text = params.get("find_text")
    by_text = find_text not in (None, "")
    action = (params.get("action") or ("click" if by_text else "")).lower()
    if action not in ACTIONS:
        raise UiaError(f"action must be one of {', '.join(ACTIONS)}")
    ref = uia.ref_of(params)
    note = None
    if by_text:
        if ref is not None:
            raise UiaError("give ref or find_text, not both")
        element, props, ref = _by_text(find_text, params)
    elif ref is not None:
        if uia.ref_entry(ref)["kind"] == "text":
            return _act_on_text(ref, action, params)
        element, props, note = uia.resolve(ref)
        if action != "get_text":        # reading never refuses
            uia.check_fresh(ref, props, bool(params.get("stale_ok")),
                            skip_text=action in ("type", "set_value"))
    else:
        element, props = uia._find_one(params)
    entry = uia.serialize_element(props)
    result = {"action": action, "element": entry}
    if ref is not None:
        result["ref"] = ref
        result["snapshot"] = uia.snapshot_of(ref)
        warning = None if by_text else uia.name_warning(params.get("name"), props)
        if warning:
            result["warning"] = warning
    if note:
        result["note"] = note
    _do(action, element, props, params, ref, result)
    if ref is not None:
        if action == "get_text":
            uia.acted(ref, None, props)
        elif action in ("click", "invoke", "hover"):
            # A click may have opened a modal dialog: no second call into that app
            # on this thread. Read it again on a helper with a short deadline
            # (播放 became 暂停); failing that, mark the ref acted so the change
            # our own click made is not refused as stale next time.
            fresh = _reread(props, _found_in(ref, params))
            uia.acted(ref, None, fresh or props, fresh=fresh is not None)
        else:
            # Re-read what the action itself changes (text, state, scroll position).
            uia.acted(ref, element, props)
    return result


REREAD_S = 1.5      # after a click: how long to look at the element again


def _reread(props: dict, window: int = 0):
    """The element's props read afresh on a helper thread within REREAD_S; None
    when it cannot be (gone, the app busy behind a modal dialog, no runtime id)."""
    if not props.get("runtime_id"):
        return None
    windows = _invoke_windows(props, window)

    def look():
        found = uia.refind(props, windows, timeout_s=REREAD_S)
        return uia.read(found, False) if found is not None else None
    try:
        return deadline.call(look, REREAD_S + 0.5, "UIA read after act",
                             setup=uia.com_thread_setup)
    except Exception:
        return None


# A same-named container of these kinds is a window or a region named after its
# title, not the control: a match inside it is kept.
CONTAINER_TYPES = frozenset({50032, 50033, 50026, 50030, 50037})   # Window Pane Group Document TitleBar


def _outermost(found: list) -> list:
    """Drop a match that sits inside another match of the same name (a menu item's or
    button's own Text child), so the clickable container is the one match. Only an
    actionable outer match drops it: a window, pane, group, document or title bar
    named the same keeps its inner control."""
    boxes = [uia.serialize_element(p)["rect"] for _e, p in found]
    names = [" ".join((p.get("name") or "").split()).casefold() for _e, p in found]

    def inside(a, b):
        return (a["left"] >= b["left"] - 2 and a["top"] >= b["top"] - 2
                and a["left"] + a["width"] <= b["left"] + b["width"] + 2
                and a["top"] + a["height"] <= b["top"] + b["height"] + 2)

    keep = []
    for i, item in enumerate(found):
        if any(j != i and names[j] == names[i] and inside(boxes[i], boxes[j])
               and int(found[j][1].get("control_type") or 0) not in CONTAINER_TYPES
               and not (inside(boxes[j], boxes[i]) and j > i)
               for j in range(len(found))):
            continue
        keep.append(item)
    return keep


def _by_text(text, params: dict):
    """(element, props, ref) of the one visible element whose name holds ``text``."""
    if not isinstance(text, str) or not text.strip():
        raise UiaError("find_text must be non-empty text")
    clash = [k for k in ("name", "automation_id", "class_name") if params.get(k)]
    if clash:
        raise UiaError(f"give find_text or {'/'.join(clash)}, not both")
    search = {k: params[k] for k in ("window", "inside_class", "not_inside_class") if params.get(k)}
    role = params.get("role") or params.get("control_type")
    if role:
        search["control_type"] = role
    search["name"] = text.strip()
    # The window or popup searched is named after its title: never a find_text match.
    found = [f for f in uia._find_elements(search, uia.MAX_FIND_MATCHES)
             if not f[1].get("search_root")]
    visible = _outermost([f for f in found if not f[1].get("offscreen")])
    hidden = _outermost([f for f in found if f[1].get("offscreen")])
    wanted = text.strip().casefold()
    exact = [f for f in visible if (f[1].get("name") or "").strip().casefold() == wanted]
    if len(exact) > 1:      # a label beside its control: prefer the one that is not plain Text
        acting = [f for f in exact if f[1].get("control_type") != TEXT_TYPE]
        exact = acting if len(acting) == 1 else exact
    pick = exact if len(exact) == 1 else visible
    window = uia._window_hwnd(search) if found else 0
    snap = uia.new_snapshot()

    def ref_for(props):
        return uia.remember(props, props.get("popup_hwnd") or window)

    if len(pick) == 1:
        element, props = pick[0]
        return element, props, ref_for(props)
    if not visible:
        message = f"no visible element with text {text!r}"
        if hidden:
            numbers = ", ".join(str(ref_for(p)) for _e, p in hidden[:MAX_CANDIDATES])
            message += (f"; {len(hidden)} {'matches are' if len(hidden) > 1 else 'match is'} "
                        f"offscreen; scroll first (ui.act scroll_into_view on ref {numbers})")
        raise UiaError(message)
    listed = []
    for _e, props in visible[:MAX_CANDIDATES]:
        box = uia.serialize_element(props)["rect"]
        listed.append(f"ref {ref_for(props)} {uia.control_type_name(props.get('control_type'))} "
                      f"{(props.get('name') or '')[:40]!r} at {box['left']},{box['top']} "
                      f"{box['width']}x{box['height']}")
    more = f" (+{len(visible) - MAX_CANDIDATES} more)" if len(visible) > MAX_CANDIDATES else ""
    raise UiaError(f"{len(visible)} visible elements match {text!r}{more}: {'; '.join(listed)}; "
                   "act on one by ref, or narrow with window/role")


def _do(action: str, element, props: dict, params: dict, ref, result: dict) -> None:
    entry = result["element"]
    # Checked before anything is sent (a refusal must leave nothing half done).
    text = _text_param(params) if action == "type" else None
    if action == "set_value" and not isinstance(params.get("value"), str):
        raise UiaError("value is required for set_value")
    if action in ("click", "type", "set_value"):
        _unstick(result)
        center = entry.get("center") or {}
        if center.get("x") is not None:
            try:                    # the window being worked on, for input.keyboard's check
                winmgr.remember_target(winmgr.window_at(center["x"], center["y"]))
            except Exception:
                pass
    if action == "click":
        result["method"] = _click(element, props, params, window=_found_in(ref, params))
    elif action == "invoke":
        result["method"] = _invoke(element, props, window=_found_in(ref, params))
    elif action == "type":
        result.update(_type_into(element, props, text))
    elif action == "get_text":
        result["text"], result["source"] = _text(element, props)
        if result["source"] == "name" and not result["text"].strip():
            result.update(_ocr_text(props))     # canvas, custom-drawn control
    elif action == "hover":
        result.update(_hover(props, params))
    elif action == "set_value":
        value = params.get("value")
        if not isinstance(value, str):
            raise UiaError("value is required for set_value")
        result.update(_set_value(element, props, value))
    elif action == "toggle":
        pattern = _need(element, uia.PATTERN_TOGGLE, "IUIAutomationTogglePattern", action)
        wanted = toggle_target(params.get("state"))
        outcome.sending()
        if wanted is None:
            pattern.Toggle()
        else:
            for _ in range(3):      # off -> on may pass through indeterminate
                if pattern.CurrentToggleState == wanted:
                    break
                pattern.Toggle()
        result["state"] = uia.TOGGLE_NAMES.get(pattern.CurrentToggleState, "unknown")
    elif action == "select":
        pattern = _need(element, uia.PATTERN_SELECTION_ITEM,
                        "IUIAutomationSelectionItemPattern", action)
        outcome.sending()
        pattern.Select()
    elif action in ("expand", "collapse"):
        pattern = _need(element, uia.PATTERN_EXPAND_COLLAPSE,
                        "IUIAutomationExpandCollapsePattern", action)
        outcome.sending()
        pattern.Expand() if action == "expand" else pattern.Collapse()
    elif action == "scroll_into_view":
        pattern = _need(element, uia.PATTERN_SCROLL_ITEM, "IUIAutomationScrollItemPattern", action)
        outcome.sending()
        pattern.ScrollIntoView()
    else:
        _focus(element)


def _found_in(ref, params: dict) -> int:
    """The window the element was found in (0 when unknown)."""
    try:
        return int(uia.ref_entry(ref)["window"] if ref is not None
                   else uia._window_hwnd(params) or 0)
    except Exception:
        return 0


def _text_param(params: dict) -> str:
    text = params.get("text")
    if not isinstance(text, str) or not text:
        raise UiaError("text is required for type")
    if len(text) > uia.MAX_TEXT_CHARS:
        raise UiaError(f"text too long (max {uia.MAX_TEXT_CHARS} chars)")
    return text


TEXT_REF_ACTIONS = ("click", "get_text", "type")


def _act_on_text(ref: int, action: str, params: dict) -> dict:
    """A ref screen.ocr gave to text that is no control: act where it was read."""
    entry = uia.ref_entry(ref)
    result = {"action": action, "ref": ref, "text": entry["text"]}
    if action not in TEXT_REF_ACTIONS:
        raise UiaError(f"ref {ref} is text read by OCR, not a control: only "
                       f"{', '.join(TEXT_REF_ACTIONS)} work on it")
    if action == "get_text":
        result["source"] = "ocr"
        return result
    point = uia.ref_point(ref)
    text = _text_param(params) if action == "type" else None
    _unstick(result)
    uia._mouse_click(*point, double=bool(params.get("double")),
                     button=(params.get("button") or "left").lower())
    result.update(method="mouse", point={"x": point[0], "y": point[1]},
                  note="clicked where OCR read the text; capture again if the screen has moved")
    if text:
        time.sleep(0.1)
        uia._type_text(text)
        result["typed"] = len(text)
    return result


READ_BACK_S = 0.5


def same_text(a, b) -> bool:
    return uia.unix_lines(a or "") == uia.unix_lines(b or "")


def _read_value(element, props: dict):
    """The field's text for checking a write; None when it cannot be read."""
    if props.get("password"):
        return None
    pattern = uia._pattern(element, uia.PATTERN_VALUE, "IUIAutomationValuePattern")
    if pattern is None:
        return None             # Text-pattern documents can be huge: not checked
    try:
        return pattern.CurrentValue or ""
    except Exception:
        return None


def _settle(read, done, sleep=time.sleep, clock=time.monotonic):
    """Read until done(value) or READ_BACK_S passes (apps apply input async)."""
    deadline = clock() + READ_BACK_S
    while True:
        value = read()
        if value is None or done(value) or clock() >= deadline:
            return value
        sleep(0.05)


def _set_range(element, props: dict, value: str):
    """A slider or spinner (RangeValue, no Value pattern): set the number,
    read it back. None when the element has no RangeValue pattern."""
    pattern = uia._pattern(element, uia.PATTERN_RANGE_VALUE, "IUIAutomationRangeValuePattern")
    if pattern is None:
        return None
    try:
        number = float(value)
    except ValueError:
        raise UiaError(f"this is a slider/spinner: value must be a number, not {value!r}") from None
    low, high = pattern.CurrentMinimum, pattern.CurrentMaximum
    if not low <= number <= high:
        raise UiaError(f"value must be {low:g}..{high:g}")
    if pattern.CurrentIsReadOnly:
        raise UiaError("element is read-only")
    outcome.sending()
    pattern.SetValue(number)
    got = _settle(lambda: pattern.CurrentValue, lambda v: abs(v - number) < 1e-6)
    out = {"method": "range", "value": got, "range": {"min": low, "max": high},
           "verified": abs(got - number) <= max(1e-6, (high - low) / 1000)}
    if not out["verified"]:
        out["note"] = "the control settled on another value (it may move in steps)"
    return out


def _set_value(element, props: dict, value: str) -> dict:
    """Value pattern, read back. If the field ignored it (unchanged) or has
    no Value pattern: focus it, select all and type the value instead. A
    field that changed to something else reformatted it: reported, not retyped."""
    pattern = uia._pattern(element, uia.PATTERN_VALUE, "IUIAutomationValuePattern")
    if pattern is None:
        ranged = _set_range(element, props, value)
        if ranged is not None:
            return ranged
    if pattern is not None:
        if pattern.CurrentIsReadOnly:
            raise UiaError("element is read-only")
        before = _read_value(element, props)
        outcome.sending()
        pattern.SetValue(value)
        got = _settle(lambda: _read_value(element, props), lambda v: same_text(v, value))
        if got is None or same_text(got, value) or not same_text(got, before):
            return _written("value", got, value)
    _focus(element)
    time.sleep(0.1)
    uia._press_keys(uia.parse_key_combo("ctrl+a"))
    if value:
        uia._type_text(value)
    else:
        uia._press_keys(uia.parse_key_combo("delete"))
    got = _settle(lambda: _read_value(element, props), lambda v: same_text(v, value))
    return _written("keyboard", got, value)


def _written(method: str, got, value: str) -> dict:
    out = {"method": method, "verified": None if got is None else same_text(got, value)}
    if got is not None:
        out["value"] = uia.unix_lines(got)[:uia.MAX_TEXT_CHARS]
    if out["verified"] is False:
        out["note"] = "the field shows something else after writing (it may reformat input)"
    return out


def typed_ok(before, after, text: str) -> bool:
    before, after, text = (uia.unix_lines(t or "") for t in (before, after, text))
    return text in after and (after != before or text not in before)


def _type_into(element, props: dict, text: str) -> dict:
    """Focus the element, type, then read it back to see the text landed."""
    before = _read_value(element, props)
    _focus(element)
    time.sleep(0.1)
    uia._type_text(text)
    out = {"typed": len(text)}
    if before is None:
        out.update(_ocr_verify(props, text))
        return out
    after = _settle(lambda: _read_value(element, props), lambda v: typed_ok(before, v, text))
    out["verified"] = after is not None and typed_ok(before, after, text)
    if not out["verified"]:
        out["note"] = ("the text is not in the field afterwards; the keys may have gone to "
                       "another control - check with get_text or screen.capture before retrying")
    return out


OCR_SETTLE_S = 0.3      # let the app paint what was typed before reading the screen


def _ocr_area(props: dict):
    """Lines OCR read off the element's on-screen box; None if it cannot."""
    entry = uia.serialize_element(props)
    box = entry["rect"]
    if entry["offscreen"] or box["width"] < 4 or box["height"] < 4:
        return None
    try:
        from musegadget import ocr
        lines, _rect = ocr.read_area({"x": box["left"], "y": box["top"],
                                            "width": box["width"], "height": box["height"]})
    except Exception:
        return None             # no OCR on this PC, or the area is off screen
    return lines


def _ocr_text(props: dict) -> dict:
    lines = _ocr_area(props)
    if lines is None:
        return {}
    return {"text": "\n".join(line["text"] for line in lines)[:uia.MAX_TEXT_CHARS],
            "source": "ocr"}


def squash(text: str) -> str:
    return "".join((text or "").split()).lower()


def _ocr_verify(props: dict, text: str) -> dict:
    """Typed into something with no readable text (canvas, custom control):
    read the screen there instead. Short text only: OCR misreads add up."""
    if props.get("password") or not squash(text) or len(text) > 200:
        return {"verified": None}
    time.sleep(OCR_SETTLE_S)
    got = _ocr_area(props)
    if got is None:
        return {"verified": None}
    seen = "\n".join(line["text"] for line in got)
    out = {"verified": squash(text) in squash(seen), "verified_by": "ocr"}
    if not out["verified"]:
        out["note"] = "OCR does not see the text there (it may have gone elsewhere, or been misread)"
        out["ocr_text"] = seen[:500]
    return out


def _hover(props: dict, params: dict) -> dict:
    """Rest the pointer on the element, then report what came up."""
    try:
        wait_ms = int(params.get("hover_ms") or HOVER_MS)
    except (TypeError, ValueError):
        raise UiaError("hover_ms must be a whole number") from None
    if not 0 < wait_ms <= MAX_HOVER_MS:
        raise UiaError(f"hover_ms must be 1..{MAX_HOVER_MS}")
    entry = uia.serialize_element(props)
    if entry["offscreen"]:
        raise UiaError("element is offscreen; scroll_into_view it first")
    import ctypes
    window = (winmgr.root_window(props["hwnd"]) if props.get("hwnd")
              else ctypes.windll.user32.GetForegroundWindow() or 0)
    before = uia.census(window)
    x, y = entry["center"]["x"], entry["center"]["y"]
    # Two real moves: hover menus open on mouse movement over them, not on a jump alone.
    raw_input.send_mouse("move", x - 2, y - 2)
    time.sleep(0.03)
    raw_input.send_mouse("move", x, y)
    time.sleep(wait_ms / 1000)
    snap = uia.new_snapshot()       # the refs of what appeared belong to this command
    shown, total = uia.appeared(before, window)
    out = {"method": "mouse", "point": {"x": x, "y": y}, "hover_ms": wait_ms,
           "appeared": shown, "appeared_count": total, "appeared_snapshot": snap}
    if total > len(shown):
        out["more"] = True
    return out


def _focus(element) -> None:
    outcome.sending()
    try:
        element.SetFocus()
    except Exception as exc:
        raise UiaError(f"could not focus element: {exc}")


def _unstick(result: dict) -> None:
    released = uia.release_modifiers()
    if released:
        result["released_modifiers"] = released


BM_CLICK = 0x00F5
# Window classes of real push buttons, which take BM_CLICK (casefolded): the
# Win32 Button (also as RealGetWindowClass reports a superclassed one), WinForms,
# Delphi/C++Builder VCL, VB6. A class merely containing "button" (the taskbar's
# TrayShowDesktopButtonWClass, Start's own) is not one of them.
BUTTON_CLASSES = frozenset({"button", "tbutton", "tbitbtn", "tcheckbox", "tradiobutton",
                            "thundercommandbutton", "thunderrt5commandbutton",
                            "thunderrt6commandbutton", "thundercheckbox", "thunderrt6checkbox",
                            "thunderoptionbutton", "thunderrt6optionbutton"})


def is_button_class(class_name: str, real_class: str = "") -> bool:
    """Whether a window of this class (or real class) is a button BM_CLICK clicks."""
    for name in (class_name, real_class):
        folded = (name or "").strip().casefold()
        if folded in BUTTON_CLASSES or folded.startswith("windowsforms10.button."):
            return True
    return False


def _real_class(hwnd: int) -> str:
    """RealGetWindowClassW: the base class of a superclassed window ("" off Windows)."""
    try:
        import ctypes
        buffer = ctypes.create_unicode_buffer(256)
        if ctypes.windll.user32.RealGetWindowClassW(hwnd, buffer, 256):
            return buffer.value
    except Exception:
        pass
    return ""


def _invoke(element, props: dict, post=None, window: int = 0, real_class=None) -> str:
    """Invoke without hanging. A classic Win32 button is clicked through
    UI Automation with a call that waits until the click is handled, and a
    button that opens a modal dialog (Save As, a message box) is not handled
    until that dialog closes. Post the click to such a button instead
    (class "Button", "WindowsForms10.BUTTON.app...", Delphi "TButton"...)."""
    hwnd = props.get("hwnd")
    if hwnd and is_button_class(props.get("class_name") or "",
                                (real_class or _real_class)(hwnd)):
        post = post or _post_message
        outcome.sending()
        if post(hwnd, BM_CLICK):
            return "invoke (posted)"
    pattern = _need(element, uia.PATTERN_INVOKE, "IUIAutomationInvokePattern", "invoke")
    # Other buttons (WPF, WinUI, Qt...) can block the same way until a dialog
    # they open is closed: wait at most INVOKE_TIMEOUT_S, then free the command.
    # The wait runs on a helper thread, which should not call ``pattern``: that
    # COM pointer belongs to this (STA) command thread and is not marshaled.
    # The helper makes its own IUIAutomation and finds the element again by
    # its runtime id (the element under its center, else FindFirst on the id),
    # within REFIND_TIMEOUT_S of its own, so every COM object it calls is its own.
    # Last resort, for an element with no runtime id or one not found again:
    # the helper calls the command thread's pointer as before (UIA's client
    # objects are in-process, so this usually works; it is not guaranteed).
    windows = _invoke_windows(props, window) if props.get("runtime_id") else []
    gate = threading.Lock()
    invoking, cancelled = threading.Event(), threading.Event()

    def fresh():
        found = uia.refind(props, windows, timeout_s=REFIND_TIMEOUT_S) if windows else None
        with gate:
            if cancelled.is_set():
                return              # the command already gave up: never click late
            invoking.set()
        if found is None:
            pattern.Invoke()
        else:
            _need(found, uia.PATTERN_INVOKE, "IUIAutomationInvokePattern", "invoke").Invoke()
    limit = INVOKE_TIMEOUT_S + (REFIND_TIMEOUT_S if windows else 0)
    outcome.sending()       # the helper may invoke; "NOT clicked" below says when it did not
    try:
        deadline.call(fresh, limit, "UIA Invoke", setup=uia.com_thread_setup)
    except deadline.Stuck:
        with gate:
            looked_up = invoking.is_set()
            if not looked_up:
                cancelled.set()
        if not looked_up:
            error = UiaError(f"could not find the element again within {REFIND_TIMEOUT_S:g} s "
                             "(the app is not answering UI Automation); it was NOT clicked; "
                             "check the screen (screen.capture) and try again")
            error.outcome_state = outcome.NOT_SENT
            error.outcome_reason = "app_not_answering"
            raise error from None
        raise UiaError(f"invoke did not return within {INVOKE_TIMEOUT_S:g} s: the app is busy or "
                       "showing a modal dialog it opened, so the click most likely happened; "
                       "check the screen (ui.find, screen.capture) before invoking again") from None
    return "invoke"


REFIND_TIMEOUT_S = 3.0      # finding the element again on the helper, before Invoke


def _invoke_windows(props: dict, window: int = 0) -> list[int]:
    """Windows to look the element up again under (plain handles, safe to
    hand to another thread): its own, its popup, the one under it, the one
    it was found in."""
    out = [props.get("hwnd") or 0, props.get("popup_hwnd") or 0]
    center = uia.serialize_element(props).get("center") or {}
    if center.get("x") is not None:
        try:
            out.append(winmgr.window_at(center["x"], center["y"]))
        except Exception:
            pass
    out.append(window or 0)
    return list(dict.fromkeys(h for h in out if h))


INVOKE_TIMEOUT_S = 10.0


def _post_message(hwnd: int, message: int) -> bool:
    import ctypes
    return bool(ctypes.windll.user32.PostMessageW(hwnd, message, 0, 0))


def _click(element, props: dict, params: dict, window: int = 0) -> str:
    """The element's own invoke/select/toggle, else a real mouse click."""
    if not params.get("double") and (params.get("button") or "left") == "left":
        if uia._pattern(element, uia.PATTERN_INVOKE, "IUIAutomationInvokePattern") is not None:
            return _invoke(element, props, window=window)
        for pattern_id, interface, method, name in (
                (uia.PATTERN_SELECTION_ITEM, "IUIAutomationSelectionItemPattern", "Select", "select"),
                (uia.PATTERN_TOGGLE, "IUIAutomationTogglePattern", "Toggle", "toggle")):
            pattern = uia._pattern(element, pattern_id, interface)
            if pattern is not None:
                outcome.sending()
                getattr(pattern, method)()
                return name
    entry = uia.serialize_element(props)
    if entry["offscreen"]:
        raise UiaError("element is offscreen; scroll_into_view it first")
    center = entry["center"]
    uia._mouse_click(center["x"], center["y"], double=bool(params.get("double")),
                     button=(params.get("button") or "left").lower())
    return "mouse"


def _text(element, props: dict) -> tuple[str, str]:
    """(text, source): Value pattern, else Text pattern, else the name."""
    value = uia._pattern(element, uia.PATTERN_VALUE, "IUIAutomationValuePattern")
    text, source = None, None
    if value is not None:
        text, source = value.CurrentValue or "", "value"
    if not text:
        pattern = uia._pattern(element, uia.PATTERN_TEXT, "IUIAutomationTextPattern")
        if pattern is not None:
            try:
                text, source = pattern.DocumentRange.GetText(-1) or "", "text"
            except Exception:
                pass
    if source is None:              # a label: its name is its text
        text, source = props["name"], "name"
    return uia.unix_lines(text)[:uia.MAX_TEXT_CHARS], source


def find_windows(query: str) -> list[dict]:
    """Top-level windows for ``query``: winmgr's title/hwnd/exe match, else
    a window-alias match (记事本 finds "Untitled - Notepad")."""
    found = winmgr.find_windows(query)
    if found or winmgr.as_hwnd(query):
        return found
    try:
        windows = winmgr.list_windows()
    except Exception:
        return []
    found = [w for w in windows if match_window(query, w.get("title") or "", w.get("exe") or "")]
    return sorted(found, key=lambda w: not w.get("foreground"))


ELEMENT_KEYS = ("name", "automation_id", "control_type", "class_name")
NARROWING_KEYS = ("inside_class", "not_inside_class")   # narrow an element condition


def wait_condition(params: dict):
    """(kind, what, present, interval): the one thing ui.wait waits for;
    present() lists what of it is there now."""
    by_element = any(params.get(k) for k in ELEMENT_KEYS)
    text = params.get("ocr_text")
    by_text = text not in (None, "")
    if by_text and (by_element or params.get("window")):
        raise UiaError("give one condition: name/automation_id/control_type/class_name "
                       "(window, inside_class, not_inside_class narrow it), window, or ocr_text")
    if not by_element and any(params.get(k) for k in NARROWING_KEYS):
        raise UiaError("inside_class/not_inside_class narrow an element condition: "
                       "give name/automation_id/control_type/class_name too")
    if by_element:
        criteria = {k: params[k] for k in ELEMENT_KEYS + NARROWING_KEYS + ("window",)
                    if params.get(k)}

        def elements():
            try:
                return [uia.serialize_element(p) for _e, p in uia._find_elements(params, 1)]
            except UiaError as exc:
                if "no visible window" in str(exc):
                    return []           # its window is not open yet (or any more)
                raise
        return "element", f"element {criteria}", elements, POLL_S
    if params.get("window"):
        query = str(params["window"])

        def windows():
            return find_windows(query)
        return "window", f"window {{'window': {query!r}}}", windows, POLL_S
    if by_text:
        if not isinstance(text, str) or not text.strip():
            raise UiaError("ocr_text must be non-empty text")
        return "text", f"text {text!r} (OCR)", _ocr_check(text, params), OCR_POLL_S
    raise UiaError("give name/automation_id/control_type/class_name, or window, or ocr_text")


def _ocr_check(text: str, params: dict):
    """present() for ocr_text, through the text trigger's own check."""
    from musegadget import triggers
    area = {k: params[k] for k in ("x", "y", "width", "height", "scale", "origin_x", "origin_y")
            if params.get(k) is not None}
    try:
        condition = triggers.Text({"text": text, **area})
    except triggers.TriggerError as exc:
        raise UiaError(str(exc)) from None

    def present():
        from musegadget import ocr
        try:
            hit, point, detail = condition.check()
        except ocr.OcrError as exc:
            raise UiaError(str(exc)) from None
        if not hit:
            return []
        return [{"text": detail.get("line", ""), "center": {"x": point[0], "y": point[1]}}]
    return present


def ui_wait(params: dict) -> dict:
    gone = bool(params.get("gone"))
    timeout_s = wait_seconds(params.get("timeout_ms"))
    started = time.monotonic()
    # OCR reads (and a first model load) end within the command's own timeout:
    # each read gets READ_BUDGET_S, but never past the wait's end plus one budget.
    with ocr.read_until(started + timeout_s + ocr.READ_BUDGET_S):
        kind, what, present, interval = wait_condition(params)

        def absent():
            return None if present() else ["gone"]

        was_present = bool(present()) if gone else None
        left = max(0.0, timeout_s - (time.monotonic() - started))
        hit = poll_until(absent if gone else present, left, interval=interval)
    waited_ms = int((time.monotonic() - started) * 1000)
    if hit is None:
        raise UiaError(f"timed out after {waited_ms} ms waiting for "
                       f"{what} to {'disappear' if gone else 'appear'}")
    result = {"ok": True, "waited_ms": waited_ms, "gone": gone}
    if gone:
        result["was_present"] = was_present
        given = {k: params[k] for k in ELEMENT_KEYS + NARROWING_KEYS + ("window", "ocr_text")
                 if params.get(k)}
        result["matched"] = {"kind": kind, **given}
    else:
        result[kind] = hit[0]
        result["matched"] = {"kind": kind, **hit[0]}
    return result


def ui_element_at(params: dict) -> dict:
    try:
        x, y = raw_input.to_screen_point(params.get("x"), params.get("y"), params.get("scale"),
                                         params.get("origin_x") or 0, params.get("origin_y") or 0)
    except raw_input.InputError as exc:
        raise UiaError(str(exc))
    automation, module = uia._load_uia()
    point = module.tagPOINT(x, y)
    try:
        element = automation.ElementFromPoint(point)
    except Exception as exc:
        raise UiaError(f"no element at ({x}, {y}): {exc}")
    walker = automation.ControlViewWalker
    root = automation.GetRootElement()
    ancestors = []
    parent = walker.GetParentElement(element)
    while parent and len(ancestors) < MAX_ANCESTORS:
        try:
            if automation.CompareElements(parent, root):
                break
            ancestors.append(uia.read(*uia._cached(parent)))
        except Exception:
            break
        parent = walker.GetParentElement(parent)
    ancestors.reverse()
    props = uia.read(*uia._cached(element))
    window = top_window(props, ancestors)
    snap = uia.new_snapshot()
    return {"snapshot": snap, "point": {"x": x, "y": y},
            "element": uia.describe(props, ref=uia.remember(props, window)),
            "ancestors": [uia.serialize_element(a) for a in ancestors]}


def top_window(props: dict, ancestors: list[dict]) -> int:
    """The top-level window an element sits in: its outermost ancestor with an hwnd."""
    for item in ancestors + [props]:
        if item.get("hwnd"):
            return winmgr.root_window(item["hwnd"])
    return 0


OPERATIONS = {"ui.act": ui_act, "ui.wait": ui_wait, "ui.element_at": ui_element_at}
