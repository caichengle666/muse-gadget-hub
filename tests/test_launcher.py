"""Muse-Gadget.bat (ASCII stub) + Muse-Gadget.ps1 (the Chinese menu)."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BAT = (ROOT / "Muse-Gadget.bat").read_bytes()
PS1 = (ROOT / "Muse-Gadget.ps1").read_bytes()


def test_bat_is_ascii_crlf():
    # cmd reads a UTF-8 batch file by byte offsets and runs the middle of
    # Chinese lines as commands, so the .bat must stay plain ASCII.
    BAT.decode("ascii")
    assert b"\n" not in BAT.replace(b"\r\n", b"")
    assert b"Muse-Gadget.ps1" in BAT


def test_ps1_has_bom_for_windows_powershell():
    assert PS1.startswith(b"\xef\xbb\xbf")       # PowerShell 5.1 reads BOM-less files as ANSI
    text = PS1[3:].decode("utf-8")
    for item in "12345678":
        assert re.search(rf'"{item}"', text), item
    for name in re.findall(r'Join-Path \$Here "([\w.-]+)"', text):
        assert (ROOT / name).exists(), name
    for script in ("winpair.py", "windaemon.py"):
        assert (ROOT / script).exists()


def test_bundled_powershell_scripts_ascii_or_bom():
    for path in ROOT.glob("*.ps1"):
        if path.name == "install.ps1":
            continue
        data = path.read_bytes()
        try:
            data.decode("ascii")
        except UnicodeDecodeError:
            assert data.startswith(b"\xef\xbb\xbf"), path.name


def test_installer_is_utf8_without_bom():
    # "irm .../install.ps1 | iex" runs the text itself: a BOM would become part of the
    # first command. raw.githubusercontent.com serves it as UTF-8, so no BOM is needed.
    data = (ROOT / "install.ps1").read_bytes()
    assert not data.startswith(b"\xef\xbb\xbf")
    data.decode("utf-8")
    assert b"\r" not in (ROOT / "install.sh").read_bytes()
