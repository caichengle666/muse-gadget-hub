"""The input guard shared by Windows, Linux desktops and Android."""

import pytest

from musegadget import focusguard
from musegadget.platforms.android import droid, droidcmds
from musegadget.platforms.linux import xwindows
from musegadget.platforms.android.droid import DroidError
from musegadget.platforms.linux.xsession import XError

HARK = {"id": 1, "title": "Hark", "exe": "chrome", "owner": 1,
        "rect": {"left": 0, "top": 0, "width": 1200, "height": 900}}
PIP = {"id": 2, "title": "画中画", "exe": "chrome", "owner": 2,
       "rect": {"left": 700, "top": 500, "width": 300, "height": 200}}
DIALOG = {"id": 3, "title": "Save", "exe": "chrome", "owner": 1,
          "rect": {"left": 100, "top": 100, "width": 300, "height": 200}}
EDITOR = {"id": 4, "title": "notes - gedit", "exe": "gedit", "owner": 4,
          "rect": {"left": 0, "top": 0, "width": 600, "height": 400}}


def test_rules():
    stack = [PIP, DIALOG, HARK]
    assert focusguard.window_at(stack, 800, 600) is PIP
    assert focusguard.window_at(stack, 150, 150) is DIALOG
    assert not focusguard.click_refusal(150, 150, DIALOG, HARK)        # its own dialog
    why = focusguard.click_refusal(800, 600, PIP, HARK, EDITOR)
    assert "画中画" in why and "not 'Hark'" in why and "gedit" in why
    assert not focusguard.click_refusal(800, 600, PIP, {})              # no target yet
    assert focusguard.typing_refusal(EDITOR, HARK) and not focusguard.typing_refusal(DIALOG, HARK)
    assert focusguard.switches_windows("alt+tab") and focusguard.switches_windows("super")
    assert not focusguard.switches_windows("home") and focusguard.switches_windows("home", phone=True)


def test_linux_click_and_typing(monkeypatch):
    state = {"front": EDITOR, "target": HARK, "under": PIP}
    monkeypatch.setattr(xwindows, "guard_state", lambda x=None, y=None, window=None: dict(state))
    with pytest.raises(XError, match="not 'Hark'"):
        xwindows.check_click(800, 600)
    with pytest.raises(XError, match="in front is 'notes - gedit'"):
        xwindows.check_typing()
    state.update(under=DIALOG, front=HARK)
    assert xwindows.check_click(150, 150) is DIALOG
    assert xwindows.check_typing() is HARK
    state.update(under=PIP, wanted=PIP)
    assert xwindows.check_click(800, 600, window="画中画") is PIP


@pytest.fixture
def phone():
    answers = {"windows": {"windows": [
        {"id": 7, "type": "app", "layer": 1, "active": False, "package": "org.telegram",
         "title": "Telegram", "bounds": [0, 0, 1080, 2400]},
        {"id": 9, "type": "app", "layer": 2, "active": True, "package": "com.android.permissioncontroller",
         "title": "Allow?", "bounds": [100, 900, 980, 1500]},
        {"id": 5, "type": "keyboard", "layer": 3, "active": False, "package": "com.ime",
         "bounds": [0, 1600, 1080, 2400]}]}}
    calls = []

    def bridge(op, args):
        calls.append(op)
        answer = answers.get(op, {"done": True})
        return answer(args) if callable(answer) else answer
    droid.use(bridge)
    droidcmds.TARGET.clear()
    yield calls
    droid.use(None)
    droidcmds.TARGET.clear()


def test_android_touch_and_typing(phone):
    droidcmds.TARGET.remember({"id": 7, "title": "Telegram", "exe": "org.telegram", "owner": "org.telegram"})
    with pytest.raises(DroidError, match="nothing touched: .*Allow.*not 'Telegram'"):
        droidcmds.touch({"x": 500, "y": 1000})
    assert "gesture" not in phone
    droidcmds.touch({"x": 500, "y": 300})                         # on Telegram itself
    droidcmds.touch({"x": 500, "y": 2000})                        # the on-screen keyboard
    droidcmds.touch({"x": 500, "y": 1000, "window": "permissioncontroller"})
    assert phone.count("gesture") == 3
    with pytest.raises(DroidError, match="nothing typed"):
        droidcmds.TARGET.remember({"id": 7, "title": "Telegram", "exe": "org.telegram", "owner": "org.telegram"})
        droidcmds.keyboard({"text": "hi"})
    droidcmds.keyboard({"keys": "home"})                          # switches on purpose
    droidcmds.keyboard({"text": "hi"})                            # no target after home


def test_android_app_start_makes_the_app_the_target(phone, monkeypatch):
    monkeypatch.setattr(droidcmds, "START_POLL_S", 0)
    out = droidcmds.app_start({"package": "com.android.permissioncontroller"})
    assert out["target"]["exe"] == "com.android.permissioncontroller"
    with pytest.raises(DroidError, match="nothing touched"):
        droidcmds.touch({"x": 50, "y": 300})        # Telegram's part of the screen


def test_android_target_hidden_by_the_shade_is_still_the_target(phone):
    """Shade pulled down over 红果: its window leaves the list, a tap on the shade is refused."""
    from musegadget.platforms.android import droid as d
    shade = {"windows": [{"id": 11, "type": "system", "layer": 9, "active": True,
                          "package": "com.android.systemui", "title": "通知栏", "bounds": [0, 0, 1080, 2400]}]}
    droidcmds.TARGET.remember({"id": 7, "title": "红果", "exe": "com.hongguo", "owner": "com.hongguo"})
    d.use(lambda op, args: shade if op == "windows" else {"done": True})
    with pytest.raises(DroidError, match="systemui.*not '红果'"):
        droidcmds.touch({"x": 540, "y": 960})
    droidcmds.touch({"x": 540, "y": 960, "check_foreground": False})
    assert droidcmds.TARGET.get()["exe"] == "com.hongguo"     # system windows never become the target
