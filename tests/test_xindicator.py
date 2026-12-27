"""Linux X11 indicator: the pure parts (the X side was checked on Xvfb, with and
without a compositor: pill + rainbow edges drawn, clicks pass through, the overlay
is out of a screenshot taken inside capture_guard)."""

import numpy as np
import pytest

from musegadget.platforms.linux import xindicator


def test_row_spans_cover_the_solid_part_row_by_row():
    a = np.zeros((3, 6), dtype=np.uint8)
    a[0, 1:5] = 255
    a[1, 0:6] = 200
    a[2, 2] = 100                       # under the threshold
    assert xindicator.row_spans(a) == [(1, 0, 4, 1), (0, 1, 6, 1)]


def test_unpremultiply_restores_straight_colour():
    px = np.array([[[50, 100, 0, 128], [0, 0, 0, 0]]], dtype=np.uint8)
    out = xindicator.unpremultiply(px)
    assert tuple(out[0, 0, :3]) == (100, 199, 0) and tuple(out[0, 1]) == (0, 0, 0, 0)


def test_pill_is_one_line_with_title_and_action():
    pytest.importorskip("PIL")
    px = xindicator.pill_pixels("Muse 正在操作", "点击", 1.0, xindicator.find_font())
    h, w = px.shape[:2]
    assert w > h > 0 and px.dtype == np.uint8
    assert px[0, 0, 3] == 0                              # rounded corner: transparent
    assert px[h // 2, w // 2, 3] > 0                     # the plate


def test_place_is_bottom_centre():
    assert xindicator.place_rect((200, 40), (0, 0, 1280, 700)) == (540, 700 - 40 - 64)


def test_no_x11_desktop_keeps_the_null_backend(monkeypatch):
    from musegadget import indicator
    monkeypatch.setattr(indicator, "_x11_desktop", lambda: False)
    if indicator.os.name != "nt":
        assert isinstance(indicator.platform_backend(), indicator.NullBackend)


def test_failure_marks_degraded_and_never_raises_into_show(monkeypatch):
    ind = xindicator.X11Indicator()

    class Broken:
        def __init__(self, owner):
            raise RuntimeError("no display")
    monkeypatch.setattr(xindicator, "_Overlay", Broken)
    ind.show("点击")
    ind._thread.join(2)
    assert ind.state() == "degraded" and "no display" in ind.details()["note"]


def test_bundled_font_wins(monkeypatch, tmp_path):
    from musegadget import indicator_draw
    f = tmp_path / "NotoSansSC-Bold.otf"; f.write_bytes(b"x")
    monkeypatch.setattr(indicator_draw, "bundled_font", lambda: str(f))
    assert xindicator.find_font(paths=()) == str(f)
