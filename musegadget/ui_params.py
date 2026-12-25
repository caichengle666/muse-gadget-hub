"""Parameters the ui.* commands share on every desktop: how an element is named.

UI Automation on Windows (platforms/windows/uia.py) and AT-SPI on the Linux desktop
(platforms/linux/xatspi.py) take the same element params with the same meaning.
"""

from __future__ import annotations

ELEMENT = {
    "name": {"type": "string", "description": "Name substring (case-insensitive)."},
    "automation_id": {"type": "string", "description": "Exact automation id."},
    "control_type": {"type": "string", "description": "e.g. Button, Edit, CheckBox, ListItem."},
    "class_name": {"type": "string", "description": "Class substring (case-insensitive); on web pages the HTML class."},
    "window": {"type": "string", "description": "Window title substring or hwnd. Default: foreground."},
    "inside_class": {"type": "string", "description": "Only elements whose own class or an ancestor's contains this."},
    "not_inside_class": {"type": "string", "description": "Skip elements whose own class or an ancestor's contains this."},
}
