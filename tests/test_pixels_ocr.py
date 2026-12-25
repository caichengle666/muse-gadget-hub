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
    assert ocr.zoom_for(400, 300, 2600) == 2.0             # small area: at most 2x
    assert ocr.zoom_for(1000, 300, 2600) == 1.28
    assert ocr.zoom_for(1920, 1080, 2600) == 1280 / 1920   # whole screen: long side 1280
    assert ocr.zoom_for(3840, 2160, 2600) == 1 / 3
    assert ocr.zoom_for(5200, 1000, 2600, 1) == 0.5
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
    raw = [("开始", 0.98, [("开", (0, 0, 20, 20), 0.99), ("始", (20, 0, 20, 20), 0.97)]),
           ("", 0.5, []), ("Exit", 0.9, [("Exit", (0, 40, 60, 20), 0.9)])]
    lines = ocr.build_lines(raw, 2.0, {"left": 100, "top": 100})
    assert [l["text"] for l in lines] == ["开始", "Exit"]
    assert ocr.to_screen((640, 360, 64, 32), 1280 / 1920, {"left": 0, "top": 0}) == \
        {"left": 960, "top": 540, "width": 96, "height": 48}     # shrunk read, screen rect
    assert lines[0]["center"] == {"x": 110, "y": 105}
    assert lines[0]["score"] == 0.98 and lines[0]["words"][1]["score"] == 0.97
    assert ocr.select(lines, None, words=False, max_lines=10, min_score=0.95)["count"] == 1
    picked = ocr.select(lines, "始", words=False, max_lines=10)
    assert picked["count"] == 1 and "words" not in picked["lines"][0]
    assert picked["lines"][0]["match"]["center"] == {"x": 115, "y": 105}
    capped = ocr.select(lines, None, words=True, max_lines=1)
    assert capped["truncated"] and len(capped["lines"]) == 1 and capped["lines"][0]["words"]


def test_ocr_checks_params_and_says_how_to_install(monkeypatch):
    with pytest.raises(OcrError, match="find"):
        ocr.ocr({"find": "  "})
    with pytest.raises(OcrError, match="min_score"):
        ocr.ocr({"min_score": 2})
    monkeypatch.setattr(ocr, "_engine", None)
    monkeypatch.setattr(ocr, "missing", lambda: ["onnxruntime"])
    monkeypatch.setattr(ocr.screen, "grab_image", lambda area: pytest.fail("captured anyway"))
    with pytest.raises(OcrError, match=r"needs PaddleOCR .*missing: onnxruntime.*pip install rapidocr onnxruntime openvino"):
        ocr.ocr({})
    health = ocr.status()
    assert health["available"] is False and "pip install" in health["install"]


def test_status_reports_versions_and_models_without_loading(monkeypatch):
    monkeypatch.setattr(ocr, "_auto", {})
    monkeypatch.setattr(ocr, "_engine", None)
    monkeypatch.setattr(ocr, "missing", lambda: [])
    monkeypatch.setattr(ocr, "_version", lambda name: "9.9")
    monkeypatch.setattr(ocr, "_default_models", lambda: {"Det": "PP-OCRv6 small"})
    monkeypatch.delenv(ocr.ENGINE_ENV, raising=False)
    monkeypatch.delenv(ocr.IDLE_ENV, raising=False)
    monkeypatch.setattr(ocr, "free_ram_gb", lambda: None)
    monkeypatch.setattr(ocr, "_has", lambda name: name != "openvino")
    monkeypatch.setattr(ocr, "_version", lambda name: None if name == "openvino" else "9.9")
    health = ocr.status()
    faster = health.pop("faster")
    assert "install openvino" in faster
    assert health == {"engine": "paddleocr", "available": True, "loaded": False,
                      "inference": "onnxruntime", "why": "openvino is not installed",
                      "idle_unload_s": 300.0,
                      "versions": {"rapidocr": "9.9", "onnxruntime": "9.9"},
                      "models": {"Det": "PP-OCRv6 small"}}
    # With OpenVINO installed it is the one used.
    monkeypatch.setattr(ocr, "_has", lambda name: True)
    assert ocr.status()["inference"] == "openvino" and "faster" not in ocr.status()
    monkeypatch.setenv(ocr.ENGINE_ENV, "onnxruntime")
    assert ocr.engine_order() == ["onnxruntime", "openvino"]


def test_engine_falls_back_and_rebuilds_when_memory_grows(monkeypatch):
    monkeypatch.delenv(ocr.ENGINE_ENV, raising=False)
    monkeypatch.setattr(ocr, "_engine", None)
    monkeypatch.setattr(ocr, "_forced_onnx", False)
    monkeypatch.setattr(ocr, "_engine_info", {})
    monkeypatch.setattr(ocr, "missing", lambda: [])
    monkeypatch.setattr(ocr, "_has", lambda name: True)
    built = []

    def build(name):
        built.append(name)
        if name == "openvino" and len(built) == 1:
            raise RuntimeError("CPU lacks AVX2")
        return object()
    monkeypatch.setattr(ocr, "_build", build)
    rss = {"mb": 500.0}
    monkeypatch.setattr(ocr, "rss_mb", lambda: rss["mb"])
    ocr.engine()
    assert built == ["openvino", "onnxruntime"] and ocr._engine_info["engine"] == "onnxruntime"
    assert "AVX2" in ocr._engine_info["fallback"][0]
    # Next load: openvino works; memory grows past the limit -> rebuilt.
    ocr._engine = None
    ocr.engine()
    assert ocr._engine_info["engine"] == "openvino"
    # The first reads take a working set once (a jump, then flat): not a leak.
    rss["mb"] = 1300.0
    for _ in range(ocr.WARMUP_READS + 5):
        ocr.check_memory()
    assert "rebuilds" not in ocr._engine_info and ocr._engine_info["rss_baseline_mb"] == 1300.0
    for i in range(ocr.MAX_REBUILDS):
        for _ in range(ocr.WARMUP_READS):
            ocr.check_memory()              # after a rebuild the baseline is taken again
        rss["mb"] = ocr._engine_info["rss_baseline_mb"] + ocr.RSS_GROWTH_MB + 1
        ocr.check_memory()
        rss["mb"] = 1300.0
    assert ocr._engine_info["rebuilds"] == ocr.MAX_REBUILDS
    assert ocr._engine_info["engine"] == "onnxruntime" and "onnxruntime is used" in ocr._engine_info["note"]


class _Out:
    txts = ("百度一下 Go", "热搜")
    scores = (0.97, 0.41)
    boxes = [[[0, 0], [100, 0], [100, 20], [0, 20]], [[0, 30], [40, 30], [40, 50], [0, 50]]]
    word_results = ((("百度一下", 0.99, [[0, 0], [80, 0], [80, 20], [0, 20]]),
                     ("Go", 0.95, [[84, 0], [100, 0], [100, 20], [84, 20]])),
                    (("热", 0.4, [[0, 30], [20, 30], [20, 50], [0, 50]]),))   # does not spell 热搜


def test_rapidocr_output_becomes_lines_with_scores():
    lines = ocr.build_lines(ocr.from_output(_Out()), 2.0, {"left": 10, "top": 0})
    assert [(l["text"], l["score"]) for l in lines] == [("百度一下 Go", 0.97), ("热搜", 0.41)]
    assert lines[0]["words"][1] == {"text": "Go", "rect": {"left": 52, "top": 0, "width": 8, "height": 10},
                                    "score": 0.95}
    assert lines[1]["words"] == [{"text": "热搜", "rect": {"left": 10, "top": 15, "width": 20, "height": 10},
                                  "score": 0.41}]          # line box when the words do not spell it
    empty = type("Empty", (), {"txts": None, "scores": None, "boxes": None, "word_results": None})()
    assert ocr.from_output(empty) == []


# ---------------------------------------------------------------------------
# DXGI helpers and the reader that falls back to GDI
# ---------------------------------------------------------------------------

def test_dxgi_local_box_and_rows():
    from musegadget.platforms.windows import dxgi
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
        from musegadget.platforms.windows.dxgi import DxgiError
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
    from musegadget.platforms.windows.dxgi import DxgiError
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
    from musegadget.platforms.windows.dxgi import NoImageYet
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
    from musegadget.platforms.windows import dxgi
    if os.name == "nt":
        pytest.skip("Windows has DXGI")
    with pytest.raises(dxgi.DxgiError):
        dxgi.Duplicator(0, 0, 1, 1)


def test_find_falls_back_to_near_misses():
    """OCR read 接囗 for 接口 (2026-12-18): find returns it as a near miss."""
    raw = [("网络接囗", 0.9, [("网络", (0, 0, 40, 20), 0.9), ("接囗", (40, 0, 40, 20), 0.9)]),
           ("设置", 0.9, [("设置", (0, 40, 40, 20), 0.9)]),
           ("Pr0xy settings", 0.9, [("Pr0xy", (0, 80, 50, 20), 0.9), ("settings", (50, 80, 80, 20), 0.9)])]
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
    monkeypatch.setattr(ocr, "grab", lambda area: (shots["image"], rect))
    monkeypatch.setattr(ocr, "engine", lambda: None)
    runs = []

    def recognize(image, origin, zoom=None):
        runs.append(1)
        return ocr.build_lines([("确定", 0.9, [("确定", (0, 0, 20, 20), 0.9)])], 1.0, origin)
    monkeypatch.setattr(ocr, "recognize", recognize)
    ocr._cache = None
    first, second = {}, {}
    ocr.read_area({}, first)
    lines, _rect = ocr.read_area({}, second)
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


def test_ocr_reads_bare_pixels_never_the_grid(monkeypatch):
    """screen.capture draws a labelled grid by default; OCR would read its labels."""
    from PIL import Image
    seen = {}
    rect = {"left": 0, "top": 0, "width": 40, "height": 20}
    monkeypatch.setattr(ocr.os, "name", "nt")
    monkeypatch.setattr(ocr.screen, "grab_image",
                        lambda area: seen.update(area) or (Image.new("RGB", (40, 20)), rect, "mss", 0))
    monkeypatch.setattr(ocr.screen, "add_grid", lambda *a, **k: pytest.fail("grid drawn for OCR"))
    monkeypatch.setattr(ocr, "engine", lambda: None)
    monkeypatch.setattr(ocr, "recognize", lambda image, origin, zoom=None: [])
    ocr.read_area({"grid": True, "x": 0, "y": 0, "width": 40, "height": 20, "cache": False})
    assert "grid" not in seen


@pytest.mark.skipif(__import__("importlib").util.find_spec("rapidocr") is None
                    or __import__("importlib").util.find_spec("onnxruntime") is None,
                    reason="PaddleOCR (rapidocr, onnxruntime) not installed")
def test_paddle_reads_rendered_text():
    from PIL import Image, ImageDraw, ImageFont
    image = Image.new("RGB", (600, 120), "white")
    ImageDraw.Draw(image).text((20, 30), "Account settings 2026", fill="black",
                               font=ImageFont.load_default(size=32))
    lines = ocr.recognize(image, {"left": 100, "top": 50})
    line = ocr.select(lines, "settings", words=True, max_lines=5)["lines"][0]
    assert line["text"].replace(" ", "") == "Accountsettings2026" and line["score"] > 0.8
    assert 100 <= line["match"]["rect"]["left"] < 400 and 50 <= line["rect"]["top"] < 120
    assert ocr.status()["loaded"] is True and ocr.status()["models"]["Rec"].startswith("PP-OCR")
    assert ocr.recognize(Image.new("RGB", (300, 100), "white"), {"left": 0, "top": 0}) == []


def test_region_forms_and_errors():
    want = {"left": 10, "top": 20, "width": 300, "height": 40}
    assert ocr.region_param("10,20,300,40") == want
    assert ocr.region_param([10, 20, 300, 40]) == want
    assert ocr.region_param({"x": 10, "y": 20, "width": 300, "height": 40}) == want
    assert ocr.region_param({"left": 10, "top": 20, "w": 300, "h": 40}) == want
    assert ocr.region_param(None) is None
    for bad in ("10,20,300", [1, 2, 0, 4], "a,b,c,d", 7):
        with pytest.raises(ocr.OcrError, match="region must be"):
            ocr.region_param(bad)
    with pytest.raises(ocr.OcrError, match="not both"):
        ocr.area_params({"region": "1,2,3,4", "x": 1, "y": 2, "width": 3, "height": 4})
    area, region, relative = ocr.area_params({"region": "1,2,3,4"})
    assert region is None and (area["x"], area["y"], area["width"], area["height"]) == (1, 2, 3, 4)
    area, region, relative = ocr.area_params({"region": "1,2,3,4", "window": "记事本"})
    assert relative and region["left"] == 1 and area["window"] == "记事本" and "x" not in area


def test_region_inside_a_window_maps_back_to_screen(monkeypatch):
    from PIL import Image
    window = {"left": 500, "top": 300, "width": 400, "height": 200}
    seen = {}
    monkeypatch.setattr(ocr, "grab", lambda area: (Image.new("RGB", (400, 200), "white"), dict(window)))
    monkeypatch.setattr(ocr, "engine", lambda: None)

    def recognize(image, origin, zoom=None):
        seen["size"], seen["origin"] = image.size, dict(origin)
        return [{"text": "保存", "score": 0.99, "rect": {"left": origin["left"] + 5, "top": origin["top"] + 2,
                 "width": 30, "height": 14}, "center": {"x": 0, "y": 0}, "words": []}]
    monkeypatch.setattr(ocr, "recognize", recognize)
    lines, rect = ocr.read_area({"window": "记事本", "region": [20, 10, 100, 50], "cache": False})
    assert seen["size"] == (100, 50)
    assert rect == {"left": 520, "top": 310, "width": 100, "height": 50}
    assert lines[0]["rect"]["left"] == 525          # screen pixels, ready to click
    # A region running past the window is cut to it; one wholly outside is refused.
    _lines, rect = ocr.read_area({"window": "记事本", "region": "350,150,500,500", "cache": False})
    assert rect == {"left": 850, "top": 450, "width": 50, "height": 50}
    with pytest.raises(ocr.OcrError, match="outside the window"):
        ocr.read_area({"window": "记事本", "region": "900,10,10,10", "cache": False})


def test_only_the_changed_part_is_read_again(monkeypatch):
    from PIL import Image, ImageDraw
    rect = {"left": 100, "top": 50, "width": 600, "height": 400}
    shot = {"image": Image.new("RGB", (600, 400), "white")}
    monkeypatch.setattr(ocr, "grab", lambda area: (shot["image"].copy(), dict(rect)))
    monkeypatch.setattr(ocr, "engine", lambda: None)
    calls = []

    def line(text, left, top):
        r = {"left": left, "top": top, "width": 80, "height": 16}
        return {"text": text, "score": 0.9, "rect": r, "center": {"x": left + 40, "y": top + 8},
                "words": [{"text": text, "rect": r, "score": 0.9}]}

    def recognize(image, origin, zoom=None):
        calls.append((image.size, dict(origin), zoom))
        if image.size == (600, 400):
            return [line("标题", 120, 70), line("旧状态", 120, 300)]
        return [line("新状态", origin["left"] + 8, origin["top"] + 8)]
    monkeypatch.setattr(ocr, "recognize", recognize)
    ocr._cache, ocr._previous = None, None
    first = {}
    ocr.read_area({}, first)
    assert len(calls) == 1 and "partial" not in first
    # Same pixels: no recognition at all.
    again = {}
    ocr.read_area({}, again)
    assert again.get("cached") and len(calls) == 1
    # The status line changes: only a strip around it is read again.
    shot["image"] = shot["image"].copy()
    ImageDraw.Draw(shot["image"]).rectangle((25, 252, 95, 262), fill="black")
    timing = {}
    lines, _ = ocr.read_area({}, timing)
    assert len(calls) == 2
    size, origin, zoom = calls[-1]
    assert size[0] * size[1] < 600 * 400 * 0.5
    assert zoom == ocr.zoom_for(600, 400, ocr.MAX_SIDE)        # same scale as a whole read
    assert timing["partial"]["top"] == origin["top"] and timing["lines_kept"] == 1
    assert [l["text"] for l in lines] == ["标题", "新状态"]
    # A change over most of the area: the whole area is read.
    shot["image"] = Image.new("RGB", (600, 400), "gray")
    timing = {}
    ocr.read_area({}, timing)
    assert calls[-1][0] == (600, 400) and "partial" not in timing
    # cache=false always reads the whole area.
    ocr.read_area({"cache": False})
    assert calls[-1][0] == (600, 400)


def test_changed_box_and_grow_over_touched_lines():
    import numpy
    a = numpy.zeros((100, 200, 3), dtype=numpy.uint8)
    b = a.copy()
    assert ocr.changed_box(a, b) is None
    b[40:44, 50:60] = 10            # below the change level: not a change
    assert ocr.changed_box(a, b) is None
    b[40:44, 50:60] = 200
    assert ocr.changed_box(a, b) == (50, 40, 60, 44)
    rect = {"left": 0, "top": 0, "width": 200, "height": 100}
    touching = {"rect": {"left": 10, "top": 38, "width": 120, "height": 10}}
    far = {"rect": {"left": 10, "top": 80, "width": 50, "height": 10}}
    box = ocr.grow_box((50, 40, 60, 44), [touching, far], rect)
    assert box[0] <= 10 and box[2] >= 130 and box[3] < 80
    assert not ocr.outside(touching, box, rect) and ocr.outside(far, box, rect)


def test_openvino_only_with_15_gb_free(monkeypatch):
    monkeypatch.delenv(ocr.ENGINE_ENV, raising=False)
    monkeypatch.setattr(ocr, "_forced_onnx", False)
    monkeypatch.setattr(ocr, "_has", lambda name: True)
    monkeypatch.setattr(ocr, "physical_cores", lambda: 8)
    monkeypatch.setattr(ocr, "free_ram_gb", lambda: 1.2)
    order, why = ocr.engine_choice()
    assert order == ["onnxruntime", "openvino"] and "under 1.5 GB" in why
    monkeypatch.setenv(ocr.ENGINE_ENV, "openvino")
    assert ocr.engine_choice()[0][0] == "openvino"
    monkeypatch.delenv(ocr.ENGINE_ENV)
    monkeypatch.setattr(ocr, "free_ram_gb", lambda: 3.0)
    order, why = ocr.engine_choice()
    assert order[0] == "openvino" and "3.0 GB RAM free" in why and ocr.ov_threads() == 4
    monkeypatch.setattr(ocr, "_has", lambda name: name != "openvino")
    assert ocr.engine_choice()[0] == ["onnxruntime"]
    params = ocr.build_params("openvino", "OV")
    assert params["Global.use_cls"] is False and params["Det.limit_type"] == "max"
    assert params["EngineConfig.openvino.performance_hint"] == "LATENCY"
    assert params["EngineConfig.openvino.num_streams"] == 1
    assert "EngineConfig.openvino.num_streams" not in ocr.build_params("onnxruntime", "ORT")


def test_idle_unload_frees_the_engine(monkeypatch):
    monkeypatch.setattr(ocr, "_engine", object())
    monkeypatch.setattr(ocr, "_engine_info", {"engine": "openvino"})
    monkeypatch.setattr(ocr, "_last_used", 0.0)
    monkeypatch.setattr(ocr, "rss_mb", lambda: 100.0)
    monkeypatch.setenv(ocr.IDLE_ENV, "1")
    calls = {"n": 0}

    def fake_sleep(_s):
        calls["n"] += 1
        if calls["n"] > 1:
            raise SystemExit
    monkeypatch.setattr(ocr.time, "sleep", fake_sleep)
    with pytest.raises(SystemExit):
        ocr._watch_idle()
    assert ocr._engine is None and ocr._engine_info["unloads"] == 1


def test_check_install_runs_pip_for_missing_packages_in_background(tmp_path, monkeypatch):
    monkeypatch.setattr(ocr, "_auto", {})
    monkeypatch.setenv(ocr.AUTO_ENV, "1")
    installed = {"rapidocr": True, "onnxruntime": True, "openvino": False}
    monkeypatch.setattr(ocr, "_has", lambda name: installed.get(name, True))
    calls = []

    def fake_run(argv, **kw):
        calls.append(argv)
        installed["openvino"] = True
        return ocr.subprocess.CompletedProcess(argv, 0, "", "")
    monkeypatch.setattr(ocr, "_pip_run", lambda argv, started=None: fake_run(argv))
    jobs = []
    out = ocr.check_install(tmp_path, run=jobs.append)
    assert out["state"] == "installing" and out["missing"] == ["openvino"] and not calls
    jobs[0]()                                         # the background thread's work
    assert calls[0][-1] == "openvino" and "install" in calls[0]
    assert ocr._auto["state"] == "installed"
    assert ocr.check_install(tmp_path, run=jobs.append)["state"] == "ok"   # next start: nothing


def test_check_install_waits_an_hour_after_a_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(ocr, "_auto", {})
    monkeypatch.setenv(ocr.AUTO_ENV, "1")
    monkeypatch.setattr(ocr, "_has", lambda name: name != "openvino")
    monkeypatch.setattr(ocr, "_pip_run",
                        lambda argv, started=None: ocr.subprocess.CompletedProcess(argv, 1, "", "no network"))
    jobs = []
    ocr.check_install(tmp_path, run=jobs.append, now=lambda: 1000.0)
    jobs[0]()
    assert ocr._auto["state"] == "failed" and "no network" in ocr._auto["error"]
    again = ocr.check_install(tmp_path, run=jobs.append, now=lambda: 1000.0 + 60)
    assert again["state"] == "failed_recently" and len(jobs) == 1
    later = ocr.check_install(tmp_path, run=jobs.append, now=lambda: 1000.0 + ocr.AUTO_RETRY_S + 1)
    assert later["state"] == "installing" and len(jobs) == 2


def test_check_install_off_and_default_by_platform(tmp_path, monkeypatch):
    monkeypatch.setattr(ocr, "_auto", {})
    monkeypatch.setenv(ocr.AUTO_ENV, "0")
    assert ocr.check_install(tmp_path, run=lambda fn: pytest.fail("ran"))["state"] == "off"
    monkeypatch.delenv(ocr.AUTO_ENV)
    assert ocr.auto_install_wanted() == (ocr.os.name == "nt")
