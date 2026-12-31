"""摄像头 / 麦克风 live in each GUI's 权限 card (OS permission + 请求 / 打开设置 + 「允许 Muse 使用」),
not in a card of their own. Source checks for the GUIs the sandbox cannot run (Windows, Android, iOS)."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DROID = ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "musegadget" / "hub"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_windows_permissions_card():
    src = _read(ROOT / "windows" / "Muse-Gadget-Gui.cpp")
    assert 'L"摄像头与麦克风"' not in src
    assert 'L"权限", Rc(' in src and 'L"允许 Muse 使用"' in src
    assert "ms-settings:privacy-webcam" in src and "ms-settings:privacy-microphone" in src
    assert "CapabilityAccessManager\\\\ConsentStore\\\\" in src and 'L"\\\\NonPackaged"' in src
    assert 'L"camera.enabled", L"webcam"' in src and 'L"microphone.enabled", L"microphone"' in src


def test_android_permissions_card():
    main, rules = _read(DROID / "MainActivity.kt"), _read(DROID / "RulesActivity.kt")
    assert 'mediaRow(perm, "camera", "摄像头", "拍照、录像")' in main
    assert 'mediaRow(perm, "microphone", "麦克风", "录音、录像的声音")' in main
    assert 'Py.call("media_set", kind' in main and 'Py.call("media_options")' in main
    assert "允许 Muse 使用" in main and "ACTION_APPLICATION_DETAILS_SETTINGS" in main
    assert "media_set" not in rules and "摄像头与麦克风\"" not in rules and "CAMERA_REQUEST" not in rules
    assert "拦截规则、摄像头" not in main + _read(DROID / "Media.kt")


def test_ios_permissions_section():
    src = _read(ROOT / "ios" / "App" / "Sources" / "Media.swift")
    assert 'Text("权限")' in src and 'Text("摄像头与麦克风")' not in src
    assert 'Toggle("允许 Muse 使用", isOn: $on)' in src
    assert "UIApplication.openSettingsURLString" in src and "requestAccess(for: type)" in src
    app = _read(ROOT / "ios" / "App" / "Sources" / "MuseGadgetApp.swift")
    assert app.count("MediaToggles()") == 1
