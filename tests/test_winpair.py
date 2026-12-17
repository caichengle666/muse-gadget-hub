import pytest

import winpair
from musegadget import config, provision
from musegadget.ble_setup import Credentials, ProvisionFailed

BD = "aa:bb:cc:dd:ee:ff"


@pytest.fixture(autouse=True)
def _log_to_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(winpair, "LOG_FILE", tmp_path / "winpair.log")


def creds(**over):
    base = dict(access_token="at", refresh_token="rt", username="u",
                api_url="https://api.example", api_url_v2="https://v2.example",
                noise_host="noise.example")
    base.update(over)
    return Credentials(**base)


def test_reconcile_identity_follows_bd_address(state):
    state.mkdir()
    ident = winpair.reconcile_identity(state, BD.upper())
    assert ident.mac == BD and ident.setup_node_id.endswith("ddeeff")
    # unpaired identity with another MAC is rewritten
    config.save_json(config.IDENTITY_FILE, {"mac": "02:00:00:00:00:01"}, state)
    assert winpair.reconcile_identity(state, BD).mac == BD


def test_reconcile_identity_keeps_paired_chip(state):
    state.mkdir()
    config.save_json(config.IDENTITY_FILE, {"mac": "02:00:00:00:00:01"}, state)
    config.save_json(config.PAIRING_FILE, {"access_token": "a"}, state)
    with pytest.raises(SystemExit, match="already holds a pairing"):
        winpair.reconcile_identity(state, BD)


def test_random_identity(state):
    state.mkdir()
    ident = winpair.random_identity(state)
    assert ident.mac != BD and config.load_json(config.IDENTITY_FILE, state)["mac"] == ident.mac
    config.save_json(config.PAIRING_FILE, {"access_token": "a"}, state)
    with pytest.raises(SystemExit):
        winpair.random_identity(state)


def test_verify_and_save(state, monkeypatch):
    state.mkdir()
    monkeypatch.setattr(provision.muse_api, "fetch_vms_with_status",
                        lambda token, root: ([{"id": "vm1"}], 200))
    winpair.verify_and_save(creds(api_url="http://plain", preferred_vm_id="vm1"),
                            lambda save: save(), "gadget-ddeeff", None, state)
    saved = config.load_json(config.PAIRING_FILE, state)
    assert saved["node_id"] == "gadget-ddeeff" and saved["preferred_vm_id"] == "vm1"
    assert saved["api_url"] == "" and saved["api_url_v2"] == "https://v2.example"
    assert config.pairing_problem(saved) is None


@pytest.mark.parametrize("vms, commit, status", [
    ([], lambda save: save(), "auth_failed"),
    ([{"id": "vm1"}], lambda save: False, "error_storage"),
])
def test_verify_and_save_failures(state, monkeypatch, vms, commit, status):
    state.mkdir()
    monkeypatch.setattr(provision.muse_api, "fetch_vms_with_status",
                        lambda token, root: (vms, 401 if not vms else 200))
    with pytest.raises(ProvisionFailed) as info:
        winpair.verify_and_save(creds(), commit, "gadget-ddeeff", None, state)
    assert info.value.status == status
    assert config.load_json(config.PAIRING_FILE, state) is None


@pytest.mark.parametrize("text, want", [
    ("10.0.0.2:9000", ("10.0.0.2", 9000)),
    ("[::1]:9000", ("::1", 9000)),
    ("host", None), (":9000", None), ("host:0", None), ("host:70000", None), ("host:x", None),
])
def test_parse_host_port(text, want):
    assert winpair.parse_host_port(text) == want


@pytest.mark.parametrize("argv", [
    ["--bridge", "h:1"],                              # no token
    ["--bridge", "nohost", "--bridge-token", "t"],
    ["--vid", "8087"],                                # pid missing
    ["--vid", "zz", "--pid", "0032"],
    ["--adv-flags", "1FF"],
])
def test_bad_arguments_exit_before_touching_hardware(argv, monkeypatch):
    monkeypatch.setattr(winpair, "open_device_auto",
                        lambda log: pytest.fail("hardware opened"))
    with pytest.raises(SystemExit) as info:
        winpair.main(argv)
    assert info.value.code == 2


def test_already_paired_returns_zero(state, monkeypatch):
    state.mkdir()
    config.save_json(config.PAIRING_FILE, {"access_token": "a"}, state)
    monkeypatch.setattr(winpair, "open_device_auto",
                        lambda log: pytest.fail("hardware opened"))
    monkeypatch.setattr(winpair.network, "is_online", lambda: True)
    assert winpair.main(["--no-token-prompt"]) == 0
