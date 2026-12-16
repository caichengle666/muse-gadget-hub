"""Cut what ui.tree and ui.find report down to what can be read or acted on.

Scroll bars, tooltips and separators are never targets, so their subtrees
are not read at all. An unnamed layout container with nothing to do and a
single child is replaced by that child; one with no children is dropped.
``raw=true`` on the command turns all of this off.
"""

from __future__ import annotations

NOISE_TYPES = frozenset({"ScrollBar", "ToolTip", "Separator"})
CONTAINER_TYPES = frozenset({"Pane", "Group", "Custom", ""})
_PLAIN_ACTIONS = ("click", "focus")


def noise(control_type: str) -> bool:
    return control_type in NOISE_TYPES


def anonymous_container(entry: dict) -> bool:
    """A wrapper with no name, no id, no state and nothing of its own to do."""
    return (entry.get("control_type", "") in CONTAINER_TYPES
            and not (entry.get("name") or "").strip()
            and not entry.get("automation_id")
            and tuple(entry.get("actions") or _PLAIN_ACTIONS) == _PLAIN_ACTIONS
            and not any(k in entry for k in ("toggle", "value", "range", "focused")))


def collapse(tree: dict) -> tuple[dict, int]:
    """(tree, wrappers removed): the root always stays, its descendants are cut."""
    removed = [0]

    def walk(node: dict) -> list[dict]:
        kids = []
        for child in node.get("children") or []:
            kids.extend(walk(child))
        if anonymous_container(node) and len(kids) <= 1:
            removed[0] += 1
            return kids
        if "children" in node:
            node["children"] = kids
        return [node]

    if "children" in tree:
        kids = []
        for child in tree["children"]:
            kids.extend(walk(child))
        tree["children"] = kids
    return tree, removed[0]
