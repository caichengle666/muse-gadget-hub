"""X keysyms (what xinput parses keys and text into) as Linux evdev key codes.

A uinput keyboard sends key codes, and the compositor turns them into
characters with the person's layout. This table is the US layout, the
default on Chinese and English installs: printable ASCII, the named keys
(Return, F1-F24, arrows, modifiers, media keys). A character it lacks
(Chinese, accents, emoji) is not typed as keys at all: the seat pastes it.
"""

from __future__ import annotations

# linux/input-event-codes.h
KEY = {
    "ESC": 1, "1": 2, "2": 3, "3": 4, "4": 5, "5": 6, "6": 7, "7": 8, "8": 9, "9": 10, "0": 11,
    "MINUS": 12, "EQUAL": 13, "BACKSPACE": 14, "TAB": 15,
    "Q": 16, "W": 17, "E": 18, "R": 19, "T": 20, "Y": 21, "U": 22, "I": 23, "O": 24, "P": 25,
    "LEFTBRACE": 26, "RIGHTBRACE": 27, "ENTER": 28, "LEFTCTRL": 29,
    "A": 30, "S": 31, "D": 32, "F": 33, "G": 34, "H": 35, "J": 36, "K": 37, "L": 38,
    "SEMICOLON": 39, "APOSTROPHE": 40, "GRAVE": 41, "LEFTSHIFT": 42, "BACKSLASH": 43,
    "Z": 44, "X": 45, "C": 46, "V": 47, "B": 48, "N": 49, "M": 50,
    "COMMA": 51, "DOT": 52, "SLASH": 53, "RIGHTSHIFT": 54, "KPASTERISK": 55, "LEFTALT": 56,
    "SPACE": 57, "CAPSLOCK": 58,
    "F1": 59, "F2": 60, "F3": 61, "F4": 62, "F5": 63, "F6": 64, "F7": 65, "F8": 66, "F9": 67,
    "F10": 68, "NUMLOCK": 69, "SCROLLLOCK": 70,
    "KP7": 71, "KP8": 72, "KP9": 73, "KPMINUS": 74, "KP4": 75, "KP5": 76, "KP6": 77,
    "KPPLUS": 78, "KP1": 79, "KP2": 80, "KP3": 81, "KP0": 82, "KPDOT": 83,
    "102ND": 86, "F11": 87, "F12": 88, "KPENTER": 96, "RIGHTCTRL": 97, "KPSLASH": 98,
    "SYSRQ": 99, "RIGHTALT": 100, "HOME": 102, "UP": 103, "PAGEUP": 104, "LEFT": 105,
    "RIGHT": 106, "END": 107, "DOWN": 108, "PAGEDOWN": 109, "INSERT": 110, "DELETE": 111,
    "MUTE": 113, "VOLUMEDOWN": 114, "VOLUMEUP": 115, "PAUSE": 119, "LEFTMETA": 125,
    "RIGHTMETA": 126, "COMPOSE": 127, "NEXTSONG": 163, "PLAYPAUSE": 164, "PREVIOUSSONG": 165,
    "STOPCD": 166,
    "F13": 183, "F14": 184, "F15": 185, "F16": 186, "F17": 187, "F18": 188, "F19": 189,
    "F20": 190, "F21": 191, "F22": 192, "F23": 193, "F24": 194,
}
BTN_LEFT, BTN_RIGHT, BTN_MIDDLE = 0x110, 0x111, 0x112

# US layout: character -> (key, shift)
_US_ROWS = {
    "`": ("GRAVE", False), "~": ("GRAVE", True),
    "1": ("1", False), "!": ("1", True), "2": ("2", False), "@": ("2", True),
    "3": ("3", False), "#": ("3", True), "4": ("4", False), "$": ("4", True),
    "5": ("5", False), "%": ("5", True), "6": ("6", False), "^": ("6", True),
    "7": ("7", False), "&": ("7", True), "8": ("8", False), "*": ("8", True),
    "9": ("9", False), "(": ("9", True), "0": ("0", False), ")": ("0", True),
    "-": ("MINUS", False), "_": ("MINUS", True), "=": ("EQUAL", False), "+": ("EQUAL", True),
    "[": ("LEFTBRACE", False), "{": ("LEFTBRACE", True),
    "]": ("RIGHTBRACE", False), "}": ("RIGHTBRACE", True),
    "\\": ("BACKSLASH", False), "|": ("BACKSLASH", True),
    ";": ("SEMICOLON", False), ":": ("SEMICOLON", True),
    "'": ("APOSTROPHE", False), '"': ("APOSTROPHE", True),
    ",": ("COMMA", False), "<": ("COMMA", True), ".": ("DOT", False), ">": ("DOT", True),
    "/": ("SLASH", False), "?": ("SLASH", True), " ": ("SPACE", False),
    "\n": ("ENTER", False), "\t": ("TAB", False),
}
CHARS: dict[str, tuple[int, bool]] = {ch: (KEY[k], s) for ch, (k, s) in _US_ROWS.items()}
for _c in "abcdefghijklmnopqrstuvwxyz":
    CHARS[_c] = (KEY[_c.upper()], False)
    CHARS[_c.upper()] = (KEY[_c.upper()], True)

# Named keysyms (X11 keysymdef.h) -> key
NAMED = {
    0xFF08: "BACKSPACE", 0xFF09: "TAB", 0xFF0D: "ENTER", 0xFF13: "PAUSE", 0xFF14: "SCROLLLOCK",
    0xFF15: "SYSRQ", 0xFF1B: "ESC", 0xFF50: "HOME", 0xFF51: "LEFT", 0xFF52: "UP", 0xFF53: "RIGHT",
    0xFF54: "DOWN", 0xFF55: "PAGEUP", 0xFF56: "PAGEDOWN", 0xFF57: "END", 0xFF61: "SYSRQ",
    0xFF63: "INSERT", 0xFF67: "COMPOSE", 0xFF7F: "NUMLOCK", 0xFF8D: "KPENTER", 0xFFFF: "DELETE",
    0xFFE1: "LEFTSHIFT", 0xFFE2: "RIGHTSHIFT", 0xFFE3: "LEFTCTRL", 0xFFE4: "RIGHTCTRL",
    0xFFE5: "CAPSLOCK", 0xFFE7: "LEFTMETA", 0xFFE8: "RIGHTMETA", 0xFFE9: "LEFTALT",
    0xFFEA: "RIGHTALT", 0xFFEB: "LEFTMETA", 0xFFEC: "RIGHTMETA", 0xFE03: "RIGHTALT",
    0x1008FF11: "VOLUMEDOWN", 0x1008FF12: "MUTE", 0x1008FF13: "VOLUMEUP",
    0x1008FF14: "PLAYPAUSE", 0x1008FF15: "STOPCD", 0x1008FF16: "PREVIOUSSONG",
    0x1008FF17: "NEXTSONG",
}
for _n in range(1, 25):
    NAMED[0xFFBE + _n - 1] = f"F{_n}"
MODIFIER_KEYS = tuple(KEY[k] for k in ("LEFTSHIFT", "RIGHTSHIFT", "LEFTCTRL", "RIGHTCTRL",
                                       "LEFTALT", "RIGHTALT", "LEFTMETA", "RIGHTMETA"))
MODIFIER_NAMES = {KEY["LEFTSHIFT"]: "Shift_L", KEY["RIGHTSHIFT"]: "Shift_R",
                  KEY["LEFTCTRL"]: "Control_L", KEY["RIGHTCTRL"]: "Control_R",
                  KEY["LEFTALT"]: "Alt_L", KEY["RIGHTALT"]: "Alt_R",
                  KEY["LEFTMETA"]: "Super_L", KEY["RIGHTMETA"]: "Super_R"}

# Key names as xinput spells them (its _KEY_NAMES values) -> keysym, for when
# python-xlib is missing.
NAME_TO_KEYSYM = {
    "Control_L": 0xFFE3, "Control_R": 0xFFE4, "Shift_L": 0xFFE1, "Shift_R": 0xFFE2,
    "Alt_L": 0xFFE9, "Alt_R": 0xFFEA, "ISO_Level3_Shift": 0xFE03, "Super_L": 0xFFEB,
    "Super_R": 0xFFEC, "Meta_L": 0xFFE7, "Meta_R": 0xFFE8, "Return": 0xFF0D, "Escape": 0xFF1B,
    "Tab": 0xFF09, "space": 0x20, "BackSpace": 0xFF08, "Delete": 0xFFFF, "Insert": 0xFF63,
    "Home": 0xFF50, "End": 0xFF57, "Prior": 0xFF55, "Next": 0xFF56, "Up": 0xFF52,
    "Down": 0xFF54, "Left": 0xFF51, "Right": 0xFF53, "Caps_Lock": 0xFFE5, "Print": 0xFF61,
    "Menu": 0xFF67, "Pause": 0xFF13, "Num_Lock": 0xFF7F, "plus": 0x2B, "minus": 0x2D,
    "XF86AudioRaiseVolume": 0x1008FF13, "XF86AudioLowerVolume": 0x1008FF11,
    "XF86AudioMute": 0x1008FF12, "XF86AudioPlay": 0x1008FF14, "XF86AudioNext": 0x1008FF17,
    "XF86AudioPrev": 0x1008FF16, "XF86AudioStop": 0x1008FF15,
}
for _n in range(1, 25):
    NAME_TO_KEYSYM[f"F{_n}"] = 0xFFBE + _n - 1


def keysym_char(keysym: int) -> str | None:
    """The character a keysym types (Latin-1 and Unicode keysyms), else None."""
    if keysym == 0xFF0D:
        return "\n"
    if keysym == 0xFF09:
        return "\t"
    if 0x20 <= keysym <= 0x7E or 0xA0 <= keysym <= 0xFF:
        return chr(keysym)
    if 0x01000100 <= keysym <= 0x0110FFFF:
        return chr(keysym - 0x01000000)
    return None


def lookup(keysym: int) -> tuple[int, bool] | None:
    """(evdev key code, needs shift) for a keysym on the US layout; None if it has none."""
    if keysym in NAMED:
        return KEY[NAMED[keysym]], False
    ch = keysym_char(keysym)
    if ch is not None and ch in CHARS:
        return CHARS[ch]
    return None


def typable(ch: str) -> bool:
    """A character the US layout types as keys."""
    return ch in CHARS


def split_runs(text: str) -> list[tuple[bool, str]]:
    """Text as runs of (typable as keys, run): "ab中文c" -> [(True,"ab"),(False,"中文"),(True,"c")]."""
    runs: list[tuple[bool, str]] = []
    for ch in text.replace("\r\n", "\n").replace("\r", ""):
        kind = typable(ch)
        if runs and runs[-1][0] == kind:
            runs[-1] = (kind, runs[-1][1] + ch)
        else:
            runs.append((kind, ch))
    return runs
