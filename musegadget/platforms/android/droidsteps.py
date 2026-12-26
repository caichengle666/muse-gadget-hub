"""``input.sequence`` and ``routine.*`` on an Android phone.

The engine is the shared one: ``sequence.Runner`` runs the steps (repeat,
gap_ms, exact waits, the run limit, ``window`` and ``expect`` checks, the
timeline of what ran) and ``routines`` saves and replays them. This module
gives the phone's steps and the adapters that carry them out through the
app: touch gestures, keys and typing (``droidcmds``), accessibility actions
(``ui.act``) and opening apps.

Steps (``{"do": ..., ...}``):

- tap / double / long: x, y or ref (a node from ui.find/ui.tree), duration_ms
- swipe / drag: x, y or ref, end_x/end_y or to_ref, duration_ms
- key: keys (back, home, enter, ... as for input.keyboard)
- type: text (into the focused field)
- wait: ms
- launch: package, name or uri (as app.start)
- act: find_text or ref, action (click, set_text, ...), text, role (as ui.act)

Any step may add repeat, gap_ms, window (an app's package or title: the step
runs only while it is in front) and expect (element, window, text (OCR),
image (a saved template) or pixel, checked before the step; a pointer step
without x/y acts where it matched, so ``{"do": "tap", "expect": {"when":
"text", "text": "登录"}}`` taps the text OCR found).
"""

from __future__ import annotations

from musegadget import focusguard, inputlock, raw_input, refs, routines, sequence
from musegadget.platforms.android import droid, droidcmds
from musegadget.platforms.android.droid import DroidError
from musegadget.raw_input import InputError

POINTER = ("tap", "double", "long", "swipe", "drag")
KINDS = POINTER + ("key", "type", "wait", "launch", "act")
EXPECT_KINDS = ("element", "window", "text", "image", "pixel")
COMMON = {"do", "repeat", "gap_ms", "window", "expect"}
FIELDS = {
    "tap": {"x", "y", "ref", "duration_ms"}, "double": {"x", "y", "ref", "duration_ms"},
    "long": {"x", "y", "ref", "duration_ms"},
    "swipe": {"x", "y", "ref", "end_x", "end_y", "to_ref", "duration_ms"},
    "drag": {"x", "y", "ref", "end_x", "end_y", "to_ref", "duration_ms"},
    "key": {"keys"}, "type": {"text"}, "wait": {"ms"},
    "launch": {"package", "name", "uri"},
    "act": {"ref", "find_text", "role", "action", "text"},
}
DEFAULT_MS = {"tap": 50, "double": 50, "long": 800, "swipe": 300, "drag": 1500}
LAUNCH_MS = 2500            # counted in the waits budget: app.start waits for the app
ACT_MS = 300

SPECS = {
    "input.sequence": {
        "description": (
            "Run many phone steps back to back, with exact gaps, in one call. steps is an array of "
            "objects with do = tap/double/long (x, y or ref, duration_ms), swipe/drag (x, y or ref, "
            "end_x, end_y or to_ref, duration_ms), key (keys as for input.keyboard), type (text), wait "
            "(ms), launch (package/name/uri as app.start), act (find_text or ref, action, text, role as "
            "ui.act); any step may add repeat, gap_ms, window (an app's package or title: runs only "
            "while it is in front) and expect (a trigger condition: element (text/desc/id/class_name), "
            "window, text (OCR), image (template), pixel (x, y, color); gone, timeout_ms; checked before "
            "the step; a pointer step without x/y acts where it matched, e.g. tap the text OCR found). "
            "A run that stops returns completed=false, stopped_at and error."
        ),
        "required": {"steps": {"type": "array", "description": "Step objects, run in order."}},
        "optional": {
            "scale": {"type": "number", "description": "screen.capture scale, if step x/y are image pixels."},
            "origin_x": {"type": "integer", "description": "screen.capture origin.x."},
            "origin_y": {"type": "integer", "description": "screen.capture origin.y."},
        },
        "timeout_ms": sequence.MAX_TOTAL_WAIT_MS + 30_000,
    },
}
SPECS.update({name: dict(spec) for name, spec in routines.SPECS.items()})
for _name in SPECS:
    if _name.startswith("routine."):
        SPECS[_name]["description"] = (SPECS[_name]["description"]
                                       .replace("on the PC", "on the phone"))
SPECS["routine.save"]["required"] = {
    **routines.SPECS["routine.save"]["required"],
    "steps": {"type": "array", "description": "Step objects as for input.sequence on the phone."},
}
SPECS["routine.run"]["optional"] = {"vars": routines.SPECS["routine.run"]["optional"]["vars"]}


def _whole(step: dict, key: str, low: int, high: int, default, where: str):
    value = step.get(key, default)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value):
        raise InputError(f"{where}: {key} must be a whole number")
    if not low <= int(value) <= high:
        raise InputError(f"{where}: {key} must be {low}..{high}")
    return int(value)


def _xy(step: dict, prefix: str, scale, origin_x, origin_y, where: str):
    x, y = step.get(prefix + "x"), step.get(prefix + "y")
    if x is None and y is None:
        return None
    if x is None or y is None or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in (x, y)):
        raise InputError(f"{where}: give both {prefix}x and {prefix}y as numbers")
    return raw_input.to_screen_point(x, y, scale, origin_x or 0, origin_y or 0)


def _ref(step: dict, key: str, where: str) -> int:
    try:
        return refs.ref_param(step[key])
    except ValueError as exc:
        raise InputError(f"{where}: {key}: {exc}") from None


def phone_keys(value, where: str) -> str:
    """keys as input.keyboard takes them on the phone (one, or several in order)."""
    try:
        keys = [focusguard.media_key(k) or k.lower() for k in focusguard.key_presses(value)]
    except (focusguard.KeysError, AttributeError, TypeError):
        keys = []
    if not keys or any(k not in droidcmds._KEYS for k in keys):
        raise InputError(f"{where}: keys must be one of {', '.join(droidcmds._KEYS)}")
    return ", ".join(keys)


def expect(raw, scale, origin_x, origin_y, where: str) -> dict:
    """A checked expect on the phone: the condition and how long to wait for it."""
    from musegadget import triggers
    from musegadget.platforms.android import droidtrig
    if not isinstance(raw, dict):
        raise InputError(f"{where}: expect must be an object like {{\"when\": \"element\", ...}}")
    when = str(raw.get("when") or "").lower()
    if when not in EXPECT_KINDS:
        raise InputError(f"{where}: expect.when must be one of {', '.join(EXPECT_KINDS)}")
    timeout = _whole(raw, "timeout_ms", 0, sequence.MAX_EXPECT_MS, 0, f"{where}: expect")
    interval = _whole(raw, "interval_ms", droidtrig.MIN_INTERVAL_MS[when], 10_000,
                      droidtrig.DEFAULT_INTERVAL_MS[when], f"{where}: expect")
    params = {k: v for k, v in raw.items() if k not in ("timeout_ms", "interval_ms")}
    params.update(scale=scale, origin_x=origin_x, origin_y=origin_y)
    try:
        condition = droidtrig.make_condition(params)
    except triggers.TriggerError as exc:
        raise InputError(f"{where}: expect: {exc}") from None
    return {"when": when, "condition": condition, "timeout_ms": timeout, "interval_s": interval / 1000}


def parse_steps(raw, scale=None, origin_x=0, origin_y=0, allow_match: bool = False) -> list[dict]:
    """Validate the phone's steps; coordinates come back as screen pixels. With
    ``allow_match`` (triggers) a pointer step may leave out x/y: it acts at the
    matched point. Expect conditions are closed again when a later step is bad."""
    if not isinstance(raw, list) or not raw:
        raise InputError("steps must be a non-empty array of step objects")
    if len(raw) > sequence.MAX_STEPS:
        raise InputError(f"too many steps ({len(raw)}, max {sequence.MAX_STEPS})")
    steps: list[dict] = []
    try:
        actions, waited, typed = 0, 0.0, 0
        for index, step in enumerate(raw):
            out, add_wait, add_typed = _parse_one(step, f"step {index}", scale, origin_x, origin_y,
                                                  allow_match, steps)
            actions += out["repeat"]
            waited += add_wait
            typed += add_typed
        if actions > sequence.MAX_ACTIONS:
            raise InputError(f"too many actions in total ({actions}, max {sequence.MAX_ACTIONS})")
        sequence.check_budget(typed, waited)
    except BaseException:
        sequence.close_steps(steps)
        raise
    return steps


def _parse_one(step, where, scale, origin_x, origin_y, allow_match, steps) -> tuple[dict, float, int]:
    if not isinstance(step, dict):
        raise InputError(f"{where}: must be an object like {{\"do\": \"tap\"}}")
    kind = str(step.get("do") or "").lower()
    if kind not in KINDS:
        raise InputError(f"{where}: do must be one of {', '.join(KINDS)}")
    unknown = set(step) - COMMON - FIELDS[kind]
    if unknown:
        raise InputError(f"{where}: {kind} does not take {', '.join(sorted(unknown))} "
                         f"(it takes {', '.join(sorted(FIELDS[kind]))})")
    repeat = _whole(step, "repeat", 1, sequence.MAX_REPEAT, 1, where)
    gap = _whole(step, "gap_ms", 0, sequence.MAX_TOTAL_WAIT_MS, 0, where)
    out = {"do": kind, "repeat": repeat, "gap_ms": gap}
    waited, typed = float(gap * (repeat - 1)), 0
    if step.get("window") is not None:
        window = str(step["window"]).strip()
        if not window:
            raise InputError(f"{where}: window must be an app's package or title")
        out["window"] = window
    if kind in POINTER:
        point = _xy(step, "", scale, origin_x, origin_y, where)
        if step.get("ref") is not None:
            if point is not None:
                raise InputError(f"{where}: give x/y or ref, not both")
            out["ref"] = _ref(step, "ref", where)
        out["point"] = point
        out["duration_ms"] = _whole(step, "duration_ms", 1, droidcmds.MAX_GESTURE_MS, None, where)
        if kind in ("swipe", "drag"):
            end = _xy(step, "end_", scale, origin_x, origin_y, where)
            if step.get("to_ref") is not None:
                if end is not None:
                    raise InputError(f"{where}: give end_x/end_y or to_ref, not both")
                out["to_ref"] = _ref(step, "to_ref", where)
            elif end is None:
                raise InputError(f"{where}: {kind} needs end_x and end_y (or to_ref)")
            out["end"] = end
        ms = out["duration_ms"] or DEFAULT_MS[kind]
        waited += (ms * 2 + 80 if kind == "double" else ms) * repeat
    elif kind == "key":
        out["keys"] = phone_keys(step.get("keys"), where)
    elif kind == "type":
        text = step.get("text")
        if not isinstance(text, str) or not text:
            raise InputError(f"{where}: type needs text")
        if len(text) > sequence.uia.MAX_TEXT_CHARS:
            raise InputError(f"{where}: text too long (max {sequence.uia.MAX_TEXT_CHARS} chars)")
        out["text"] = text
        typed += len(text) * repeat
        waited += sequence.typing_ms(text, windows=False, android=True) * repeat
    elif kind == "wait":
        out["ms"] = _whole(step, "ms", 0, sequence.MAX_TOTAL_WAIT_MS, 0, where)
        waited += out["ms"] * repeat
    elif kind == "launch":
        given = {k: step[k] for k in ("package", "name", "uri") if step.get(k) not in (None, "")}
        if not given or not all(isinstance(v, str) for v in given.values()):
            raise InputError(f"{where}: launch needs package, name or uri (text)")
        out["app"] = given
        waited += LAUNCH_MS * repeat
    else:   # act
        if (step.get("ref") is None) == (step.get("find_text") in (None, "")):
            raise InputError(f"{where}: act needs ref or find_text (one of them)")
        action = str(step.get("action") or "click")
        if action not in droidcmds._ACTIONS:
            raise InputError(f"{where}: action must be one of {', '.join(droidcmds._ACTIONS)}")
        if action == "set_text" and not isinstance(step.get("text"), str):
            raise InputError(f"{where}: set_text needs text")
        act = {"action": action}
        if step.get("ref") is not None:
            act["ref"] = _ref(step, "ref", where)
        else:
            if not isinstance(step["find_text"], str):
                raise InputError(f"{where}: find_text must be text")
            act["find_text"] = step["find_text"]
        for key in ("role", "text"):
            if step.get(key) is not None:
                if not isinstance(step[key], str):
                    raise InputError(f"{where}: {key} must be text")
                act[key] = step[key]
        out["act"] = act
        waited += ACT_MS * repeat
    if step.get("expect") is not None:
        out["expect"] = expect(step["expect"], scale, origin_x, origin_y, where)
        waited += out["expect"]["timeout_ms"]
    steps.append(out)
    if kind in POINTER and out["point"] is None and "ref" not in out and not allow_match \
            and "expect" not in out:
        raise InputError(f"{where}: {kind} needs x and y (or ref, or an expect to act where it matched)")
    return out, waited, typed


def _locate(ref: int) -> tuple[int, int]:
    """Where a ui.find/ui.tree node is now (refused when it changed: stale)."""
    try:
        center = droid.call("center", ref=ref)
    except DroidError as exc:
        raise InputError(str(exc)) from None
    return int(center["x"]), int(center["y"])


def check_window(window: str) -> None:
    """The step's app must be in front."""
    try:
        windows = droidcmds.guard_windows()
        wanted = droidcmds._named(windows, window)
    except DroidError as exc:
        raise InputError(str(exc)) from None
    front = droidcmds._front(windows)
    if not focusguard.same_window(front, wanted):
        raise InputError(f"{wanted['title']!r} is not in front ({focusguard.name(front)} is)")


class Runner(sequence.Runner):
    """sequence.Runner with the phone's steps: gestures and keys hold nothing afterwards."""

    def __init__(self, touch=None, keyboard=None, act=None, launch=None,
                 locate=None, check=None, sleep=None) -> None:
        super().__init__(send=lambda _events: None, send_mouse=lambda *_a, **_k: None, sleep=sleep,
                         locate=locate or _locate, check_window=check or check_window)
        self.touch = touch or droidcmds.touch
        self.keyboard = keyboard or droidcmds.keyboard
        self.act = act or droidcmds.act
        self.launch = launch or droidcmds.app_start

    def _one(self, step: dict, match, wait) -> None:
        kind = step["do"]
        if kind == "wait":
            super()._one(step, match, wait)
            return
        try:
            if kind == "key":
                self.keyboard({"keys": step["keys"]})
            elif kind == "type":
                self.keyboard({"text": step["text"]})
            elif kind == "launch":
                self.launch(dict(step["app"]))
            elif kind == "act":
                self.act(dict(step["act"]))
            else:
                self._gesture(step, match)
        except DroidError as exc:
            raise InputError(str(exc)) from None

    def _gesture(self, step: dict, match) -> None:
        point = step.get("point") or match
        if point is None:
            raise InputError("no x/y and nothing matched to act on")
        params = {"action": step["do"], "x": point[0], "y": point[1], "duration_ms": step.get("duration_ms")}
        if step["do"] in ("swipe", "drag"):
            end = self.locate(step["to_ref"]) if step.get("to_ref") is not None else step["end"]
            params.update(end_x=end[0], end_y=end[1])
        self.touch({k: v for k, v in params.items() if v is not None})

    def release(self) -> list[str]:
        return []


def run_sequence(params: dict, runner: Runner | None = None) -> dict:
    """input.sequence on the phone: as on the desktops, a step that stops the run is
    reported (completed=false, stopped_at, error, the timeline so far), not raised."""
    if params.get("observe") is not None:
        raise InputError("observe is not available on the phone; take screen.capture after the steps")
    scale, ox, oy = params.get("scale"), params.get("origin_x") or 0, params.get("origin_y") or 0
    steps = parse_steps(params.get("steps"), scale, ox, oy)
    runner = runner or Runner()
    result = {"steps": len(steps), "completed": True}
    try:
        with inputlock.held("input.sequence"):
            runner.run(steps)
    except InputError as exc:
        failed = next((e["step"] for e in runner.timeline if e.get("failed")), None)
        result.update(completed=False, stopped_at=failed, error=str(exc))
    finally:
        sequence.close_steps(steps)
    result["actions"] = runner.sent
    result["timeline"] = runner.timeline
    return sequence.add_outcome(result, runner)


def _check(steps) -> None:
    """routine.save: parse the steps now (placeholders filled with a stand-in)."""
    sample = routines.fill(steps, {name: "x" for name in routines.placeholders(steps)})
    sequence.close_steps(parse_steps(sample))


def routine_save(params: dict) -> dict:
    return routines.save(params, check=_check)


def routine_run(params: dict) -> dict:
    if params.get("observe") is not None:
        raise InputError("observe is not available on the phone; take screen.capture after the routine")
    return routines.run(params, run_steps=run_sequence)


OPERATIONS = {
    "input.sequence": run_sequence,
    "routine.save": routine_save,
    "routine.run": routine_run,
    "routine.list": routines.OPERATIONS["routine.list"],
    "routine.delete": routines.OPERATIONS["routine.delete"],
}
