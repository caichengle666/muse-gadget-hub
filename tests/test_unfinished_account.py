"""An account whose Bluetooth pairing failed keeps only its SDK token: 添加账号 may finish
it under the same name, pickers list it (so it can be deleted), and a folder made by the
failed attempt itself is removed."""
from pathlib import Path

from musegadget import config, transfer

TOKEN = "mgst_" + "a" * 43


def _account(root: Path, name: str, pairing: bool = False) -> Path:
    d = config.account_dir(name, root)
    d.mkdir(parents=True, exist_ok=True)
    (d / config.SDK_TOKEN_FILE).write_text(TOKEN + "\n")
    if pairing:
        (d / config.PAIRING_FILE).write_text("{}")
    return d


def test_unfinished_is_token_without_pairing(tmp_path):
    _account(tmp_path, "longwang")
    _account(tmp_path, "work", pairing=True)
    assert transfer.unfinished("longwang", tmp_path)
    assert not transfer.unfinished("work", tmp_path)
    assert not transfer.unfinished("nobody", tmp_path)
    assert not transfer.unfinished("../x", tmp_path)


def test_discard_only_removes_an_unpaired_extra_account(tmp_path):
    d = _account(tmp_path, "longwang")
    paired = _account(tmp_path, "work", pairing=True)
    (tmp_path / config.SDK_TOKEN_FILE).write_text(TOKEN)
    assert transfer.discard_unfinished("longwang", tmp_path) and not d.exists()
    assert not transfer.discard_unfinished("work", tmp_path) and paired.exists()
    assert not transfer.discard_unfinished("main", tmp_path)
    assert (tmp_path / config.SDK_TOKEN_FILE).exists()


def test_mac_pickers_list_token_only_accounts(tmp_path):
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "macos" / "app"))
    import dashboard_state as ds
    _account(tmp_path, "longwang")
    paired = [ds.Account(name="main", shown="小狗子")]
    found = ds.existing_accounts(tmp_path, paired)
    assert [a.name for a in found] == ["main", "longwang"]
    assert found[1].note == "只有 SDK token，还没配对"
    assert ds.unfinished_account(tmp_path, "longwang")
    assert ds.discard_unfinished(tmp_path, "longwang")
    assert [a.name for a in ds.existing_accounts(tmp_path, paired)] == ["main"]


def test_replace_gives_a_token_only_account_its_pairing(tmp_path):
    import json
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "macos" / "app"))
    import dashboard_state as ds
    d = _account(tmp_path, "longwang")
    pairing = {"node_id": "gadget-abc123", "access_token": "x", "refresh_token": "y", "token_type": "device"}
    result = ds.replace_pairing(tmp_path, "longwang", json.dumps(pairing))
    assert "error" not in result, result
    assert (d / config.PAIRING_FILE).is_file() and not transfer.unfinished("longwang", tmp_path)


def test_account_state_is_decided_by_pairing_json_alone(tmp_path):
    _account(tmp_path, "longwang")
    (config.account_dir("longwang", tmp_path) / config.IDENTITY_FILE).write_text("{}")
    _account(tmp_path, "work", pairing=True)
    assert transfer.account_state("longwang", tmp_path) == transfer.UNFINISHED
    assert transfer.account_state("work", tmp_path) == transfer.PAIRED
    assert transfer.account_state("nobody", tmp_path) == transfer.NONE


def test_add_takes_an_unfinished_account_but_never_a_paired_one(tmp_path):
    _account(tmp_path, "longwang")
    _account(tmp_path, "work", pairing=True)
    other = "mgst_" + "b" * 43
    assert transfer.add("longwang", other, tmp_path).get("imported") == "token"
    assert "already exists" in transfer.add("work", other, tmp_path)["error"]


def test_discard_dir_never_touches_main(tmp_path):
    (tmp_path / config.SDK_TOKEN_FILE).write_text(TOKEN)
    assert not transfer.discard_unfinished_dir(tmp_path)
    assert (tmp_path / config.SDK_TOKEN_FILE).exists()


def test_winpair_removes_the_folder_it_made_when_pairing_fails(tmp_path, monkeypatch):
    import winpair
    made = config.account_dir("longwang", tmp_path)

    def fake_main(argv):
        made.mkdir(parents=True)
        (made / config.SDK_TOKEN_FILE).write_text(TOKEN)
        winpair._MADE_HERE.append(made)
        return 1
    monkeypatch.setattr(winpair, "_main", fake_main)
    assert winpair.main([]) == 1
    assert not made.exists()


def test_mac_advertises_a_short_name_and_the_setup_uuid_only():
    from musegadget.platforms.macos import mble
    assert mble.short_name("MuseGadget-FC6AE1") == "MG-6AE1"
    assert len(mble.short_name("MuseGadget-FC6AE1").encode()) <= 8
    # flags 3 + one 128-bit UUID 18 + name (2 + len) must fit 31 bytes
    assert 3 + 18 + 2 + len(mble.short_name("MuseGadget-ABCDEF")) <= 31
