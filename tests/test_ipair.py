"""给 iPad/iPhone 配对 (musegadget/ipair.py) against a stand-in helper (tests/fake_ipair.py)."""

import base64
import plistlib
import sys
from pathlib import Path

import pytest

from musegadget import ipair as ip

FAKE = Path(__file__).resolve().parent / "fake_ipair.py"
sys.path.insert(0, str(FAKE.parent))
import fake_ipair  # noqa: E402

UDID = "00008103-000641111AD0801E"


@pytest.fixture
def session(tmp_path, monkeypatch):
    monkeypatch.setenv("MUSEGADGET_IPAIR", str(FAKE))
    monkeypatch.delenv("FAKE_IPAIR_MODE", raising=False)
    return ip.PairSession(tmp_path / "state", platform="darwin")


def test_find_helper_order(tmp_path):
    exe = tmp_path / "app" / "Contents" / "MacOS" / "Muse Gadget"
    frameworks = tmp_path / "app" / "Contents" / "Frameworks" / "mg-ipair"
    for f in (exe, frameworks):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("x")
    root = tmp_path / "repo"
    # inside a Mac app: next to the frozen runtime's Frameworks
    assert ip.find_helper(env={"PATH": ""}, platform="darwin", executable=str(exe), meipass="", root=root) == frameworks
    # PyInstaller's _MEIPASS first
    meipass = tmp_path / "mei"
    (meipass).mkdir()
    (meipass / "mg-ipair").write_text("x")
    assert ip.find_helper(env={"PATH": ""}, platform="darwin", executable=str(exe), meipass=str(meipass),
                          root=root) == meipass / "mg-ipair"
    # an explicit path wins, and a missing explicit path is "no helper"
    assert ip.find_helper(env={"MUSEGADGET_IPAIR": str(FAKE)}, platform="linux") == FAKE
    assert ip.find_helper(env={"MUSEGADGET_IPAIR": str(tmp_path / "nope")}, platform="linux") is None
    # Windows looks for mg-ipair.exe; a repo build in bin/
    (root / "bin").mkdir(parents=True)
    (root / "bin" / "mg-ipair.exe").write_text("x")
    assert ip.find_helper(env={"PATH": ""}, platform="win32", executable=str(tmp_path / "py" / "python.exe"),
                          meipass="", root=root) == root / "bin" / "mg-ipair.exe"
    assert ip.find_helper(env={"PATH": ""}, platform="linux", executable=str(tmp_path / "py" / "python"),
                          meipass="", root=tmp_path / "empty") is None


def test_missing_helper_is_a_clear_error():
    r = ip.run_helper(None, ["list"])
    assert r == {"ok": False, "error_code": "helper_missing"}
    assert "mg-ipair" in ip.error_text(r)


def test_list_keeps_usb_devices(session):
    session.refresh()
    snap = session.snapshot()
    assert snap["listed"] and snap["list_error"] == ""
    assert [d["udid"] for d in snap["devices"]] == [UDID]          # the Wi-Fi one is not offered
    d = snap["devices"][0]
    assert ip.describe(d) == "蔡总的 iPad · iPad13,4 · iPadOS 26.7.3（23H31）"
    assert ip.trust_text(d) == ("已信任这台电脑", "good")
    text, tone = ip.developer_mode_text(d)
    assert tone == "warn" and "设置 › 隐私与安全性 › 开发者模式" in text and "iPad" in text
    assert ip.needs_file(d) is True and ip.version_note(d) == ""


@pytest.mark.parametrize("platform,needle", [("darwin", "usbmuxd"), ("win32", "Apple Devices"),
                                             ("linux", "apt install usbmuxd")])
def test_no_usbmuxd_per_platform(tmp_path, monkeypatch, platform, needle):
    monkeypatch.setenv("MUSEGADGET_IPAIR", str(FAKE))
    monkeypatch.setenv("FAKE_IPAIR_MODE", "no_usbmuxd")
    s = ip.PairSession(tmp_path, platform=platform)
    s.refresh()
    snap = s.snapshot()
    assert snap["devices"] == [] and needle in snap["list_error"]
    if platform == "win32":
        assert "Apple Mobile Device Service" in snap["list_error"]


def test_pair_rp_success_never_shows_the_key(session):
    session.refresh()
    logged = []
    r = session.pair(UDID, "rp", log=logged.append)
    assert r["ok"] and r["kind"] == "rp"
    path = Path(r["path"])
    assert path.parent == session.state / ip.FOLDER and path.name == "蔡总的-iPad-1AD0801E-remote-pairing.plist"
    assert path.exists() and (path.stat().st_mode & 0o777) == 0o600
    assert ((session.state / ip.FOLDER).stat().st_mode & 0o777) == 0o700
    assert r["message"].startswith("已生成 Remote pairing（推荐） 配对文件")
    assert r["device"]["developer_mode"] is False and r["device"]["trusted"] is True
    snap = session.snapshot()
    assert snap["busy"] == "" and snap["result"]["ok"]
    assert any("点「信任」" in line and "iPad" in line for line in snap["progress"])
    assert any("Remote pairing" in line for line in snap["progress"])
    # the file's contents never reach a log line, the progress, the result or the digest
    for text in [*logged, *snap["progress"], session.digest(), repr(r)]:
        assert fake_ipair.SECRET not in text
    # what 「从剪贴板粘贴」 takes: the XML plist text itself
    clip = ip.clipboard_text(path)
    assert clip.startswith("<?xml") and fake_ipair.SECRET in clip


def test_pair_lockdown_and_next_steps(session):
    session.refresh()
    r = session.pair(UDID, "lockdown")
    assert r["ok"] and Path(r["path"]).name.endswith("-lockdown.plist")
    steps = ip.next_steps("lockdown", r["device"])
    assert steps[0].startswith("在 iPad 上打开 Muse Gadget → 第 1 步「导入配对文件」→ 点「导入」")
    assert "「连接」" in steps[2] and "「挂载」" in steps[3]
    assert any("ConnectionReset" in s for s in steps)
    copied = ip.next_steps("rp", r["device"], copied=True)
    assert "已把配对拷到剪贴板" in copied[1] and not any("ConnectionReset" in s for s in copied)
    assert "「选择文件」" in ip.next_steps("rp", r["device"])[1]


def test_pair_denied_locked_crash_timeout(session, monkeypatch):
    session.refresh()
    monkeypatch.setenv("FAKE_IPAIR_MODE", "denied")
    r = session.pair(UDID, "rp")
    assert not r["ok"] and "不信任" in r["message"] and session.snapshot()["busy"] == ""
    assert not list((session.state / ip.FOLDER).glob("*.plist"))
    monkeypatch.setenv("FAKE_IPAIR_MODE", "locked_then_ok")
    r = session.pair(UDID, "rp")
    assert r["ok"] and any("先解锁" in line for line in session.snapshot()["progress"])
    monkeypatch.setenv("FAKE_IPAIR_MODE", "crash")
    r = session.pair(UDID, "rp")
    assert r["error_code"] == "helper_crashed" and "panicked" in r["message"]
    monkeypatch.setenv("FAKE_IPAIR_MODE", "hang")
    r = ip.run_helper(FAKE, ["list"], timeout=1.5)
    assert r == {"ok": False, "error_code": "timeout"}


def test_busy_guard(session):
    session.busy = UDID
    r = session.pair(UDID, "rp")
    assert not r["ok"] and r["error_code"] == "busy"


def test_clipboard_text_binary_plist_is_base64(tmp_path):
    f = tmp_path / "b.plist"
    data = plistlib.dumps({"identifier": "x", "public_key": b"1" * 32}, fmt=plistlib.FMT_BINARY)
    f.write_bytes(data)
    assert base64.b64decode(ip.clipboard_text(f)) == data


def test_versions_and_texts():
    assert ip.needs_file({"version": "27.2.1"}) is False
    assert "可以直接在 iPhone 上配对" in ip.version_note({"version": "27.2.1", "model": "iPhone14,2"})
    assert "太旧" in ip.version_note({"version": "16.7", "model": "iPhone10,1"})
    assert ip.needs_file({}) is None
    assert ip.trust_text({"pair_record": True, "trusted": False})[1] == "warn"
    assert ip.trust_text({"trusted": False, "session_error": "locked"})[0].startswith("设备已锁定")
    assert ip.developer_mode_text({"trusted": False})[1] == "unknown"
    assert ip.file_name({"name": "a/b\\c", "udid": ""}, "lockdown") == "a-b-c-unknown-lockdown.plist"
    assert ip.progress_text("nope", "raw text " + "A" * 60) == "raw text …"
    # error detail is shortened and long base64 runs are cut
    text = ip.error_text({"error_code": "rp_failed", "error": "x " + "Q" * 80})
    assert "QQQQ" not in text and text.startswith("Remote pairing 没有成功")
