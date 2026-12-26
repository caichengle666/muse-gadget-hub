"""The iPhone app's device.guide must stay within the same 2048-byte limit as the desktop."""
from pathlib import Path

from musegadget.device_guide import MAX_BYTES

SOURCE = Path(__file__).resolve().parent.parent / "ios" / "App" / "Sources" / "Commands.swift"


def _swift_guide() -> str:
    text = SOURCE.read_text(encoding="utf-8")
    start = text.index('static let guide = """') + len('static let guide = """')
    end = text.index('"""', start)
    raw = text[start:end]
    lines = raw.split("\n")
    indent = len(lines[-1])              # Swift strips the closing delimiter's indentation
    return "\n".join(line[indent:] for line in lines[1:-1])


def test_ios_guide_within_limit():
    size = len(_swift_guide().encode("utf-8"))
    assert 0 < size <= MAX_BYTES, f"iOS device.guide is {size} bytes; limit {MAX_BYTES}"
