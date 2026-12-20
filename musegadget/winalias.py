"""Window names in other words: 记事本 finds "Untitled - Notepad", Notepad finds "无标题 - 记事本".

``matches(query, title, process)`` is a plain case-insensitive substring
match first; when that fails, ``query`` is looked up in the alias table (a
Chinese name, an English title or a program name, whole word) and the window
matches when its title contains any of that entry's names or its program is
one of the entry's programs. ``select`` keeps the old behaviour exactly when
any window matches plainly, and only then falls back to aliases.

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
BUILTIN: list[tuple] = [
    (("记事本", "Notepad"), ("notepad",)),
    (("计算器", "Calculator"), ("calc", "calculatorapp", "gnome-calculator")),
    (("画图", "Paint"), ("mspaint",)),
    (("文件资源管理器", "资源管理器", "File Explorer"), ("explorer",), ("Explorer",)),
    (("任务管理器", "Task Manager"), ("taskmgr",)),
    (("命令提示符", "Command Prompt"), ("cmd",)),
    (("终端", "Terminal", "Windows Terminal"),
     ("windowsterminal", "gnome-terminal", "gnome-terminal-server", "konsole", "xterm")),
    (("设置", "Settings"), ("systemsettings",)),
    (("控制面板", "Control Panel"), ()),
    (("浏览器", "Microsoft Edge", "Google Chrome", "Mozilla Firefox", "Chromium"),
     ("msedge", "chrome", "firefox", "chromium", "chromium-browser"),
     ("Browser", "Edge", "Chrome", "Firefox")),
    (("微信", "WeChat", "Weixin"), ("wechat", "weixin")),
    (("QQ",), ("qq",)),
    (("企业微信", "WXWork", "WeCom"), ("wxwork",)),
    (("钉钉", "DingTalk"), ("dingtalk",)),
    (("记事本++", "Notepad++"), ("notepad++",)),
    (("写字板", "WordPad"), ("wordpad",)),
    (("截图工具", "Snipping Tool"), ("snippingtool",)),
    (("文本编辑器", "Text Editor", "gedit"), ("gedit", "gnome-text-editor")),
    ((), ("nautilus",), ("文件", "Files")),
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


def expand(query: str) -> tuple[set, set]:
    """Title parts and program stems ``query`` stands for (casefolded); empty when none."""
    wanted = _fold(query)
    names, programs = set(), set()
    if not wanted:
        return names, programs
    for entry in BUILTIN + _user_entries():
        entry_names, entry_programs = entry[0], entry[1]
        folded = {_fold(n) for n in entry_names}
        stems = {_stem(p) for p in entry_programs}
        if (wanted in folded or _stem(wanted) in stems
                or wanted in {_fold(w) for w in (entry[2] if len(entry) > 2 else ())}):
            names |= {n for n in folded if n}
            programs |= {p for p in stems if p}
    return names, programs


def matches(query: str, title: str, process: str = "") -> bool:
    """Plain case-insensitive substring of the title; else an alias of ``query``
    in the title, or ``process`` (exe name) is one of its programs."""
    wanted, folded = _fold(query), str(title or "").casefold()
    if not wanted:
        return False
    if wanted in folded:
        return True
    folded = folded.replace("\u200b", "")     # Edge titles: "Microsoft\u200b Edge"
    names, programs = expand(query)
    if any(name in folded for name in names):
        return True
    return bool(process) and _stem(process) in programs


def select(query: str, items: list[dict], title_key: str = "title",
           process_key: str = "exe") -> list[dict]:
    """Items whose title contains ``query``; when none does, the ones an alias matches."""
    wanted = _fold(query)
    if not wanted:
        return []
    plain = [i for i in items if wanted in str(i.get(title_key) or "").casefold()]
    if plain:
        return plain
    return [i for i in items
            if matches(query, i.get(title_key) or "", i.get(process_key) or "")]
