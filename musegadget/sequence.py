"""``input.sequence``: many mouse/keyboard steps in one command.

One round trip to Muse takes seconds; a sequence runs its steps back to
back on the PC with exact gaps, so "press W three times 200 ms apart,
then click" is one call. ``trigger.start`` runs the same steps when its
condition fires, so both share this parser and runner.

Steps are an array of objects, each ``{"do": ..., ...}``:

- click / double / right / middle / move / down / up / drag / scroll:
  x, y (screen pixels; in a trigger they default to the matched point),
  button, end_x/end_y (drag), dx/dy (scroll notches, or drag offset)
- move_by: dx, dy relative motion (games turn it into camera moves)
- key: keys combo ("space", "ctrl+s"); key_down / key_up hold or release
- type: text
- wait: ms
- launch: name or uri (as app.start; args, wait_ms), the program / file / page it opens
- act: find_text or ref, action (as ui.act; default click), text, role

Any step may add ``expect``: a condition as for ``trigger.start``
(pixel with a color, element, window, text, image; ``gone`` too) checked
right before the step, waiting up to its ``timeout_ms``; when it does not
hold the sequence stops there. A pointer step with an expect and no x/y
acts where the condition matched.

A pointer step may name its target by ``ref`` (from ui.find/ui.tree/
screen.ocr) instead of x/y, and a drag where it ends by ``to_ref``: the element is looked up again right before
the step, so a control that moved is still hit and one that is gone,
hidden or disabled stops the sequence. Any step may add ``window``: it
runs only while that window is in front, else the sequence stops. Any
step may add ``repeat`` (times) and ``gap_ms`` (pause between repeats). The whole list is checked before anything is sent, and keys or
buttons still held when it ends (finished, failed or stopped) are
released, so a failed sequence never leaves a key stuck down.
"""

from __future__ import annotations

import threading
import time

from musegadget import host, humaninput, inputlock, outcome, raw_input, refs
from musegadget.platforms.windows import uia, winmgr
from musegadget.raw_input import InputError

MAX_STEPS = 100
MAX_REPEAT = 1000
MAX_ACTIONS = 2000
MAX_TOTAL_WAIT_MS = 600_000
MAX_TYPED_CHARS = 20_000        # all type steps of one sequence together, repeats counted
RUN_LIMIT_S = MAX_TOTAL_WAIT_MS / 1000 + 20     # a run past this is stopped (spec timeout: +30 s)

MOUSE = ("click", "double", "right", "middle", "move", "move_by", "down", "up", "drag", "scroll")
KEYS = ("key", "key_down", "key_up")
APP_KINDS = ("launch", "act")      # as app.start / ui.act (Android: droidsteps, iPhone: SeqSteps)
KINDS = MOUSE + KEYS + ("type", "wait") + APP_KINDS
_COMMON = {"do", "repeat", "gap_ms", "window", "expect"}
EXPECT_KINDS = ("pixel", "element", "window", "text", "image")
MAX_EXPECT_MS = 60_000
_FIELDS = {
    **{kind: {"x", "y", "ref", "button"} for kind in MOUSE},
    "drag": {"x", "y", "ref", "button", "end_x", "end_y", "to_ref", "dx", "dy"},
    "scroll": {"x", "y", "ref", "dx", "dy"},
    "move_by": {"dx", "dy"},
    **{kind: {"keys"} for kind in KEYS},
    "type": {"text"},
    "wait": {"ms"},
    "launch": {"name", "uri", "args", "wait_ms"},
    "act": {"ref", "find_text", "role", "action", "text"},
}
ACT_MS = 300        # counted in the waits budget, as on Android (a launch counts its wait_ms)
# The owner's guard for the app.start / ui.act a launch / act step runs (Executor sets it
# to its check_guard: a guard covering app.start sees a launch step as that command).
STEP_GUARD = None
_NEEDS_POINT = {"click", "double", "right", "middle", "move", "down", "up", "drag"}

SPECS = {
    "input.sequence": {
        "description": (
            "Run many mouse/keyboard steps back to back on the PC, with exact "
            "gaps, in one call. steps is an array of objects with do = "
            "click/double/right/middle/move/move_by/down/up/drag/scroll (x, y or ref, "
            "button, end_x, end_y or to_ref, dx, dy), key/key_down/key_up (keys), type (text), "
            "wait (ms), launch (name or uri as app.start, args, wait_ms), act (find_text or ref, "
            "action, text, role as ui.act); any step may add repeat, gap_ms, window (runs only while "
            "that window is in front) and expect (a trigger.start condition object: "
            "pixel+color/element/window/text/image, gone, timeout_ms; checked before the "
            "step, a pointer step without x/y acts where it matched). A run that stops "
            "returns completed=false, stopped_at and error. observe returns, after the "
            "screen settles, only what changed: rect, image, lines."
        ),
        "required": {
            "steps": {"type": "array", "description": "Step objects, run in order."},
        },
        "optional": {
            "scale": {"type": "number", "description": "screen.capture scale, if step x/y are image pixels."},
            "origin_x": {"type": "integer", "description": "screen.capture origin.x."},
            "origin_y": {"type": "integer", "description": "screen.capture origin.y."},
            "observe": {"type": "object", "description": "Look after the steps: area x/y/width/height or window (default whole screen), settle_ms (250), timeout_ms (3000), image (true), text (OCR, false), full (whole area, not just the change), max_width."},
        },
        "timeout_ms": MAX_TOTAL_WAIT_MS + 30_000,
    },
}


# How long typing takes, counted in the waits budget: Windows sends 16
# characters per SendInput with a short gap; X types one key at a time and
# maps a spare keycode (two settle pauses) for a character the layout lacks;
# the phone sets the text in one call.
TYPE_MS_WINDOWS = 1.0
TYPE_MS_X = 5.0
TYPE_MS_X_REMAP = 65.0
TYPE_MS_PHONE = 0.05
# A drag holds, moves in DRAG_STEPS steps and dwells on the target (about 0.8 s).
DRAG_MS = (raw_input.DRAG_HOLD_S + raw_input.DRAG_STEPS * raw_input.DRAG_MOVE_S
           + raw_input.DRAG_DWELL_S) * 1000 + 50


def typing_ms(text: str, windows: bool | None = None, android: bool | None = None) -> float:
    """Estimated time to type ``text`` on this computer, in ms."""
    windows = host.WINDOWS if windows is None else windows
    android = (host.ANDROID and not windows) if android is None else android
    if windows:
        return len(text) * TYPE_MS_WINDOWS
    if android:
        return len(text) * TYPE_MS_PHONE
    plain = sum(1 for ch in text if " " <= ch <= "~" or ch in "\n\t")
    return plain * TYPE_MS_X + (len(text) - plain) * TYPE_MS_X_REMAP


def check_budget(typed: int, waited: float) -> None:
    """InputError when the typing or the waits (typing time included) are too much."""
    if typed > MAX_TYPED_CHARS:
        raise InputError(f"type steps add up to {typed} characters (max {MAX_TYPED_CHARS} "
                         "per sequence, repeats counted)")
    if waited > MAX_TOTAL_WAIT_MS:
        raise InputError(f"waits add up to {int(waited)} ms with drag and typing time counted "
                         f"(max {MAX_TOTAL_WAIT_MS})")


def _int(step: dict, key: str, low: int, high: int, default: int, where: str) -> int:
    value = step.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value):
        raise InputError(f"{where}: {key} must be a whole number")
    value = int(value)
    if not low <= value <= high:
        raise InputError(f"{where}: {key} must be {low}..{high}")
    return value


def parse_steps(raw, scale=None, origin_x=0, origin_y=0, allow_match: bool = False) -> list[dict]:
    """Validate the steps array into runnable dicts; InputError if any is bad.

    Coordinates come back as screen pixels. With ``allow_match`` a pointer
    step may leave out x/y: it then acts at the trigger's matched point.
    """
    if not isinstance(raw, list) or not raw:
        raise InputError("steps must be a non-empty array of step objects")
    if len(raw) > MAX_STEPS:
        raise InputError(f"too many steps ({len(raw)}, max {MAX_STEPS})")
    steps, actions, waited, typed = [], 0, 0, 0
    for index, step in enumerate(raw):
        where = f"step {index}"
        if not isinstance(step, dict):
            raise InputError(f"{where}: must be an object like {{\"do\": \"click\"}}")
        kind = str(step.get("do") or "").lower()
        if kind not in KINDS:
            raise InputError(f"{where}: do must be one of {', '.join(KINDS)}")
        unknown = set(step) - _COMMON - _FIELDS[kind]
        if unknown:
            raise InputError(f"{where}: {kind} does not take {', '.join(sorted(unknown))} "
                             f"(it takes {', '.join(sorted(_FIELDS[kind]))})")
        repeat = _int(step, "repeat", 1, MAX_REPEAT, 1, where)
        gap = _int(step, "gap_ms", 0, MAX_TOTAL_WAIT_MS, 0, where)
        out = {"do": kind, "repeat": repeat, "gap_ms": gap}
        if step.get("window") is not None:
            window = str(step["window"]).strip()
            if not window:
                raise InputError(f"{where}: window must be a title or hwnd")
            out["window"] = window
        if step.get("expect") is not None:
            out["expect"] = _expect(step["expect"], scale, origin_x, origin_y, where)
            waited += out["expect"]["timeout_ms"]
        if kind in MOUSE:
            out.update(_pointer(step, kind, scale, origin_x, origin_y,
                                allow_match or "expect" in out, where))
        elif kind in KEYS:
            out["vks"] = uia_keys(step.get("keys"), where)
        elif kind == "type":
            text = step.get("text")
            if not isinstance(text, str) or not text:
                raise InputError(f"{where}: type needs text")
            if len(text) > uia.MAX_TEXT_CHARS:
                raise InputError(f"{where}: text too long (max {uia.MAX_TEXT_CHARS} chars)")
            out["text"] = text
            typed += len(text) * repeat
            waited += typing_ms(text) * repeat
        elif kind == "launch":
            out["app"], launch_ms = _launch(step, where)
            waited += launch_ms * repeat
        elif kind == "act":
            out["act"] = _act(step, where)
            waited += ACT_MS * repeat
        else:
            out["ms"] = _int(step, "ms", 0, MAX_TOTAL_WAIT_MS, 0, where)
            waited += out["ms"] * repeat
        if kind == "drag":
            waited += DRAG_MS * repeat
        actions += repeat
        waited += gap * (repeat - 1)
        steps.append(out)
    if actions > MAX_ACTIONS:
        raise InputError(f"too many actions in total ({actions}, max {MAX_ACTIONS})")
    check_budget(typed, waited)
    return steps


def _launch(step: dict, where: str) -> tuple[dict, int]:
    """A launch step's app.start params (a uri is opened like a name: the default
    program) and how long it may wait for the window."""
    from musegadget import apps
    given = {k: step[k] for k in ("name", "uri") if step.get(k) not in (None, "")}
    if not given or not all(isinstance(v, str) for v in given.values()):
        raise InputError(f"{where}: launch needs name or uri (text)")
    if len(given) > 1:
        raise InputError(f"{where}: give name or uri, not both")
    app = {"name": next(iter(given.values()))}
    if step.get("args") not in (None, ""):
        if not isinstance(step["args"], str):
            raise InputError(f"{where}: args must be text")
        app["args"] = step["args"]
    wait = apps.DEFAULT_WAIT_MS
    if step.get("wait_ms") is not None:
        wait = app["wait_ms"] = _int(step, "wait_ms", 0, apps.MAX_WAIT_MS, 0, where)
    return app, wait


def act_actions() -> tuple:
    """ui.act's actions on this computer (set_text is Windows' set_value)."""
    if host.WINDOWS:
        from musegadget.platforms.windows import uia_actions
        return tuple(uia_actions.ACTIONS) + ("set_text",)
    if host.MACOS:
        from musegadget.platforms.macos import maccess
        return tuple(maccess.ACTIONS)
    from musegadget.platforms.linux import xatspi
    return tuple(xatspi.ACTIONS)


def _act(step: dict, where: str) -> dict:
    """An act step's ui.act params, with Android's checks and wording."""
    if (step.get("ref") is None) == (step.get("find_text") in (None, "")):
        raise InputError(f"{where}: act needs ref or find_text (one of them)")
    action = str(step.get("action") or "click")
    actions = act_actions()
    if action not in actions:
        raise InputError(f"{where}: action must be one of {', '.join(actions)}")
    if action in ("set_text", "set_value", "type") and not isinstance(step.get("text"), str):
        raise InputError(f"{where}: {action} needs text")
    act = {"action": action}
    if step.get("ref") is not None:
        try:
            act["ref"] = refs.ref_param(step["ref"])
        except ValueError as exc:
            raise InputError(f"{where}: ref: {exc}") from None
    else:
        if not isinstance(step["find_text"], str):
            raise InputError(f"{where}: find_text must be text")
        act["find_text"] = step["find_text"]
    for key in ("role", "text"):
        if step.get(key) is not None:
            if not isinstance(step[key], str):
                raise InputError(f"{where}: {key} must be text")
            act[key] = step[key]
    return act


def ui_act_params(act: dict) -> dict:
    """An act step as this computer's ui.act takes it: Windows sets text with set_value
    (value); the Mac finds by name (its ui.act has no find_text)."""
    params = dict(act)
    if host.WINDOWS and params["action"] == "set_text":
        params["action"] = "set_value"
    if host.WINDOWS and params["action"] == "set_value" and "text" in params:
        params["value"] = params.pop("text")
    if host.MACOS and "find_text" in params:
        params["name"] = params.pop("find_text")
    return params


def _default_launch(params: dict) -> dict:
    if host.WINDOWS:
        from musegadget import apps
        return apps.app_start(params)
    if host.MACOS:
        from musegadget.platforms.macos import mapps
        return mapps.app_start(params)
    from musegadget.platforms.linux import xapps
    return xapps.app_start(params)


def _default_act(params: dict) -> dict:
    if host.WINDOWS:
        from musegadget.platforms.windows import uia_actions
        return uia_actions.ui_act(params)
    if host.MACOS:
        from musegadget.platforms.macos import maccess
        return maccess.act(params)
    from musegadget.platforms.linux import xatspi
    return xatspi.act(params)


def _step_errors() -> tuple:
    """What app.start / ui.act raise to say why they could not (becomes the step's error)."""
    from musegadget import apps
    errors = [apps.AppError, uia.UiaError, winmgr.WindowError]
    for module, name in (("musegadget.platforms.linux.xsession", "XError"),
                         ("musegadget.platforms.macos.macsession", "MacError"),
                         ("musegadget.inputlock", "InputBusy")):
        try:
            errors.append(getattr(__import__(module, fromlist=[name]), name))
        except Exception:
            pass
    return tuple(errors)


def _expect(raw, scale, origin_x, origin_y, where: str) -> dict:
    """A checked expect: the condition object and how long to wait for it."""
    from musegadget import triggers
    if not isinstance(raw, dict):
        raise InputError(f"{where}: expect must be an object like {{\"when\": \"pixel\", ...}}")
    when = str(raw.get("when") or "").lower()
    if when not in EXPECT_KINDS:
        raise InputError(f"{where}: expect.when must be one of {', '.join(EXPECT_KINDS)}")
    if when == "pixel" and not raw.get("color"):
        raise InputError(f"{where}: expect pixel needs a color")
    timeout = _int(raw, "timeout_ms", 0, MAX_EXPECT_MS, 0, f"{where}: expect")
    interval = _int(raw, "interval_ms", triggers.MIN_INTERVAL_MS[when], 10_000,
                    triggers.DEFAULT_INTERVAL_MS[when], f"{where}: expect")
    params = {k: v for k, v in raw.items() if k not in ("timeout_ms", "interval_ms")}
    params.update(scale=scale, origin_x=origin_x, origin_y=origin_y)
    try:
        condition = triggers.make_condition(params)
    except triggers.TriggerError as exc:
        raise InputError(f"{where}: expect: {exc}") from None
    return {"when": when, "condition": condition, "timeout_ms": timeout,
            "interval_s": interval / 1000}


def close_steps(steps: list[dict] | None) -> None:
    """Free the screen readers the steps' expect conditions hold."""
    for step in steps or ():
        close = getattr(step.get("expect", {}).get("condition"), "close", None)
        if close:
            try:
                close()
            except Exception:
                pass


def uia_keys(combo, where: str) -> list[int]:
    """Virtual-key codes on Windows, keysyms on Linux, in press order."""
    if host.MACOS:
        from musegadget.platforms.macos import msteps
        try:
            return msteps.parse_keys(combo)
        except InputError as exc:
            raise InputError(f"{where}: {exc}") from None
    if not host.WINDOWS:
        from musegadget.platforms.linux import xinput
        from musegadget.platforms.linux.xsession import XError
        try:
            return xinput.parse_combo(combo)
        except XError as exc:
            raise InputError(f"{where}: {exc}") from None
    try:
        return uia.parse_key_combo(combo)
    except uia.UiaError as exc:
        raise InputError(f"{where}: {exc}") from None


def _pointer(step, kind, scale, origin_x, origin_y, allow_match, where) -> dict:
    out = {"button": str(step.get("button") or "left").lower()}
    if out["button"] not in ("left", "right", "middle"):
        raise InputError(f"{where}: button must be left, right or middle")
    has_x, has_y = step.get("x") is not None, step.get("y") is not None
    if has_x != has_y:
        raise InputError(f"{where}: give both x and y")
    if (step.get("ref") is not None or step.get("to_ref") is not None) and host.ANDROID \
            and not host.WINDOWS:     # Linux resolves refs through AT-SPI (xsteps)
        raise InputError(f"{where}: ref is not supported in steps here; give x/y")
    if step.get("ref") is not None:
        if has_x:
            raise InputError(f"{where}: give x/y or ref, not both")
        try:
            out["ref"] = refs.ref_param(step["ref"])
        except ValueError as exc:
            raise InputError(f"{where}: {exc}") from None
    elif has_x:
        out["x"], out["y"] = _point(step["x"], step["y"], scale, origin_x, origin_y, where)
    elif kind in _NEEDS_POINT and not allow_match:
        raise InputError(f"{where}: {kind} needs x and y (or ref)")
    if kind == "drag":
        if step.get("to_ref") is not None:
            if step.get("end_x") is not None or step.get("dx") is not None:
                raise InputError(f"{where}: give end_x/end_y, dx/dy or to_ref, one of them")
            try:
                out["to_ref"] = refs.ref_param(step["to_ref"])
            except ValueError as exc:
                raise InputError(f"{where}: to_ref: {exc}") from None
        elif step.get("end_x") is not None or step.get("end_y") is not None:
            out["end"] = _point(step.get("end_x"), step.get("end_y"), scale,
                                origin_x, origin_y, where)
        elif step.get("dx") is not None or step.get("dy") is not None:
            out["offset"] = (_int(step, "dx", -100_000, 100_000, 0, where),
                             _int(step, "dy", -100_000, 100_000, 0, where))
        else:
            raise InputError(f"{where}: drag needs end_x/end_y, dx/dy or to_ref")
    if kind == "move_by":
        out["dx"] = _int(step, "dx", -100_000, 100_000, 0, where)
        out["dy"] = _int(step, "dy", -100_000, 100_000, 0, where)
        if not out["dx"] and not out["dy"]:
            raise InputError(f"{where}: move_by needs dx and/or dy")
    if kind == "scroll":
        out["dx"] = _int(step, "dx", -raw_input.MAX_SCROLL_NOTCHES, raw_input.MAX_SCROLL_NOTCHES, 0, where)
        out["dy"] = _int(step, "dy", -raw_input.MAX_SCROLL_NOTCHES, raw_input.MAX_SCROLL_NOTCHES, 0, where)
        if not out["dx"] and not out["dy"]:
            raise InputError(f"{where}: scroll needs dy and/or dx")
    return out


def _point(x, y, scale, origin_x, origin_y, where) -> tuple[int, int]:
    for value in (x, y):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise InputError(f"{where}: x/y must be numbers")
    return raw_input.to_screen_point(x, y, scale, origin_x or 0, origin_y or 0)


MAX_TIMES = 20      # per-repeat timestamps kept for one step


def _locate(ref: int) -> tuple[int, int]:
    try:
        return uia.ref_point(ref)
    except uia.UiaError as exc:
        raise InputError(str(exc)) from None


def _check_window(window: str) -> None:
    try:
        winmgr.check_in_front(window)
    except winmgr.WindowError as exc:
        raise InputError(str(exc)) from None


def _precise_wait(stop: threading.Event, seconds: float) -> None:
    """Sleep ``seconds`` accurately (Event.wait alone can overshoot by a
    timer tick); returns early when ``stop`` is set."""
    deadline = time.perf_counter() + seconds
    while not stop.is_set():
        left = deadline - time.perf_counter()
        if left <= 0:
            return
        stop.wait(left - 0.002 if left > 0.004 else 0)
        if left <= 0.004:
            time.sleep(0)       # spin the last few ms


class Runner:
    """Sends parsed steps; remembers held keys/buttons so they can be released."""

    def __init__(self, send=None, send_mouse=None, sleep=None,
                 locate=None, check_window=None, launch=None, act=None) -> None:
        self.launch = launch or _default_launch
        self.act = act or _default_act
        self.send = send or raw_input._send
        self.send_mouse = send_mouse or raw_input.send_mouse
        self.locate = locate or _locate
        self.check_window = check_window or _check_window
        self.held_keys: list[int] = []
        self.held_buttons: list[str] = []
        self.released: list[str] = []   # everything release() let go of
        self.timeline: list[dict] = []   # last run: when each step started and ended
        self.sent = 0                    # last run: actions sent, even when it failed
        self.outcomes: list = []         # last run: each step's outcome
        self._sleep = sleep

    def run(self, steps: list[dict], match=None, stop: threading.Event | None = None) -> int:
        """Run every step (``match`` is the point for steps without x/y); actions sent.

        The run stops at ``stop`` and past RUN_LIMIT_S; typing checks both
        between its chunks (inputlock.stop_requested), so a long type step
        stops too, not only the gaps between steps. Inside an action command
        a person's input stops it before the next step (humaninput). Each
        step's outcome is in ``self.outcomes`` afterwards."""
        stop = stop or threading.Event()
        wait = self._sleep or (lambda seconds: _precise_wait(stop, seconds))
        sent, began = 0, time.perf_counter()
        self.timeline, self.sent = [], 0
        self.outcomes = [None] * len(steps)
        limit = time.monotonic() + RUN_LIMIT_S
        self._until = limit
        watch = humaninput.watched()
        cause = [outcome.STOPPED, "not run: the sequence stopped before it"]

        def ms() -> float:
            return round((time.perf_counter() - began) * 1000, 1)
        try:
            with inputlock.stop_when(limit, stop):
                for index, step in enumerate(steps):
                    entry = {"step": index, "do": step["do"], "start_ms": ms()}
                    self.timeline.append(entry)
                    with outcome.tracking() as tracker:
                        for turn in range(step["repeat"]):
                            if stop.is_set():
                                self._mark(index, step, tracker, turn, outcome.STOPPED, "stopped")
                                return sent
                            if turn and step["gap_ms"]:
                                wait(self._capped(step["gap_ms"] / 1000))
                                if stop.is_set():
                                    self._mark(index, step, tracker, turn, outcome.STOPPED, "stopped")
                                    return sent
                            try:
                                if time.monotonic() >= limit:
                                    raise InputError(f"stopped: the sequence ran past {RUN_LIMIT_S:g} s")
                                if watch:
                                    self._check_person(turn)
                                if turn == 0:
                                    target = self._prepare(step, match, stop, entry)
                                    if watch and step.get("expect"):
                                        self._check_person(turn)     # the expect may have waited long
                                self._one(step, target, wait)
                            except InputError as exc:
                                reason = outcome.reason_for(exc)
                                if stop.is_set():       # typing cut short by trigger.stop
                                    self._mark(index, step, tracker, turn, outcome.STOPPED, str(exc))
                                    return sent
                                entry.update(failed=True, error=str(exc), end_ms=ms())
                                self._mark(index, step, tracker, turn, reason, str(exc))
                                if reason == outcome.HUMAN_INTERFERENCE:
                                    cause[:] = [reason, "not run: a person is using the device"]
                                else:
                                    cause[:] = ["not_run", f"not run: the sequence stopped at step {index}"]
                                raise InputError(f"step {index} ({step['do']}): {exc}") from None
                            sent += 1
                            self.sent = sent
                            if step["repeat"] > 1 and len(entry.setdefault("at_ms", [])) < MAX_TIMES:
                                entry["at_ms"].append(ms())
                        self.outcomes[index] = {
                            "step": index, "do": step["do"],
                            **outcome.make(outcome.DONE, outcome.SENT if tracker.sent else outcome.OK)}
                    entry["end_ms"] = ms()
        finally:
            for index, step in enumerate(steps):
                if self.outcomes[index] is None:
                    self.outcomes[index] = {"step": index, "do": step["do"],
                                            **outcome.make(outcome.NOT_SENT, *cause)}
            self.release()
        return sent

    def _check_person(self, turn: int) -> None:
        found = humaninput.interference()
        if found is not None:
            raise InputError("stopped: " + humaninput.refusal_text(found))

    def _mark(self, index: int, step: dict, tracker, turn: int, reason: str, detail: str) -> None:
        """The outcome of step ``index``, which stopped during its ``turn``-th repeat."""
        if tracker.sent:
            state = outcome.UNKNOWN
            if reason not in (outcome.HUMAN_INTERFERENCE, outcome.STOPPED):
                reason = outcome.ERROR_AFTER_SEND
            if step["repeat"] > 1:
                detail = f"{turn} of {step['repeat']} repeats sent, then: {detail}"
        else:
            state = outcome.NOT_SENT
        self.outcomes[index] = {"step": index, "do": step["do"],
                                **outcome.make(state, reason, detail)}

    _until: float | None = None     # time.monotonic() the current run must stop by

    def _left(self) -> float:
        """Seconds left before RUN_LIMIT_S (a long wait is cut there)."""
        return float("inf") if self._until is None else max(0.0, self._until - time.monotonic())

    def _capped(self, seconds: float) -> float:
        return min(seconds, self._left())

    def _prepare(self, step: dict, match, stop: threading.Event, entry: dict):
        """Check the step's window and expect; the point to act on."""
        if step.get("window"):
            self.check_window(step["window"])
        if step.get("expect"):
            point = self._expect(step["expect"], stop, entry)
            if point is not None:
                match = point
        if step.get("ref") is not None:
            return self.locate(step["ref"])
        return match

    def _expect(self, expect: dict, stop: threading.Event, entry: dict):
        """Wait until the condition holds (its matched point) or stop the run."""
        began = time.perf_counter()
        deadline = began + min(expect["timeout_ms"] / 1000, self._left())
        while True:
            try:
                hit, point, detail = expect["condition"].check()
            except Exception as exc:
                raise InputError(f"expect {expect['when']} check failed: "
                                 f"{type(exc).__name__}: {exc}") from None
            waited = round((time.perf_counter() - began) * 1000, 1)
            if hit:
                entry["expect"] = {"waited_ms": waited, **detail}
                return point
            if time.perf_counter() >= deadline or stop.is_set():
                entry["expect"] = {"waited_ms": waited, **detail}
                raise InputError(f"expect {expect['when']} did not hold"
                                 + (f" within {expect['timeout_ms']} ms" if expect["timeout_ms"] else ""))
            stop.wait(expect["interval_s"])

    def _app_step(self, step: dict) -> None:
        """launch / act: app.start / ui.act of this computer, checked by the owner's guard
        as those commands; their error stops the run at this step."""
        command, params = (("app.start", dict(step["app"])) if step["do"] == "launch"
                           else ("ui.act", ui_act_params(step["act"])))
        refused = STEP_GUARD(command, params) if STEP_GUARD else ""
        if refused:
            raise InputError(refused)
        try:
            (self.launch if step["do"] == "launch" else self.act)(params)
        except InputError:
            raise
        except _step_errors() as exc:
            raise InputError(str(exc)) from None

    def _one(self, step: dict, match, wait) -> None:
        kind = step["do"]
        if kind in APP_KINDS:
            self._app_step(step)
        elif kind == "wait":
            seconds = step["ms"] / 1000
            cut = seconds > self._left()        # would run past the limit: wait up to it
            wait(self._capped(seconds))
            if cut:
                raise InputError(f"stopped: the sequence ran past {RUN_LIMIT_S:g} s")
        elif kind == "type":
            try:
                uia._type_text(step["text"])
            except uia.UiaError as exc:
                raise InputError(str(exc)) from None
        elif kind in KEYS:
            events = uia.combo_key_events(step["vks"])
            half = len(step["vks"])
            if kind == "key":
                self.send(events)
            elif kind == "key_down":
                self.send(events[:half])
                self.held_keys.extend(vk for vk in step["vks"] if vk not in self.held_keys)
            else:
                self.send(events[half:])
                self.held_keys = [vk for vk in self.held_keys if vk not in step["vks"]]
        else:
            self._mouse(step, match)

    def _mouse(self, step: dict, match) -> None:
        kind = step["do"]
        x, y = step.get("x"), step.get("y")
        if x is None and match is not None:
            x, y = match
        if x is None and kind in _NEEDS_POINT:
            raise InputError("no x/y and nothing matched to act on")
        button = step["button"]
        options = {"button": button}
        if kind == "drag":
            if step.get("to_ref") is not None:
                end = self.locate(step["to_ref"])       # where the target is now
            else:
                end = step.get("end") or (x + step["offset"][0], y + step["offset"][1])
            options.update(end_x=end[0], end_y=end[1])
        elif kind in ("scroll", "move_by"):
            options.update(dx=step["dx"], dy=step["dy"])
            if kind == "move_by":
                x = y = None        # relative: never jump to a point first
        if kind == "drag" and button not in self.held_buttons:
            # Held from the press on: a drag that fails half way is let go by release().
            self.held_buttons.append(button)
        self.send_mouse(kind, x, y, **options)
        if kind == "down" and button not in self.held_buttons:
            self.held_buttons.append(button)
        elif kind in ("up", "click", "double", "drag") and button in self.held_buttons:
            self.held_buttons.remove(button)

    def release(self) -> list[str]:
        """Let go of everything still held; names of what was released."""
        released = []
        for vk in reversed(self.held_keys):
            try:
                self.send([("key", {"wVk": vk, "dwFlags": uia.KEYEVENTF_KEYUP
                                    | (uia.KEYEVENTF_EXTENDEDKEY if vk in uia.EXTENDED_VKS else 0)})])
                released.append(f"key 0x{vk:02X}")
            except Exception:
                pass
        for button in self.held_buttons:
            try:
                self.send([("mouse", {"dwFlags": raw_input._BUTTONS[button][1]})])
                released.append(f"{button} button")
            except Exception:
                pass
        self.held_keys, self.held_buttons = [], []
        self.released += released
        return released


def make_runner() -> Runner:
    """The runner for this computer: SendInput on Windows, XTEST on Linux."""
    if host.WINDOWS:
        return Runner()
    if host.MACOS:
        from musegadget.platforms.macos import msteps
        return msteps.MacRunner()
    from musegadget.platforms.linux import xsteps
    return xsteps.XRunner()


def run_sequence(params: dict, runner: Runner | None = None, observer=None) -> dict:
    """Run the steps. A step that stops the run (its window not in front,
    its ref gone, its expect not met) is reported, not raised, so Muse sees
    what already ran: completed=false, stopped_at, error and the timeline
    so far. With observe, ``observed`` says what changed on screen."""
    from musegadget import observe
    scale, ox, oy = params.get("scale"), params.get("origin_x") or 0, params.get("origin_y") or 0
    observe_module = observe
    if params.get("observe") and host.MACOS:
        from musegadget.platforms.macos import macsession, mobserve
        if not macsession.desktop():
            raise InputError("observe needs the Mac's desktop session; use screen.capture after the steps")
        observe_module = mobserve
    elif params.get("observe") and not host.WINDOWS:
        from musegadget.platforms.linux import xsession, xobserve
        if not xsession.desktop():
            raise InputError("observe needs a Linux X11 desktop; use screen.capture after the steps")
        observe_module = xobserve
    options = observe_module.parse(params.get("observe"), scale, ox, oy)
    steps = parse_steps(params.get("steps"), scale, ox, oy)
    runner = runner or make_runner()
    result = {"steps": len(steps), "completed": True}
    try:
        if options and observer is None:
            observer = observe_module.Observer(options)
        try:
            with inputlock.held("input.sequence"):     # re-entrant: the executor holds it already
                runner.run(steps)
        except InputError as exc:
            failed = next((e["step"] for e in runner.timeline if e.get("failed")), None)
            result.update(completed=False, stopped_at=failed, error=str(exc))
    except BaseException:
        if observer is not None:
            getattr(observer, "close", lambda: None)()
        raise
    finally:
        close_steps(steps)
    if observer is not None:
        result["observed"] = observer.report()
    result["actions"] = runner.sent
    result["timeline"] = runner.timeline
    if runner.released:
        result["released"] = runner.released
    return add_outcome(result, runner)


def add_outcome(result: dict, runner: Runner) -> dict:
    """Each step's outcome (step_outcomes) and the whole run's: the worst step;
    observe seeing no change makes a sent run unknown."""
    steps = [s for s in getattr(runner, "outcomes", None) or () if s]
    if not steps:
        return result
    result["step_outcomes"] = steps
    whole = outcome.sequence_outcome(steps, result.get("stopped_at"))
    observed = result.get("observed")
    if whole["outcome"] == outcome.DONE and isinstance(observed, dict):
        if observed.get("changed") is False and whole["outcome_reason"] == outcome.SENT:
            whole = outcome.make(outcome.UNKNOWN, outcome.NO_CHANGE,
                                 "the steps were sent, but observe saw nothing change on screen")
        elif observed.get("changed"):
            whole = outcome.make(outcome.DONE, outcome.OBSERVED)
    result.update(whole)
    return result


OPERATIONS = {"input.sequence": run_sequence}
