import pytest

from musegadget import device_guide


def test_guide_limit_is_2048_utf8_bytes():
    assert device_guide.MAX_BYTES == 2048
    assert len(device_guide.check("a" * 2048).encode("utf-8")) == 2048
    assert len(device_guide.check("a" * 2045 + "界").encode("utf-8")) == 2048
    with pytest.raises(ValueError, match="2048"):
        device_guide.check("a" * 2049)
    with pytest.raises(ValueError, match="2048"):
        device_guide.check("a" * 2046 + "界")


def test_default_guides_fit_hard_limit():
    assert len(device_guide.WINDOWS_GUIDE.encode("utf-8")) <= device_guide.MAX_BYTES - 512
    assert len(device_guide.LINUX_GUIDE.encode("utf-8")) <= 2048
    assert len(device_guide.LINUX_DESKTOP_GUIDE.encode("utf-8")) <= 2048
    assert len(device_guide.ANDROID_GUIDE.encode("utf-8")) <= 2048


def test_windows_guide_points_to_ui_tree_for_hidden_trees():
    from musegadget.platforms.windows import uia
    assert "jabswitch" not in device_guide.WINDOWS_GUIDE
    assert "`ui.tree`" in device_guide.WINDOWS_GUIDE
    tree = uia.SPECS["ui.tree"]["description"]
    assert "--force-renderer-accessibility" in tree and "jabswitch -enable" in tree


def test_linux_desktop_guide_names_wait_and_element_at():
    guide = device_guide.LINUX_DESKTOP_GUIDE
    assert "`ui.wait`" in guide and "`ui.element_at`" in guide
