"""GUI self-restart after an in-app update (v0.2.14rc4).

The updater renames the locked Muse-Gadget-Gui.exe to .old and writes a new one; the running GUI
must notice and relaunch the new exe itself. These are source checks of windows/Muse-Gadget-Gui.cpp.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUI = (ROOT / "windows/Muse-Gadget-Gui.cpp").read_text(encoding="utf-8")


def _body(name: str) -> str:
    start = GUI.index(name)
    return GUI[start:GUI.index("\n}\n", start)]


def test_detects_old_suffix_case_insensitively_and_never_relaunches_old():
    assert '_wcsicmp(path.c_str() + path.size() - 4, L".old")' in GUI
    body = _body("std::wstring UpdatedExePath(")
    assert "EndsWithOld(target)" in body and "SameFile(self, target)" in body
    assert "GetFileAttributesW(target.c_str())" in body


def test_state_thread_checks_each_poll_and_posts_to_ui_thread():
    assert "CheckForUpdatedExe();" in _body("DWORD WINAPI StateWorker(")
    assert "PostMessageW(g_hwnd, kUpdatedMessage" in GUI
    assert "case kUpdatedMessage: OnUpdatedExe(); return 0;" in GUI


def test_relaunch_defers_for_forms_and_releases_tray_and_mutex_first():
    assert "g_dialog != nullptr" in _body("bool RelaunchBlocked(")
    assert "界面已更新，关闭表单后自动重启界面" in GUI
    body = _body("void RelaunchAfterUpdate(")
    assert body.index("NIM_DELETE") < body.index("LaunchExe(") and body.index("ReleaseMutex") < body.index("LaunchExe(")
    assert "--after-update" in body and "DestroyWindow(g_hwnd)" in body
    # Only the outermost message loop relaunches.
    assert "MaybeRelaunchAfterUpdate();" in _body("int WINAPI wWinMain(")


def test_after_update_instance_waits_for_mutex_and_startup_handover():
    main = _body("int WINAPI wWinMain(")
    assert 'a == L"--after-update"' in main
    assert "g_afterUpdate && mutex && GetLastError() == ERROR_ALREADY_EXISTS && tries < 50" in main
    assert main.index("UpdatedExePath(g_selfPath)") < main.index("CreateMutexW(")
    assert "if (g_afterUpdate) g_closeHintShown = true;" in main


def test_version_bumped():
    # At least the version that shipped this feature; both files agree (later bumps keep passing).
    import re
    pkg = re.search(r'__version__ = "([^"]+)"', (ROOT / "musegadget/__init__.py").read_text(encoding="utf-8")).group(1)
    # pyproject reads it from the package (dynamic), so the two cannot drift.
    assert 'version = { attr = "musegadget.__version__" }' in (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert pkg != "0.2.14rc3" and pkg not in ("0.2.14rc1", "0.2.14rc2") and not pkg.startswith("0.2.13")
