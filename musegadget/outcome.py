"""``outcome``: whether an action command reached the device, in three states.

Every command that changes the device (click, type, keys, touch, a window or
app change, a browser action) answers with::

    outcome         done | not_sent | unknown
    outcome_reason  short machine code (sent, confirmed, observed, ref_stale,
                    focus_changed, human_interference, policy, error_after_send, ...)
    outcome_detail  one human sentence (optional)

- ``done``: sent, and confirmed by a check the command already makes when one
  was asked for (``observe``, the text read back after typing, ``verified``);
  otherwise ``outcome_reason="sent"``: sent, not confirmed. Nothing extra is
  waited for, read or captured to confirm: confirmation costs no time.
- ``not_sent``: definitely nothing was sent (validation, a stale ref, the focus
  guard, the owner's guard, a person using the device): safe to fix and retry.
- ``unknown``: something may have gone out (an error after the first event was
  sent, ``observe`` saw no change, a typed text not read back): check the screen
  before repeating; it is never repeated automatically.

How "sent" is known: every place that really sends input or changes the
device calls ``sending()`` right before it does (SendInput, XTEST, the uinput
seat, the phone's bridge, a window or app change, a DevTools input). The
executor tracks each action command (``tracking``); an error with no
``sending()`` before it is ``not_sent``, one after it ``unknown``. Pure Python,
no platform imports.
"""

from __future__ import annotations

import contextlib
import threading

DONE = "done"
NOT_SENT = "not_sent"
UNKNOWN = "unknown"
STATES = (DONE, NOT_SENT, UNKNOWN)
_RANK = {DONE: 0, NOT_SENT: 1, UNKNOWN: 2}

# outcome_reason codes
SENT = "sent"                       # sent; nothing confirmed it (no observe / read-back asked)
CONFIRMED = "confirmed"             # sent and read back as expected
OBSERVED = "observed"               # sent and observe saw the screen change
OK = "ok"                           # done, and nothing needed sending (already so)
NO_CHANGE = "no_change"             # observe saw no change
READBACK_MISMATCH = "readback_mismatch"
ERROR_AFTER_SEND = "error_after_send"
REF_STALE = "ref_stale"
FOCUS_CHANGED = "focus_changed"
HUMAN_INTERFERENCE = "human_interference"
NOT_FOUND = "not_found"
INVALID_PARAMS = "invalid_params"
UNSUPPORTED = "unsupported"
PERMISSION = "permission"
GUARD_REFUSED = "guard_refused"
POLICY = "policy"                   # the owner's choice (a blocked app on screen, paused): don't retry
INPUT_BUSY = "input_busy"
EXPECT_FAILED = "expect_failed"
STOPPED = "stopped"
REFUSED = "refused"
REPLAY_REFUSED = "replay_refused"
CONNECTION_LOST = "connection_lost"


def make(state: str, reason: str, detail: str = "") -> dict:
    """{"outcome", "outcome_reason"[, "outcome_detail"]}."""
    if state not in _RANK:
        raise ValueError(f"outcome must be one of {', '.join(STATES)}")
    out = {"outcome": state, "outcome_reason": reason}
    if detail:
        out["outcome_detail"] = detail[:300]
    return out


def worst(states) -> str:
    """The worst of ``states``: unknown > not_sent > done (done when empty)."""
    found = DONE
    for state in states:
        if _RANK.get(state, 2) > _RANK[found]:
            found = state if state in _RANK else UNKNOWN
    return found


def has(container) -> bool:
    return isinstance(container, dict) and container.get("outcome") in _RANK


# --- was anything sent? ----------------------------------------------------------

class Tracker:
    """Records whether anything was sent while it is current (and tells its parent)."""

    __slots__ = ("sent", "parent")

    def __init__(self, parent: "Tracker | None" = None) -> None:
        self.sent = False
        self.parent = parent


_local = threading.local()
# Called on every sending() (humaninput notes Muse's own input there); must be cheap.
listeners: list = []


def sending() -> None:
    """Call right BEFORE sending input or changing the device (cheap; any thread)."""
    tracker = getattr(_local, "tracker", None)
    while tracker is not None:
        tracker.sent = True
        tracker = tracker.parent
    for listener in listeners:
        try:
            listener()
        except Exception:
            pass


def current() -> Tracker | None:
    return getattr(_local, "tracker", None)


@contextlib.contextmanager
def tracking():
    """A Tracker for the work inside (nested: a step inside a command marks both)."""
    parent = getattr(_local, "tracker", None)
    tracker = Tracker(parent)
    _local.tracker = tracker
    try:
        yield tracker
    finally:
        _local.tracker = parent


def was_sent() -> bool:
    tracker = getattr(_local, "tracker", None)
    return bool(tracker and tracker.sent)


# --- reasons from error text ------------------------------------------------------

_REASONS = (
    (REF_STALE, ("is stale", "ref is gone", "is gone: its element", "changed since",
                 "no longer exists", "its window has closed", "controls look like it",
                 "unknown ref", "no longer resolves", "no node with ref",
                 "is gone from the screen")),
    (FOCUS_CHANGED, ("the window in front is", "you were working in", "is not in front",
                     "nothing typed:", "nothing clicked:", "not the window", "came to the front")),
    (HUMAN_INTERFERENCE, ("person is using",)),
    (INPUT_BUSY, ("input busy",)),
    (PERMISSION, ("accessibility service is off", "permission", "elevated", "access denied",
                  "not allowed", "screen locked", "locked")),
    (UNSUPPORTED, ("not supported", "not available", "unsupported", "needs a linux",
                   "needs an x11", "only on", "not running inside")),
    (NOT_FOUND, ("no window", "no visible element", "not found", "no element", "no app",
                 "no such", "found no", "nothing matched", "no program", "does not exist")),
    (EXPECT_FAILED, ("expect ",)),
    (STOPPED, ("stopped",)),
    (INVALID_PARAMS, ("must be", "give ", "is required", "needs ", "does not take",
                      "too long", "too many", "invalid", "unknown", "only for", "not both")),
)


def reason_for(error, default: str = REFUSED) -> str:
    """A reason code for an error (its ``outcome_reason`` attribute, else its text)."""
    reason = getattr(error, "outcome_reason", None)
    if isinstance(reason, str) and reason:
        return reason
    text = str(error or "").lower()
    for code, needles in _REASONS:
        if any(n in text for n in needles):
            return code
    return default


# --- a result's outcome -----------------------------------------------------------

def from_payload(payload: dict, sent: bool) -> dict:
    """Outcome of a successful action, from the checks its result already carries."""
    observed = payload.get("observed")
    if isinstance(observed, dict) and observed.get("changed") is False:
        return make(UNKNOWN, NO_CHANGE, "sent, but observe saw nothing change on screen")
    if payload.get("window_changed") is False:
        return make(UNKNOWN, NO_CHANGE, "sent, but the window did not change (verify)")
    if payload.get("verified") is False:
        return make(UNKNOWN, READBACK_MISMATCH,
                    "sent, but reading it back did not show the expected result")
    if (isinstance(observed, dict) and observed.get("changed")) or payload.get("window_changed"):
        return make(DONE, OBSERVED)
    if payload.get("verified") is True:
        return make(DONE, CONFIRMED)
    return make(DONE, SENT if sent else OK)


def for_error(error, sent: bool) -> dict:
    """Outcome of an action that failed with ``error`` (an exception or its text).

    An exception may know better: ``outcome_state`` (e.g. a helper thread's
    invoke that never happened says not_sent)."""
    state = getattr(error, "outcome_state", None)
    if state == NOT_SENT:
        return make(NOT_SENT, reason_for(error), "nothing was sent")
    if state == UNKNOWN:
        sent = True
    if sent:
        return make(UNKNOWN, ERROR_AFTER_SEND,
                    "failed after input was sent; check the screen before repeating")
    return make(NOT_SENT, reason_for(error), "nothing was sent")


def apply(result: dict, sent: bool, error=None) -> dict:
    """``result`` (a link.result dict) with its outcome fields set, kept if already there.

    A success carries them in its payload; a failure next to ``error``, whose
    text also ends with them, so a reader of the text alone sees it too."""
    if result.get("ok"):
        payload = result.get("payload")
        if isinstance(payload, dict) and not has(payload):
            payload.update(from_payload(payload, sent))
        return result
    if has(result):
        return result
    fields = for_error(error if error is not None else result.get("error"), sent)
    result.update(fields)
    if isinstance(result.get("error"), str) and "[outcome " not in result["error"]:
        result["error"] += f" [outcome {fields['outcome']}: {fields['outcome_reason']}]"
    return result


def refused(result: dict, reason: str, detail: str = "") -> dict:
    """A pre-send refusal (guard, human, control): not_sent with ``reason``."""
    result.update(make(NOT_SENT, reason, detail or "nothing was sent"))
    if isinstance(result.get("error"), str) and "[outcome " not in result["error"]:
        result["error"] += f" [outcome not_sent: {reason}]"
    return result


# --- input.sequence ---------------------------------------------------------------

def sequence_outcome(step_outcomes: list[dict], stopped_at=None) -> dict:
    """The batch outcome from each step's: the worst step; a not_sent batch says where it stopped."""
    states = [s.get("outcome") for s in step_outcomes]
    state = worst(states)
    if state == DONE:
        reasons = {s.get("outcome_reason") for s in step_outcomes}
        return make(DONE, SENT if SENT in reasons else (CONFIRMED if reasons == {CONFIRMED} else OK))
    first = next(s for s in step_outcomes if s.get("outcome") == state)
    done = sum(1 for s in step_outcomes if s.get("outcome") == DONE)
    where = stopped_at if stopped_at is not None else first.get("step")
    if state == UNKNOWN:
        detail = f"step {first.get('step')} may have been sent but is unconfirmed; check before repeating"
    else:
        detail = f"stopped at step {where}; {done} step(s) before it ran, the rest were not sent"
    out = make(state, first.get("outcome_reason") or REFUSED, detail)
    if state == NOT_SENT:
        out["outcome_stopped_at"] = where
    return out


# --- which commands are actions ---------------------------------------------------

# Every command that changes the device. Read-only commands carry no outcome.
ACTION_COMMANDS = frozenset({
    "ui.act", "ui.window", "input.mouse", "input.keyboard", "input.sequence", "input.touch",
    "input.post", "routine.run", "app.start", "clipboard.set",
    "browser.start", "browser.navigate", "browser.input", "browser.eval", "browser.dialog",
    "browser.tabs",
    # Android (brought over from the iPhone app): ui.alert presses a button unless action=get.
    "ui.alert", "app.stop", "app.install", "app.uninstall", "location.set",
    # Android and iPhone: opens Recents / the App Switcher (and taps a card with open=).
    "ui.app_switcher",
})
# Actions a person using the device does not block: input.post sends window messages
# to a back window without the real cursor or focus.
NOT_HUMAN_CHECKED = frozenset({"input.post"})
READ_ONLY_ACTS = frozenset({"get_text"})


def is_action(command: str, params: dict | None = None) -> bool:
    if command not in ACTION_COMMANDS:
        return False
    params = params or {}
    if command == "ui.act":
        return str(params.get("action") or "").lower() not in READ_ONLY_ACTS
    if command == "ui.alert":
        return str(params.get("action") or "get").lower() != "get" or bool(params.get("button"))
    if command == "browser.tabs":
        return str(params.get("action") or "list").lower() != "list"
    return True


def human_checked(command: str) -> bool:
    return command not in NOT_HUMAN_CHECKED
