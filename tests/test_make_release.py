import importlib.util
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if not (ROOT / "tools" / "make_release.py").is_file() or not (ROOT / ".git").exists():
    pytest.skip("release tooling only exists in a git checkout", allow_module_level=True)
spec = importlib.util.spec_from_file_location("make_release", ROOT / "tools" / "make_release.py")
make_release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(make_release)


def test_zips_split_by_platform(tmp_path):
    gui = tmp_path / "gui.exe"; gui.write_bytes(b"MZ")
    make_release.build(tmp_path / "dist", gui, None, require_extras=False)
    win = zipfile.ZipFile(tmp_path / "dist" / "muse-gadget-windows.zip").namelist()
    lin = zipfile.ZipFile(tmp_path / "dist" / "muse-gadget-linux.zip").namelist()
    for names in (win, lin):
        for needed in make_release.REQUIRED:
            assert needed in names
        assert not any(n.startswith(("android/", "windows/", ".github/", "tools/")) for n in names)
    assert "Muse-Gadget-Gui.exe" in win and "Muse-Gadget.ps1" in win and "muse-gadget.sh" not in win
    assert "muse-gadget.sh" in lin
    assert not any(n.lower().endswith((".ps1", ".bat", ".exe")) for n in lin)
    import json
    stamp = json.loads(zipfile.ZipFile(tmp_path / "dist" / "muse-gadget-windows.zip")
                       .read("musegadget/build.json"))
    assert len(stamp["commit"]) == 12 and stamp["date"]      # rebuilds of one version differ here


def test_version_matches_package():
    from musegadget import __version__
    assert make_release.version() == __version__
