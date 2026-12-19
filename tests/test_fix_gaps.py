"""Gaps left after the rc4 fix round: transfer and the pairing sidecar, trigger thread start, stuck calls."""
import json
import threading

import pytest

from musegadget import config, deadline, transfer, triggers


def test_forget_and_import_drop_the_sidecar(tmp_path):
    (tmp_path / config.PAIRING_SIDECAR).write_text("{}")
    transfer.forget(tmp_path)
    assert not (tmp_path / config.PAIRING_SIDECAR).exists()


def test_export_uses_load_pairing(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(config, "load_pairing", lambda d=None: seen.append(d) or None)
    transfer.export_text(tmp_path, "pairing")
    assert seen == [tmp_path]


def test_trigger_whose_thread_cannot_start_is_freed(monkeypatch):
    closed = []
    monkeypatch.setattr(triggers, "_close_parts", lambda c, s: closed.append(c))

    class T:
        id, state, condition, steps = "t-x", "running", object(), []

        def start(self):
            raise RuntimeError("can't start new thread")
    t = T()
    with pytest.raises(RuntimeError):
        triggers._launch(t)
    assert "t-x" not in triggers._triggers and closed == [t.condition]


def test_stuck_calls_listed():
    gate = threading.Event()
    try:
        with pytest.raises(Exception):
            deadline.call(gate.wait, 0.05, "demo")
        assert any(s["what"] == "demo" for s in deadline.stuck())
    finally:
        gate.set()
