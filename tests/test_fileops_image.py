"""file.read image=true: a saved screenshot comes back whole, not in 64 KiB chunks."""

import base64
import io

import pytest
from PIL import Image

from musegadget import fileops


def test_picture_returned_as_one_jpeg(tmp_path):
    path = tmp_path / "shot.png"
    Image.effect_noise((2560, 1440), 80).convert("RGB").save(path)   # several MB as PNG
    out = fileops.read({"path": str(path), "image": True})
    assert out["format"] == "jpeg" and out["original"] == {"width": 2560, "height": 1440}
    assert out["width"] <= 1280 and len(base64.b64decode(out["data_b64"])) <= 180_000
    assert Image.open(io.BytesIO(base64.b64decode(out["data_b64"]))).size == (out["width"], out["height"])
    small = fileops.read({"path": str(path), "image": True, "max_width": 400})
    assert small["width"] <= 400
    text = tmp_path / "a.txt"
    text.write_text("hi")
    with pytest.raises(fileops.FileOpError, match="picture"):
        fileops.read({"path": str(text), "image": True})
