"""``code.run``: a Python snippet run inside the daemon, with every command at hand.

Loops, branches and waits that would each cost a round trip to Muse run
here in one call. ``call(command, **params)`` runs any device command the
way Muse would (the owner's guard included) and returns its payload, or
raises ``CommandFailed``. Variables persist between runs until ``reset``.

The snippet's ``print`` output comes back as ``stdout``; a final bare
expression comes back as ``value``. A run past its ``timeout_ms`` is
stopped at its next Python line (``sleep`` here wakes up for it too).
Modifier keys still down when a run fails are released.
"""

from __future__ import annotations

import ast
import contextvars
import json
import sys
import threading
import time
import traceback

DEFAULT_TIMEOUT_MS = 60_000
MAX_TIMEOUT_MS = 600_000
MAX_STDOUT_CHARS = 20_000
MAX_CODE_CHARS = 100_000
JOIN_GRACE_S = 5.0     # past the timeout, how long a call inside the run gets to return

SPECS = {
    "code.run": {
        "description": (
            "Run Python on the PC inside this daemon, not sandboxed. call(command, **params) runs "
            "any device command (ui.find, input.sequence, screen.ocr, ...) and returns its payload, "
            "raising CommandFailed on error; sleep(seconds) waits. Variables persist across runs: "
            "carried_over lists the ones this run started with, kept the ones the next run will see. "
            "Returns stdout (print), value (a final bare expression) and completed; a failed run "
            "has error and the stdout so far."
        ),
        "required": {
            "code": {"type": "string", "description": "Python source."},
        },
        "optional": {
            "timeout_ms": {"type": "integer", "description": "Stop the run after this long. Default 60000, max 600000."},
            "reset": {"type": "boolean", "description": "Forget all variables first."},
            "keep": {"type": "boolean", "description": "false: forget this run's variables afterwards. Default true."},
        },
        "timeout_ms": MAX_TIMEOUT_MS + 30_000,
    },
}


class CommandFailed(Exception):
    """A command run through call() returned an error."""


class RunStopped(BaseException):
    """The run passed its time limit (not catchable by a plain ``except Exception``)."""


class CodeError(Exception):
    """code.run could not start the run."""


class Runtime:
    def __init__(self, call_command, release_keys=None) -> None:
        self._call_command = call_command
        self._release_keys = release_keys or (lambda: [])
        self._lock = threading.Lock()
        self._stuck: dict | None = None     # a timed-out run's worker still inside a call
        self._names: dict = {}
        self.reset()

    BUILTIN_NAMES = frozenset({"__name__", "__builtins__", "CommandFailed", "json", "time",
                               "print", "call", "sleep"})

    def reset(self) -> None:
        self._names = {"__name__": "__gadget__", "CommandFailed": CommandFailed,
                       "json": json, "time": time}

    def user_names(self) -> list[str]:
        """The variables (and imports) a snippet left behind."""
        return sorted(n for n in self._names if n not in self.BUILTIN_NAMES and not n.startswith("__"))

    def run(self, params: dict) -> dict:
        code = params.get("code")
        if not isinstance(code, str) or not code.strip():
            raise CodeError("code must be Python source")
        if len(code) > MAX_CODE_CHARS:
            raise CodeError(f"code is too long (max {MAX_CODE_CHARS} characters)")
        timeout_ms = int(params.get("timeout_ms") or DEFAULT_TIMEOUT_MS)
        timeout_ms = max(100, min(timeout_ms, MAX_TIMEOUT_MS))
        try:
            body, last = split_last_expression(code)
        except SyntaxError as exc:
            raise CodeError(f"syntax error line {exc.lineno}: {exc.msg}") from None
        if not self._lock.acquire(blocking=False):
            raise CodeError("another code.run is still running")
        try:
            stuck = self.stuck()
            if stuck:
                raise CodeError(f"previous code.run still stuck in {stuck['in']}, "
                                f"{stuck['seconds']:g} s; a new run can start once it returns")
            if params.get("reset"):
                self.reset()
            before = self.user_names()
            result = self._run(body, last, timeout_ms / 1000)
            if before:
                result["carried_over"] = before
            if params.get("keep", True) is False:
                self.reset()
            kept = self.user_names()
            result["kept"] = kept[:50]
            if len(kept) > 50:
                result["kept_more"] = len(kept) - 50
            return result
        finally:
            self._lock.release()

    def stuck(self) -> dict | None:
        """{in, seconds} while a timed-out run's worker has not returned yet."""
        stuck = self._stuck
        if stuck is None:
            return None
        if not stuck["thread"].is_alive():
            self._stuck = None
            return None
        calling = stuck["state"].get("calling")
        where = calling[0] if calling else "its own code"
        since = calling[1] if calling else stuck["since"]
        return {"in": where, "seconds": round(time.monotonic() - since)}

    def _run(self, body, last, timeout_s: float) -> dict:
        out: list[str] = []
        size = [0]
        deadline = time.monotonic() + timeout_s
        state: dict = {}

        def emit(*values, sep=" ", end="\n", **_ignored):
            text = sep.join(str(v) for v in values) + end
            if size[0] < MAX_STDOUT_CHARS:
                out.append(text[:MAX_STDOUT_CHARS - size[0]])
            size[0] += len(text)

        def check():
            if time.monotonic() > deadline:
                raise RunStopped(f"stopped after {timeout_s:g} s (timeout_ms)")

        def sleep(seconds):
            end = time.monotonic() + max(0.0, float(seconds))
            while True:
                check()
                left = end - time.monotonic()
                if left <= 0:
                    return
                time.sleep(min(left, 0.05))

        # Positional-only: a command's own `command`/`params` (system.run command=...)
        # goes through **kwargs instead of clashing with call's parameters.
        def call(command, params=None, /, **kwargs):
            check()
            state["calling"] = (str(command), time.monotonic())
            try:
                result = self._call_command(str(command), {**(params or {}), **kwargs})
            finally:
                state.pop("calling", None)
            if not result.get("ok"):
                raise CommandFailed(f"{command}: {result.get('error')}")
            return result.get("payload")

        def line(frame, event, arg):
            check()
            return line

        def tracer(frame, event, arg):     # only the snippet's own lines, not the commands'
            if frame.f_code.co_filename != "<code.run>":
                return None
            check()
            return line

        self._names.update(print=emit, call=call, sleep=sleep)
        ending = threading.Lock()       # the worker finishing vs. the run giving up on it

        def work():
            sys.settrace(tracer)
            try:
                exec(body, self._names)
                if last is not None:
                    state["value"] = eval(last, self._names)
            except BaseException as exc:    # the run's own errors, SystemExit included
                state["error"] = exc
                state["trace"] = traceback.format_exc(limit=8)
            finally:
                sys.settrace(None)
                with ending:
                    state["finished"] = True
                    abandoned = state.get("abandoned")
                if abandoned:
                    # Given up on while stuck: only now, with nothing more coming
                    # from it, let go of what it may have left held down.
                    try:
                        self._release_keys()
                    except Exception:
                        pass

        started = time.monotonic()
        # The account the run is for (control.py) follows its calls into the worker.
        worker = threading.Thread(target=contextvars.copy_context().run, args=(work,),
                                  name="code.run", daemon=True)
        worker.start()
        worker.join(timeout_s + JOIN_GRACE_S)
        result: dict = {"stdout": "".join(out), "completed": True}
        if size[0] > MAX_STDOUT_CHARS:
            result["stdout_truncated"] = True
        with ending:
            stuck = worker.is_alive() and not state.get("finished")
            if stuck:
                state["abandoned"] = True
        if stuck:
            # The worker cannot be killed; the runtime stays busy until it returns,
            # so a new run never shares the variables (or the input) with it.
            self._stuck = {"thread": worker, "state": state, "since": time.monotonic()}
            calling = state.get("calling")
            result.update(completed=False, error=(
                f"still running after {timeout_s:g} s inside "
                + (calling[0] if calling else "a call") + " that does not return; "
                "it is left running in the background and code.run refuses new runs until it ends"))
        elif "error" in state:
            exc = state["error"]
            result.update(completed=False, error=_short_error(exc, state["trace"]))
        elif state.get("value") is not None:
            result["value"] = _plain(state["value"])
        if not result["completed"] and not stuck:
            # (a stuck worker may still be typing: it releases in its own finally)
            released = self._release_keys()
            if released:
                result["released"] = released
        result["run_ms"] = int((time.monotonic() - started) * 1000)
        return result


def split_last_expression(code: str):
    """(compiled body, compiled last expression or None)."""
    tree = ast.parse(code, filename="<code.run>", mode="exec")
    last = None
    if tree.body and isinstance(tree.body[-1], ast.Expr):
        last = compile(ast.Expression(tree.body.pop().value), "<code.run>", "eval")
    return compile(tree, "<code.run>", "exec"), last


def _plain(value):
    """The value as JSON carries it, else its repr."""
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        return repr(value)


def _short_error(exc: BaseException, trace: str) -> str:
    if isinstance(exc, (RunStopped, CommandFailed)):
        return f"{type(exc).__name__}: {exc}"
    lines = [line for line in trace.splitlines() if "<code.run>" in line or not line.startswith("  ")]
    return "\n".join(lines[-12:])
