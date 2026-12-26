"""Windows and monitors of a Wayland session, through what its compositor offers.

Wayland gives ordinary programs no window list; each desktop has its own door:

- sway: ``swaymsg`` (IPC socket SWAYSOCK)
- Hyprland: ``hyprctl -j``
- KDE Plasma: a KWin script loaded over D-Bus (no extra package)
- GNOME: the "Window Calls" Shell extension's D-Bus interface, when installed;
  otherwise there is no window list (GNOME offers none)

Windows come back in xwindows' shape (id, title, pid, exe, class_name,
state, rect, topmost, foreground), front-most first, so the X11 code that
picks, guards and reports windows works unchanged. Coordinates are the
desktop's logical pixels, the space the virtual pointer and the cropped
screenshots use.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import time

from musegadget.platforms.linux.wayland import session as wsession
from musegadget.platforms.linux.wayland.session import Session, SessionError

log = logging.getLogger(__name__)

HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dbus_helper.py")
SYSTEM_PYTHONS = ("/usr/bin/python3", "/bin/python3", "/usr/local/bin/python3")
GNOME_EXTENSION = "window-calls@domandoman.xyz"
ACTIONS = ("focus", "minimize", "maximize", "restore", "close", "move", "topmost", "untopmost")


class CompositorError(Exception):
    """The compositor could not be asked or refused."""


def _exe(pid) -> str:
    if not pid:
        return ""
    try:
        return os.path.basename(os.readlink(f"/proc/{int(pid)}/exe"))
    except (OSError, ValueError):
        return ""


def window(wid: int, title: str, pid, class_name: str, rect: dict | None, foreground: bool,
           state: str = "normal", topmost: bool = False, **extra) -> dict:
    item = {"id": int(wid), "title": title or "", "pid": int(pid) if pid else None,
            "exe": _exe(pid), "class_name": class_name or "",
            "state": "minimized" if rect is None and state == "normal" else state,
            "rect": rect, "topmost": bool(topmost), "foreground": bool(foreground)}
    item.update(extra)
    return item


# ---------------------------------------------------------------------------
# Helpers run as the session's user
# ---------------------------------------------------------------------------

def system_python() -> str | None:
    for path in SYSTEM_PYTHONS:
        if os.path.exists(path):
            return path
    return shutil.which("python3")


def helper(s: Session, *args: str, timeout: float = 15) -> dict:
    """Run dbus_helper.py as the session's user; its JSON answer, CompositorError on failure."""
    python = system_python()
    if not python:
        raise CompositorError("python3 is missing (needed for the desktop's D-Bus calls)")
    try:
        done = wsession.run(s, [python, HELPER, *args], timeout=timeout)
    except SessionError as exc:
        raise CompositorError(str(exc)) from None
    text = done.stdout.decode("utf-8", "replace").strip()
    try:
        answer = json.loads(text.splitlines()[-1]) if text else {}
    except ValueError:
        answer = {}
    if not answer:
        err = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise CompositorError(f"desktop D-Bus helper failed: {(err[-1] if err else 'no output')[:300]}")
    if not answer.get("ok"):
        raise CompositorError(str(answer.get("error") or "desktop D-Bus helper failed"))
    return answer


def _json(s: Session, argv: list[str], timeout: float = 5):
    try:
        done = wsession.run(s, argv, timeout=timeout)
    except SessionError as exc:
        raise CompositorError(str(exc)) from None
    if done.returncode != 0:
        err = (done.stderr or done.stdout).decode("utf-8", "replace").strip()
        raise CompositorError(f"{argv[0]}: {err[:300] or f'exit {done.returncode}'}")
    try:
        return json.loads(done.stdout.decode("utf-8", "replace") or "null")
    except ValueError:
        raise CompositorError(f"{argv[0]} returned something that is not JSON") from None


def _check(s: Session, argv: list[str], timeout: float = 5) -> str:
    try:
        done = wsession.run(s, argv, timeout=timeout)
    except SessionError as exc:
        raise CompositorError(str(exc)) from None
    text = (done.stdout + done.stderr).decode("utf-8", "replace").strip()
    if done.returncode != 0:
        raise CompositorError(f"{os.path.basename(argv[0])}: {text[:300] or f'exit {done.returncode}'}")
    return text


# ---------------------------------------------------------------------------
# Backends
# ---------------------------------------------------------------------------

class Backend:
    name = "none"
    missing = ""                    # what to install when it is unavailable

    def __init__(self, s: Session):
        self.s = s

    def available(self) -> bool:
        return False

    def windows(self) -> list[dict]:
        raise CompositorError(self.unavailable())

    def act(self, item: dict, action: str, params: dict) -> None:
        raise CompositorError(self.unavailable())

    def monitors(self) -> list[dict]:
        return []

    def unavailable(self) -> str:
        what = {"gnome": "GNOME", "kde": "KDE Plasma"}.get(self.s.desktop, self.s.desktop_name or
                                                             self.s.compositor or "this desktop")
        return (f"listing and arranging windows is not available on {what} (Wayland)"
                + (f": {self.missing}" if self.missing else ""))


def _move_box(item: dict, params: dict) -> tuple[int, int, int, int]:
    frame = item.get("rect") or {"left": 0, "top": 0, "width": 0, "height": 0}
    if all(params.get(k) is None for k in ("x", "y", "width", "height")):
        raise CompositorError("move needs x/y and/or width/height")
    x = int(params["x"]) if params.get("x") is not None else frame["left"]
    y = int(params["y"]) if params.get("y") is not None else frame["top"]
    w = int(params["width"]) if params.get("width") is not None else frame["width"]
    h = int(params["height"]) if params.get("height") is not None else frame["height"]
    if w <= 0 or h <= 0:
        raise CompositorError("width/height too small")
    return x, y, w, h


class Sway(Backend):
    name = "sway"
    missing = "swaymsg is missing (it ships with sway)"

    def available(self) -> bool:
        return bool(shutil.which("swaymsg"))

    def _msg(self, *args: str, json_out: bool = True):
        argv = ["swaymsg", *args]
        return _json(self.s, argv + ["-r"]) if json_out else _check(self.s, argv)

    @staticmethod
    def walk(tree: dict) -> list[dict]:
        """Windows of a get_tree reply, front-most first (floating before tiled, by focus order)."""
        found: list[tuple[tuple, dict]] = []
        counter = [0]

        def visit(node, workspace, depth_key, scratch):
            kids = {c["id"]: c for c in node.get("nodes", []) + node.get("floating_nodes", [])}
            order = [i for i in node.get("focus", []) if i in kids] + \
                [i for i in kids if i not in node.get("focus", [])]
            for rank_, cid in enumerate(order):
                child = kids[cid]
                ws = child.get("name") if child.get("type") == "workspace" else workspace
                floating = child in node.get("floating_nodes", [])
                key = depth_key + ((0 if floating else 1, rank_),)
                is_window = child.get("type") in ("con", "floating_con") and (
                    child.get("pid") or child.get("app_id") or child.get("window_properties")) \
                    and not child.get("nodes")
                if is_window:
                    counter[0] += 1
                    found.append((key, dict(child, _workspace=ws,
                                            _scratch=scratch or ws == "__i3_scratch")))
                visit(child, ws, key, scratch or ws == "__i3_scratch")
        visit(tree, "", (), False)
        found.sort(key=lambda pair: pair[0])
        out = []
        for _key, n in found:
            r = n.get("rect") or {}
            visible = n.get("visible", True) and not n["_scratch"]
            rect = {"left": r.get("x", 0), "top": r.get("y", 0), "width": r.get("width", 0),
                    "height": r.get("height", 0)} if visible else None
            props = n.get("window_properties") or {}
            state = "maximized" if n.get("fullscreen_mode") else (
                "minimized" if n["_scratch"] else "normal")
            out.append(window(n["id"], n.get("name") or "", n.get("pid"),
                              n.get("app_id") or props.get("class") or "", rect,
                              bool(n.get("focused")), state if rect or n["_scratch"] else "hidden",
                              bool(n.get("sticky")), workspace=n["_workspace"]))
        out.sort(key=lambda w: not w["foreground"])
        return out

    def windows(self) -> list[dict]:
        return self.walk(self._msg("-t", "get_tree"))

    def act(self, item: dict, action: str, params: dict) -> None:
        sel = f"[con_id={int(item['id'])}]"
        commands = {
            "focus": f"{sel} focus",
            "close": f"{sel} kill",
            "maximize": f"{sel} fullscreen enable",
            "minimize": f"{sel} move scratchpad",
            "topmost": f"{sel} floating enable; {sel} sticky enable",
            "untopmost": f"{sel} sticky disable",
        }
        if action == "restore":
            cmd = (f"{sel} scratchpad show; {sel} floating disable" if item["state"] == "minimized"
                   else f"{sel} fullscreen disable")
        elif action == "move":
            x, y, w, h = _move_box(item, params)
            # ";" between commands: after "," sway takes a new criteria as a command.
            cmd = (f"{sel} floating enable; {sel} resize set {w} {h}; "
                   f"{sel} move absolute position {x} {y}")
        else:
            cmd = commands[action]
        replies = self._msg(cmd)
        bad = [r.get("error") for r in replies or [] if isinstance(r, dict) and not r.get("success")]
        if bad:
            raise CompositorError(f"sway refused {action}: {bad[0]}")

    def monitors(self) -> list[dict]:
        outs = self._msg("-t", "get_outputs")
        return [{"left": o["rect"]["x"], "top": o["rect"]["y"], "width": o["rect"]["width"],
                 "height": o["rect"]["height"], "name": o.get("name", ""), "scale": o.get("scale", 1),
                 "primary": bool(o.get("focused"))}
                for o in outs if o.get("active", True) and o.get("rect")]


class Hyprland(Backend):
    name = "hyprland"
    missing = "hyprctl is missing (it ships with Hyprland)"

    def available(self) -> bool:
        return bool(shutil.which("hyprctl"))

    @staticmethod
    def address(item_id: int) -> str:
        return f"address:0x{int(item_id):x}"

    @staticmethod
    def shape(clients: list, monitors: list) -> list[dict]:
        shown = {m.get("activeWorkspace", {}).get("id") for m in monitors}
        shown |= {m.get("specialWorkspace", {}).get("id") for m in monitors
                  if m.get("specialWorkspace", {}).get("id")}
        out = []
        for c in clients:
            if not c.get("mapped", True) or not c.get("address"):
                continue
            ws = (c.get("workspace") or {}).get("id")
            visible = ws in shown and not c.get("hidden")
            at, size = c.get("at") or [0, 0], c.get("size") or [0, 0]
            rect = {"left": at[0], "top": at[1], "width": size[0], "height": size[1]} if visible else None
            full = c.get("fullscreen")
            state = "maximized" if (full not in (None, False, 0)) else (
                "minimized" if str((c.get("workspace") or {}).get("name", "")).startswith("special")
                else "normal")
            out.append(window(int(str(c["address"]), 16), c.get("title", ""), c.get("pid"),
                              c.get("class", ""), rect, c.get("focusHistoryID") == 0,
                              state, bool(c.get("pinned")), workspace=(c.get("workspace") or {}).get("name"),
                              _order=c.get("focusHistoryID", 999)))
        out.sort(key=lambda w: w.pop("_order"))
        return out

    def windows(self) -> list[dict]:
        return self.shape(_json(self.s, ["hyprctl", "-j", "clients"]),
                          _json(self.s, ["hyprctl", "-j", "monitors"]))

    def _dispatch(self, *args: str) -> None:
        text = _check(self.s, ["hyprctl", "dispatch", *args])
        if text and text.strip().lower() != "ok":
            raise CompositorError(f"Hyprland: {text[:200]}")

    def act(self, item: dict, action: str, params: dict) -> None:
        addr = self.address(item["id"])
        if action == "focus":
            self._dispatch("focuswindow", addr)
        elif action == "close":
            self._dispatch("closewindow", addr)
        elif action == "minimize":
            self._dispatch("movetoworkspacesilent", f"special:minimized,{addr}")
        elif action == "maximize":
            self._dispatch("focuswindow", addr)
            self._dispatch("fullscreen", "1")
        elif action == "restore":
            if item["state"] == "minimized":
                self._dispatch("movetoworkspace", f"e+0,{addr}")
            elif item["state"] == "maximized":
                self._dispatch("focuswindow", addr)
                self._dispatch("fullscreen", "1")
            self._dispatch("focuswindow", addr)
        elif action == "move":
            x, y, w, h = _move_box(item, params)
            self._dispatch("setfloating", addr)
            self._dispatch("resizewindowpixel", f"exact {w} {h},{addr}")
            self._dispatch("movewindowpixel", f"exact {x} {y},{addr}")
        elif action == "topmost":
            self._dispatch("setfloating", addr)
            self._dispatch("alterzorder", f"top,{addr}")
        elif action == "untopmost":
            self._dispatch("alterzorder", f"bottom,{addr}")

    def monitors(self) -> list[dict]:
        out = []
        for m in _json(self.s, ["hyprctl", "-j", "monitors"]):
            scale = float(m.get("scale") or 1)
            w, h = m.get("width", 0), m.get("height", 0)
            if int(m.get("transform", 0)) % 2:
                w, h = h, w
            out.append({"left": m.get("x", 0), "top": m.get("y", 0), "width": round(w / scale),
                        "height": round(h / scale), "name": m.get("name", ""), "scale": scale,
                        "primary": bool(m.get("focused"))})
        return out


KWIN_SCRIPT = r"""
(function () {
  function report(obj) {
    callDBus("@BRIDGE@", "/org/musegadget/Bridge", "org.musegadget.Bridge", "Done", JSON.stringify(obj));
  }
  try {
    var six = typeof workspace.windowList === "function";
    var list = six ? workspace.windowList() : workspace.clientList();
    var active = six ? workspace.activeWindow : workspace.activeClient;
    var order = workspace.stackingOrder || list;
    function idOf(w) { return String(w.internalId).replace(/[{}]/g, ""); }
    function geo(w) { var g = w.frameGeometry || w.geometry; return {x: g.x, y: g.y, width: g.width, height: g.height}; }
    var cmd = @COMMAND@;
    if (cmd.op === "list") {
      var out = [];
      for (var i = order.length - 1; i >= 0; i--) {
        var w = order[i];
        if (!w || w.desktopWindow || w.dock || w.splash || w.notification || w.onScreenDisplay || w.popupWindow) continue;
        if (w.specialWindow && !w.dialog) continue;
        out.push({id: idOf(w), title: String(w.caption || ""), pid: w.pid || 0,
                  cls: String(w.resourceClass || ""), minimized: !!w.minimized, fullscreen: !!w.fullScreen,
                  above: !!w.keepAbove, active: w === active, geo: geo(w)});
      }
      var screens = [];
      if (workspace.screens) {
        for (var s = 0; s < workspace.screens.length; s++) {
          var sg = workspace.screens[s].geometry;
          screens.push({x: sg.x, y: sg.y, width: sg.width, height: sg.height, name: String(workspace.screens[s].name || "")});
        }
      } else if (workspace.numScreens !== undefined) {
        for (var n = 0; n < workspace.numScreens; n++) {
          var a = workspace.clientArea(KWin.ScreenArea, n, workspace.currentDesktop);
          screens.push({x: a.x, y: a.y, width: a.width, height: a.height, name: ""});
        }
      }
      report({windows: out, screens: screens});
      return;
    }
    var target = null;
    for (var j = 0; j < list.length; j++) { if (idOf(list[j]) === cmd.id) { target = list[j]; break; } }
    if (!target) { report({error: "the window is gone"}); return; }
    if (cmd.op === "focus") { target.minimized = false; if (six) workspace.activeWindow = target; else workspace.activeClient = target; }
    else if (cmd.op === "close") { target.closeWindow(); }
    else if (cmd.op === "minimize") { target.minimized = true; }
    else if (cmd.op === "maximize") { target.setMaximize(true, true); }
    else if (cmd.op === "restore") { target.minimized = false; target.setMaximize(false, false); target.fullScreen = false; }
    else if (cmd.op === "move") { target.setMaximize(false, false); target.frameGeometry = {x: cmd.x, y: cmd.y, width: cmd.w, height: cmd.h}; }
    else if (cmd.op === "topmost") { target.keepAbove = true; }
    else if (cmd.op === "untopmost") { target.keepAbove = false; }
    report({done: cmd.op});
  } catch (e) {
    report({error: "KWin script: " + e});
  }
})();
"""


def kde_int_id(uuid: str) -> int:
    """KWin's window UUID as a number that stays exact in JSON (52 bits)."""
    digits = "".join(c for c in str(uuid) if c in "0123456789abcdefABCDEF")
    return int(digits[:13] or "0", 16)


class KWin(Backend):
    name = "kwin"
    missing = "python3-gi is needed (sudo apt install python3-gi)"

    def __init__(self, s: Session):
        super().__init__(s)
        self._uuids: dict[int, str] = {}

    def available(self) -> bool:
        return bool(system_python())

    def run(self, command: dict) -> dict:
        tmp = wsession.user_tempdir(self.s)
        path = os.path.join(tmp, "musegadget-kwin.js")
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(KWIN_SCRIPT.replace("@COMMAND@", json.dumps(command)))
            if hasattr(os, "geteuid") and os.geteuid() == 0 and self.s.uid:
                os.chown(path, self.s.uid, self.s.gid if self.s.gid is not None else -1)
            return helper(self.s, "kwin", path).get("result") or {}
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def shape(self, result: dict) -> list[dict]:
        out = []
        for w in result.get("windows", []):
            wid = kde_int_id(w["id"])
            self._uuids[wid] = w["id"]
            g = w.get("geo") or {}
            rect = None if w.get("minimized") else {"left": int(g.get("x", 0)), "top": int(g.get("y", 0)),
                                                    "width": int(g.get("width", 0)),
                                                    "height": int(g.get("height", 0))}
            state = "minimized" if w.get("minimized") else ("maximized" if w.get("fullscreen") else "normal")
            out.append(window(wid, w.get("title", ""), w.get("pid"), w.get("cls", ""), rect,
                              bool(w.get("active")), state, bool(w.get("above"))))
        out.sort(key=lambda i: not i["foreground"])
        return out

    def windows(self) -> list[dict]:
        return self.shape(self.run({"op": "list"}))

    def act(self, item: dict, action: str, params: dict) -> None:
        uuid = self._uuids.get(int(item["id"]))
        if uuid is None:
            self.windows()
            uuid = self._uuids.get(int(item["id"]))
        if uuid is None:
            raise CompositorError("the window is gone")
        command = {"op": action, "id": uuid}
        if action == "move":
            command.update(zip(("x", "y", "w", "h"), _move_box(item, params)))
        self.run(command)

    def monitors(self) -> list[dict]:
        screens = self.run({"op": "list"}).get("screens", [])
        return [{"left": int(m["x"]), "top": int(m["y"]), "width": int(m["width"]),
                 "height": int(m["height"]), "name": m.get("name", ""), "primary": i == 0}
                for i, m in enumerate(screens)]


def gnome_extension_installed(s: Session) -> bool:
    for base in ([os.path.join(s.home, ".local/share/gnome-shell/extensions")] if s.home else []) + \
            ["/usr/share/gnome-shell/extensions", "/usr/local/share/gnome-shell/extensions"]:
        if os.path.isdir(os.path.join(base, GNOME_EXTENSION)):
            return True
    return False


class Gnome(Backend):
    name = "gnome-window-calls"
    missing = ("GNOME offers no window list to other programs; install and enable the GNOME Shell "
               "extension \"Window Calls\" (window-calls@domandoman.xyz) to list, focus and arrange "
               "windows")

    def available(self) -> bool:
        return bool(system_python()) and gnome_extension_installed(self.s)

    @staticmethod
    def shape(items: list) -> list[dict]:
        out = []
        for w in items:
            if w.get("window_type") not in (None, 0) and w.get("window_type") != "NORMAL":
                if w.get("window_type") not in (3, 4, "DIALOG", "MODAL_DIALOG"):
                    continue
            minimized = bool(w.get("minimized"))
            visible = not minimized and w.get("in_current_workspace", True)
            rect = {"left": int(w.get("x", 0)), "top": int(w.get("y", 0)), "width": int(w.get("width", 0)),
                    "height": int(w.get("height", 0))} if visible and "width" in w else None
            maximized = w.get("maximized") in (3, True) or w.get("fullscreen")
            state = "minimized" if minimized else ("maximized" if maximized else "normal")
            out.append(window(int(w["id"]), w.get("title", ""), w.get("pid"),
                              w.get("wm_class") or w.get("wm_class_instance") or "",
                              rect, bool(w.get("focus")), state, bool(w.get("above"))))
        out.sort(key=lambda i: not i["foreground"])
        return out

    def windows(self) -> list[dict]:
        return self.shape(helper(self.s, "gnome-windows").get("windows", []))

    def act(self, item: dict, action: str, params: dict) -> None:
        if action in ("topmost", "untopmost"):
            raise CompositorError(f"{action} is not available on GNOME (Wayland)")
        args = [str(v) for v in _move_box(item, params)] if action == "move" else []
        helper(self.s, "gnome-window", action, str(int(item["id"])), *args)

    def monitors(self) -> list[dict]:
        return helper(self.s, "gnome-monitors").get("monitors", [])


class GnomeMonitors(Backend):
    """GNOME without the extension: no windows, but the monitor layout still."""
    name = "none"
    missing = Gnome.missing

    def monitors(self) -> list[dict]:
        return helper(self.s, "gnome-monitors").get("monitors", [])


def backend(s: Session) -> Backend:
    """The window backend for this session (a Backend whose available() may be False)."""
    if s.desktop == "sway":
        return Sway(s)
    if s.desktop == "hyprland":
        return Hyprland(s)
    if s.desktop == "kde":
        return KWin(s)
    if s.desktop == "gnome":
        g = Gnome(s)
        return g if g.available() else GnomeMonitors(s)
    b = Backend(s)
    b.missing = ""
    return b


_lock = threading.Lock()
_cache: dict = {}


def cached_backend(s: Session) -> Backend:
    key = (s.uid, s.wayland_display, s.desktop)
    with _lock:
        b = _cache.get(key)
        if b is None:
            _cache.clear()
            b = _cache[key] = backend(s)
        return b


_layout: dict = {}
LAYOUT_CACHE_S = 10.0


def monitors(s: Session) -> list[dict]:
    """Logical monitor rects (cached a few seconds); [] when the compositor cannot say."""
    key = (s.uid, s.wayland_display)
    now = time.monotonic()
    with _lock:
        hit = _layout.get(key)
        if hit and now - hit[0] < LAYOUT_CACHE_S:
            return hit[1]
    try:
        found = cached_backend(s).monitors()
    except CompositorError as exc:
        log.debug("monitors: %s", exc)
        found = []
    with _lock:
        _layout.clear()
        _layout[key] = (now, found)
    return found


def bounds(rects: list[dict]) -> dict | None:
    if not rects:
        return None
    left = min(r["left"] for r in rects)
    top = min(r["top"] for r in rects)
    right = max(r["left"] + r["width"] for r in rects)
    bottom = max(r["top"] + r["height"] for r in rects)
    return {"left": left, "top": top, "width": right - left, "height": bottom - top}
