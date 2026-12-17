"""Which kind of computer this is; read at call time so tests can switch it."""

from __future__ import annotations

import os
import sys

WINDOWS = os.name == "nt"
# Python 3.13+ inside an Android app (Chaquopy) reports "android".
ANDROID = sys.platform == "android"


def name() -> str:
    return "windows" if WINDOWS else "android" if ANDROID else "linux"
