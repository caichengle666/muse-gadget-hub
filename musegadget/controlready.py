"""device.health's ``control_ready`` / ``control_reason`` on every platform: whether
input and UI control (input.*, ui.*) can work here now, and when not, why in one
short line. The same keys on Windows, macOS, the Linux desktop, Android and iOS
(the iOS app answers them itself: developer services connected and the DDI mounted).
Read from facts device.health already gathered; nothing new is asked of the system.
"""

from __future__ import annotations


def judge(health: dict, windows: bool, android: bool, mac: bool, linux_desktop=None) -> dict:
    ready, reason = True, ""
    if windows:
        s = health.get("session") if isinstance(health.get("session"), dict) else {}
        if s.get("state") == "disconnected" or s.get("locked"):
            ready, reason = False, s.get("note") or "the session is locked or disconnected"
    elif android:
        phone = health.get("phone") if isinstance(health.get("phone"), dict) else {}
        perms = phone.get("permissions") if isinstance(phone.get("permissions"), dict) else {}
        if health.get("phone_error"):
            ready, reason = False, f"the app's bridge did not answer: {health['phone_error']}"[:300]
        elif perms and not perms.get("accessibility_connected", perms.get("accessibility")):
            ready = False
            reason = ("the accessibility service is switched on but not connected: switch Muse Gadget "
                      "off and on again in Settings › Accessibility"
                      if perms.get("accessibility_enabled") else
                      "the accessibility service is off: Settings › Accessibility › Muse Gadget › on")
    elif mac:
        m = health.get("mac_desktop") if isinstance(health.get("mac_desktop"), dict) else {}
        if m and m.get("desktop") is False:
            ready, reason = False, "no signed-in desktop session (logged out or at the login window)"
        elif m.get("accessibility") is False:
            from musegadget.platforms.macos import macsession
            ready, reason = False, f"no Accessibility permission: {macsession.ACCESSIBILITY_HINT}"
    elif linux_desktop is False:
        ready, reason = False, ("no graphical desktop session (X11 or Wayland) found: input and ui.* "
                                "are not available")
    out = {"control_ready": ready}
    if not ready:
        out["control_reason"] = reason
    return out
