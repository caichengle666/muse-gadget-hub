import os

import pytest

from musegadget import ocr, pixels
from musegadget.ocr import OcrError
from musegadget.pixels import PixelError


def test_parse_color_forms():
    assert pixels.parse_color("#00ff7F") == (0, 255, 127)
    assert pixels.parse_color("0f0") == (0, 255, 0)
    assert pixels.parse_color(" 1, 2,3 ") == (1, 2, 3)
    for bad in ("", "#12345", "300,0,0", "red", None):
        with pytest.raises(PixelError):
            pixels.parse_color(bad)
    assert pixels.hex_color((0, 255, 127)) == "#00FF7F"


def test_color_distance_and_pixel_at():
    assert pixels.color_distance((10, 20, 30), (15, 0, 30)) == 20
    buf = bytes([1, 2, 3, 255, 4, 5, 6, 255])          # BGRA, 2x1
    assert pixels.pixel_at(buf, 2, 1, 0) == (6, 5, 4)


def test_mean_difference():
    a = bytes([0, 0, 0, 255]) * 100
    assert pixels.mean_difference(a, a) == 0
    assert pixels.mean_difference(a, bytes([30, 30, 30, 255]) * 100) == 30
    assert pixels.mean_difference(a, a[:-4]) == 255     # size changed
    big = bytes(4 * 100_000)
    assert pixels.mean_difference(big, bytes([9, 9, 9, 0]) * 100_000) == 9   # sampled


def test_grab_off_windows():
    with pytest.raises(PixelError, match="Windows"):
        pixels.grab(0, 0, 1, 1)


def test_join_words_spaces_only_between_latin():
    assert ocr.join_words(["中", "文", "OCR", "test", "，", "好"]) == "中文 OCR test，好"
    assert ocr.join_words(["Hello", "", "world"]) == "Hello world"


def word(text, left, width=10):
    return {"text": text, "rect": {"left": left, "top": 0, "width": width, "height": 10}}


def test_locate_spans_words_case_and_space_insensitive():
    words = [word("点", 0), word("击", 10), word("开", 20), word("始", 30), word("Play", 40, 40)]
    assert ocr.locate(words, "击开") == {"left": 10, "top": 0, "width": 20, "height": 10}
    assert ocr.locate(words, "始 play")["width"] == 50
    assert ocr.locate(words, "结束") is None and ocr.locate(words, " ") is None


def test_zoom_and_mapping_back_to_screen():
    assert ocr.zoom_for(400, 300, 2600) == 2.0
    assert ocr.zoom_for(1920, 1080, 2600) == 1.0
    assert ocr.zoom_for(5200, 1000, 2600) == 0.5
    assert ocr.zoom_for(1790, 936, 10000, 3) == 3.0
    assert ocr.zoom_for(1790, 936, 2600, 3) == 2600 / 1790
    assert ocr.zoom_param(None) is None and ocr.zoom_param("2.5") == 2.5
    for bad in ("x", 0.1, 9):
        with pytest.raises(OcrError, match="zoom"):
            ocr.zoom_param(bad)
    with pytest.raises(OcrError):
        ocr.zoom_for(0, 10, 2600)
    rect = ocr.to_screen((20, 40, 10, 6), 2.0, {"left": -100, "top": 50})
    assert rect == {"left": -90, "top": 70, "width": 5, "height": 3}


def test_build_and_select_lines():
    raw = [[("开", (0, 0, 20, 20)), ("始", (20, 0, 20, 20))], [], [("Exit", (0, 40, 60, 20))]]
    lines = ocr.build_lines(raw, 2.0, {"left": 100, "top": 100})
    assert [l["text"] for l in lines] == ["开始", "Exit"]
    assert lines[0]["center"] == {"x": 110, "y": 105}
    picked = ocr.select(lines, "始", words=False, max_lines=10)
    assert picked["count"] == 1 and "words" not in picked["lines"][0]
    assert picked["lines"][0]["match"]["center"] == {"x": 115, "y": 105}
    capped = ocr.select(lines, None, words=True, max_lines=1)
    assert capped["truncated"] and len(capped["lines"]) == 1 and capped["lines"][0]["words"]


def test_ocr_checks_find_and_needs_windows():
    with pytest.raises(OcrError, match="find"):
        ocr.ocr({"find": "  "})
    with pytest.raises(OcrError, match="Windows"):
        ocr.ocr({})


def test_capability_hint_names_the_asked_language():
    assert "Language.OCR~~~en-US~0.0.1.0" in ocr.capability_hint("en-US")
    assert "Language.OCR~~~zh-CN~0.0.1.0" in ocr.capability_hint("zh-Hans-CN")
    assert "Language.OCR~~~zh-TW~0.0.1.0" in ocr.capability_hint("zh-Hant")
    assert "Get-WindowsCapability" in ocr.capability_hint("en")


# ---------------------------------------------------------------------------
# DXGI helpers and the reader that falls back to GDI
# ---------------------------------------------------------------------------

def test_dxgi_local_box_and_rows():
    from musegadget import dxgi
    assert dxgi.local_box((100, 50, 10, 5), (0, 0, 1790, 936)) == (100, 50, 110, 55)
    assert dxgi.local_box((1800, 10, 1, 1), (1790, 0, 3000, 900)) == (10, 10, 11, 11)
    assert dxgi.local_box((1785, 10, 10, 1), (0, 0, 1790, 936)) is None    # spans two screens
    assert dxgi.local_box((0, 0, 0, 1), (0, 0, 10, 10)) is None
    padded = bytes(range(8)) + b"\xff" * 8 + bytes(range(8, 16)) + b"\xee" * 8
    assert dxgi.pack_rows(padded, 16, 2, 2) == bytes(range(16))
    assert dxgi.pack_rows(bytes(range(16)), 8, 2, 2) == bytes(range(16))


class FakeGdi:
    def __init__(self, width, height, layered=False):
        self.closed = False

    def grab(self, left, top):
        return b"gdi!"

    def close(self):
        self.closed = True


class FakeDup:
    def __init__(self, *area, fail_after=None):
        self.area, self.reads, self.fail_after, self.closed = area, 0, fail_after, False

    def grab(self):
        from musegadget.dxgi import DxgiError
        self.reads += 1
        if self.fail_after is not None and self.reads > self.fail_after:
            raise DxgiError("access denied")
        return b"dxgi"

    def close(self):
        self.closed = True


def test_area_reader_prefers_dxgi(monkeypatch):
    monkeypatch.delenv("MUSE_GADGET_CAPTURE", raising=False)
    made = []
    reader = pixels.AreaReader(5, 6, 1, 1, duplicate=lambda *a: made.append(FakeDup(*a)) or made[-1])
    assert reader.backend is None               # nothing opened until the first read
    assert reader.read() == b"dxgi" and reader.backend == "dxgi" and made[0].area == (5, 6, 1, 1)
    reader.close()
    assert made[0].closed


def test_area_reader_falls_back_to_gdi(monkeypatch):
    from musegadget.dxgi import DxgiError
    monkeypatch.delenv("MUSE_GADGET_CAPTURE", raising=False)
    monkeypatch.setattr(pixels, "Grabber", FakeGdi)

    def refuse(*area):
        raise DxgiError("DuplicateOutput failed (0x887A0004)")
    reader = pixels.AreaReader(0, 0, 2, 2, duplicate=refuse)
    assert reader.read() == b"gdi!"
    assert reader.backend == "gdi" and "DuplicateOutput" in reader.note

    dup = FakeDup(fail_after=1)
    reader = pixels.AreaReader(0, 0, 2, 2, duplicate=lambda *a: dup)
    assert reader.read() == b"dxgi"
    assert reader.read() == b"gdi!" and reader.backend == "gdi" and dup.closed
    assert reader.read() == b"gdi!" and dup.reads == 2      # DXGI is not tried again

    monkeypatch.setenv("MUSE_GADGET_CAPTURE", "gdi")
    reader = pixels.AreaReader(0, 0, 2, 2, duplicate=lambda *a: FakeDup())
    assert reader.read() == b"gdi!" and reader.note == "MUSE_GADGET_CAPTURE=gdi"
    with pytest.raises(PixelError):
        pixels.AreaReader(0, 0, 0, 2)


def test_area_reader_seeds_dxgi_from_gdi_on_static_screen(monkeypatch):
    from musegadget.dxgi import NoImageYet
    monkeypatch.delenv("MUSE_GADGET_CAPTURE", raising=False)
    monkeypatch.setattr(pixels, "Grabber", FakeGdi)

    class Static:
        seeded = None

        def grab(self):
            if self.seeded is None:
                raise NoImageYet()
            return self.seeded

        def seed(self, image):
            self.seeded = image

        def close(self):
            pass
    reader = pixels.AreaReader(0, 0, 2, 2, duplicate=lambda *a: Static())
    assert reader.read() == b"gdi!" and reader.backend == "dxgi"   # DXGI kept
    assert reader.read() == b"gdi!" and reader._dxgi.seeded == b"gdi!"


def test_dxgi_refuses_off_windows():
    from musegadget import dxgi
    if os.name == "nt":
        pytest.skip("Windows has DXGI")
    with pytest.raises(dxgi.DxgiError):
        dxgi.Duplicator(0, 0, 1, 1)


def test_missing_language_falls_back_to_an_installed_one(monkeypatch):
    class Lang:
        def __init__(self, tag):
            self.language_tag = tag

    class Engine:
        def __init__(self, tag):
            self.recognizer_language = Lang(tag)

    class OcrEngine:
        available_recognizer_languages = [Lang("zh-Hans-CN")]
        is_language_supported = staticmethod(lambda lang: lang.language_tag == "zh-Hans-CN")
        try_create_from_language = staticmethod(lambda lang: Engine(lang.language_tag))
        try_create_from_user_profile_languages = staticmethod(lambda: None)

    monkeypatch.setattr(ocr, "_modules", lambda: (Lang, None, None, None, OcrEngine, None))
    monkeypatch.setattr(ocr, "_engines", {})
    engine = ocr._engine("en-US")
    assert engine.recognizer_language.language_tag == "zh-Hans-CN"
    note = ocr.fallback_note("en-US", "zh-Hans-CN")
    assert "read with zh-Hans-CN" in note and "Language.OCR~~~en-US" in note
    assert ocr.fallback_note("zh", "zh-Hans-CN") is None
    assert ocr.fallback_note(None, "zh-Hans-CN") is None
    OcrEngine.available_recognizer_languages = []
    monkeypatch.setattr(ocr, "_engines", {})
    with pytest.raises(ocr.OcrError, match="no OCR language pack installed"):
        ocr._engine("en-US")


def test_find_falls_back_to_near_misses():
    """OCR read 接囗 for 接口 (2026-12-18): find returns it as a near miss."""
    raw = [[("网络", (0, 0, 40, 20)), ("接囗", (40, 0, 40, 20))],
           [("设置", (0, 40, 40, 20))],
           [("Pr0xy", (0, 80, 50, 20)), ("settings", (50, 80, 80, 20))]]
    lines = ocr.build_lines(raw, 1.0, {"left": 0, "top": 0})
    hit = ocr.select(lines, "接口", words=False, max_lines=10)
    assert hit["fuzzy"] and hit["count"] == 1 and "near misses" in hit["note"]
    line = hit["lines"][0]
    assert line["read_as"] == "接囗" and line["edits"] == 0 and line["fuzzy"]
    assert line["match"]["center"] == {"x": 60, "y": 10}
    assert ocr.select(lines, "Proxy settngs", words=False, max_lines=10)["lines"][0]["edits"] == 1
    assert ocr.select(lines, "接口", words=False, max_lines=10, fuzzy=False)["count"] == 0
    assert ocr.select(lines, "打印机", words=False, max_lines=10)["count"] == 0   # nothing close
    exact = ocr.select(lines, "设置", words=False, max_lines=10)
    assert "fuzzy" not in exact and exact["count"] == 1


def test_unchanged_pixels_are_not_recognized_twice(monkeypatch):
    from PIL import Image
    shots = {"image": Image.new("RGB", (40, 20), "white")}
    rect = {"left": 0, "top": 0, "width": 40, "height": 20}
    monkeypatch.setattr(ocr.screen, "grab_image", lambda area: (shots["image"], rect, "gdi", 0))
    runs = []

    def recognize(image, origin, language=None, zoom=None):
        runs.append(1)
        return ocr.build_lines([[("确定", (0, 0, 20, 20))]], 1.0, origin), "zh-Hans-CN"
    monkeypatch.setattr(ocr, "recognize", recognize)
    ocr._cache = None
    first, second = {}, {}
    ocr.read_area({}, first)
    lines, _rect, _lang = ocr.read_area({}, second)
    assert len(runs) == 1 and second.get("cached") and not first.get("cached")
    lines[0]["text"] = "changed by the caller"                  # the cache keeps its own copy
    assert ocr.read_area({})[0][0]["text"] == "确定"
    shots["image"] = Image.new("RGB", (40, 20), "black")       # the screen changed
    ocr.read_area({})
    ocr.read_area({"cache": False})
    assert len(runs) == 3


def test_capture_is_held_in_memory_and_fetched_by_id(monkeypatch, tmp_path):
    from PIL import Image
    screen = ocr.screen
    rect = {"left": 0, "top": 0, "width": 200, "height": 100}
    monkeypatch.setattr(screen, "grab_image",
                        lambda p: (Image.new("RGB", (200, 100), "white"), rect, "gdi", 0))
    monkeypatch.chdir(tmp_path)
    out = screen.capture({})
    assert "data_b64" not in out and "saved" not in out and out["image_id"].startswith("cap-")
    assert list(tmp_path.iterdir()) == []                               # nothing on disk
    kept = screen.capture({"image_id": out["image_id"], "keep": True})
    assert kept["data_b64"] and kept["width"] == out["width"] and kept["kept"]
    assert screen.capture({"image_id": out["image_id"]})["data_b64"]    # fetched, then freed
    with pytest.raises(screen.ScreenError, match="no held capture"):
        screen.capture({"image_id": out["image_id"]})
    assert screen.capture({"inline": True})["data_b64"]
    assert screen.capture({"save_path": str(tmp_path / "a.jpg")})["saved"].endswith("a.jpg")


def test_image_store_keeps_the_newest_and_expires():
    now = [0.0]
    store = ocr.screen.ImageStore(keep=2, ttl=60, clock=lambda: now[0])
    a, b, c = (store.put(b"x", {}) for _ in range(3))
    assert store.ids() == [b, c]
    now[0] = 61
    assert store.ids() == []
