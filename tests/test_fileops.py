import base64
import hashlib

import pytest

from musegadget import fileops
from musegadget.fileops import FileOpError


def chunks(data, size):
    return [data[i:i + size] for i in range(0, len(data), size)] or [b""]


def write_all(path, data, **extra):
    parts = chunks(data, fileops.MAX_CHUNK_BYTES)
    offset, result = 0, None
    for i, part in enumerate(parts):
        result = fileops.write({
            "path": str(path), "offset": offset,
            "data_b64": base64.b64encode(part).decode(),
            "final": i == len(parts) - 1, **extra})
        offset += len(part)
    return result


def test_chunked_write_and_read_roundtrip(tmp_path):
    data = bytes(range(256)) * 600            # 150 KB, three chunks
    target = tmp_path / "sub" / "out.bin"
    result = write_all(target, data, create_parents=True,
                       sha256=hashlib.sha256(data).hexdigest())
    assert result["complete"] and result["size"] == len(data)
    assert target.read_bytes() == data
    assert not list(target.parent.glob("*.musegadget-partial"))
    got, offset = b"", 0
    while True:
        r = fileops.read({"path": str(target), "offset": offset})
        got += base64.b64decode(r["data_b64"])
        offset = r["next_offset"]
        if r["eof"]:
            break
    assert got == data


def test_sha_mismatch_and_bad_type_discard(tmp_path):
    target = tmp_path / "f.txt"
    with pytest.raises(FileOpError, match="mismatch"):
        write_all(target, b"abc", sha256="00" * 32)
    with pytest.raises(FileOpError, match="hex string"):
        write_all(target, b"abc", sha256=123)
    assert not target.exists()
    assert not list(tmp_path.glob("*.musegadget-partial"))


def test_overwrite_false_refuses_existing(tmp_path):
    target = tmp_path / "f.txt"
    target.write_bytes(b"old")
    with pytest.raises(FileOpError, match="overwrite is false"):
        write_all(target, b"new", overwrite=False)
    assert target.read_bytes() == b"old"
    write_all(tmp_path / "g.txt", b"new", overwrite=False)
    assert (tmp_path / "g.txt").read_bytes() == b"new"


def test_offset_checks(tmp_path):
    target = str(tmp_path / "f.txt")
    with pytest.raises(FileOpError, match="start at offset 0"):
        fileops.write({"path": target, "offset": 5, "data_b64": ""})
    fileops.write({"path": target, "offset": 0, "data_b64": base64.b64encode(b"ab").decode()})
    with pytest.raises(FileOpError, match="expected offset 2"):
        fileops.write({"path": target, "offset": 7, "data_b64": ""})


def test_relative_path_rejected():
    with pytest.raises(FileOpError, match="absolute"):
        fileops.read({"path": "x.txt"})


def test_no_hard_links_detection():
    assert fileops._no_hard_links(OSError(fileops.errno.EPERM, "x"))
    err = OSError(22, "x")
    err.winerror = 1
    assert fileops._no_hard_links(err)
    assert not fileops._no_hard_links(OSError(fileops.errno.EACCES, "x"))


def test_list_dir_sorted_and_byte_budget(tmp_path):
    (tmp_path / "b_dir").mkdir()
    (tmp_path / "a.txt").write_text("x")
    listing = fileops.list_dir({"path": str(tmp_path)})
    assert [e["name"] for e in listing["entries"]] == ["b_dir", "a.txt"]
    assert listing["total"] == 2 and listing["truncated"] is False

    big = tmp_path / "big"
    big.mkdir()
    for i in range(900):                      # long Chinese names, ~330 B JSON each
        (big / f"{i:04d}{'很长的中文文件名' * 6}.txt").touch()
    listing = fileops.list_dir({"path": str(big)})
    import json
    assert listing["truncated"] and listing["total"] == 900
    assert len(json.dumps(listing)) < 256 * 1024


def test_write_text_mode_and_local_times(tmp_path):
    target = tmp_path / "t.txt"
    fileops.write({"path": str(target), "text": "你好 Muse\n", "final": True})
    assert target.read_bytes() == "你好 Muse\n".encode("utf-8")
    with pytest.raises(FileOpError, match="not both"):
        fileops.write({"path": str(target), "text": "a", "data_b64": "YQ=="})
    modified = fileops.list_dir({"path": str(tmp_path)})["entries"][0]["modified"]
    assert modified[:4].isdigit() and modified[10] == "T"
    assert modified[-6] in "+-"            # carries the PC's UTC offset
