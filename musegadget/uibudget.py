"""The wall-clock budget of an accessibility search (ui.find, ui.act's find, ui.tree's
walk) on every platform: below the command timeout (commands.DEFAULT_TIMEOUT_MS,
30 s), so a search through a huge tree (a save panel with every folder expanded, a
long web page) stops in time and hands back what it found instead of losing it all
to the timeout.

Every platform reports it with the same keys: ``scanned`` (elements looked at) in
every result; when the budget ran out, ``truncated: true`` and a ``note``; when it
ran out with nothing found, ``count: 0`` and ``reason: "time_budget"``.
The iOS and Android apps take the same number in milliseconds (BUDGET_MS).
"""

from __future__ import annotations

import time

BUDGET_S = 20.0
BUDGET_MS = int(BUDGET_S * 1000)
REASON = "time_budget"
SPEC = (f"scanned = elements looked at. A search stops after {BUDGET_S:g} s with the matches so far "
        "(truncated=true, note); nothing found by then: count 0, reason time_budget. ")


def note(scanned: int, budget_s: float = BUDGET_S) -> str:
    return (f"the search stopped at its {budget_s:g} s time budget after {scanned} elements; "
            "these are the matches found so far")


def hint() -> str:
    return ("nothing matched before the time budget ran out: narrow the search (window=..., "
            "role/control_type, a more exact name), or ui.tree ref=... under the part you want")


class Budget:
    """Counts elements looked at and says when the time is up."""

    def __init__(self, seconds: float = BUDGET_S, clock=time.monotonic) -> None:
        self.seconds, self.clock = seconds, clock
        self.began = clock()
        self.scanned = 0
        self.expired = False

    def tick(self) -> bool:
        """One more element; False (and expired) once the time is up."""
        if self.expired:
            return False
        if self.clock() - self.began >= self.seconds:
            self.expired = True
            return False
        self.scanned += 1
        return True

    def over(self) -> bool:
        if not self.expired and self.clock() - self.began >= self.seconds:
            self.expired = True
        return self.expired

    def fields(self, found: int) -> dict:
        """The keys a result adds: scanned always; truncated/note, or reason/hint with
        nothing found, when the time ran out."""
        return fields(found, self.scanned, self.expired, self.seconds)


def fields(found: int, scanned: int, expired: bool, budget_s: float = BUDGET_S) -> dict:
    out: dict = {"scanned": int(scanned)}
    if expired:
        out["truncated"] = True
        out["note"] = note(scanned, budget_s)
        if not found:
            out.update(count=0, reason=REASON, hint=hint())
    return out


def join_note(out: dict, extra: dict) -> dict:
    """out updated with extra, an existing note kept in front of extra's."""
    if "note" in extra and out.get("note"):
        extra = {**extra, "note": f"{out['note']}; {extra['note']}"}
    out.update(extra)
    return out
