import pytest

from musegadget import screen
from musegadget.screen import ScreenError


def test_fit_dimensions():
    assert screen.fit_dimensions(1000, 500, 1280) == (1000, 500, 1.0)
    assert screen.fit_dimensions(2560, 1440, 1280) == (1280, 720, 0.5)
    with pytest.raises(ScreenError):
        screen.fit_dimensions(0, 10, 100)


def test_clamp_params():
    assert screen.clamp_params({}) == (0, 1280, 70, screen.DEFAULT_MAX_BYTES)
    assert screen.clamp_params({"max_width": 99999, "quality": 1, "max_bytes": 10**9}) \
        == (0, screen.MAX_MAX_WIDTH, 10, screen.HARD_MAX_BYTES)
    with pytest.raises(ScreenError):
        screen.clamp_params({"monitor": -1})


def test_encode_jpeg_capped_fits_budget():
    from PIL import Image
    import os
    image = Image.frombytes("RGB", (1920, 1080), os.urandom(1920 * 1080 * 3))
    jpeg, width, height, scale, quality = screen.encode_jpeg_capped(image, 1280, 70, 60_000)
    assert len(jpeg) <= 60_000 or width <= 320
    assert width <= 1280 and abs(scale - width / 1920) < 1e-9
    assert jpeg[:2] == b"\xff\xd8"

DESKTOP = {"left": -1920, "top": 0, "width": 3840, "height": 1080}


def test_clip_rect():
    assert screen.clip_rect({"left": -2000, "top": -10, "width": 500, "height": 100}, DESKTOP) == \
        {"left": -1920, "top": 0, "width": 420, "height": 90}
    with pytest.raises(ScreenError, match="off screen"):
        screen.clip_rect({"left": 5000, "top": 0, "width": 10, "height": 10}, DESKTOP)


def test_requested_rect_area_and_window():
    assert screen.requested_rect({}) is None
    assert screen.requested_rect({"x": 10, "y": 20, "width": 30, "height": 40}) == \
        {"left": 10, "top": 20, "width": 30, "height": 40}
    window = {"state": "normal", "rect": {"left": 5, "top": 6, "right": 105, "bottom": 56}}
    assert screen.requested_rect({"window": "记事本"}, lambda p: window) == \
        {"left": 5, "top": 6, "width": 100, "height": 50}


@pytest.mark.parametrize("params, message", [
    ({"x": 1, "y": 1, "width": 5}, "all of"),
    ({"x": 1, "y": 1, "width": 0, "height": 5}, "positive"),
    ({"x": "a", "y": 1, "width": 5, "height": 5}, "integers"),
    ({"x": 1, "y": 1, "width": 5, "height": 5, "window": "a"}, "not both"),
])
def test_requested_rect_rejects(params, message):
    with pytest.raises(ScreenError, match=message):
        screen.requested_rect(params)


def test_minimized_window_rejected():
    window = {"state": "minimized", "rect": {"left": -32000, "top": -32000, "right": 0, "bottom": 0}}
    with pytest.raises(ScreenError, match="minimized"):
        screen.requested_rect({"window": "a"}, lambda p: window)


def test_save_jpeg_keeps_image_on_pc(tmp_path):
    target = tmp_path / "shots" / "a.jpg"
    assert screen.save_jpeg(str(target), b"\xff\xd8jpeg") == str(target)
    assert target.read_bytes() == b"\xff\xd8jpeg"
    with pytest.raises(ScreenError, match="absolute"):
        screen.save_jpeg("a.jpg", b"x")
