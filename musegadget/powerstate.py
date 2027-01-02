"""device.health low_power_mode: the same key on every platform.

- iOS: ProcessInfo.isLowPowerModeEnabled (Swift, KeepAlive.swift); iOS throttles
  background location then, so the gadget may be suspended in the background.
- Android: PowerManager.isPowerSaveMode (Phone.info low_power_mode, Kotlin).
- Windows: battery saver, GetSystemPowerStatus SYSTEM_POWER_STATUS.SystemStatusFlag
  bit 0 (1 = battery saver on).
- Linux / macOS desktop: not read (None) with a note; a daemon on a desktop is not
  suspended by a power saver the way a phone app is.
"""
from __future__ import annotations

ANDROID_NOTE = ("Battery saver is on: Android may restrict background work, so the gadget "
                "can answer late or drop while in the background. Turn Battery saver off, "
                "or exempt Muse Gadget from battery optimisation.")
WINDOWS_NOTE = "Battery saver is on (Windows): background activity may be throttled."
DESKTOP_NOTE = "not read on this desktop (n/a: a desktop daemon is not suspended by a power saver)"


def windows_battery_saver() -> bool | None:
    """Windows battery saver on/off; None when it cannot be read."""
    try:
        import ctypes

        class _PowerStatus(ctypes.Structure):
            _fields_ = [("ACLineStatus", ctypes.c_ubyte),
                        ("BatteryFlag", ctypes.c_ubyte),
                        ("BatteryLifePercent", ctypes.c_ubyte),
                        ("SystemStatusFlag", ctypes.c_ubyte),
                        ("BatteryLifeTime", ctypes.c_ulong),
                        ("BatteryFullLifeTime", ctypes.c_ulong)]

        status = _PowerStatus()
        if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
            return None
        return bool(status.SystemStatusFlag & 1)
    except Exception:
        return None


def facts(windows: bool, android: bool, phone: dict | None = None) -> dict:
    """{"low_power_mode": bool | None, "low_power_note"?: str} for device.health."""
    if android:
        value = (phone or {}).get("low_power_mode")
        value = value if isinstance(value, bool) else None
        out: dict = {"low_power_mode": value}
        if value:
            out["low_power_note"] = ANDROID_NOTE
        return out
    if windows:
        value = windows_battery_saver()
        out = {"low_power_mode": value}
        if value:
            out["low_power_note"] = WINDOWS_NOTE
        return out
    return {"low_power_mode": None, "low_power_note": DESKTOP_NOTE}
