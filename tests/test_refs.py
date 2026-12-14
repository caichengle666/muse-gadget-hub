import pytest

from musegadget import ocr, refs

BUTTON = {"name": "开始游戏", "control_type": 50000, "automation_id": "start",
          "runtime_id": (42, 1), "rect": {"left": 100, "top": 100, "right": 200, "bottom": 140}}


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def test_same_element_keeps_its_ref_and_refs_never_repeat():
    table = refs.Table()
    first = table.add_element(BUTTON, 7, "Button")
    assert table.add_element({**BUTTON, "name": "继续"}, 7) == first
    assert table.get(first)["name"] == "继续"          # latest name kept
    other_window = table.add_element(BUTTON, 8)
    no_id = table.add_element({**BUTTON, "runtime_id": ()}, 7)
    assert len({first, other_window, no_id}) == 3
    assert table.add_element({**BUTTON, "runtime_id": ()}, 7) not in (first, other_window, no_id)


def test_oldest_refs_are_evicted():
    table = refs.Table(max_entries=3)
    made = [table.add_element({**BUTTON, "runtime_id": (i,)}, 1) for i in range(5)]
    assert table.get(made[0]) is None and table.get(made[-1])
    assert table.add_element({**BUTTON, "runtime_id": (0,)}, 1) not in made   # new number
    assert table.recent(2)[0].startswith(f"{made[-1] + 1} element")


def test_ocr_text_joins_the_control_it_sits_on():
    clock = Clock()
    table = refs.Table(clock=clock)
    button = table.add_element(BUTTON, 7, "Button")
    on_button = {"left": 120, "top": 110, "width": 60, "height": 20}
    assert table.add_text("开始 游戏", on_button) == button      # inside it and names it
    elsewhere = table.add_text("开始游戏", {"left": 500, "top": 110, "width": 60, "height": 20})
    assert elsewhere != button and table.get(elsewhere)["kind"] == "text"
    assert table.add_text("设置", on_button) != button           # inside, other words
    same_box = {"left": 102, "top": 101, "width": 96, "height": 38}
    assert table.add_text("别的字", same_box) != button          # IoU high but named otherwise
    clock.now = refs.TEXT_ON_CONTROL_S + 1
    assert table.add_text("开始游戏", on_button) != button       # too old to trust its rect


def test_text_seen_twice_keeps_its_ref():
    table = refs.Table()
    box = {"left": 1, "top": 2, "width": 30, "height": 10}
    assert table.add_text("确定", box) == table.add_text("确 定", box)


@pytest.mark.parametrize("value, want", [(None, None), ("", None), (5, 5), ("12", 12), ("#7", 7)])
def test_ref_param(value, want):
    assert refs.ref_param(value) == want


@pytest.mark.parametrize("value", [True, "x", -1, 0, "1.5"])
def test_ref_param_rejects(value):
    with pytest.raises(ValueError):
        refs.ref_param(value)


def test_overlap():
    a = {"left": 0, "top": 0, "width": 10, "height": 10}
    assert refs.overlap(a, {"left": 0, "top": 0, "right": 10, "bottom": 10}) == (1.0, 1.0)
    iou, inside = refs.overlap(a, {"left": 5, "top": 0, "width": 10, "height": 10})
    assert round(iou, 3) == 0.333 and inside == 0.5
    assert refs.overlap({"left": 0, "top": 0, "width": 0, "height": 0}, a) == (0.0, 0.0)


def test_ocr_lines_and_matches_get_refs():
    table = refs.Table()
    line = {"text": "下一页 >", "rect": {"left": 0, "top": 0, "width": 80, "height": 20},
            "match": {"rect": {"left": 0, "top": 0, "width": 40, "height": 20}}}
    ocr.add_refs([line], "下一页", table)
    assert table.get(line["ref"])["text"] == "下一页"
    assert table.get(line["ref"])["rect"]["right"] == 40
    plain = {"text": "首页", "rect": {"left": 0, "top": 30, "width": 40, "height": 20}}
    ocr.add_refs([plain], None, table)
    assert table.get(plain["ref"])["text"] == "首页"
