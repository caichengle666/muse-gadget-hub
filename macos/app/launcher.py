"""Muse Gadget.app's one executable (PyInstaller freezes this file).

The app carries a Python runtime with every dependency and a copy of the program
(windaemon.py, musegadget/, macos/...). The program is copied once per version to
~/Library/Application Support/MuseGadget Program, a folder the program may write
(proxy.txt, relay.txt, commands) and where it runs from, exactly as from a zip.

How it is started:
    Muse Gadget                    the menu bar app and its control window (no arguments)
    Muse Gadget --menubar          the menu bar app only (the window opens from its menu)
    Muse Gadget --daemon [args]    the daemon (windaemon.py), e.g. from launchd
    Muse Gadget --pair [args]      pairing on the command line (macos/macpair.py)
    Muse Gadget <script.py> [args] run a program script (the daemon restarting itself)
    Muse Gadget -c CODE / -m MOD   like python, for the program's own child processes
"""

from __future__ import annotations

import os
import runpy
import shutil
import sys
from pathlib import Path

APP_SUPPORT = Path.home() / "Library" / "Application Support"
PROGRAM_DIR = APP_SUPPORT / "MuseGadget Program"
STAMP = ".bundled-version"
# Copied out of the app (the rest of the bundle is the runtime).
PROGRAM_ITEMS = ("windaemon.py", "winpair.py", "token_wizard.py", "gatt.py", "hci_transport.py",
                 "hci_linux.py", "hcibridge.py", "requirements.txt", "musegadget", "macos", "fonts",
                 "relay-worker", "examples", "README.md", "LICENSE", "NOTICE")


def bundled_program() -> Path:
    """The program folder inside the app (PyInstaller puts datas under sys._MEIPASS)."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent.parent))
    inside = base / "program"
    return inside if inside.is_dir() else base


def bundled_version(src: Path) -> str:
    try:
        text = (src / "musegadget" / "__init__.py").read_text(encoding="utf-8")
    except OSError:
        return ""
    for line in text.splitlines():
        if line.startswith("__version__"):
            return line.split("=", 1)[1].strip().strip("\"'")
    return ""


def ensure_program(src: Path | None = None, dest: Path = PROGRAM_DIR) -> Path:
    """Copy the program out of the app when this app's version is not there yet
    (proxy.txt, relay.txt and other files the owner added stay)."""
    src = src or bundled_program()
    if not getattr(sys, "frozen", False) and src == Path(__file__).resolve().parent.parent.parent:
        return src                      # running from a checkout: use it as is
    version = bundled_version(src) + "|" + str(int((src / "musegadget" / "__init__.py").stat().st_mtime)
                                                 if (src / "musegadget" / "__init__.py").exists() else 0)
    stamp = dest / STAMP
    try:
        if stamp.read_text(encoding="utf-8").strip() == version:
            return dest
    except OSError:
        pass
    dest.mkdir(parents=True, exist_ok=True)
    for name in PROGRAM_ITEMS:
        item = src / name
        target = dest / name
        if item.is_dir():
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(item, target, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        elif item.is_file():
            shutil.copy2(item, target)
    stamp.write_text(version + "\n", encoding="utf-8")
    return dest


def _use(program: Path) -> None:
    os.chdir(program)
    if str(program) not in sys.path:
        sys.path.insert(0, str(program))
    os.environ.setdefault("MUSEGADGET_AUTO_UPDATE", "0")     # a new version comes as a new app
    os.environ.setdefault("MUSEGADGET_APP", sys.executable)


def run_script(path: Path, args: list[str]) -> None:
    sys.argv = [str(path), *args]
    runpy.run_path(str(path), run_name="__main__")


def main(argv: list[str]) -> int:
    program = ensure_program()
    _use(program)
    if argv[:1] == ["--daemon"]:
        run_script(program / "windaemon.py", argv[1:])
        return 0
    if argv[:1] == ["--pair"]:
        run_script(program / "macos" / "macpair.py", argv[1:])
        return 0
    if argv[:1] == ["-c"] and len(argv) > 1:
        sys.argv = ["-c", *argv[2:]]
        exec(compile(argv[1], "<string>", "exec"), {"__name__": "__main__"})
        return 0
    if argv[:1] == ["-m"] and len(argv) > 1:
        sys.argv = [argv[1], *argv[2:]]
        runpy.run_module(argv[1], run_name="__main__", alter_sys=True)
        return 0
    if argv and argv[0].endswith(".py"):
        run_script(Path(argv[0]), argv[1:])
        return 0
    from macos.app import menubar
    menubar.run(program, show_window=argv[:1] != ["--menubar"])
    return 0


if __name__ == "__main__":
    # macOS adds -psn_0_xxx when Finder starts an old-style app: not ours.
    sys.exit(main([a for a in sys.argv[1:] if not a.startswith("-psn_")]))
