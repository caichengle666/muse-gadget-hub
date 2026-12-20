import pytest

from musegadget import grid, screen


def test_cell_follows_real_screen_and_scaling():
    # 3072x1728 at 200 % shown 1280 wide: 48 scaled px = 96 screen px a cell.
    plan = grid.plan(3072, 1728, 1280 / 3072, 2.0)
    assert plan == {"cell": 96, "cols": 32, "rows": 18}
    # 1920x1080 at 100 %: more, smaller cells.
    assert grid.plan(1920, 1080, 1280 / 1920, 1.0)["cols"] == 40
    # a phone at 2.75x density, not shrunk.
    phone = grid.plan(1080, 2400, 1.0, 2.75)
    assert phone["cols"] == 9 and phone["rows"] <= grid.MAX_ROWS


def test_small_area_is_finer_but_legible():
    whole = grid.plan(3072, 1728, 1280 / 3072, 2.0)["cell"]
    area = grid.plan(400, 300, 1.0, 2.0)["cell"]
    assert area < whole and area >= grid.MIN_IMAGE
    assert grid.plan(60, 60, 1.0, 2.0)["cell"] == grid.MIN_IMAGE


def test_rows_never_pass_z():
    plan = grid.plan(800, 20000, 1.0, 1.0)
    assert plan["rows"] <= grid.MAX_ROWS and plan["cols"] <= grid.MAX_COLS
    with pytest.raises(ValueError):
        grid.plan(0, 10, 1.0)


def test_legend_and_draw():
    pil = pytest.importorskip("PIL.Image")
    plan = grid.plan(3072, 1728, 1280 / 3072, 2.0)
    out = grid.legend(plan, 1280 / 3072)
    assert out == {"cell": 40.0, "cols": 32, "rows": 18, "labels": "A1-R32"}
    image = pil.new("RGB", (1280, 720), (255, 255, 255))
    grid.draw(image, out["cell"], plan["cols"], plan["rows"])
    assert image.getpixel((40, 300)) != (255, 255, 255)      # a column line
    assert image.getpixel((60, 300)) == (255, 255, 255)      # inside a cell


def test_grid_default_and_add_grid():
    assert screen.wants_grid({}) and not screen.wants_grid({"save_path": "/x.jpg"})
    assert not screen.wants_grid({"grid": False}) and screen.wants_grid({"grid": True, "save_path": "/x"})
    pil = pytest.importorskip("PIL.Image")
    image, scale, plan = screen.add_grid(pil.new("RGB", (2560, 1440)),
                                         {"left": 0, "top": 0, "width": 2560, "height": 1440}, 1280, 1.0,
                                         screen.grid_options({"grid": "lines"}))
    assert image.size == (1280, 720) and scale == 0.5 and plan["cols"] == 46
    image, scale, plan = screen.add_grid(pil.new("RGB", (2560, 1440)),
                                         {"left": 0, "top": 0, "width": 2560, "height": 1440}, 1280, 1.0)
    assert image.size == (1280, 720) and plan["mode"] == "points" and plan["step_x"] == 200


def test_row_labels_go_excel_style_past_z():
    assert [grid.row_label(i) for i in (0, 25, 26, 27, 51, 52, 701, 702)] == \
        ["A", "Z", "AA", "AB", "AZ", "BA", "ZZ", "AAA"]
    plan = {"cell": 10, "cols": 4, "rows": 28}
    assert grid.legend(plan, 1.0)["labels"] == "A1-AB4"
