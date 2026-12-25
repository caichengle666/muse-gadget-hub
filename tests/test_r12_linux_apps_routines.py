"""Linux X11 desktop parity: routine.* and app.start (fake .desktop dir, spawn, windows)."""
import os

import pytest

from musegadget import apps, executor, routines
from musegadget.platforms.linux import xapps, xwindows
from musegadget.apps import AppError

pytestmark = pytest.mark.skipif(os.name == "nt", reason="Linux only")


# --- routines ------------------------------------------------------------------

def test_linux_desktop_routes_routines_and_app_start():
    linux = executor.handlers(False, desktop=True)
    assert linux["routine.run"] is routines.run and linux["routine.save"] is routines.save
    assert linux["app.start"] is xapps.app_start
    assert executor.handlers(True)["app.start"] is apps.app_start          # Windows unchanged
    assert "routine.run" not in executor.handlers(False, desktop=False)
    specs = executor.LINUX_DESKTOP_SPECS
    assert specs["routine.run"] == executor.WINDOWS_SPECS["routine.run"]
    assert specs["app.start"]["optional"].keys() == executor.WINDOWS_SPECS["app.start"]["optional"].keys()
    assert "Windows" not in specs["app.start"]["description"]


def test_routine_save_and_run_on_linux_parse_keysyms(monkeypatch, tmp_path):
    from musegadget import host
    monkeypatch.setattr(host, "WINDOWS", False)        # keys are checked as X keysyms
    monkeypatch.setattr(routines.config, "state_dir", lambda: tmp_path)
    steps = [{"do": "key", "keys": "ctrl+a"}, {"do": "type", "text": "{{who}}"}]
    saved = routines.save({"name": "greet", "steps": steps})
    assert saved == {"saved": "greet", "replaced": False, "steps": 2, "placeholders": ["who"]}
    assert (tmp_path / "routines" / "greet.json").is_file()          # the state dir, as on Windows
    seen = []

    def run_steps(request):
        seen.append(request)
        return {"steps": 2, "completed": True}
    out = routines.run({"name": "greet", "vars": {"who": "张三"}}, run_steps=run_steps)
    assert seen[0]["steps"][1]["text"] == "张三"
    assert out["routine"] == {"name": "greet", "runs": 1, "finished": 1}
    assert routines.list_routines({})["routines"][0]["last_ok"] is True
    with pytest.raises(routines.InputError):
        routines.save({"name": "bad", "steps": [{"do": "key", "keys": "ctrl+nosuchkey"}]})


def test_routine_run_through_executor_uses_x_runner(monkeypatch, tmp_path):
    from musegadget import host, sequence
    from musegadget.platforms.linux import xsteps
    monkeypatch.setattr(host, "WINDOWS", False)
    monkeypatch.setattr(routines.config, "state_dir", lambda: tmp_path)
    ex = executor.Executor(windows=False, desktop=True)
    assert ex.run("routine.save", {"name": "r", "steps": [{"do": "wait", "ms": 1}]})["ok"]
    runners = []
    real = sequence.make_runner

    def make():
        runner = real()
        runners.append(runner)
        return runner
    monkeypatch.setattr(sequence, "make_runner", make)
    result = ex.run("routine.run", {"name": "r"})
    assert result["ok"] and result["payload"]["completed"] is True
    assert isinstance(runners[0], xsteps.XRunner)
    assert result["payload"]["routine"]["runs"] == 1
    assert ex.run("routine.delete", {"name": "r"})["payload"]["deleted"] == "r"


# --- .desktop resolution ---------------------------------------------------------

def _entry(folder, file, body):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / file).write_text("[Desktop Entry]\nType=Application\n" + body, encoding="utf-8")


@pytest.fixture
def menus(tmp_path):
    user, system = tmp_path / "home/.local/share/applications", tmp_path / "usr/applications"
    _entry(system, "org.gnome.TextEditor.desktop",
           "Name=Text Editor\nName[zh_CN]=文本编辑器\nExec=gnome-text-editor %U\n"
           "StartupWMClass=gnome-text-editor\n[Desktop Action new]\nName=Other\nExec=nope\n")
    _entry(system, "firefox.desktop", "Name=Firefox\nExec=env MOZ_X=1 /usr/lib/firefox/firefox %u\n")
    _entry(system, "viewer.desktop", "Name=Viewer\nExec=viewer --icon %i --class %c %k %F\nPath=/opt/v\n")
    _entry(system, "gone.desktop", "Name=Gone\nExec=gone\nHidden=true\n")
    _entry(system, "top.desktop", "Name=Top\nExec=htop\nTerminal=true\n")
    _entry(system, "org.gnome.gedit.desktop",
           "Name=gedit\nExec=/usr/bin/flatpak run --command=gedit org.gnome.gedit @@u %U @@\n")
    _entry(user, "firefox.desktop", "Name=Firefox\nExec=/home/me/ff/firefox -P work %u\n")
    return [user, system]


def which(table):
    return lambda name: table.get(name)


def test_resolve_by_name_zh_name_stem_and_exec(menus):
    w = which({"xdg-open": "/usr/bin/xdg-open", "x-terminal-emulator": "/usr/bin/xterm"})
    by_name = xapps.resolve("text editor", "'/tmp/a b.txt'", menus, w)
    assert by_name["argv"] == ["gnome-text-editor", "/tmp/a b.txt"]
    assert {"gnome-text-editor", "org.gnome.texteditor", "texteditor"} <= by_name["stems"]
    assert xapps.resolve("文本编辑器", "", menus, w)["argv"] == ["gnome-text-editor"]
    # The user's own entry overrides the system one by desktop id.
    assert xapps.resolve("firefox", "'https://x.org'", menus, w)["argv"] == \
        ["/home/me/ff/firefox", "-P", "work", "https://x.org"]
    assert xapps.resolve("gnome-text-editor", "", menus, w)["argv"] == ["gnome-text-editor"]
    assert xapps.resolve("TextEditor", "", menus, w)["argv"] == ["gnome-text-editor"]
    viewer = xapps.resolve("viewer", '"/a.png" /b.png', menus, w)
    assert viewer["argv"] == ["viewer", "--icon", "--class", "/a.png", "/b.png"] and viewer["cwd"] == "/opt/v"
    assert xapps.resolve("top", "", menus, w)["argv"] == ["/usr/bin/xterm", "-e", "htop"]
    gedit = xapps.resolve("gedit", "", menus, w)
    assert gedit["argv"][:2] == ["/usr/bin/flatpak", "run"] and "flatpak" not in gedit["stems"]
    assert "gedit" in gedit["stems"]
    with pytest.raises(AppError, match="could not start 'gone': not found"):
        xapps.resolve("gone", "", menus, w)


def test_resolve_path_url_and_which(menus, tmp_path):
    w = which({"xdg-open": "/usr/bin/xdg-open", "mousepad": "/usr/bin/mousepad"})
    assert xapps.resolve("mousepad", "x.txt", menus, w)["argv"] == ["/usr/bin/mousepad", "x.txt"]
    url = xapps.resolve("https://example.org", "", menus, w)
    assert url["argv"] == ["/usr/bin/xdg-open", "https://example.org"] and url["opener"]
    doc = tmp_path / "todo.txt"
    doc.write_text("x")
    assert xapps.resolve(str(doc), "", menus, w)["argv"] == ["/usr/bin/xdg-open", str(doc)]
    tool = tmp_path / "tool.sh"
    tool.write_text("#!/bin/sh\n")
    tool.chmod(0o755)
    assert xapps.resolve(str(tool), "-v", menus, w)["argv"] == [str(tool), "-v"]
    with pytest.raises(AppError, match="path not found"):
        xapps.resolve(str(tmp_path / "missing"), "", menus, w)


def test_expand_exec_codes():
    assert xapps.expand_exec("app --file=%f %% %i", ["/x"]) == ["app", "--file=/x", "%"]
    assert xapps.expand_exec("app", ["a", "b"]) == ["app", "a", "b"]
    assert xapps.expand_exec('"/opt/my app/run" %F', []) == ["/opt/my app/run"]


def test_desktop_dirs_include_every_source(tmp_path):
    dirs = [str(d) for d in xapps.desktop_dirs(str(tmp_path))]
    assert dirs[0] == str(tmp_path / ".local/share/applications")
    for d in ("/usr/share/applications", "/usr/local/share/applications",
              "/var/lib/snapd/desktop/applications", "/var/lib/flatpak/exports/share/applications"):
        assert d in dirs


# --- app.start window picking ----------------------------------------------------

def _w(wid, title, exe="gnome-text-editor", pid=10, cls="Gnome-text-editor", front=False):
    return {"id": wid, "title": title, "exe": exe, "pid": pid, "class_name": cls,
            "state": "normal", "rect": None, "foreground": front}


class Desk:
    """Fake windows: the program's window appears after the first poll."""

    def __init__(self, before, after, front_after):
        self.before, self.after, self.front_after, self.calls = before, after, front_after, 0
        self.focused = []

    def listed(self):
        self.calls += 1
        items = self.before if self.calls == 1 else self.after
        front = next((w["id"] for w in items if w["foreground"]), 0)
        if self.calls > 1 and self.front_after is not None:
            front = self.front_after
        return items, front

    def focus(self, w):
        self.focused.append(w["id"])
        self.front_after = w["id"]


def test_app_start_picks_new_window_and_targets_it(monkeypatch, menus):
    xwindows.TARGET.clear()
    term = _w(1, "Terminal", "bash", 5, "Xterm", front=True)
    desk = Desk([term], [term, _w(7, "Untitled Document 1 - Text Editor", pid=999)], front_after=7)
    launched = []
    out = xapps.app_start({"name": "Text Editor"}, launch=lambda argv, cwd: launched.append(argv) or 999,
                          listed=desk.listed, focus=desk.focus, dirs=menus,
                          which=which({}), sleep=lambda s: None)
    assert launched == [["gnome-text-editor"]]
    assert out["started"] == "Text Editor" and out["pid"] == 999
    assert out["window"] == {"hwnd": 7, "title": "Untitled Document 1 - Text Editor",
                             "exe": "gnome-text-editor", "new_window": True}
    assert out["foreground"] == {"title": "Untitled Document 1 - Text Editor",
                                 "exe": "gnome-text-editor", "hwnd": 7}
    assert "note" not in out and desk.focused == []
    assert xwindows.TARGET.get()["id"] == 7


def test_app_start_wrapper_child_window(monkeypatch, menus, tmp_path):
    xwindows.TARGET.clear()
    tool = tmp_path / "launcher"
    tool.write_text("#!/bin/sh\n")
    tool.chmod(0o755)
    term = _w(1, "Terminal", "bash", 5, "Xterm", front=True)
    editor = _w(7, "notes.md - Editor", exe="python3", pid=1001, cls="Other")
    desk = Desk([term], [dict(term), editor], front_after=1)
    ours = xapps.matcher({"launcher"}, 999, parent=lambda pid: {1001: 999}.get(pid, 0))
    assert ours(editor) and not ours(term)
    monkeypatch.setattr(xapps, "_parent", lambda pid: {1001: 999}.get(pid, 0))
    out = xapps.app_start({"name": str(tool), "args": "/home/me/todo.txt"},
                          launch=lambda argv, cwd: 999, listed=desk.listed, focus=desk.focus,
                          dirs=menus, which=which({}), sleep=lambda s: None)
    assert desk.focused == [7]                    # left behind the terminal: brought forward
    assert out["window"]["hwnd"] == 7 and out["window"]["new_window"] is True
    assert "not 'todo.txt'" in out["note"]       # same wording as Windows


def test_app_start_no_window_and_stayed_behind(menus):
    term = _w(1, "Terminal", "bash", 5, "Xterm", front=True)
    desk = Desk([term], [term], front_after=None)
    ticks = iter(range(0, 100))
    out = xapps.app_start({"name": "Text Editor", "wait_ms": 300}, launch=lambda a, c: 50,
                          listed=desk.listed, focus=desk.focus, dirs=menus, which=which({}),
                          clock=lambda: next(ticks) * 0.2, sleep=lambda s: None)
    assert out["note"] == apps.no_window_note("Text Editor", 0.3)
    assert out["foreground"] == {"title": "Terminal", "exe": "bash", "hwnd": 1}
    # Focus does not take: the window opened behind another.
    editor = _w(7, "Untitled - Text Editor", pid=50)
    desk = Desk([term], [term, editor], front_after=1)
    desk.focus = lambda w: None
    out = xapps.app_start({"name": "Text Editor"}, launch=lambda a, c: 50, listed=desk.listed,
                          focus=desk.focus, dirs=menus, which=which({}), sleep=lambda s: None)
    assert out["note"] == apps.behind_note("Untitled - Text Editor", "Terminal")


def test_app_start_url_takes_the_new_front_window(menus):
    term = _w(1, "Terminal", "bash", 5, "Xterm", front=True)
    page = _w(9, "Example - Mozilla Firefox", "firefox", 77, "firefox")
    desk = Desk([term], [term, page], front_after=9)
    out = xapps.app_start({"name": "https://example.org"}, launch=lambda a, c: 3,
                          listed=desk.listed, focus=desk.focus, dirs=menus,
                          which=which({"xdg-open": "/usr/bin/xdg-open"}), sleep=lambda s: None)
    assert out["pid"] is None and out["window"]["hwnd"] == 9


def test_app_start_errors(menus):
    with pytest.raises(AppError, match="name is required"):
        xapps.app_start({"name": " "})
    with pytest.raises(AppError, match="wait_ms must be a number"):
        xapps.app_start({"name": "x", "wait_ms": "soon"})
    with pytest.raises(AppError, match="could not start 'nosuch': not found"):
        xapps.app_start({"name": "nosuch"}, listed=lambda: ([], 0), dirs=menus, which=which({}))
