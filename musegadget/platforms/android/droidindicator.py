"""The indicator's Android backend: an accessibility overlay drawn by the app.

``Indicator.kt`` draws it (TYPE_ACCESSIBILITY_OVERLAY, not touchable, not
focusable, no overlay permission needed). Both calls only post to the app's
main thread and return at once; the app catches a bad window token or display
and answers ``{"shown": false, "degraded": why}``, which turns
``indicator.status()`` to degraded without failing the command.
"""

from __future__ import annotations

from musegadget import indicator
from musegadget.platforms.android import droid


class Backend:
    def show(self, text: str) -> dict:
        return droid.call("indicator_show", title=indicator.TITLE, text=str(text))

    def hide(self) -> dict:
        return droid.call("indicator_hide")


def install() -> None:
    indicator.set_backend(Backend())
