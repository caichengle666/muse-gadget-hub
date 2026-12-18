import logging

import pytest

import windaemon
from musegadget import config

PAIRING = {"access_token": "a", "refresh_token": "r",
           "access_token_saved_at": 1, "node_id": "gadget-abc123"}


@pytest.fixture(autouse=True)
def _restore_logging():
    root = logging.getLogger()
    saved = root.handlers[:], root.level
    yield
    for handler in root.handlers:
        if handler not in saved[0]:
            handler.close()
    root.handlers[:], root.level = saved


@pytest.fixture
def no_proxy_env(monkeypatch):
    for name in ("https_proxy", "http_proxy", "HTTPS_PROXY", "HTTP_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(windaemon, "HERE", windaemon.HERE / "no-such-dir")


def test_not_paired_logs_to_state_dir(state, tmp_path):
    other = tmp_path / "other-state"
    assert windaemon.main(["--state-dir", str(other), "--no-token-prompt"]) == 2
    log_file = other / windaemon.LOG_FILE
    assert "not paired" in log_file.read_text(encoding="utf-8")


def test_broken_pairing_rejected(state):
    config.save_json(config.PAIRING_FILE, {"access_token": "a"})
    assert windaemon.main(["--no-token-prompt"]) == 2
    assert "Saved pairing lacks device tokens" in (state / windaemon.LOG_FILE).read_text(encoding="utf-8")


def test_runs_service_with_paired_node(state, monkeypatch, no_proxy_env):
    config.save_json(config.PAIRING_FILE, PAIRING)
    seen = {}

    class FakeService:
        def __init__(self, **kwargs):
            seen.update(kwargs)

        async def run(self):
            seen["ran"] = True

    monkeypatch.setattr(windaemon, "Service", FakeService)
    assert windaemon.main(["--no-token-prompt", "--name", "office-pc",
                           "--proxy", "http://127.0.0.1:9"]) == 0
    assert seen["ran"] and seen["display_name"] == "office-pc"
    assert seen["identity"].node_id == "gadget-abc123"
    assert seen["sdk_token"] is None
    log_text = (state / windaemon.LOG_FILE).read_text(encoding="utf-8")
    assert "node_id=gadget-abc123" in log_text and "http://127.0.0.1:9" in log_text


def test_ctrl_c_is_clean_exit(state, monkeypatch, no_proxy_env):
    config.save_json(config.PAIRING_FILE, PAIRING)

    class Interrupted:
        def __init__(self, **_kwargs):
            pass

        async def run(self):
            raise KeyboardInterrupt

    monkeypatch.setattr(windaemon, "Service", Interrupted)
    assert windaemon.main(["--no-token-prompt"]) == 0


def test_logging_without_console(state, monkeypatch):
    """pythonw: sys.stderr is None, logs still reach the file."""
    monkeypatch.setattr(windaemon.sys, "stderr", None)
    windaemon.setup_logging(state, verbose=True)
    logging.getLogger("windaemon").debug("hello file")
    for handler in logging.getLogger().handlers:
        handler.flush()
    assert "hello file" in (state / windaemon.LOG_FILE).read_text(encoding="utf-8")


def test_primary_watcher_gets_account_names_not_device_names(state, monkeypatch, no_proxy_env):
    """Regression: the primary.txt watcher was handed the device-name dict, so a
    new primary was always 'not paired' and the switch never applied."""
    config.save_json(config.PAIRING_FILE, PAIRING)
    config.save_json(config.PAIRING_FILE, {**PAIRING, "node_id": "gadget-abc124"},
                     config.account_dir("work", state))
    (state / config.DEVICE_FILE).write_text('{"display_name": "PC", "model_id": "m"}', encoding="utf-8")
    seen = {}

    class FakeService:
        def __init__(self, **kwargs):
            pass

        async def run(self):
            pass

    async def fake_run_all(services, watch=None, **kwargs):
        seen["watch"] = watch

    monkeypatch.setattr(windaemon, "Service", FakeService)
    monkeypatch.setattr(windaemon, "_run_all", fake_run_all)
    assert windaemon.main(["--no-token-prompt"]) == 0
    assert seen["watch"][0] == state and list(seen["watch"][1]) == ["main", "work"]
