"""``measure`` on every ``ui.tree`` result: how big the reading was and how long it took,
with the same keys on every platform, so a tester (or Muse) can compare platforms and
count what a task spent.

    measure = {"bytes": UTF-8 size of the result as compact JSON (measure itself left out),
               "elapsed_ms": time the command took on the device,
               "nodes": elements in the result}

Each platform keeps its own element list (Windows ``tree`` + ``popups``, Linux
``element``, macOS ``elements``, Android and iPhone ``nodes``); ``nodes`` counts them
all the same way, nested children included. The iOS app computes the same three
keys in Swift (CommandsMore.uiTree). ``bytes`` is an estimate of what a model reads,
not the link's wire size (the link escapes non-ASCII text as \\uXXXX).
"""

from __future__ import annotations

import json

KEY = "measure"
COMMANDS = ("ui.tree",)
SPEC = "measure: bytes (result size), elapsed_ms, nodes (same keys on every platform). "
_LISTS = ("elements", "nodes", "popups")
_ROOTS = ("tree", "element")


def count_nodes(payload: dict) -> int:
    """Elements a ui.tree payload holds, whatever its platform's shape (format=lines:
    the element lines, ``count``)."""
    if payload.get("format") == "lines":
        return int(payload.get("count") or 0)
    def deep(node) -> int:
        if not isinstance(node, dict):
            return 0
        return 1 + sum(deep(k) for k in node.get("children") or [])

    total = 0
    for key in _ROOTS:
        if isinstance(payload.get(key), dict):
            total += deep(payload[key])
    for key in _LISTS:
        items = payload.get(key)
        if isinstance(items, list):
            total += sum(deep(item) for item in items)
    return total


def size_bytes(payload: dict) -> int:
    body = {k: v for k, v in payload.items() if k != KEY}
    try:
        return len(json.dumps(body, separators=(",", ":"), ensure_ascii=False, default=str).encode())
    except (TypeError, ValueError):
        return -1


def make(payload: dict, elapsed_ms: int) -> dict:
    return {"bytes": size_bytes(payload), "elapsed_ms": int(elapsed_ms), "nodes": count_nodes(payload)}


def attach(command: str, result: dict, elapsed_ms: int) -> dict:
    """Adds measure to a successful ui.tree result (in place); other results untouched."""
    payload = result.get("payload") if isinstance(result, dict) else None
    if command in COMMANDS and result.get("ok") and isinstance(payload, dict):
        payload[KEY] = make(payload, elapsed_ms)
    return result
