"""rc5: clipboard on desktops, stuck_calls always shown, plain versions, launch record, deleted notify target."""
import json
import os

import pytest

from musegadget import clipboard, updater, update_helper


def test_clipboard_specs_match_android():
    from musegadget.platforms.android import droidcmds
    for name in ("clipboard.get", "clipboard.set"):
        assert clipboard.SPECS[name]["required"].keys() == droidcmds.SPECS[name]["required"].keys()


def test_clipboard_registered_on_windows_and_linux_desktop():
    from musegadget import executor
    for specs in (executor.WINDOWS_SPECS, executor.LINUX_DESKTOP_SPECS):
        assert "clipboard.get" in specs and "clipboard.set" in specs
    assert "clipboard.get" in executor.handlers(True) and "clipboard.get" in executor.handlers(False, desktop=True)


@pytest.mark.skipif(os.name == "nt", reason="linux path")
def test_linux_clipboard_set_needs_text_and_tool(monkeypatch):
    with pytest.raises(clipboard.ClipboardError, match="text"):
        clipboard.clipboard_set({})
    monkeypatch.setattr(clipboard.shutil, "which", lambda name: None)
    with pytest.raises(clipboard.ClipboardError, match="xclip"):
        clipboard.clipboard_get({})


@pytest.mark.skipif(os.name == "nt", reason="linux path")
def test_linux_clipboard_get_reads_xclip(monkeypatch):
    monkeypatch.setattr(clipboard.shutil, "which", lambda name: "/usr/bin/" + name if name == "xclip" else None)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)

    class R:
        returncode, stdout, stderr = 0, "你好".encode(), b""
    monkeypatch.setattr(clipboard.subprocess, "run", lambda argv, **k: R())
    assert clipboard.clipboard_get({}) == {"text": "你好"}


def test_versions_written_either_way():
    assert updater.tag_name("0.2.9rc4") == "v0.2.9rc4" == updater.tag_name("v0.2.9rc4")
    assert updater.plain_version("v0.2.9rc4") == "0.2.9rc4" == updater.plain_version("0.2.9rc4")


def test_fetch_release_by_plain_version_asks_for_the_v_tag():
    asked = []

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"tag_name": "v0.2.9rc4", "published_at": "", "body": "",
                               "assets": []}).encode()

    def get(url):
        asked.append(url)
        return Resp()
    try:
        updater.fetch_release("0.2.9rc4", get)
    except updater.UpdateError:
        pass                    # no assets in the fake: only the URL matters here
    assert asked and asked[0].endswith("tags/v0.2.9rc4")


def test_health_shows_how_the_update_came_up(tmp_path, monkeypatch):
    state = tmp_path / updater.STATE_FILE
    monkeypatch.setattr(updater, "state_path", lambda: state)
    update_helper.write(state, {"state": "confirmed", "from": "0.2.8", "to": "0.2.9rc5"})
    monkeypatch.setattr(update_helper, "_launch", {"launch_via": "task", "run_tries": 1})
    update_helper.record_launch(state, {"to": "0.2.9rc5"}, {"started_pid": 4242})
    last = updater.health()["last_update"]
    assert last["relaunch"]["launch_via"] == "task" and last["relaunch"]["pid"] == 4242


def test_stuck_calls_always_in_health():
    from musegadget import executor
    src = open(executor.__file__, encoding="utf-8").read()
    assert 'health["stuck_calls"] = deadline.stuck()' in src


def test_notify_target_deleted_ends_the_trigger(monkeypatch):
    from musegadget import kept, triggers
    monkeypatch.setattr(triggers, "_account_deleted", lambda name: True)
    forgotten = []
    monkeypatch.setattr(kept, "forget", lambda i: forgotten.append(i))
    ended = []

    class T:
        id, kept = "k9", True

        def _end(self, state, reason, error=None):
            ended.append((state, reason))
    assert triggers.Trigger._target_gone(T(), "dev1") is False
    assert ended == [("failed", "account_gone")] and forgotten == ["k9"]
    assert "account_gone" in kept.ENDS
