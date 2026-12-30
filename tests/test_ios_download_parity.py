"""The iPhone app's file.download / file.download_status take the desktop's parameters."""
import re
from pathlib import Path

from musegadget import download

SOURCE = Path(__file__).resolve().parent.parent / "ios" / "App" / "Sources" / "FileDownload.swift"


def _swift() -> str:
    return SOURCE.read_text(encoding="utf-8")


def test_wait_cap_matches_desktop():
    m = re.search(r"static let maxWaitMs = ([\d_]+)", _swift())
    assert m and int(m.group(1).replace("_", "")) == download.MAX_WAIT_MS


def test_optional_params_match_desktop():
    text = _swift()
    status = text[text.index('d["file.download_status"]'):text.index('d["file.download_cancel"]')]
    assert '"wait_ms"' in status
    for name in download.SPECS["file.download_status"]["optional"]:
        assert f'"{name}"' in status
    dl = text[text.index('d["file.download"]'):text.index('d["file.download_status"]')]
    for name in download.SPECS["file.download"]["optional"]:
        assert f'"{name}"' in dl, name
    assert 'params["create_parents"]' in text and 'params["wait_ms"]' in text


def test_via_omitted_when_empty():
    assert '"via": via.isEmpty ? NSNull()' not in _swift()
