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


def _menu_items(text: str, start: str, end: str) -> dict:
    """Number -> title (before any （…） note) of a number menu's printed lines."""
    block = text[text.index(start):text.index(end)]
    items = {}
    for number, title in re.findall(r'"\s*(\d+)\s+([^"（]+)', block):
        items.setdefault(int(number), title.strip())
    return items


def test_windows_and_linux_menus_share_numbers():
    ps1 = PS1[3:].decode("utf-8")
    sh = (ROOT / "muse-gadget.sh").read_text(encoding="utf-8")
    win = _menu_items(ps1, '"【账号】"', '"  0  退出"')
    lin = _menu_items(sh, '"【账号】"', '"  0  退出"')
    assert sorted(win) == list(range(1, 19))
    assert sorted(lin) == list(range(1, 16)) + [18]     # 16, 17 are Windows only
    for number in list(range(1, 16)) + [18]:
        if number == 9:     # the on/off toggle names its current state at run time
            assert "守护进程" in lin[9]
            continue
        assert win[number] == lin[number], number
    for heading in ("【账号】", "【运行】", "【设置】"):
        assert heading in ps1 and heading in sh
    assert "【Windows 专用】" in ps1 and "【Windows 专用】" not in sh
    # Every number the Windows menu prints has a case; the GUI calls named actions only.
    for number in range(1, 19):
        assert re.search(rf'"{number}"', ps1), number
    gui = (ROOT / "windows" / "Muse-Gadget-Gui.cpp").read_text(encoding="utf-8")
    for action in re.findall(r'RunScript\(\w+, \{([^}]*)\}', gui):
        for arg in re.findall(r'L"([^"]+)"', action):
            assert not arg.isdigit(), arg
            assert f'"{arg}"' in ps1, arg
