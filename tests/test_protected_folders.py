import os

import pytest

from musegadget import fileops


def test_write_into_state_dir_is_refused(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setenv("MUSEGADGET_STATE_DIR", str(state))
    from musegadget import config
    monkeypatch.setattr(config, "state_dir", lambda: state)
    with pytest.raises(fileops.FileOpError):
        fileops.require_writable(str(state / "guard.json"))
    with pytest.raises(fileops.FileOpError):
        fileops.require_writable(str(state / "sub" / "x"))


def test_write_into_program_code_is_refused():
    prog = os.path.dirname(os.path.dirname(os.path.abspath(fileops.__file__)))
    with pytest.raises(fileops.FileOpError):
        fileops.require_writable(os.path.join(prog, "musegadget", "guard.py"))


def test_symlink_into_state_dir_is_refused(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    from musegadget import config
    monkeypatch.setattr(config, "state_dir", lambda: state)
    link = tmp_path / "link"
    link.symlink_to(state)
    with pytest.raises(fileops.FileOpError):
        fileops.require_writable(str(link / "guard.json"))


def test_elsewhere_is_fine(tmp_path, monkeypatch):
    from musegadget import config
    monkeypatch.setattr(config, "state_dir", lambda: tmp_path / "state")
    assert fileops.require_writable(str(tmp_path / "out.bin")) == str(tmp_path / "out.bin")
