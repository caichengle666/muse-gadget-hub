"""screen.capture's default overlay: dots labelled with their own screen coordinates."""

import random

import pytest

from musegadget import grid, screen


def _plan(w, h, ox=0, oy=0, max_width=1280, **params):
    pic_w = min(w, max_width)
    pic_h = max(1, round(h * pic_w / w))
    return grid.plan_points(w, h, ox, oy, pic_w, pic_h, grid.options(params))


def _label_points(plan):
    """{label text: (screen x, screen y)} read back through the plan's own mapping."""
    o, sw, sh = plan["origin"], plan["source_width"], plan["source_height"]
    sx, sy = plan["width"] / sw, plan["height"] / sh
    return [(grid.to_screen(px, o["x"], sx), grid.to_screen(py, o["y"], sy))
            for px, py in plan["points"]]


def _inside(box, w, h):
    left, top, bw, bh = box[:4]
    return left >= 0 and top >= 0 and left + bw <= w + 1e-6 and top + bh <= h + 1e-6


def _overlap(a, b):
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def test_portrait_1080x1920_default():
    plan = _plan(1080, 1920)
    assert plan["step_x"] == plan["step_y"] == 200          # the user's demo spacing
    assert plan["xs"] == [200, 400, 600, 800, 1000] and plan["ys"][0] == 200 and plan["ys"][-1] == 1800
    assert (plan["width"], plan["height"]) == (1080, 1920)
    texts = [label[4] for label in plan["labels"]]
    assert texts[0] == "200,200" and "1000,1800" in texts and len(texts) == 5 * 9


def test_landscape_2560x1440_default_is_scaled_but_labels_are_screen_px():
    plan = _plan(2560, 1440)
    assert plan["width"] == 1280 and plan["step_x"] == 200 and plan["cols"] == 12 and plan["rows"] == 7
    # 2400,1400 sits near picture (1200, 700): labels undo the 0.5 scaling.
    last = plan["points"][-1]
    assert abs(last[0] - 1199.75) < 0.01 and abs(last[1] - 699.75) < 0.01
    assert plan["labels"][-1][4] == "2400,1400"
    # Same look on both: about 5-7 points on the short side, sizes legible.
    assert 4 <= min(plan["cols"], plan["rows"]) <= 8 and 4 <= min(_plan(1080, 1920)["cols"], 9)
    assert plan["style"]["label_size"] >= 12 and plan["style"]["dot"] >= 4


def test_area_origin_offset_labels_are_absolute():
    plan = _plan(900, 500, ox=1210, oy=333, grid_step=100)
    assert plan["xs"][0] == 1300 and plan["ys"][0] == 400 and plan["xs"][-1] == 2100
    assert plan["labels"][0][4] == "1300,400"
    px, py = plan["points"][0]
    assert abs(px - 90) < 0.01 and abs(py - 67) < 0.01        # 1300-1210, 400-333
    neg = _plan(800, 600, ox=-1920, oy=-37, grid_step=200)     # a monitor left of the primary
    assert neg["xs"][0] == -1800 and neg["labels"][0][4] == "-1800,0"


def test_scaled_image_and_picture_to_screen_roundtrip():
    plan = _plan(3840, 2160, max_width=1280)                   # scale 1/3
    for (sx, sy), x, y in zip(_label_points(plan), [x for y in plan["ys"] for x in plan["xs"]],
                              [y for y in plan["ys"] for x in plan["xs"]]):
        assert abs(sx - x) < 0.02 and abs(sy - y) < 0.02


def test_edge_labels_never_cut_off_or_cover_dots():
    for w, h, kw in ((1080, 1920, {}), (2560, 1440, {}), (1000, 700, {"grid_step": 100}),
                     (1080, 1920, {"grid_cols": 8}), (420, 300, {}), (1280, 800, {"grid_label_size": 30})):
        plan = _plan(w, h, **kw)
        r = plan["style"]["dot"] / 2 + plan["style"]["halo"]
        for label in plan["labels"]:
            assert _inside(label, plan["width"], plan["height"]), (w, h, kw, label)
            for px, py in plan["points"]:
                assert not _overlap(label, (px - r, py - r, 2 * r, 2 * r)), (w, h, kw, label)
    # 1000,y on a 1080 wide portrait: the demo's cut "1000," label now flips inside.
    plan = _plan(1080, 1920)
    right = [lab for lab in plan["labels"] if lab[4].startswith("1000,")]
    assert right and all(lab[0] + lab[2] <= 1080 and lab[0] + lab[2] <= 1000 for lab in right)


def test_default_labels_do_not_overlap():
    for w, h in ((1080, 1920), (2560, 1440), (1920, 1080), (3840, 2160), (1080, 2400),
                 (1366, 768), (800, 600), (300, 200)):
        plan = _plan(w, h)
        labels = plan["labels"]
        assert plan["labels_every"] == [1, 1] and len(labels) == len(plan["points"])
        for i, a in enumerate(labels):
            for b in labels[i + 1:]:
                assert not _overlap(a, b), (w, h, a, b)


def test_step_is_raised_until_labels_fit():
    small = grid.plan_points(2560, 1440, 0, 0, 640, 360, grid.options({}))
    assert small["step_x"] > 200                     # 200 px would be 50 picture px
    assert small["step_x"] in (500, 1000)


def test_cols_rows_and_step_are_exclusive():
    with pytest.raises(grid.GridError, match="not both"):
        grid.options({"grid_step": 100, "grid_cols": 5})
    with pytest.raises(grid.GridError, match="not both"):
        grid.options({"grid_step": 100, "grid_rows": 5})
    with pytest.raises(screen.ScreenError, match="not both"):
        screen.grid_options({"grid_step": 100, "grid_cols": 5})
    plan = _plan(1080, 1920, grid_cols=8)
    assert plan["cols"] == 8 and plan["step_x"] == 135 and plan["xs"][0] == 68
    plan = _plan(1080, 1920, grid_cols=4, grid_rows=6)
    assert (plan["cols"], plan["rows"]) == (4, 6) and plan["step_y"] == 320


def test_validation_errors_are_clear():
    bad = [({"grid": "dots"}, "grid must be"), ({"grid_cols": 0}, "grid_cols must be 1 to 100"),
           ({"grid_cols": 2.5}, "whole number"), ({"grid_step": 2}, "grid_step must be"),
           ({"grid_color": "pink"}, "#RRGGBB"), ({"grid_alpha": 2}, "grid_alpha must be"),
           ({"grid_dot_size": 0}, "grid_dot_size"), ({"grid_label_size": 100}, "grid_label_size"),
           ({"grid_label_bg_alpha": -1}, "grid_label_bg_alpha"), ({"grid_ticks": "maybe"}, "grid_ticks"),
           ({"grid_label_format": "{z}"}, "placeholders"), ({"grid_label_format": "{x} only"}, "both x and y"),
           ({"grid": "lines", "grid_step": 50}, "only apply to grid=\"points\"")]
    for params, message in bad:
        with pytest.raises(grid.GridError, match=message):
            grid.options(params)
    with pytest.raises(grid.GridError, match="no point inside"):
        _plan(300, 200, grid_step=5000)
    with pytest.raises(grid.GridError, match="px apart"):
        _plan(3840, 2160, grid_step=10)


def test_modes_and_old_switches():
    assert grid.mode_of(None) == "points" and grid.mode_of(None, saving=True) == "off"
    assert grid.mode_of(True) == "points" and grid.mode_of(False) == "off"
    assert grid.mode_of("LINES") == "lines" and grid.mode_of("off") == "off"
    assert screen.wants_grid({}) and not screen.wants_grid({"grid": "off"})
    assert screen.grid_options({"save_path": "/x.jpg"})["mode"] == "off"
    assert screen.grid_options({"grid": "points", "save_path": "/x.jpg"})["mode"] == "points"


def test_label_format():
    assert grid.label_template(None) == "{x},{y}"
    assert grid.label_template("x y") == "{x} {y}"
    assert grid.label_template("({x}, {y})") == "({x}, {y})"
    plan = _plan(1080, 1920, grid_label_format="x:y")
    assert plan["labels"][0][4] == "200:200" and plan["label_format"] == "{x}:{y}"


def test_ticks_every_quarter_step():
    plan = _plan(1080, 1920)
    xs, ys = plan["xs"], plan["ys"]
    # quarter steps strictly inside the screen, the main points excluded
    tx = len([v for v in range(50, 1080, 50) if v % 200])
    ty = len([v for v in range(50, 1920, 50) if v % 200])
    assert len(plan["ticks"]) == len(ys) * tx + len(xs) * ty
    assert [round(t[0]) for t in plan["ticks"][:3]] == [50, 100, 150]
    assert not _plan(1080, 1920, grid_ticks=False)["ticks"]
    st = plan["style"]
    assert st["tick_dot"] == st["dot"] / 2 and st["tick_alpha"] < st["alpha"]


def test_legend():
    plan = _plan(900, 500, ox=1210, oy=333, grid_step=100)
    out = grid.describe(plan, 1.0)
    assert out == {"mode": "points", "step_x": 100, "step_y": 100, "origin": {"x": 1210, "y": 333},
                   "cols": 9, "rows": 5, "label_format": "{x},{y}", "ticks": 25,
                   "hint": grid.HINT + "; ticks are 1/4 step apart"}
    lines = grid.plan(2560, 1440, 0.5, 1.0)
    assert grid.describe(lines, 0.5) == {"mode": "lines", **grid.legend(lines, 0.5)}
    sent = grid.android_plan(plan)
    assert set(sent) == {"mode", "width", "height", "style", "points", "labels", "ticks"}


def test_lines_mode_unchanged():
    assert grid.plan(3072, 1728, 1280 / 3072, 2.0) == {"cell": 96, "cols": 32, "rows": 18}
    pil = pytest.importorskip("PIL.Image")
    rect = {"left": 0, "top": 0, "width": 2560, "height": 1440}
    a, _s, plan = screen.add_grid(pil.new("RGB", (2560, 1440), (255, 255, 255)), rect, 1280, 1.0,
                                  screen.grid_options({"grid": "lines"}))
    b = pil.new("RGB", (1280, 720), (255, 255, 255))
    grid.draw(b, plan["cell"] * 0.5, plan["cols"], plan["rows"])
    assert a.tobytes() == b.tobytes()


def _reader_error(plan, tx, ty):
    """Read a target the way a person would: from the nearest marks (dots and 1/4 ticks)
    drawn at whole picture pixels, interpolating between the two marks either side."""
    o = plan["origin"]
    sx, sy = plan["width"] / plan["source_width"], plan["height"] / plan["source_height"]
    px, py = grid.to_picture(tx, o["x"], sx), grid.to_picture(ty, o["y"], sy)
    qx, qy = plan["step_x"] / 4, plan["step_y"] / 4
    base_x, base_y = plan["xs"][0], plan["ys"][0]

    def read(p, base, q, origin, scale, axis_len):
        # marks along this axis: screen value base + m*q, drawn at round(picture position)
        m = (grid.to_screen(p, origin, scale) - base) // q
        lo_v, hi_v = base + m * q, base + (m + 1) * q
        lo_p = round(grid.to_picture(lo_v, origin, scale))
        hi_p = round(grid.to_picture(hi_v, origin, scale))
        if hi_p == lo_p:
            return lo_v
        return lo_v + (p - lo_p) / (hi_p - lo_p) * (hi_v - lo_v)

    ex = read(px, base_x, qx, o["x"], sx, plan["source_width"])
    ey = read(py, base_y, qy, o["y"], sy, plan["source_height"])
    return max(abs(ex - tx), abs(ey - ty))


def test_accuracy_random_targets_under_2px():
    rnd = random.Random(7)
    cases = [(1080, 1920, 0, 0, 1280), (2560, 1440, 0, 0, 1280), (3840, 2160, 0, 0, 1280),
             (1920, 1080, -1920, 0, 1280), (900, 500, 1210, 333, 1280), (2560, 1600, 0, 0, 800)]
    for w, h, ox, oy, mw in cases:
        plan = _plan(w, h, ox, oy, mw)
        scale = plan["width"] / w
        worst = 0.0
        for _ in range(400):
            tx, ty = ox + rnd.uniform(0, w - 1), oy + rnd.uniform(0, h - 1)
            worst = max(worst, _reader_error(plan, tx, ty))
        # whole-pixel drawing costs at most half a picture pixel each side
        assert worst < 2 and worst <= 1 / scale + 1e-6, (w, h, worst)
        # every label is exactly where its dot sits on screen
        for (sx_, sy_), label in zip(_label_points(plan), plan["labels"]):
            x, y = (int(v) for v in label[4].split(","))
            assert abs(sx_ - x) < 0.02 and abs(sy_ - y) < 0.02


def test_render_dots_where_the_plan_says():
    pil = pytest.importorskip("PIL.Image")
    image = pil.new("RGB", (2560, 1440), (30, 30, 30))
    rect = {"left": 0, "top": 0, "width": 2560, "height": 1440}
    out, scale, plan = screen.add_grid(image, rect, 1280, 1.0)
    assert out.size == (1280, 720) and plan["mode"] == "points"
    px = out.load()
    for x, y in plan["points"]:
        r, g, b = px[round(x), round(y)]
        assert r > 200 and g < 60 and b > 80            # magenta centre
    # a white halo ring just outside the dot
    x, y = plan["points"][0]
    ring = plan["style"]["dot"] / 2 + plan["style"]["halo"] / 2
    assert min(px[round(x + ring), round(y)]) > 180
    # label background box: dark, with white text pixels in it
    left, top, w, h, _text = plan["labels"][0]
    box = [px[i, j] for i in range(int(left) + 1, int(left + w) - 1) for j in range(int(top) + 1, int(top + h) - 1)]
    assert any(min(p) > 200 for p in box) and sum(1 for p in box if max(p) < 40) > len(box) / 3
    # the area between points stays bare (except ticks)
    assert px[640 + 37, 360 + 61] == (30, 30, 30)


def test_render_scaled_further_still_fits():
    pil = pytest.importorskip("PIL.Image")
    plan = _plan(1080, 1920)
    image = pil.new("RGB", (540, 960), (255, 255, 255))     # the phone shrank the picture by half
    grid.draw_points(image, plan)
    px = image.load()
    x, y = plan["points"][0]
    r, g, b = px[round(x / 2), round(y / 2)]
    assert r > 200 and g < 80
