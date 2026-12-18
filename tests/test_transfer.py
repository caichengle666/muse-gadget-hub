import json

from musegadget import config, transfer

TOKEN = "mgst_" + "A" * 43
RECORD = {"access_token": "a", "refresh_token": "r", "access_token_saved_at": 1, "node_id": "gadget-928b24"}


def test_cli_export_import_forget(tmp_path, monkeypatch, capsys):
    src, dst = tmp_path / "src", tmp_path / "dst"
    monkeypatch.setenv(config.STATE_DIR_ENV, str(src))
    config.save_json(config.PAIRING_FILE, RECORD, config.account_dir("work"))
    (config.account_dir("work") / config.SDK_TOKEN_FILE).write_text(TOKEN + "\n", encoding="utf-8")
    out = tmp_path / "out"; out.mkdir()
    assert transfer.main(["--account", "work", "export", "--kind", "pairing", "--out", str(out / "p.json")]) == 0
    assert transfer.main(["--account", "work", "export", "--kind", "token", "--out", str(out / "t.txt")]) == 0
    capsys.readouterr()
    assert json.loads((out / "p.json").read_text(encoding="utf-8"))["node_id"] == "gadget-928b24"

    monkeypatch.setenv(config.STATE_DIR_ENV, str(dst))
    assert transfer.main(["import", str(out / "p.json"), str(out / "t.txt")]) == 0
    result = json.loads(capsys.readouterr().out)
    assert [r.get("imported") for r in result["results"]] == ["pairing", "token"]
    assert config.load_json(config.PAIRING_FILE, dst)["node_id"] == "gadget-928b24"
    assert config.sdk_token(dst, use_env=False) == TOKEN

    # A different pairing is refused; the same one again is fine.
    other = out / "other.json"; other.write_text(json.dumps({**RECORD, "pairing_id": "p2"}), encoding="utf-8")
    assert transfer.main(["import", str(other)]) == 1
    assert "already paired" in json.loads(capsys.readouterr().out)["error"]
    assert transfer.main(["import", str(out / "p.json")]) == 0
    capsys.readouterr()

    monkeypatch.setenv(config.STATE_DIR_ENV, str(src))
    assert transfer.main(["--account", "work", "forget"]) == 0
    assert not (config.account_dir("work") / config.PAIRING_FILE).exists()


def test_cli_errors(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv(config.STATE_DIR_ENV, str(tmp_path))
    assert transfer.main(["--account", "bad name", "forget"]) == 1
    assert transfer.main(["export", "--kind", "pairing", "--out", str(tmp_path / "x")]) == 1
    junk = tmp_path / "junk.txt"; junk.write_text("hello", encoding="utf-8")
    assert transfer.main(["import", str(junk), str(tmp_path / "missing")]) == 1
    result = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert len(result["results"]) == 2 and all("error" in r for r in result["results"])


def test_delete_accounts(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv(config.STATE_DIR_ENV, str(tmp_path))
    config.save_json(config.PAIRING_FILE, RECORD, tmp_path)
    (tmp_path / config.SDK_TOKEN_FILE).write_text(TOKEN, encoding="utf-8")
    (tmp_path / config.DEVICE_FILE).write_text("{}", encoding="utf-8")
    work = config.account_dir("work", tmp_path)
    config.save_json(config.PAIRING_FILE, RECORD, work)
    (tmp_path / config.PRIMARY_FILE).write_text("work\n", encoding="utf-8")

    assert transfer.main(["--account", "work", "delete"]) == 0
    assert not work.exists()
    assert config.primary_account(tmp_path) == "main"           # the primary role moved on
    assert transfer.main(["--account", "work", "delete"]) == 1   # already gone

    assert transfer.main(["delete"]) == 0                         # main: credentials only
    assert not (tmp_path / config.PAIRING_FILE).exists()
    assert not (tmp_path / config.SDK_TOKEN_FILE).exists()
    assert (tmp_path / config.DEVICE_FILE).exists()
    assert transfer.main(["--account", "..", "delete"]) == 1
    capsys.readouterr()
