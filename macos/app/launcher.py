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

import contextlib
import faulthandler
import importlib.machinery
import os
import runpy
import shutil
import sys
import time
import traceback
from pathlib import Path

APP_SUPPORT = Path.home() / "Library" / "Application Support"
PROGRAM_DIR = APP_SUPPORT / "MuseGadget Program"
STAMP = ".bundled-version"
LOCK = ".copy.lock"
# The program's top-level modules: imported from the copy, never from the app's frozen archive.
PROGRAM_MODULES = frozenset({"musegadget", "macos", "windaemon", "winpair", "token_wizard", "gatt",
                             "hci_transport", "hci_linux", "hcibridge"})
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


@contextlib.contextmanager
def _locked(dest: Path):
    """One copier at a time (the menu bar app and launchd's daemon may start together)."""
    dest.mkdir(parents=True, exist_ok=True)
    try:
        import fcntl
    except ImportError:                 # not a Mac: nothing to lock against
        yield
        return
    with open(dest / LOCK, "a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _version_of(src: Path) -> str:
    init = src / "musegadget" / "__init__.py"
    return bundled_version(src) + "|" + str(int(init.stat().st_mtime) if init.exists() else 0)


def _current(stamp: Path, version: str) -> bool:
    try:
        return stamp.read_text(encoding="utf-8").strip() == version
    except OSError:
        return False


def ensure_program(src: Path | None = None, dest: Path = PROGRAM_DIR) -> Path:
    """Copy the program out of the app when this app's version is not there yet
    (proxy.txt, relay.txt and other files the owner added stay).

    The copy is made beside the folder first and each item is then swapped in with a
    rename, under a lock, so a daemon still running never reads half a copy, and two
    processes starting at once never copy over each other."""
    src = src or bundled_program()
    if not getattr(sys, "frozen", False) and src == Path(__file__).resolve().parent.parent.parent:
        return src                      # running from a checkout: use it as is
    version = _version_of(src)
    stamp = dest / STAMP
    if _current(stamp, version):
        return dest
    with _locked(dest):
        if _current(stamp, version):    # another process copied it while we waited
            return dest
        staging = dest / f".staging-{os.getpid()}-{int(time.time())}"
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir()
        try:
            for name in PROGRAM_ITEMS:
                item = src / name
                if item.is_dir():
                    shutil.copytree(item, staging / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
                elif item.is_file():
                    shutil.copy2(item, staging / name)
            for name in PROGRAM_ITEMS:
                new = staging / name
                if not new.exists():
                    continue
                target = dest / name
                old = staging / f"{name}.old"
                if target.exists():
                    os.replace(target, old)
                os.replace(new, target)
            stamp.write_text(version + "\n", encoding="utf-8")
            os.environ["MUSEGADGET_PROGRAM_UPDATED"] = "1"
        finally:
            shutil.rmtree(staging, ignore_errors=True)
    return dest


class ProgramFinder:
    """Import the program's own modules from the copied folder.

    PyInstaller's frozen importer sits before the path finders in sys.meta_path, and
    the spec also freezes musegadget (so PyInstaller sees its dependencies). Without
    this finder ``import musegadget`` would load the frozen copy inside the app: its
    fonts and the file guard would point into the bundle, not the program folder."""

    def __init__(self, program: Path) -> None:
        self.path = [str(program)]

    def find_spec(self, name, path=None, target=None):
        top = name.partition(".")[0]
        if top not in PROGRAM_MODULES:
            return None
        return importlib.machinery.PathFinder.find_spec(name, path if "." in name else self.path, target)


def use_program_modules(program: Path) -> None:
    if any(isinstance(f, ProgramFinder) for f in sys.meta_path):
        return
    for name in list(sys.modules):
        if name.partition(".")[0] in PROGRAM_MODULES:
            del sys.modules[name]
    sys.meta_path.insert(0, ProgramFinder(program))


def _use(program: Path) -> None:
    os.chdir(program)
    if str(program) not in sys.path:
        sys.path.insert(0, str(program))
    if getattr(sys, "frozen", False):
        use_program_modules(program)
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


APP_LOG = "app.log"
APP_LOG_MAX = 5 << 20        # trimmed at start past this
APP_LOG_KEEP = 1 << 20       # to its last this many bytes


def state_dir() -> Path:
    """config.state_dir() on a Mac, without importing the program (not copied yet)."""
    override = os.environ.get("MUSEGADGET_STATE_DIR")
    return Path(override) if override else APP_SUPPORT / "MuseGadget"


def is_gui(argv: list[str]) -> bool:
    """The menu bar app (no arguments or --menubar). The other modes are the program's own
    child processes, whose output their caller reads (a pipe is not a terminal either)."""
    return not argv or argv[:1] == ["--menubar"]


def _isatty(stream) -> bool:
    try:
        return bool(stream) and stream.isatty()
    except (AttributeError, ValueError, OSError):
        return False


def trim_log(path: Path, max_bytes: int = APP_LOG_MAX, keep: int = APP_LOG_KEEP) -> None:
    try:
        size = path.stat().st_size
    except OSError:
        return
    if size <= max_bytes:
        return
    try:
        with open(path, "rb") as f:
            f.seek(max(0, size - keep))
            tail = f.read()
        tmp = path.with_name(path.name + ".trim")
        tmp.write_bytes(tail)
        os.replace(tmp, path)
    except OSError:
        pass


def redirect_output(path: Path, max_bytes: int = APP_LOG_MAX, keep: int = APP_LOG_KEEP, dup_fds: bool = True):
    """Started from Finder, the app's stdout and stderr go nowhere: send them (and a crash's
    faulthandler dump) to <state>/app.log, appended line by line. The open file, or None."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        trim_log(path, max_bytes, keep)
        out = open(path, "a", buffering=1, encoding="utf-8", errors="replace")
    except OSError:
        return None
    if dup_fds:
        for fd in (1, 2):           # C-level writes (pyobjc, rumps) and child processes too
            try:
                os.dup2(out.fileno(), fd)
            except OSError:
                pass
    sys.stdout = sys.stderr = out
    try:
        faulthandler.enable(file=out)
    except (OSError, ValueError, RuntimeError):
        pass
    out.write(f"\n--- Muse Gadget started {time.strftime('%Y-%m-%d %H:%M:%S')} pid {os.getpid()} ---\n")
    return out


def show_alert(title: str, text: str) -> bool:
    """An NSAlert when AppKit is there; False otherwise."""
    try:
        from AppKit import NSAlert, NSApplication
    except Exception:
        return False
    try:
        NSApplication.sharedApplication()
        alert = NSAlert.alloc().init()
        alert.setMessageText_(title)
        alert.setInformativeText_(text)
        alert.runModal()
        return True
    except Exception:
        return False


def run(argv: list[str], log_path: Path | None = None, alert=show_alert) -> int:
    """main() for the app: a Finder-launched menu bar app logs to <state>/app.log, and a
    crash there is logged with its traceback and shown, instead of the app just vanishing."""
    gui = is_gui(argv)
    log_path = log_path or state_dir() / APP_LOG
    if gui and not _isatty(sys.__stdout__):
        redirect_output(log_path)
    try:
        return main(argv)
    except Exception as exc:
        traceback.print_exc()
        try:
            sys.stderr.flush()
        except Exception:
            pass
        if gui:
            alert("Muse Gadget 出错了", f"{type(exc).__name__}: {exc}\n\n详情见 {log_path}")
        return 1


if __name__ == "__main__":
    # macOS adds -psn_0_xxx when Finder starts an old-style app: not ours.
    sys.exit(run([a for a in sys.argv[1:] if not a.startswith("-psn_")]))
