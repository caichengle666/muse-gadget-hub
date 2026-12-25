import pytest

from musegadget import raw_input
from musegadget.platforms.windows import uia
from musegadget.raw_input import InputError, mouse_events, normalize_absolute, to_screen_point
from musegadget.platforms.windows.uia import UiaError


def test_parse_key_combo():
    assert uia.parse_key_combo("ctrl+c") == [0x11, ord("C")]
    assert uia.parse_key_combo("Alt+F4") == [0x12, 0x73]
    assert uia.parse_key_combo("ctrl+plus") == [0x11, 0xBB]
    with pytest.raises(UiaError):
        uia.parse_key_combo("ctrl+nosuchkey")
    with pytest.raises(UiaError):
        uia.parse_key_combo("")


def test_combo_events_flag_extended_keys():
    events = uia.combo_key_events(uia.parse_key_combo("shift+left"))
    flags = [(e[1]["wVk"], e[1]["dwFlags"]) for e in events]
    assert flags == [(0x10, 0), (0x25, uia.KEYEVENTF_EXTENDEDKEY),
                     (0x25, uia.KEYEVENTF_EXTENDEDKEY | uia.KEYEVENTF_KEYUP),
                     (0x10, uia.KEYEVENTF_KEYUP)]
    win = uia.combo_key_events(uia.parse_key_combo("win+r"))
    assert win[0][1]["dwFlags"] & uia.KEYEVENTF_EXTENDEDKEY


def test_text_events_crlf_is_one_enter():
    events = uia.text_key_events("a\r\nb\rc\n")
    enters = [e for e in events if e[1].get("wVk") == 0x0D]
    assert len(enters) == 6                   # three Enters, down + up each
    assert len(events) == 6 + 3 * 2


def test_unicode_events_surrogates():
    assert uia.unicode_events("中") == [(0x4E2D, False)]
    assert uia.unicode_events("😀") == [(0xD83D, True), (0xDE00, True)]


def test_control_types_and_matches():
    assert uia.control_type_id("ButtonControl") == 50000
    assert uia.control_type_id("edit") == 50004
    assert uia.control_type_name(50032) == "Window"
    props = {"name": "Save As", "automation_id": "btn1", "control_type": 50000}
    assert uia.matches(props, name="save")
    assert not uia.matches(props, name="save", exact=True)
    assert uia.matches(props, automation_id="btn1", control_type="Button")
    assert not uia.matches(props, control_type="Edit")
    card = {**props, "class_name": "bili-video-card__info--tit"}
    assert uia.matches(card, class_name="VIDEO-CARD") and not uia.matches(props, class_name="card")


def test_serialize_element():
    out = uia.serialize_element({"name": "OK", "control_type": 50000, "hwnd": 7,
                                 "rect": {"left": 10, "top": 20, "right": 30, "bottom": 60}})
    assert out["center"] == {"x": 20, "y": 40}
    assert out["rect"]["width"] == 20 and out["hwnd"] == 7


@pytest.mark.parametrize("width,left", [(1366, 0), (1920, 0), (3840, -1920), (5120, -2560)])
def test_normalize_absolute_hits_exact_pixel(width, left):
    rect = {"left": left, "top": 0, "width": width, "height": 1080}
    for x in range(left, left + width):
        nx, _ = normalize_absolute(x, 0, rect)
        assert (nx * width >> 16) + left == x


def test_to_screen_point():
    assert to_screen_point(100, 50) == (100, 50)
    assert to_screen_point(640, 360, scale=0.5, origin_x=-1920, origin_y=0) == (-640, 720)
    with pytest.raises(InputError):
        to_screen_point(None, 1)
    with pytest.raises(InputError):
        to_screen_point(1, 1, scale=-1)


def test_mouse_events_shapes():
    rect = {"left": 0, "top": 0, "width": 1920, "height": 1080}
    double = mouse_events("double", 10, 10, rect)
    assert len(double) == 5
    drag = mouse_events("drag", 0, 0, rect, end_x=100, end_y=0)
    assert len(drag) == 2 + raw_input.DRAG_STEPS + 2 + 1
    scroll = mouse_events("scroll", None, None, rect, dy=-3)
    assert scroll[0][1]["mouseData"] == (-360) & 0xFFFFFFFF
    with pytest.raises(InputError):
        mouse_events("scroll", None, None, rect)
    with pytest.raises(InputError):
        mouse_events("teleport", 1, 1, rect)


def test_key_events_get_scan_codes_for_games():
    scan = {0x57: 0x11}.get
    assert uia.with_scan_code("key", {"wVk": 0x57}, scan) == {"wVk": 0x57, "wScan": 0x11}
    unicode = {"wScan": 0x4E2D, "dwFlags": uia.KEYEVENTF_UNICODE}
    assert uia.with_scan_code("key", unicode, scan) is unicode
    assert uia.with_scan_code("mouse", {"dwFlags": 1}, scan) == {"dwFlags": 1}


def test_move_by_is_relative():
    assert mouse_events("move_by", dx=5, dy=-3) == [("mouse", {"dx": 5, "dy": -3, "dwFlags": raw_input.MOVE})]
    with pytest.raises(InputError, match="move_by needs"):
        mouse_events("move_by")


def test_inside_class_fragment_matches_own_class():
    from musegadget.platforms.windows import uia
    assert uia.fragment_in("bili-video-card__info--owner", "bili-video-card")
    assert not uia.fragment_in("", "bili-video-card") and not uia.fragment_in(None, "x")


def test_drag_is_paced_and_dwells_on_the_target(monkeypatch):
    sent, slept = [], []
    monkeypatch.setattr(raw_input, "_virtual_rect",
                        lambda: {"left": 0, "top": 0, "width": 1920, "height": 1080})
    monkeypatch.setattr(raw_input, "_send", lambda events: sent.append(events))
    monkeypatch.setattr(raw_input.time, "sleep", slept.append)
    raw_input.send_mouse("drag", 10, 10, button="left", end_x=500, end_y=300)
    assert sent[0][1][1]["dwFlags"] == raw_input.LEFT_DOWN
    assert slept[0] == raw_input.DRAG_HOLD_S                  # press settles first
    assert sent[-1][0][1]["dwFlags"] == raw_input.LEFT_UP
    assert sum(slept[-2:]) == raw_input.DRAG_DWELL_S         # hovers on the target before release
    assert sum(len(batch) for batch in sent) == 2 + raw_input.DRAG_STEPS + 3


def test_paced_clicks_hold_and_gap():
    sent, slept = [], []
    uia.paced_clicks(sent.append, "down", "up", 2, sleep=slept.append)
    assert sent == [["down"], ["up"], ["down"], ["up"]]
    assert slept == [uia.HOVER_S, uia.PRESS_S, uia.DOUBLE_GAP_S, uia.PRESS_S]


def test_standalone_click_is_paced_sequence_click_is_not(monkeypatch):
    sent, slept = [], []
    monkeypatch.setattr(raw_input, "_virtual_rect",
                        lambda: {"left": 0, "top": 0, "width": 1920, "height": 1080})
    monkeypatch.setattr(raw_input, "_send", sent.append)
    monkeypatch.setattr(uia.time, "sleep", slept.append)
    raw_input.send_mouse("double", 10, 10, paced=True, button="left")
    assert [len(batch) for batch in sent] == [1, 1, 1, 1, 1] and len(slept) == 4
    sent.clear()
    raw_input.send_mouse("click", 10, 10, button="left")
    assert [len(batch) for batch in sent] == [3]


def test_release_modifiers_lets_go_of_held_ones():
    sent = []
    held = {0x11, 0x5C}
    assert uia.release_modifiers(lambda vk: vk in held, sent.append) == ["ctrl", "win"]
    ups = sent[0]
    assert [e[1]["wVk"] for e in ups] == [0x11, 0x5C]
    assert all(e[1]["dwFlags"] & uia.KEYEVENTF_KEYUP for e in ups)
    sent.clear()
    assert uia.release_modifiers(lambda vk: False, sent.append) == [] and sent == []


def test_typing_goes_in_small_paced_chunks():
    sent, slept = [], []
    uia._type_text("a" * 40, sleep=slept.append, send=sent.append)
    assert [len(batch) for batch in sent] == [32, 32, 16]
    assert slept == [uia.TYPE_GAP_S] * 2


def test_mouse_takes_ref_and_to_ref(monkeypatch):
    calls = []
    monkeypatch.setattr(raw_input, "_require_windows", lambda: None)
    monkeypatch.setattr(raw_input, "_release_modifiers", lambda: [])
    monkeypatch.setattr(raw_input, "send_mouse", lambda *a, **k: calls.append((a, k)))
    monkeypatch.setattr(raw_input, "cursor", lambda p: {"cursor": {"x": 0, "y": 0}})
    monkeypatch.setattr(uia, "ref_point", lambda ref: {3: (10, 20), 8: (300, 400)}[ref])
    out = raw_input.mouse({"action": "drag", "ref": 3, "to_ref": 8})
    assert (out["x"], out["y"], out["end_x"], out["end_y"]) == (10, 20, 300, 400)
    assert calls[0][0][:3] == ("drag", 10, 20)
    with pytest.raises(InputError, match="only for action=drag"):
        raw_input.mouse({"action": "click", "ref": 3, "to_ref": 8})
    with pytest.raises(InputError, match="not both"):
        raw_input.mouse({"action": "drag", "x": 1, "y": 1, "ref": 3, "end_x": 2, "end_y": 2})
    monkeypatch.setattr(uia, "ref_point", lambda ref: (_ for _ in ()).throw(UiaError("ref 8 no longer resolves")))
    with pytest.raises(InputError, match="no longer resolves"):
        raw_input.mouse({"action": "drag", "x": 1, "y": 1, "to_ref": 8})
