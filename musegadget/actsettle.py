"""ui.tree format=lines / interactive=true and ui.act diff=true / settle=true on the
Python platforms (Windows, Linux desktop, macOS, Android), run by the executor around
each platform's own ui.tree / ui.act. The iOS app does the same in Swift
(CommandsMore.uiTree / uiActSettled, TreeLines.swift).

Settling: after the action the screen is read with the platform's own ui.tree until two
readings in a row are the same (refs left out), or settle_ms (default 1500, max 5000)
has passed. settle=true alone reads quietly: no refs are handed out and the refs Muse
holds keep their stale checks (refs.quiet on the desktops, keep=false on Android).
diff=true reads as ui.tree does, so the refs in its answer are the ones to use next,
and compares the last reading with the last ui.tree (or diff) reading: changes
(+ - ~ lines), new_refs, or the whole tree_lines with diff_fallback when there is
nothing to compare with, the screen did not settle, another app/window came to the
front, or more than 60% changed. The changes cover every element; interactive (of
the last ui.tree) only shortens tree_lines.
"""

from __future__ import annotations

import contextlib
import logging
import threading
import time

from musegadget import refs, treelines, uibudget

log = logging.getLogger(__name__)

DEFAULT_SETTLE_MS = 1500
MAX_SETTLE_MS = 5000
FIRST_PAUSE_S = 0.1         # the action's own animation starts
POLL_S = 0.2                # between readings
SCREEN_TTL_S = 10.0

_LOCK = threading.Lock()
_BASE: dict = {}            # the last reading: shown elements, scope, interactive, params
_SCREEN = {"at": 0.0, "size": None, "platform": ""}
_TREE_KEYS = ("format", "interactive")


def platform_of(executor) -> str:
    if executor.windows:
        return "windows"
    if executor.android:
        return "android"
    if executor.macos:
        return "macos"
    return "linux"


def screen_size(platform: str, clock=time.monotonic):
    """(width, height) of the desktop for the header; None when unknown (phones read it
    with the tree)."""
    if platform in ("android", "ios"):
        return None
    now = clock()
    with _LOCK:
        if _SCREEN["platform"] == platform and now - _SCREEN["at"] < SCREEN_TTL_S:
            return _SCREEN["size"]
    size = None
    try:
        if platform == "windows":
            from musegadget import screen
            r = screen._virtual_screen_rect()
        elif platform == "macos":
            from musegadget.platforms.macos import mwatch
            r = mwatch.screen_rect()
        else:
            from musegadget.platforms.linux import xwatch
            r = xwatch.screen_rect()
        w = int(r.get("width") or (r.get("right", 0) - r.get("left", 0)))
        h = int(r.get("height") or (r.get("bottom", 0) - r.get("top", 0)))
        size = (w, h) if w > 0 and h > 0 else None
    except Exception as exc:       # the header just leaves it out
        log.debug("screen size unknown: %s", exc)
    with _LOCK:
        _SCREEN.update(at=now, size=size, platform=platform)
    return size


def _tree_params(params: dict) -> dict:
    return {k: v for k, v in params.items() if k not in _TREE_KEYS}


def remember(shown_all: list, scope: str, interactive: bool, params: dict, platform: str) -> None:
    with _LOCK:
        _BASE.clear()
        _BASE.update(shown=shown_all, scope=scope, interactive=interactive,
                     params=_tree_params(params), platform=platform, at=time.monotonic())


def baseline() -> dict:
    with _LOCK:
        return dict(_BASE)


def forget() -> None:
    with _LOCK:
        _BASE.clear()


def after_tree(executor, params: dict, result: dict) -> None:
    """A successful ui.tree: kept as the diff baseline; format=lines / interactive
    rewrite the payload (in place)."""
    payload = result.get("payload")
    if not isinstance(payload, dict):
        return
    platform = platform_of(executor)
    interactive = params.get("interactive") is True
    lines = params.get("format") == "lines"
    screen = screen_size(platform) if lines else None
    try:
        header, elems = treelines.normalize(payload, platform, screen)
    except Exception as exc:           # never breaks a reading
        log.warning("tree lines: %s", exc)
        return
    remember(treelines.select(elems), header.get("scope", ""), interactive, params, platform)
    if lines:
        text, shown = treelines.render(header, elems, interactive, payload)
        keep = {k: payload[k] for k in ("snapshot", "truncated", "note", "hint", "reason", "apps")
                if k in payload}
        result["payload"] = {"format": "lines", "lines": text, "count": len(shown),
                             "interactive": interactive, **keep}
    elif interactive:
        result["payload"] = treelines.filter_json(payload, platform, screen)


def wants(params: dict) -> tuple[bool, bool]:
    diff = params.get("diff") is True
    settle = params.get("settle") is True or (params.get("settle_ms") is not None
                                              and not isinstance(params.get("settle_ms"), bool))
    return diff, settle


def settle_ms(params: dict) -> int:
    value = params.get("settle_ms")
    if value is None or isinstance(value, bool):
        return DEFAULT_SETTLE_MS
    try:
        return max(0, min(int(value), MAX_SETTLE_MS))
    except (TypeError, ValueError):
        return DEFAULT_SETTLE_MS


def _read(executor, platform: str, tparams: dict, quiet: bool):
    """(payload, header, elements) of one reading with the platform's ui.tree."""
    if platform == "android":
        from musegadget.platforms.android import droidcmds
        payload = droidcmds.read_tree(tparams, keep=not quiet, extras=True, front=not quiet)
    else:
        handler = executor._handlers.get("ui.tree")
        if handler is None:
            raise RuntimeError("ui.tree is not available here")
        with refs.quiet() if quiet else contextlib.nullcontext():
            payload = handler(dict(tparams))
    header, elems = treelines.normalize(payload, platform, screen_size(platform))
    return payload, header, elems


def after_act(executor, params: dict, result: dict, clock=time.monotonic, sleep=time.sleep) -> None:
    """A successful ui.act with diff / settle: wait, then add settle_ms_used, settled and
    (diff) changes + new_refs or tree_lines + diff_fallback to its payload (in place)."""
    diff, settle = wants(params)
    payload = result.get("payload")
    if not (diff or settle) or not result.get("ok") or not isinstance(payload, dict):
        return
    platform = platform_of(executor)
    limit_s = settle_ms(params) / 1000
    base = baseline()
    tparams = dict(base.get("params") or {}) if base.get("platform") == platform else {}
    started = clock()
    deadline = started + limit_s
    hard_stop = started + uibudget.BUDGET_S          # the shared 20 s search cap
    quiet = not diff
    last = None
    prev_sig = None
    settled = False
    reads = 0
    error = ""
    if limit_s > 0:
        sleep(min(FIRST_PAUSE_S, limit_s))
    while True:
        try:
            got = _read(executor, platform, tparams, quiet)
            reads += 1
            sig = treelines.signature(treelines.select(got[2]))
            last = got
            if prev_sig is not None and sig == prev_sig:
                settled = True
                break
            prev_sig = sig
        except Exception as exc:
            error = str(exc) or type(exc).__name__
            reads += 1
        now = clock()
        if limit_s <= 0 or now >= deadline or now >= hard_stop:
            break
        sleep(max(0.0, min(POLL_S, deadline - now)))
    used = int((clock() - started) * 1000)
    payload["settle_ms_used"] = used
    payload["settled"] = settled
    payload["settle_reads"] = reads
    if not diff:
        return
    interactive = bool(base.get("interactive"))
    if last is None:
        payload["diff_fallback"] = "read_failed"
        payload["tree_error"] = error or "no reading"
        return
    tree_payload, header, elems = last
    shown_all = treelines.select(elems)
    text, _shown = treelines.render(header, elems, interactive, tree_payload)
    payload["header"] = text.split("\n", 1)[0]
    reason = None
    if "shown" not in base or base.get("platform") != platform:
        reason = "no_baseline"
    elif not settled and limit_s > 0:
        reason = "settle_timeout"       # settle_ms=0: one reading, compared as it is
    d = None
    if reason is None:
        d = treelines.diff(base["shown"], shown_all, base.get("scope", ""), header.get("scope", ""))
        reason = d["fallback"]
    remember(shown_all, header.get("scope", ""), interactive, tparams, platform)
    if reason:
        payload["diff_fallback"] = reason
        payload["tree_lines"] = text
    else:
        payload["changes"] = "\n".join(d["changes"])
        payload["new_refs"] = d["new_refs"]
