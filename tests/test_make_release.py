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


def test_build_info_read_through_the_loader(tmp_path, monkeypatch):
    """On Android the package sits in a zip: build.json must be read via its loader."""
    import json, sys, zipfile as zf
    pkg = tmp_path / "pkg.zip"
    with zf.ZipFile(pkg, "w") as z:
        z.writestr("musegadget/__init__.py", (ROOT / "musegadget" / "__init__.py").read_text(encoding="utf-8"))
        z.writestr("musegadget/build.json", json.dumps({"commit": "abc123def456"}))
    saved = {k: v for k, v in sys.modules.items() if k == "musegadget" or k.startswith("musegadget.")}
    for k in saved:
        del sys.modules[k]
    monkeypatch.syspath_prepend(str(pkg))
    try:
        import musegadget
        assert musegadget.__file__.startswith(str(pkg))
        assert musegadget.build_info() == {"commit": "abc123def456"}
    finally:
        for k in [k for k in sys.modules if k == "musegadget" or k.startswith("musegadget.")]:
            del sys.modules[k]
        sys.modules.update(saved)


@pytest.mark.parametrize("good", ["0.2.9", "0.2.9rc1", "0.3.0a2", "1.0.0b1", "0.2.9.post1", "0.2.9.dev3"])
def test_normalized_versions_accepted(good):
    assert make_release.check_version(good, f"v{good}") == good


@pytest.mark.parametrize("bad", ["0.2.9RC1", "0.2.9-rc1", "0.2.9rc", "0.2.9.rc1", "v0.2.9", "0.2.9 ", "0.2.9Beta1"])
def test_non_normalized_versions_refused(bad):
    with pytest.raises(SystemExit):
        make_release.check_version(bad)


def test_tag_must_equal_v_version():
    with pytest.raises(SystemExit):
        make_release.check_version("0.2.9rc1", "v0.2.9RC1")
    with pytest.raises(SystemExit):
        make_release.check_version("0.2.9rc1", "0.2.9rc1")


def test_current_version_is_releasable():
    from musegadget import __version__
    assert make_release.check_version(__version__) == __version__


def test_font_goes_into_both_zips_when_its_sha256_matches(tmp_path, monkeypatch):
    font = tmp_path / "NotoSansSC-Bold.otf"; font.write_bytes(b"OTTO fake")
    lic = tmp_path / "OFL.txt"; lic.write_text("SIL Open Font License")
    with pytest.raises(SystemExit):
        make_release.build(tmp_path / "bad", None, None, False, font, lic)
    monkeypatch.setattr(make_release, "FONT_SHA256", make_release.sha256(font))
    make_release.build(tmp_path / "dist", None, None, False, font, lic)
    for asset in ("muse-gadget-windows.zip", "muse-gadget-linux.zip"):
        names = zipfile.ZipFile(tmp_path / "dist" / asset).namelist()
        assert make_release.FONT_NAME in names and make_release.FONT_LICENSE in names


def test_release_requires_the_font(tmp_path):
    gui = tmp_path / "gui.exe"; gui.write_bytes(b"MZ")
    with pytest.raises(SystemExit):
        make_release.build(tmp_path / "dist", gui, None, True)
