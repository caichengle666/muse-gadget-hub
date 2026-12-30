"""macOS desktop: Quartz (CoreGraphics) events and window list, mss capture,
System Events (Accessibility) for window actions, ``open`` for programs.

The daemon runs as the signed-in user (not root, unlike Linux): macOS only lets a
process in the user's GUI session post input or read the screen, and only after the
user allows it once in System Settings → Privacy & Security (Accessibility for
input and window actions, Screen Recording for screen.capture and window titles).

Modules:
``macsession``  pyobjc loading, permissions, displays, osascript.
``mwindows``    ui.windows / ui.window, the typing/click target check.
``mscreen``     screen.capture.
``minput``      input.mouse / input.keyboard (CGEvent).
``mapps``       app.start.
``mhuman``      a person's input (HID idle time), for humaninput.

Like every platform folder, these import on any OS: pyobjc is loaded only when a
function needs it.
"""
