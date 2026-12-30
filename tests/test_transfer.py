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


def test_add_never_overwrites_and_cleans_up(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv(config.STATE_DIR_ENV, str(tmp_path))
    assert transfer.suggest_name(tmp_path) == "dev1"
    assert transfer.add("dev1", json.dumps(RECORD), tmp_path) == {
        "account": "dev1", "imported": "pairing", "node_id": "gadget-928b24"}
    assert transfer.suggest_name(tmp_path) == "dev2"
    assert config.primary_account(tmp_path) == "dev1"            # the only account: primary
    # The same name again: refused, whatever the text, and nothing changed.
    other = {**RECORD, "pairing_id": "p2", "node_id": "gadget-000001"}
    assert "already exists" in transfer.add("dev1", json.dumps(other), tmp_path)["error"]
    assert "already exists" in transfer.add("dev1", TOKEN, tmp_path)["error"]
    assert config.load_json(config.PAIRING_FILE, config.account_dir("dev1", tmp_path))["node_id"] == "gadget-928b24"
    # Junk makes no folder.
    assert "error" in transfer.add("dev2", "hello", tmp_path)
    assert not config.account_dir("dev2", tmp_path).exists()
    # A token alone adds an account that pairs over Bluetooth next.
    assert transfer.add("dev2", TOKEN + "\n", tmp_path)["imported"] == "token"
    assert transfer.account_exists("dev2", tmp_path)
    assert transfer.main(["--account", "dev3", "add", "--stdin"]) == 1      # empty stdin
    capsys.readouterr()


def test_maintenance_imports_say_what_they_change(tmp_path):
    work = config.account_dir("work", tmp_path)
    work.mkdir(parents=True)
    assert transfer.import_text(work, json.dumps(RECORD))["imported"] == "pairing"
    # "change token" refuses a pairing file, and "replace pairing" refuses a token.
    assert "not an SDK token" in transfer.import_text(work, json.dumps(RECORD), expect="token")["error"]
    assert "not a pairing file" in transfer.import_text(work, TOKEN, expect="pairing")["error"]
    assert transfer.import_text(work, TOKEN, expect="token")["imported"] == "token"
    # Another Muse device record: refused, then replaced once the owner confirmed.
    other = {**RECORD, "pairing_id": "p2", "node_id": "gadget-000001", "access_token_saved_at": 0}
    (work / config.MUSE_FILE).write_text("{}", encoding="utf-8")
    assert transfer.import_text(work, json.dumps(other), expect="pairing")["error"] == "already paired"
    done = transfer.import_text(work, json.dumps(other), expect="pairing", replace=True)
    assert done["node_id"] == "gadget-000001"
    assert not (work / config.MUSE_FILE).exists()
    assert config.sdk_token(work, use_env=False) == TOKEN            # the token stays


def test_pasted_credentials_leave_the_clipboard(monkeypatch):
    from musegadget import clipboard
    held = {"text": TOKEN + "\n"}
    monkeypatch.setattr(clipboard, "clipboard_get", lambda p: dict(held))
    monkeypatch.setattr(clipboard, "clipboard_set", lambda p: held.update(text=p["text"]) or {})
    assert transfer.clear_clipboard_if("something else") is False and held["text"]
    assert transfer.clear_clipboard_if(TOKEN) is True and held["text"] == ""
    assert transfer.kind_of(TOKEN) == "token" and transfer.kind_of(json.dumps(RECORD)) == "pairing"
    assert transfer.kind_of("{}") == ""


def test_add_many_takes_pairing_then_token_into_one_new_account(tmp_path):
    results = transfer.add_many("work", [TOKEN, json.dumps(RECORD), None], tmp_path)
    assert [r.get("imported") for r in results] == ["token", "pairing", None]
    assert results[2]["error"] == "cannot read"
    work = config.account_dir("work", tmp_path)
    assert config.sdk_token(work, use_env=False) == TOKEN
    again = transfer.add_many("work", [json.dumps(RECORD)], tmp_path)
    assert "already exists" in again[0]["error"]
