"""Which kind of computer this is; read at call time so tests can switch it."""

from __future__ import annotations

import os
import sys

WINDOWS = os.name == "nt"
# Python 3.13+ inside an Android app (Chaquopy) reports "android"; 3.12 and older
# (the 32-bit APK runs 3.11) report "linux", so also look for Android's runtime.
ANDROID = sys.platform == "android" or hasattr(sys, "getandroidapilevel") or (
    sys.platform == "linux" and bool(os.environ.get("ANDROID_ROOT")) and bool(os.environ.get("ANDROID_DATA")))
MACOS = sys.platform == "darwin"


def name() -> str:
    return "windows" if WINDOWS else "android" if ANDROID else "macos" if MACOS else "linux"
