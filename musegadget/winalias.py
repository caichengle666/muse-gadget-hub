"""Window names in other words: 记事本 finds "Untitled - Notepad", Notepad finds "无标题 - 记事本".

``matches(query, title, process)`` is a plain case-insensitive substring
match first; then the window's program named outright (msedge = msedge.exe);
then ``query`` is looked up in the alias table (a Chinese name, an English
title or a program name, whole word). A specific name (Edge, msedge, Chrome,
微信) stands only for its own program; only generic words (浏览器, Browser)
stand for a whole family. A window of a rival program (one whose own name
contains the query, or another of the same family) never matches, even by a
title substring: 微信 is never WXWork.exe, Notepad never notepad++.exe, Edge
never a Chrome tab. For an alias, when the window's program is one the table
knows, the program decides (微信 = WeChat.exe/Weixin.exe); otherwise
the title must contain one of the entry's names, with longer names of other
programs (企业微信, Notepad++) not counting. ``select`` tries plain titles,
then exe names, then aliases, and returns the first step that found any.

The owner can add aliases in ``window-aliases.json`` in the state dir:
``{"别名": ["Title part", "process.exe"]}`` (each value is tried both as a
title part and as a program name). A missing or bad file is ignored.
"""

from __future__ import annotations

import json
import logging
import threading

log = logging.getLogger(__name__)

USER_FILE = "window-aliases.json"

# (names: Chinese names and English titles, looked up and found in titles;
#  programs: exe stems without .exe; words: looked up only, too common to look for in titles)
# A specific name stands only for its own program: Edge is msedge, never Chrome.
BUILTIN: list[tuple] = [
    (("记事本", "Notepad", "TextEdit"), ("notepad", "textedit", "com.apple.textedit")),
    (("计算器", "Calculator"), ("calc", "calculatorapp", "gnome-calculator", "calculator",
                                "com.apple.calculator")),
    (("画图", "Paint"), ("mspaint",)),
    (("文件资源管理器", "资源管理器", "File Explorer"), ("explorer",), ("Explorer",)),
    (("任务管理器", "Task Manager"), ("taskmgr",)),
    (("命令提示符", "Command Prompt"), ("cmd",)),
    (("终端", "Terminal", "Windows Terminal"),
     ("windowsterminal", "gnome-terminal", "gnome-terminal-server", "konsole", "xterm",
      "terminal", "com.apple.terminal")),
    (("设置", "Settings", "系统设置", "System Settings", "系统偏好设置", "System Preferences"),
     ("systemsettings", "system settings", "system preferences", "com.apple.systempreferences")),
    (("访达", "Finder"), ("finder", "com.apple.finder")),
    (("控制面板", "Control Panel"), ()),
    (("Microsoft Edge",), ("msedge", "microsoft-edge", "microsoft-edge-stable", "microsoft edge",
                           "com.microsoft.edgemac"), ("Edge",)),
    (("Google Chrome",), ("chrome", "google-chrome", "google-chrome-stable", "google chrome",
                          "com.google.chrome"), ("Chrome",)),
    (("Mozilla Firefox",), ("firefox", "firefox-esr", "org.mozilla.firefox"), ("Firefox",)),
    ((), ("safari", "com.apple.safari"), ("Safari",)),
    (("Chromium",), ("chromium", "chromium-browser")),
    (("微信", "WeChat", "Weixin"), ("wechat", "weixin", "com.tencent.xinwechat")),
    (("QQ",), ("qq",)),
    (("企业微信", "WXWork", "WeCom"), ("wxwork",)),
    (("钉钉", "DingTalk"), ("dingtalk",)),
    (("记事本++", "Notepad++"), ("notepad++",)),
    (("写字板", "WordPad"), ("wordpad",)),
    (("截图工具", "Snipping Tool"), ("snippingtool",)),
    (("文本编辑器", "Text Editor", "gedit"), ("gedit", "gnome-text-editor")),
    ((), ("nautilus",), ("文件", "Files")),
]

# Generic words that stand for a whole family of programs:
# (words looked up, titles found, programs).
FAMILIES: list[tuple] = [
    (("浏览器", "网页浏览器", "Browser", "Web Browser"),
     ("Microsoft Edge", "Google Chrome", "Mozilla Firefox", "Chromium"),
     ("msedge", "microsoft-edge", "microsoft-edge-stable", "chrome", "google-chrome",
      "google-chrome-stable", "firefox", "firefox-esr", "chromium", "chromium-browser",
      # macOS: bundle names and ids (the window list's own names are localized)
      "safari", "com.apple.safari", "google chrome", "com.google.chrome", "microsoft edge",
      "com.microsoft.edgemac", "org.mozilla.firefox")),
]

_lock = threading.Lock()
_user_cache: dict = {"key": None, "entries": []}


def _fold(text) -> str:
    return str(text or "").strip().casefold()


def _stem(process) -> str:
    name = _fold(process).replace("\\", "/").rsplit("/", 1)[-1]
    return name[:-4] if name.endswith(".exe") else name


def _user_entries() -> list[tuple]:
    """The owner's aliases, read again only when the file changes; [] when missing or bad."""
    try:
        from musegadget import config
        path = config.state_dir() / USER_FILE
        stat = path.stat()
        key = (str(path), stat.st_mtime_ns, stat.st_size)
    except Exception:
        return []
    with _lock:
        if _user_cache["key"] == key:
            return _user_cache["entries"]
    entries = []
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            raise ValueError("not an object")
        for alias, values in data.items():
            if isinstance(values, str):
                values = [values]
            if not isinstance(alias, str) or not alias.strip() or not isinstance(values, list):
                continue
            words = tuple(v.strip() for v in values if isinstance(v, str) and v.strip())
            entries.append(((alias.strip(), *words), tuple(_stem(w) for w in words)))
    except Exception as exc:
        log.warning("%s ignored: %s", USER_FILE, exc)
        entries = []
    with _lock:
        _user_cache.update(key=key, entries=entries)
    return entries


def _entries() -> list[tuple]:
    """Every alias entry as (lookup keys, title names, programs), casefolded."""
    out = []
    for entry in BUILTIN + _user_entries():
        names = {_fold(n) for n in entry[0]} - {""}
        programs = {_stem(p) for p in entry[1]} - {""}
        words = {_fold(w) for w in (entry[2] if len(entry) > 2 else ())} - {""}
        out.append((names | programs | words, names, programs))
    for words, names, programs in FAMILIES:
        out.append(({_fold(w) for w in words}, {_fold(n) for n in names},
                    {_stem(p) for p in programs}))
    return out


def expand(query: str) -> tuple[set, set]:
    """Title parts and program stems ``query`` stands for (casefolded); empty when none.

    A specific name (msedge, Edge, Chrome, 微信) stands for its own program only;
    a generic word (浏览器, Browser) for the whole family."""
    wanted = _fold(query)
    names, programs = set(), set()
    if not wanted:
        return names, programs
    for keys, entry_names, entry_programs in _entries():
        if wanted in keys or _stem(wanted) in keys:
            names |= entry_names
            programs |= entry_programs
    return names, programs


def _known_programs() -> set:
    """Every program some alias names: a window of one of these is told apart by process."""
    known = set()
    for _keys, _names, programs in _entries():
        known |= programs
    return known


def _clean_title(title, keys) -> str:
    """The title casefolded, Edge's zero-width space dropped, and longer names of
    other programs that contain one of ``keys`` blanked out (企业微信 for 微信,
    Notepad++ for Notepad), so they do not match by substring."""
    folded = str(title or "").casefold().replace("\u200b", "")
    keys = {k for k in keys if k}
    longer = set()
    for _k, names, _p in _entries():
        for name in names:
            if name not in keys and any(k in name and k != name for k in keys):
                longer.add(name)
    for name in sorted(longer, key=len, reverse=True):
        folded = folded.replace(name, "\x00")
    return folded


def _by_process(query: str, process) -> bool | None:
    """True/False when ``process`` decides it (a program the alias table knows, and
    ``query`` is an alias with programs); None when the title must decide."""
    stem = _stem(process)
    if not stem:
        return None
    _names, programs = expand(query)
    if not programs or stem not in _known_programs():
        return None
    return stem in programs


def _rival(query: str, process) -> bool:
    """Whether the window's program is a rival of the one ``query`` names: a program
    whose own name contains it (企业微信 for 微信, Notepad++ for Notepad) or another
    of the same family (Chrome for Edge). Such a window never matches by title."""
    wanted, stem = _fold(query), _stem(process)
    if not wanted or not stem or _by_process(query, process) is not False:
        return False
    _names, programs = expand(query)
    for keys, names, entry_programs in _entries():
        if stem in entry_programs and any(wanted in k and wanted != k for k in keys | names):
            return True
    return any(stem in family and programs & family
               for family in ({_stem(p) for p in f[2]} for f in FAMILIES))


def plain(query: str, title: str, process: str = "") -> bool:
    """``query`` is a substring of the title, unless the window's program is a
    rival of the one it names (微信 is not the 企业微信 window, Notepad is not
    Notepad++, Edge is not a Chrome tab titled "Edge cases")."""
    wanted = _fold(query)
    if not wanted or _rival(query, process):
        return False
    return wanted in _clean_title(title, {wanted})


def matches(query: str, title: str, process: str = "") -> bool:
    """Plain case-insensitive substring of the title; else the window's program
    is ``query`` (msedge = msedge.exe); else an alias of ``query``: by program when
    the window's program is known, by a name in the title when it is not."""
    wanted = _fold(query)
    if not wanted:
        return False
    if plain(query, title, process):
        return True
    if process and _stem(process) == _stem(wanted):
        return True
    decided = _by_process(query, process)
    if decided is not None:
        return decided
    names, programs = expand(query)
    folded = _clean_title(title, names | {wanted})
    if any(name in folded for name in names):
        return True
    return bool(process) and _stem(process) in programs


def select(query: str, items: list[dict], title_key: str = "title",
           process_key: str = "exe") -> list[dict]:
    """Items whose title contains ``query``; when none does, the ones whose program
    is ``query`` (exe name); when none is, the ones an alias matches."""
    wanted = _fold(query)
    if not wanted:
        return []
    found = [i for i in items
             if plain(query, i.get(title_key) or "", i.get(process_key) or "")]
    if found:
        return found
    stem = _stem(wanted)
    found = [i for i in items if i.get(process_key) and _stem(i.get(process_key)) == stem]
    if found:
        return found
    return [i for i in items
            if matches(query, i.get(title_key) or "", i.get(process_key) or "")]


# -- picking windows by title, hwnd or program (Windows and the Linux desktop) --

class WindowError(Exception):
    """A ui.window command could not be carried out (no such window, a bad hwnd).

    Shared by every desktop: winmgr (Windows) re-exports it, the Linux modules raise it
    through match_windows."""


def as_hwnd(value) -> int | None:
    """An hwnd given as a number, or a title that is all digits; else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def exe_stem(exe: str) -> str:
    name = (exe or "").strip().lower()
    return name[:-4] if name.endswith(".exe") else name


def match_windows(windows: list[dict], title=None, hwnd=None, exe=None) -> list[dict]:
    """Windows matching an exact hwnd, else an exe name, else a title; foreground first.

    A title that is all digits is taken as an hwnd, so callers can pass
    the hwnd from ui.windows anywhere a title goes. A title no window title
    contains matches the program's exe name next (Telegram's window is titled
    after the chat, its exe is Telegram.exe), and only then an alias
    (``winalias``): a specific name (msedge, Edge, Chrome, 微信) stands for its
    own program only, a generic one (浏览器, Browser) for every browser.
    """
    if exe:
        stem = exe_stem(str(exe))
        found = [w for w in windows if exe_stem(w.get("exe", "")) == stem]
        if title and isinstance(title, str) and title.strip():
            found = select(title, found)
        return sorted(found, key=lambda w: not w.get("foreground"))
    hwnd = hwnd or as_hwnd(title)
    if hwnd:
        try:
            hwnd = int(hwnd)
        except (TypeError, ValueError):
            raise WindowError("hwnd must be an integer") from None
        return [w for w in windows if w["hwnd"] == hwnd]
    if not isinstance(title, str) or not title.strip():
        raise WindowError("give title or hwnd")
    # title substring, else the exe name (msedge = msedge.exe), else an alias
    # (记事本 = Notepad); a window whose program is known is matched by program,
    # so "微信" never picks 企业微信 and "msedge" never picks Chrome in front.
    found = select(title, windows)
    return sorted(found, key=lambda w: not w.get("foreground"))
