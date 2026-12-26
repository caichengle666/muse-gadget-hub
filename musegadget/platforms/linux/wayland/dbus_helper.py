"""D-Bus calls into a Wayland session, run by the system python3 as the session's user.

The daemon may live in a venv without PyGObject, and runs as root, which a
session bus turns away; so desktop-specific D-Bus work runs here, in a
short-lived ``/usr/bin/python3`` (python3-gi ships with GNOME and KDE
desktops) started as the person, and answers one JSON object on stdout:
{"ok": true, ...} or {"ok": false, "error": "..."}.

    gnome-shot FILE         org.gnome.Shell.Screenshot (as org.gnome.Screenshot, the
                            name GNOME 41+ lets take screenshots without asking)
    portal-shot             xdg-desktop-portal Screenshot, interactive=false
    gnome-monitors          logical monitors (org.gnome.Mutter.DisplayConfig)
    gnome-windows           windows through the "Window Calls" Shell extension
    gnome-window ACTION ID [X Y W H]
    kwin SCRIPT_FILE        run a KWin script that reports through callDBus

This file must stay importable by a bare python3 (standard library + gi).
"""

import json
import os
import sys
import time

BRIDGE_IFACE = "org.musegadget.Bridge"
BRIDGE_PATH = "/org/musegadget/Bridge"
WINDOWS_PATH = "/org/gnome/Shell/Extensions/Windows"
WINDOWS_IFACE = "org.gnome.Shell.Extensions.Windows"


def out(obj):
    sys.stdout.write(json.dumps(obj))
    sys.stdout.flush()


def fail(message):
    out({"ok": False, "error": message})
    sys.exit(0)


Gio = GLib = None


def _load_gi():
    """Import PyGObject (here, not at import time: the daemon's own checks import this file)."""
    global Gio, GLib
    try:
        import gi
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio as _Gio, GLib as _GLib
    except Exception as exc:  # noqa: BLE001 - reported to the daemon as a hint
        out({"ok": False, "error": "python3-gi is missing (sudo apt install python3-gi): %s" % exc,
             "missing": "python3-gi"})
        sys.exit(0)
    Gio, GLib = _Gio, _GLib


def bus():
    try:
        return Gio.bus_get_sync(Gio.BusType.SESSION, None)
    except GLib.Error as exc:
        fail("no session bus: %s" % exc.message)


def call(conn, dest, path, iface, method, args=None, signature=None, timeout_ms=10000):
    return conn.call_sync(dest, path, iface, method, args,
                          GLib.VariantType(signature) if signature else None,
                          Gio.DBusCallFlags.NONE, timeout_ms, None)


def request_name(conn, name):
    """1 = we own it now, 3 = someone else does."""
    reply = call(conn, "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                 "RequestName", GLib.Variant("(su)", (name, 4)), "(u)")
    return reply.unpack()[0]


def gnome_shot(path):
    conn = bus()
    try:
        owned = request_name(conn, "org.gnome.Screenshot")
    except GLib.Error as exc:
        fail("could not take the org.gnome.Screenshot name: %s" % exc.message)
    if owned not in (1, 4):
        fail("org.gnome.Screenshot is taken by another program (gnome-screenshot running?)")
    last = ""
    # GNOME Shell learns the new owner of the name asynchronously: retry a moment.
    for attempt in range(8):
        try:
            reply = call(conn, "org.gnome.Shell", "/org/gnome/Shell/Screenshot",
                         "org.gnome.Shell.Screenshot", "Screenshot",
                         GLib.Variant("(bbs)", (False, False, path)), "(bs)", 15000)
            ok, used = reply.unpack()
            if ok:
                out({"ok": True, "file": used or path})
                return
            last = "GNOME Shell refused the screenshot"
        except GLib.Error as exc:
            last = exc.message
            if "AccessDenied" not in last and "not allowed" not in last.lower():
                break
        time.sleep(0.15 * (attempt + 1))
    fail("org.gnome.Shell.Screenshot: %s" % last)


def portal_shot():
    conn = bus()
    loop = GLib.MainLoop()
    token = "musegadget%d" % os.getpid()
    sender = conn.get_unique_name()[1:].replace(".", "_")
    handle = "/org/freedesktop/portal/desktop/request/%s/%s" % (sender, token)
    result = {}

    def on_response(_conn, _sender, _path, _iface, _signal, params):
        code, results = params.unpack()
        result["code"] = code
        result["uri"] = results.get("uri", "")
        loop.quit()

    sub = conn.signal_subscribe("org.freedesktop.portal.Desktop", "org.freedesktop.portal.Request",
                                "Response", handle, None, Gio.DBusSignalFlags.NO_MATCH_RULE,
                                on_response)
    conn.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                   "AddMatch", GLib.Variant("(s)", ("type='signal',interface='org.freedesktop."
                                                    "portal.Request',path='%s'" % handle,)),
                   None, Gio.DBusCallFlags.NONE, 5000, None)
    try:
        call(conn, "org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
             "org.freedesktop.portal.Screenshot", "Screenshot",
             GLib.Variant("(sa{sv})", ("", {"handle_token": GLib.Variant("s", token),
                                            "interactive": GLib.Variant("b", False),
                                            "modal": GLib.Variant("b", False)})), "(o)")
    except GLib.Error as exc:
        fail("xdg-desktop-portal Screenshot: %s" % exc.message)
    GLib.timeout_add_seconds(int(os.environ.get("MUSEGADGET_PORTAL_WAIT_S", "30")), loop.quit)
    loop.run()
    conn.signal_unsubscribe(sub)
    if "code" not in result:
        fail("xdg-desktop-portal Screenshot: no answer (a permission dialog may be waiting "
             "on the screen)")
    if result["code"] != 0 or not result.get("uri"):
        fail("xdg-desktop-portal Screenshot was refused or cancelled (response %s)" % result["code"])
    out({"ok": True, "uri": result["uri"]})


def gnome_monitors():
    conn = bus()
    try:
        reply = call(conn, "org.gnome.Mutter.DisplayConfig", "/org/gnome/Mutter/DisplayConfig",
                     "org.gnome.Mutter.DisplayConfig", "GetCurrentState", None, None, 5000)
    except GLib.Error as exc:
        fail("DisplayConfig: %s" % exc.message)
    _serial, monitors, logical, props = reply.unpack()
    modes = {}
    for spec, mode_list, _mprops in monitors:
        for mode in mode_list:
            if mode[6].get("is-current"):
                modes[spec[0]] = (mode[1], mode[2])
    physical = props.get("layout-mode") == 2
    rects = []
    for x, y, scale, transform, primary, specs, _lprops in logical:
        size = next((modes[s[0]] for s in specs if s[0] in modes), None)
        if size is None:
            continue
        w, h = size
        if transform in (1, 3, 5, 7):
            w, h = h, w
        if not physical and scale:
            w, h = int(round(w / scale)), int(round(h / scale))
        rects.append({"left": x, "top": y, "width": w, "height": h, "scale": scale,
                      "primary": bool(primary), "name": specs[0][0] if specs else ""})
    rects.sort(key=lambda r: (not r["primary"], r["left"], r["top"]))
    out({"ok": True, "monitors": rects})


def _windows_call(conn, method, args=None, signature=None):
    return call(conn, "org.gnome.Shell", WINDOWS_PATH, WINDOWS_IFACE, method, args, signature, 5000)


def gnome_windows():
    conn = bus()
    try:
        listed = json.loads(_windows_call(conn, "List", None, "(s)").unpack()[0])
    except GLib.Error as exc:
        fail("the GNOME Shell extension \"Window Calls\" is not installed or not enabled: %s"
             % exc.message)
    except ValueError:
        fail("Window Calls returned something that is not JSON")
    items = []
    for w in listed:
        item = dict(w)
        wid = w.get("id")
        if wid is None:
            continue
        if "title" not in item:
            try:
                item["title"] = _windows_call(conn, "GetTitle", GLib.Variant("(u)", (wid,)),
                                              "(s)").unpack()[0]
            except GLib.Error:
                item["title"] = ""
        if "x" not in item or "width" not in item:
            try:
                item.update(json.loads(_windows_call(conn, "Details", GLib.Variant("(u)", (wid,)),
                                                     "(s)").unpack()[0]))
            except (GLib.Error, ValueError):
                pass
        items.append(item)
    out({"ok": True, "windows": items})


def gnome_window(action, wid, *geometry):
    conn = bus()
    wid = int(wid)
    methods = {"focus": "Activate", "close": "Close", "minimize": "Minimize",
               "maximize": "Maximize", "restore": "Unmaximize"}
    try:
        if action == "move":
            x, y, w, h = (int(v) for v in geometry)
            _windows_call(conn, "MoveResize", GLib.Variant("(uiiuu)", (wid, x, y, w, h)))
        elif action in methods:
            if action == "restore":
                try:
                    _windows_call(conn, "Unminimize", GLib.Variant("(u)", (wid,)))
                except GLib.Error:
                    pass
            _windows_call(conn, methods[action], GLib.Variant("(u)", (wid,)))
        else:
            fail("%s is not available on GNOME" % action)
    except GLib.Error as exc:
        fail("Window Calls %s: %s" % (action, exc.message))
    out({"ok": True})


BRIDGE_XML = """<node><interface name="%s"><method name="Done">
<arg type="s" name="json" direction="in"/></method></interface></node>""" % BRIDGE_IFACE


def kwin(script_path):
    """Load the script into KWin, run it, wait for its callDBus report, unload it."""
    conn = bus()
    name = "org.musegadget.Bridge.p%d" % os.getpid()
    if request_name(conn, name) != 1:
        fail("could not own %s" % name)
    loop = GLib.MainLoop()
    got = {}

    def on_call(_conn, _sender, _path, _iface, method, params, invocation):
        if method == "Done":
            got["json"] = params.unpack()[0]
            invocation.return_value(None)
            loop.quit()

    node = Gio.DBusNodeInfo.new_for_xml(BRIDGE_XML)
    reg = conn.register_object(BRIDGE_PATH, node.interfaces[0], on_call, None, None)
    plugin = "musegadget_%d" % os.getpid()
    with open(script_path, encoding="utf-8") as f:
        source = f.read().replace("@BRIDGE@", name)
    script = script_path + ".run.js"
    with open(script, "w", encoding="utf-8") as f:
        f.write(source)
    try:
        try:
            call(conn, "org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", "unloadScript",
                 GLib.Variant("(s)", (plugin,)), None, 3000)
        except GLib.Error:
            pass
        try:
            sid = call(conn, "org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", "loadScript",
                       GLib.Variant("(ss)", (script, plugin)), "(i)", 5000).unpack()[0]
        except GLib.Error as exc:
            fail("KWin scripting is not reachable: %s" % exc.message)
        if sid < 0:
            fail("KWin did not load the script")
        ran = False
        errors = []
        for path in ("/Scripting/Script%d" % sid, "/%d" % sid):        # Plasma 6, Plasma 5
            try:
                call(conn, "org.kde.KWin", path, "org.kde.kwin.Script", "run", None, None, 5000)
                ran = True
                break
            except GLib.Error as exc:
                errors.append(exc.message)
        if not ran:
            fail("KWin did not run the script: %s" % "; ".join(errors))
        GLib.timeout_add(4000, loop.quit)
        loop.run()
    finally:
        try:
            call(conn, "org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", "unloadScript",
                 GLib.Variant("(s)", (plugin,)), None, 3000)
        except GLib.Error:
            pass
        conn.unregister_object(reg)
        try:
            os.unlink(script)
        except OSError:
            pass
    if "json" not in got:
        fail("the KWin script did not report back")
    try:
        result = json.loads(got["json"])
    except ValueError:
        fail("the KWin script reported something that is not JSON")
    if isinstance(result, dict) and result.get("error"):
        fail(str(result["error"]))
    out({"ok": True, "result": result})


def main(argv):
    if not argv:
        fail("no command")
    command, args = argv[0], argv[1:]
    table = {"gnome-shot": gnome_shot, "portal-shot": portal_shot, "gnome-monitors": gnome_monitors,
             "gnome-windows": gnome_windows, "gnome-window": gnome_window, "kwin": kwin}
    if command not in table:
        fail("unknown command %s" % command)
    _load_gi()
    try:
        table[command](*args)
    except TypeError as exc:
        fail("bad arguments for %s: %s" % (command, exc))


if __name__ == "__main__":
    main(sys.argv[1:])
