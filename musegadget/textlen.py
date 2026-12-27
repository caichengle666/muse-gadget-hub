"""How many characters a person sees in a text: extended grapheme clusters, roughly.

For 「输入文本（N 字）」 (the indicator and logs), never for anything that must be
exact. Python's standard library has no grapheme segmentation, so this joins the
common cases to the character before them: combining marks (a kana's voicing
mark, accents), variation selectors, emoji skin tones and tags, a zero-width
joiner and the character after it, a keycap, a CR LF pair, Hangul jamo
sequences, and regional indicators in pairs (a flag). Pure Python.
"""

from __future__ import annotations

import unicodedata

_ZWJ = 0x200D


def _extends(cp: int) -> bool:
    if 0xFE00 <= cp <= 0xFE0F or 0xE0100 <= cp <= 0xE01EF:     # variation selectors
        return True
    if 0x1F3FB <= cp <= 0x1F3FF:                                # skin tones
        return True
    if 0xE0020 <= cp <= 0xE007F:                                # emoji tags
        return True
    if cp in (0x20E3, 0x200C):                                  # keycap, ZWNJ
        return True
    return unicodedata.category(chr(cp)) in ("Mn", "Me", "Mc")


def _regional(cp: int) -> bool:
    return 0x1F1E6 <= cp <= 0x1F1FF


def _jamo_l(cp):
    return 0x1100 <= cp <= 0x115F or 0xA960 <= cp <= 0xA97C


def _jamo_vt(cp):
    return 0x1160 <= cp <= 0x11FF or 0xD7B0 <= cp <= 0xD7FF


def count(text: str) -> int:
    """User-perceived characters in ``text``."""
    if not text:
        return 0
    n = 0
    prev = None
    joined = False          # the previous code point was a ZWJ: this one joins
    regional_run = 0
    for ch in text:
        cp = ord(ch)
        if prev is None:
            n += 1
        elif joined or cp == _ZWJ or _extends(cp):
            pass
        elif prev == 0x0D and cp == 0x0A:
            pass
        elif _regional(cp) and _regional(prev) and regional_run % 2 == 1:
            pass
        elif (_jamo_l(prev) or _jamo_vt(prev) or 0xAC00 <= prev <= 0xD7A3) and _jamo_vt(cp):
            pass
        elif _jamo_l(prev) and (_jamo_l(cp) or 0xAC00 <= cp <= 0xD7A3):
            pass
        else:
            n += 1
        regional_run = regional_run + 1 if _regional(cp) else 0
        joined = cp == _ZWJ
        prev = cp
    return n


def typing_label(text: str) -> str:
    """What a typing action is shown as: its length, never its content."""
    return f"输入文本（{count(text)} 字）"
