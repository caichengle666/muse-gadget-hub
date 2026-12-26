"""Linux: the command set with and without a desktop, bash, health, guide, state dir, HCI user channel."""
import os
import socket
import subprocess
from pathlib import Path

import pytest

from musegadget import browser as browser_mod
from musegadget import config, device_guide, executor, host
from musegadget.executor import Executor

pytestmark = pytest.mark.skipif(os.name == "nt", reason="Linux only")


def test_linux_registers_no_desktop_commands():
    specs = Executor(windows=False, desktop=False).specs(node_id="gadget-abcdef", display_name="box")
    assert {"system.run", "file.read", "file.write", "file.list", "device.health",
            "device.update", "code.run"} <= set(specs)
    assert not [n for n in specs if n.split(".")[0] in ("ui", "screen", "input",
                                                        "routine", "browser")]
    # process/file triggers need no desktop; no Windows-only parameter is offered.
    assert {"trigger.start", "trigger.list", "trigger.stop"} <= set(specs)
    start = specs["trigger.start"]
    assert "automation_id" in start["optional"] and "inside_class" in start["optional"]
    assert "bash" in specs["system.run"]["description"]
    assert "Windows" not in specs["file.read"]["required"]["path"]["description"]


def test_linux_has_no_desktop_handlers():
    result = Executor(windows=False, desktop=False).run("input.mouse", {"action": "move", "x": 1, "y": 1})
    assert result["ok"] is False
    assert result["error"].startswith("unsupported command: input.mouse")
    assert (result["outcome"], result["outcome_reason"]) == ("not_sent", "unsupported")


def test_system_run_uses_bash(tmp_path):
    payload = Executor(home=str(tmp_path), windows=False).run(
        "system.run", {"command": "echo $((2+3)); pwd"})["payload"]
    assert payload["exit_code"] == 0
    assert payload["stdout"].split() == ["5", str(tmp_path)]


def test_bash_argv_falls_back_to_sh(monkeypatch):
    monkeypatch.setattr(executor.shutil, "which", lambda name: None)
    assert executor.bash_argv("ls") == ["/bin/sh", "-c", "ls"]


def test_linux_health(tmp_path):
    (tmp_path / "uptime").write_text("1234.56 99.0\n")
    (tmp_path / "meminfo").write_text("MemTotal:  8192000 kB\nMemFree: 1 kB\nMemAvailable: 4096000 kB\n")
    facts = executor._linux_facts(str(tmp_path))
    assert facts["uptime_s"] == 1234
    assert facts["memory_mb"] == {"total": 8000, "available": 4000}
    assert isinstance(facts["root"], bool)
    health = executor.device_health(windows=False)
    assert "session" not in health and "keep_awake" not in health
    assert health["user"]


def test_linux_desktop_registers_x_commands():
    specs = Executor(windows=False, desktop=True).specs(node_id="gadget-abcdef", display_name="box")
    assert {"ui.windows", "ui.window", "screen.capture", "input.mouse", "input.keyboard",
            "input.sequence", "ui.tree", "ui.find", "ui.act", "ui.wait", "ui.element_at",
            "trigger.start", "system.run", "code.run"} <= set(specs)
    assert {"routine.save", "routine.list", "routine.run", "routine.delete", "app.start"} <= set(specs)
    assert {n for n in specs if n.startswith("browser.")} == set(browser_mod.SPECS)
    assert "observe" in specs["input.sequence"]["optional"]
    assert "SendInput" not in specs["input.mouse"]["description"]


def test_guide_follows_platform(monkeypatch):
    from musegadget.platforms.linux import xsession
    monkeypatch.setattr(host, "WINDOWS", False)
    monkeypatch.setattr(xsession, "_desktop", [False])
    guide = device_guide.default_guide()
    assert guide.startswith("# Linux") and "bash" in guide and "screen.capture" not in guide
    monkeypatch.setattr(xsession, "_desktop", [True])
    guide = device_guide.default_guide()
    assert guide.startswith("# Linux") and "screen.capture" in guide
    monkeypatch.setattr(host, "WINDOWS", True)
    assert device_guide.default_guide().startswith("# Windows")


def test_default_executor_follows_host(monkeypatch):
    from musegadget.platforms.linux import xsession
    monkeypatch.setattr(host, "WINDOWS", False)
    monkeypatch.setattr(xsession, "_desktop", [True])
    specs = Executor().specs()
    assert "ui.tree" in specs and "screen.capture" in specs


def test_state_dir_is_var_lib(monkeypatch):
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    assert config.default_state_dir() == Path("/var/lib/muse-gadget")


def test_hci_user_channel_device_demuxes():
    import hci_linux
    from hci_transport import EP_ACL_IN, EP_EVENT_IN
    ours, kernel = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    dev = hci_linux.LinuxHciDevice(0, lambda m: None, sock=ours)
    try:
        dev.ctrl_transfer(0x20, 0, 0, 0, b"\x03\x0c\x00")
        dev.write(0x02, b"\x40\x00\x01\x00\xaa")
        assert kernel.recv(64) == b"\x01\x03\x0c\x00"
        assert kernel.recv(64) == b"\x02\x40\x00\x01\x00\xaa"
        kernel.send(b"\x04\x0e\x04\x01\x03\x0c\x00")
        kernel.send(b"\x02\x40\x00\x01\x00\xbb")
        assert dev.read(EP_EVENT_IN, 256) == b"\x0e\x04\x01\x03\x0c\x00"
        assert dev.read(EP_ACL_IN, 1024) == b"\x40\x00\x01\x00\xbb"
        with pytest.raises(TimeoutError):
            dev.read(EP_EVENT_IN, 256, timeout=10)
    finally:
        dev.close()
        kernel.close()


def test_hci_adapters(tmp_path):
    import hci_linux
    for name in ("hci1", "hci0", "other"):
        (tmp_path / name).mkdir()
    assert hci_linux.adapters(str(tmp_path)) == [0, 1]


def test_pairing_needs_root(monkeypatch):
    import hci_linux
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    with pytest.raises(SystemExit, match="sudo"):
        hci_linux.open_user_channel(0, lambda m: None)


ROOT = Path(__file__).resolve().parent.parent


def test_menu_script_is_lf_and_valid():
    data = (ROOT / "muse-gadget.sh").read_bytes()
    assert b"\r\n" not in data and data.startswith(b"#!/usr/bin/env bash")
    assert subprocess.run(["bash", "-n", str(ROOT / "muse-gadget.sh")]).returncode == 0
    for name in ("winpair.py", "windaemon.py", "requirements.txt"):
        assert (ROOT / name).exists()


def test_menu_sets_primary(tmp_path):
    for directory in (tmp_path, tmp_path / "accounts" / "work"):
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "pairing.json").write_text("{}")
    env = {**os.environ, "MUSEGADGET_STATE_DIR": str(tmp_path)}
    done = subprocess.run(["bash", str(ROOT / "muse-gadget.sh"), "5"], input="2\n",
                          capture_output=True, text=True, env=env, timeout=30)
    assert "work" in done.stdout
    assert (tmp_path / "primary.txt").read_text().strip() == "work"


def test_menu_sets_proxy(tmp_path):
    import shutil
    shutil.copy(ROOT / "muse-gadget.sh", tmp_path / "muse-gadget.sh")
    env = {**os.environ, "MUSEGADGET_STATE_DIR": str(tmp_path / "state")}
    (tmp_path / "state").mkdir()
    run = lambda text: subprocess.run(["bash", str(tmp_path / "muse-gadget.sh"), "14"], input=text,
                                      capture_output=True, text=True, env=env, timeout=30)
    assert "没保存" in run("2\nftp://x\n").stdout
    assert not (tmp_path / "proxy.txt").exists()
    run("2\nsocks5://u:p@1.2.3.4:1080\n")
    assert (tmp_path / "proxy.txt").read_text() == "socks5://u:p@1.2.3.4:1080\n"
    (tmp_path / "proxy.txt").write_text("http://a:1\n# off\nhttp://b:2\n")
    assert "代理：http://a:1，http://b:2" in run("\n").stdout
    run("2\n-\n")
    assert not (tmp_path / "proxy.txt").exists()


def test_update_keeps_scripts_runnable(tmp_path):
    import io
    import zipfile
    from musegadget import updater
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name in ("windaemon.py", "musegadget/__init__.py", "musegadget/update_helper.py"):
            archive.writestr(name, "")
        script = zipfile.ZipInfo("muse-gadget.sh")
        script.external_attr = 0o755 << 16
        archive.writestr(script, "#!/usr/bin/env bash\n")
    (tmp_path / "r.zip").write_bytes(buf.getvalue())
    updater.unpack(tmp_path / "r.zip", tmp_path / "s")
    assert os.access(tmp_path / "s" / "muse-gadget.sh", os.X_OK)
    assert not os.access(tmp_path / "s" / "windaemon.py", os.X_OK)


def test_adapter_selection_skips_a_busy_one(monkeypatch):
    import errno
    import hci_linux
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    tried = []

    def take(index, log):
        tried.append(index)
        if index == 0:
            raise OSError(errno.EBUSY, "busy")
        return "socket"
    assert hci_linux.open_free_adapter([0, 1], lambda m: None, take=take) == (1, "socket")
    assert tried == [0, 1]


def test_every_adapter_busy_says_to_stop_bluetoothd(monkeypatch):
    import errno
    import hci_linux
    monkeypatch.setattr(os, "geteuid", lambda: 0)

    def take(index, log):
        raise OSError(errno.EBUSY, "busy")
    with pytest.raises(SystemExit, match="systemctl stop bluetooth"):
        hci_linux.open_free_adapter([0, 1], lambda m: None, take=take)
    assert "systemctl stop bluetooth" in hci_linux._explain(0, OSError(errno.EBUSY, "busy"))


def test_linux_pairing_resets_the_controller_by_default():
    source = (ROOT / "winpair.py").read_text(encoding="utf-8")
    linux_branch = source[source.index("import hci_linux"):source.index("    else:\n        if usb_id")]
    assert "no_reset = True" not in linux_branch


def test_registration_reports_the_real_platform(monkeypatch):
    from musegadget import host, link_client
    desc = link_client.DeviceDescription(node_id="gadget-abc123", display_name="pc",
                                         version="0.2.4", commands={})
    monkeypatch.setattr(host, "WINDOWS", False)
    monkeypatch.setattr(host, "ANDROID", False)
    assert desc.register_params()["platform"] == "linux"
    monkeypatch.setattr(host, "WINDOWS", True)
    assert desc.register_params()["platform"] == "windows"
    monkeypatch.setattr(host, "WINDOWS", False)
    monkeypatch.setattr(host, "ANDROID", True)
    assert desc.register_params()["platform"] == "android"


def test_linux_desktop_has_screen_ocr_without_background():
    from musegadget import executor
    spec = executor.command_specs(False, desktop=True)["screen.ocr"]
    assert "background" not in spec["optional"] and "min_score" in spec["optional"]
    assert "screen.ocr" in executor.handlers(False, desktop=True)
    assert "screen.ocr" not in executor.handlers(False)
    # The phone has its own screen.ocr (ML Kit, droidvision), not the desktop's.
    assert "min_score" in executor.command_specs(False, android=True)["screen.ocr"]["optional"]
    assert "background" not in executor.command_specs(False, android=True)["screen.ocr"]["optional"]
