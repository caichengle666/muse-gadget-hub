"""The per-platform folders (musegadget/platforms/...) and updating into them.

Up to 0.2.16 every module sat flat in musegadget/. Installed machines update with
their own, older updater: musegadget.updater.apply copies the new files in and
removes every file under musegadget/ the release does not list (backed up first),
then the old helper restarts windaemon.py. apply and update_helper are unchanged
since 0.2.16, so running today's code here is running what those machines run.
"""
from __future__ import annotations

import ast
import importlib
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from musegadget import update_helper, updater

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "musegadget"

MOVED = {
    "windows": ("uia", "uia_actions", "winmgr", "dxgi", "background", "surfaces", "prune", "session"),
    "linux": ("xapps", "xatspi", "xinput", "xobserve", "xscreen", "xsession", "xsteps", "xwatch",
              "xwindows"),
    "android": ("droid", "droidapp", "droidcmds", "droidtrig"),
}
FLAT_0_2_16 = [f"musegadget/{m}.py" for mods in MOVED.values() for m in mods]
STALE_SOURCE = "raise ImportError('a module of the 0.2.16 flat layout was imported')\n"


def _program_files() -> list[str]:
    """What a release puts in place that matters here: the package and the entry points."""
    names = [p.relative_to(ROOT).as_posix() for p in PKG.rglob("*")
             if p.is_file() and "__pycache__" not in p.parts and p.suffix in (".py", ".json")]
    names += [p.name for p in ROOT.glob("*.py")]  # the entry points
    return sorted(names + ["requirements.txt"])


def _copy(names: list[str], target: Path) -> None:
    for rel in names:
        (target / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / rel, target / rel)


def _add_flat_0_2_16(program: Path) -> None:
    """The flat modules of an install, booby-trapped: importing one fails loudly."""
    for rel in FLAT_0_2_16:
        (program / rel).write_text(STALE_SOURCE, encoding="utf-8")
    cache = program / "musegadget" / "__pycache__"
    cache.mkdir(exist_ok=True)
    tag = sys.implementation.cache_tag
    for mods in MOVED.values():
        for m in mods:                         # old bytecode stays: __pycache__ is never removed
            (cache / f"{m}.{tag}.pyc").write_bytes(b"not bytecode")


def _import_everything(program: Path) -> subprocess.CompletedProcess:
    """A fresh Python in ``program`` loads what the 0.2.16 smoke test loads, and every module."""
    modules = sorted({".".join(Path(rel[:-3]).parts) for rel in _program_files()
                      if rel.startswith("musegadget/") and rel.endswith(".py")} - {"musegadget.__init__"})
    code = ("import sys; sys.path.insert(0, '.')\n"
            "import musegadget.executor, musegadget.service, musegadget.updater, windaemon\n"
            f"for name in {[m.replace('.__init__', '') for m in modules]!r}:\n"
            "    __import__(name)\n"
            f"stale = [m for m in sys.modules if m.split('.')[-1] in {sorted(sum(MOVED.values(), ()))!r}\n"
            "         and not m.startswith('musegadget.platforms.')]\n"
            "assert not stale, stale\n")
    return subprocess.run([sys.executable, "-c", code], cwd=program, capture_output=True, text=True,
                          timeout=120)


def test_moved_modules_live_only_in_their_platform_folder():
    for platform, mods in MOVED.items():
        for m in mods:
            assert (PKG / "platforms" / platform / f"{m}.py").is_file()
            assert not (PKG / f"{m}.py").exists()
            importlib.import_module(f"musegadget.platforms.{platform}.{m}")


def test_platform_folders_never_import_each_other():
    for platform in MOVED:
        others = [f"musegadget.platforms.{p}" for p in MOVED if p != platform]
        for path in (PKG / "platforms" / platform).rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                names = ([node.module or ""] if isinstance(node, ast.ImportFrom)
                         else [a.name for a in node.names] if isinstance(node, ast.Import) else [])
                for name in names:
                    assert not name.startswith(tuple(others)), f"{path.name} imports {name}"


def test_nothing_imports_a_flat_name_of_a_moved_module():
    flat = {m for mods in MOVED.values() for m in mods}
    for path in list(PKG.rglob("*.py")) + [ROOT / "windaemon.py", ROOT / "winpair.py"]:
        if "__pycache__" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module == "musegadget":
                bad = [a.name for a in node.names if a.name in flat]
            elif isinstance(node, ast.ImportFrom) and (node.module or "").startswith("musegadget."):
                bad = [node.module] if node.module.split(".")[1] in flat else []
            elif isinstance(node, ast.Import):
                bad = [a.name for a in node.names
                       if a.name.startswith("musegadget.") and a.name.split(".")[1] in flat]
            else:
                bad = []
            assert not bad, f"{path.relative_to(ROOT)} imports {bad}"


@pytest.fixture
def update_dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("MUSEGADGET_STATE_DIR", str(tmp_path / "state"))
    names = _program_files()
    staging, program = tmp_path / "staging", tmp_path / "program"
    _copy(names, staging)
    # A 0.2.16 install: no platforms/ folder, the moved modules flat in musegadget/.
    _copy([n for n in names if not n.startswith("musegadget/platforms/")], program)
    _add_flat_0_2_16(program)
    return staging, program, names, tmp_path / "backup"


def test_update_from_the_0_2_16_flat_layout_installs_and_loads(update_dirs):
    staging, program, names, backup = update_dirs
    created, skipped = updater.apply(staging, names, program, backup)
    assert not skipped
    assert {n for n in names if n.startswith("musegadget/platforms/")} <= set(created)
    for rel in FLAT_0_2_16:
        assert not (program / rel).exists(), rel           # stale: backed up and removed
        assert (backup / rel).read_text(encoding="utf-8") == STALE_SOURCE
    updater.smoke_test(program, missing_ok=True)            # what the new version is checked with
    done = _import_everything(program)
    assert done.returncode == 0, done.stderr[-2000:]


def test_a_failed_update_rolls_back_to_the_flat_layout(update_dirs):
    staging, program, names, backup = update_dirs
    created, _ = updater.apply(staging, names, program, backup)
    record = {"program_dir": str(program), "backup_dir": str(backup), "created": created}
    assert update_helper.restore(record) == []              # the old helper's rollback
    assert not list((program / "musegadget" / "platforms").rglob("*.py"))
    for rel in FLAT_0_2_16:
        assert (program / rel).read_text(encoding="utf-8") == STALE_SOURCE


def test_flat_files_left_by_a_manual_unzip_over_the_folder_are_never_loaded(tmp_path):
    """Unzipping a release over an install removes nothing: the old flat files stay."""
    program = tmp_path / "program"
    _copy(_program_files(), program)
    _add_flat_0_2_16(program)
    done = _import_everything(program)
    assert done.returncode == 0, done.stderr[-2000:]


# Added after 0.2.16: new modules, never flat, shipped in both release zips.
NEW_LINUX = ("xpost", "wayland/__init__", "wayland/session", "wayland/keymap", "wayland/uinput",
             "wayland/seat", "wayland/clip", "wayland/dbus_helper", "wayland/compositor",
             "wayland/capture")


def test_new_linux_modules_live_in_the_linux_folder_and_import_anywhere():
    for rel in NEW_LINUX:
        assert (PKG / "platforms" / "linux" / f"{rel}.py").is_file(), rel
        name = "musegadget.platforms.linux." + rel.replace("/", ".").replace(".__init__", "")
        importlib.import_module(name)        # no Linux-only library at import time
    assert "xpost.py" in {p.name for p in (PKG / "platforms" / "linux").glob("*.py")}


def test_wayland_subfolder_is_a_listed_package_and_in_the_program_files():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert '"musegadget.platforms.linux.wayland"' in text
    names = _program_files()
    for rel in NEW_LINUX:
        assert f"musegadget/platforms/linux/{rel}.py" in names


def test_dbus_helper_imports_without_pygobject_and_does_not_exit():
    """It is run by the system python3, but the updater and the layout checks import it."""
    code = ("import sys; sys.modules['gi'] = None\n"
            "import musegadget.platforms.linux.wayland.dbus_helper as h\n"
            "print('alive', h.Gio is None)\n")
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True,
                          timeout=60)
    assert done.returncode == 0 and "alive True" in done.stdout, done.stderr[-1000:]
