"""screen.find_image, the image trigger, and OCR of turned and vertical text."""

import numpy as np
import pytest
from PIL import Image, ImageDraw

from musegadget import imagefind, ocr, ocr_layout, refs, triggers
from musegadget.imagefind import ImageError


def icon():
    picture = Image.new("RGB", (32, 32), (255, 255, 255))
    draw = ImageDraw.Draw(picture)
    draw.ellipse([2, 2, 29, 29], fill=(200, 30, 30))
    draw.rectangle([12, 8, 18, 24], fill=(0, 0, 0))
    return picture


def screen_with(positions, size=(1600, 900)):
    rng = np.random.default_rng(3)
    picture = Image.new("RGB", size, (235, 235, 235))
    draw = ImageDraw.Draw(picture)
    for _ in range(200):
        x, y = int(rng.integers(0, size[0] - 40)), int(rng.integers(0, size[1] - 40))
        draw.rectangle([x, y, x + int(rng.integers(4, 30)), y + int(rng.integers(4, 30))],
                       fill=tuple(int(c) for c in rng.integers(0, 255, 3)))
    for pos in positions:
        picture.paste(icon(), pos)
    return picture


def test_finds_every_copy_to_the_pixel_best_first():
    found = imagefind.find(imagefind.gray(screen_with([(90, 150), (1400, 800), (700, 333)])),
                           imagefind.gray(icon()))
    assert sorted((x, y) for x, y, _ in found) == [(90, 150), (700, 333), (1400, 800)]
    assert all(score > 0.99 for *_xy, score in found)
    assert imagefind.find(imagefind.gray(screen_with([])), imagefind.gray(icon())) == []


def test_small_area_matches_without_the_coarse_pass_and_respects_limit():
    area = imagefind.gray(screen_with([(10, 10), (60, 10)], size=(120, 60)))
    assert imagefind.coarse_factor(area.shape, (32, 32)) == 1.0
    assert len(imagefind.find(area, imagefind.gray(icon()), limit=1)) == 1


def test_plain_or_tiny_templates_are_refused():
    with pytest.raises(ImageError, match="plain colour"):
        imagefind.check_template(np.full((20, 20), 128, dtype=np.float32))
    with pytest.raises(ImageError, match="too small"):
        imagefind.check_template(np.zeros((3, 30), dtype=np.float32))


def test_templates_are_cut_saved_and_loaded(tmp_path):
    cut = imagefind.template_from({"template_rect": {"x": 1, "y": 2, "width": 32, "height": 32},
                                   "save_as": "红点"}, grab=lambda rect: icon(), directory=tmp_path)
    assert cut[1:] == ("红点", "红点") and (tmp_path / "红点.png").is_file()
    assert imagefind.saved_templates(tmp_path) == [{"name": "红点", "width": 32, "height": 32}]
    image, label, saved = imagefind.template_from({"template": "红点"}, directory=tmp_path)
    assert image.size == (32, 32) and label == "红点" and saved is None
    file = tmp_path / "other.png"
    icon().save(file)
    assert imagefind.load_template(str(file), tmp_path)[1] == "other.png"
    with pytest.raises(ImageError, match="saved: other, 红点"):
        imagefind.load_template("nothing", tmp_path)
    with pytest.raises(ImageError, match="not both"):
        imagefind.template_from({"template": "红点", "template_rect": {}}, directory=tmp_path)
    with pytest.raises(ImageError, match="save_as"):
        imagefind.template_from({"template_rect": {"x": 0, "y": 0, "width": 9, "height": 9},
                                 "save_as": "../x"}, grab=lambda r: icon(), directory=tmp_path)


def test_command_reports_screen_rects_and_refs(monkeypatch):
    monkeypatch.setattr(refs, "TABLE", refs.Table())
    shot = screen_with([(200, 100)], size=(400, 300))
    monkeypatch.setattr(imagefind.screen, "grab_image",
                        lambda params: (icon() if "template_rect" in str(params) or params.get("width") == 32
                                        else shot, {"left": 1000, "top": 50, "width": 400, "height": 300},
                                        "mss", None))
    monkeypatch.setattr(imagefind, "_grab", lambda rect: icon())
    result = imagefind.find_image({"template_rect": {"x": 0, "y": 0, "width": 32, "height": 32},
                                   "x": 1000, "y": 50, "width": 400, "height": 300})
    match = result["matches"][0]
    assert result["count"] == 1 and match["rect"] == {"left": 1200, "top": 150, "width": 32, "height": 32}
    assert match["center"] == {"x": 1216, "y": 166} and isinstance(result["capture_ms"], int)
    assert refs.TABLE.get(match["ref"])["kind"] == "text"
    with pytest.raises(ImageError, match="threshold"):
        imagefind.find_image({"template": "x", "threshold": 2})


def test_image_trigger_fires_on_the_match():
    shot = screen_with([(50, 40)], size=(200, 120))
    bgra = np.asarray(shot.convert("RGBA"))[..., [2, 1, 0, 3]].tobytes()
    params = {"when": "image", "x": 10, "y": 20, "width": 200, "height": 120}
    cond = triggers.Image(params, grab=lambda *area: bgra, template=imagefind.gray(icon()))
    hit, point, detail = cond.check()
    assert hit and point == (10 + 50 + 16, 20 + 40 + 16) and detail["score"] > 0.99
    gone = triggers.Image({**params, "gone": True}, grab=lambda *a: bgra,
                          template=imagefind.gray(icon()))
    assert gone.check()[0] is False
    with pytest.raises(triggers.TriggerError, match="bigger"):
        triggers.Image({**params, "width": 20, "height": 20}, grab=lambda *a: bgra,
                       template=imagefind.gray(icon()))


def test_turned_text_maps_back_to_screen():
    for degrees in (90, 180, 270):
        original = Image.new("L", (40, 100), 255)
        upright = ocr_layout.turn_upright(original, degrees)
        size = upright.size
        box = {"left": 0, "top": 0, "width": size[0], "height": size[1]}
        back = ocr_layout.unturn_rect(box, degrees, 40, 100, {"left": 500, "top": 7})
        assert back == {"left": 500, "top": 7, "width": 40, "height": 100}
    # text turned 90 clockwise reads downwards: the upright line's first word is at the top
    word = ocr_layout.unturn_rect({"left": 0, "top": 0, "width": 10, "height": 40}, 90, 40, 100,
                                  {"left": 0, "top": 0})
    assert word == {"left": 0, "top": 0, "width": 40, "height": 10}
    with pytest.raises(ocr_layout.LayoutError):
        ocr_layout.rotation_param(45)


def vertical_picture():
    picture = Image.new("L", (300, 300), 255)
    draw = ImageDraw.Draw(picture)
    for k in range(3):                                      # 三 in the right column
        draw.rectangle([200, 20 + k * 14, 236, 25 + k * 14], fill=0)
    for k in range(3):                                      # 川 under it
        draw.rectangle([200 + k * 15, 75, 205 + k * 15, 111], fill=0)
    draw.rectangle([100, 20, 136, 56], fill=0)              # one block, left column
    return np.asarray(picture, dtype=np.float32)


def test_vertical_columns_become_rows_right_to_left():
    rows, slots, row_h = ocr_layout.vertical_layout(vertical_picture())
    assert len(slots) == 2 and rows.size[1] == 2 * row_h
    assert [s[2]["top"] for s in slots[0]] == [20, 75]     # 三 kept whole, 川 kept whole
    assert slots[0][0][2]["left"] == 200 and slots[1][0][2]["left"] == 100
    lines = [{"words": [{"text": "三", "rect": {"left": slots[0][0][0], "top": 10, "width": 30, "height": 30}},
                        {"text": "川", "rect": {"left": slots[0][1][0], "top": 10, "width": 30, "height": 30}}]},
             {"words": [{"text": "口", "rect": {"left": slots[1][0][0], "top": row_h + 10, "width": 30, "height": 30}}]}]
    mapped = ocr_layout.map_vertical(lines, slots, row_h, {"left": 1000, "top": 0})
    assert [line["text"] for line in mapped] == ["三川", "口"]
    assert mapped[0]["words"][1]["rect"]["top"] == 75 and mapped[0]["words"][1]["rect"]["left"] == 1200
    with pytest.raises(ocr_layout.LayoutError, match="no text"):
        ocr_layout.vertical_layout(np.full((50, 50), 255, dtype=np.float32))


def test_read_area_reads_turned_and_vertical_text(monkeypatch):
    shot = Image.fromarray(vertical_picture().astype("uint8")).convert("RGB")
    monkeypatch.setattr(ocr, "grab", lambda params: (shot, {"left": 5, "top": 6, "width": 300, "height": 300}))
    monkeypatch.setattr(ocr, "engine", lambda: None)
    seen = []

    def recognize(image, origin, zoom):
        seen.append((image.size, origin))
        return [{"text": "x", "score": 0.9, "words": [{"text": "x", "score": 0.9, "rect": {"left": 0, "top": 0, "width": 10, "height": 10}}]}]
    monkeypatch.setattr(ocr, "recognize", recognize)
    timing = {}
    lines, _rect = ocr.read_area({"rotate": 90}, timing)
    assert lines[0]["score"] == 0.9 and lines[0]["words"][0]["score"] == 0.9
    assert isinstance(timing["capture_ms"], int)
    assert seen[-1] == ((300, 300), {"left": 0, "top": 0}) and lines[0]["rect"]["left"] == 5 + 290
    ocr.read_area({"vertical": True})
    assert seen[-1][0][1] < 300
    with pytest.raises(ocr.OcrError, match="not both"):
        ocr.read_area({"vertical": True, "rotate": 90})


def _icon_scene(scale):
    """A 60x40 icon with some structure, drawn on a 900x600 screen at ``scale``."""
    import numpy as np
    from PIL import Image, ImageDraw
    icon = Image.new("L", (60, 40), 230)
    d = ImageDraw.Draw(icon)
    d.rectangle((4, 4, 55, 35), outline=40, width=3)
    d.ellipse((12, 10, 30, 30), fill=90)
    d.line((34, 10, 50, 30), fill=20, width=3)
    d.text((36, 4), "OK", fill=0)
    screen = Image.new("L", (900, 600), 200)
    sd = ImageDraw.Draw(screen)
    for i in range(0, 900, 37):
        sd.line((i, 0, i, 600), fill=180)
    big = icon.resize((round(60 * scale), round(40 * scale)), Image.BICUBIC)
    screen.paste(big, (500, 300))
    return np.asarray(screen, dtype=np.float32), np.asarray(icon, dtype=np.float32)


@pytest.mark.parametrize("engine", ["opencv", "numpy"])
def test_template_cut_at_100_percent_is_found_at_150(monkeypatch, engine):
    if engine == "numpy":
        monkeypatch.setattr(imagefind, "_cv2", lambda: None)
    elif imagefind._cv2() is None:
        pytest.skip("opencv not installed")
    image, tmpl = _icon_scene(1.5)
    found = imagefind.find_scaled(image, tmpl)
    assert found, "not found at any scale"
    x, y, score, scale, h, w = found[0]
    assert scale == 1.5 and abs(x - 500) <= 2 and abs(y - 300) <= 2 and (w, h) == (90, 60)
    assert score >= imagefind.DEFAULT_THRESHOLD
    # Same size first: at 100% it is found at scale 1 without trying others.
    image, tmpl = _icon_scene(1.0)
    assert imagefind.find_scaled(image, tmpl)[0][3] == 1.0
    # A forced scale is the only one tried.
    image, tmpl = _icon_scene(1.5)
    assert imagefind.find_scaled(image, tmpl, scale=1.25) == [] or \
        imagefind.find_scaled(image, tmpl, scale=1.25)[0][3] == 1.25
    matches = imagefind.to_matches(found[:1], {"left": 10, "top": 20}, 40, 60, "icon")
    assert matches[0]["scale"] == 1.5 and matches[0]["rect"]["width"] == 90


def test_opencv_and_numpy_agree(monkeypatch):
    if imagefind._cv2() is None:
        pytest.skip("opencv not installed")
    import numpy as np
    image, tmpl = _icon_scene(1.0)
    a = imagefind.ncc_map(image, tmpl)
    monkeypatch.setattr(imagefind, "_cv2", lambda: None)
    b = imagefind.ncc_map(image, tmpl)
    assert a.shape == b.shape and float(np.abs(a - b).max()) < 1e-3
