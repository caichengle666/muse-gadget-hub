"""Which kind of computer this is; read at call time so tests can switch it."""

from __future__ import annotations

import os

WINDOWS = os.name == "nt"


def name() -> str:
    return "windows" if WINDOWS else "linux"
