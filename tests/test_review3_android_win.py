"""Review 3 fixes: Android (System UI bars are not alerts, mock location cleanup, saved
pending add, 更换令牌 only for accounts here), the Windows menu / control center and the
Linux menu (token-only accounts in pickers, adding through ``transfer add``, clipboard
cleared only when it still holds the credential, CRLF for Muse-Gadget.ps1)."""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from musegadget import config, transfer
from musegadget.platforms.android import droid, droidapp, droidextra

ROOT = Path(__file__).resolve().parent.parent
HUB = ROOT / "android/app/src/main/java/com/musegadget/hub"
GUI = (ROOT / "windows/Muse-Gadget-Gui.cpp").read_text(encoding="utf-8")
PS1_BYTES = (ROOT / "Muse-Gadget.ps1").read_bytes()
PS1 = PS1_BYTES[3:].decode("utf-8")
SH = (ROOT / "muse-gadget.sh").read_text(encoding="utf-8")
TOKEN = "mgst_" + "A" * 43
RECORD = {"access_token": "a", "refresh_token": "r", "access_token_saved_at": 1, "node_id": "gadget-928b24"}


def _kt(name: str) -> str:
    return (HUB / name).read_text(encoding="utf-8")


def _func(text: str, start: str, end: str) -> str:
    i = text.index(start)
    return text[i:text.index(end, i + len(start))]


# --- 1 / 3. Linux menu: set -u, token-only accounts ----------------------------------

@pytest.fixture
def menu(tmp_path):
    """The Linux menu in its own folder, its .venv/bin/python this Python with the repo."""
    here = tmp_path / "app"
    (here / ".venv" / "bin").mkdir(parents=True)
    shutil.copy(ROOT / "muse-gadget.sh", here / "muse-gadget.sh")
    py = here / ".venv" / "bin" / "python"
    py.write_text(f'#!/bin/sh\nPYTHONPATH="{ROOT}" exec "{sys.executable}" "$@"\n')
    py.chmod(0o755)
    state = tmp_path / "state"
    state.mkdir()

    def run(item: str, text: str = "") -> subprocess.CompletedProcess:
        env = {**os.environ, "MUSEGADGET_STATE_DIR": str(state)}
        return subprocess.run(["bash", str(here / "muse-gadget.sh"), item], input=text,
                              capture_output=True, text=True, env=env, timeout=60)
    run.state = state
    return run


def test_linux_export_without_argument_and_token_only_account(menu):
    (menu.state / "accounts" / "dev1").mkdir(parents=True)
    (menu.state / "accounts" / "dev1" / "sdk_token").write_text(TOKEN + "\n")
    done = menu("4", "\n")
    assert "unbound variable" not in done.stderr
    assert "已导出到" in done.stdout and "只有 sdk_token" in done.stdout
    assert (menu.state / "export" / "dev1" / "sdk_token").read_text().strip() == TOKEN
    assert not (menu.state / "export" / "dev1" / "pairing.json").exists()


def test_linux_manage_lists_token_only_accounts(menu):
    for name in ("dev1", "dev2"):
        (menu.state / "accounts" / name).mkdir(parents=True)
        (menu.state / "accounts" / name / "sdk_token").write_text(TOKEN + "\n")
    done = menu("3", "2\n\n")
    assert "unbound variable" not in done.stderr
    assert "dev1" in done.stdout and "dev2" in done.stdout and "只有 SDK token" in done.stdout
    assert "账号 dev2：" in done.stdout


def test_linux_menu_functions_read_arguments_safely():
    assert 'if [ -n "${1:-}" ]; then ACCOUNT="$1"' in SH
    assert "names --plain --all" in _func(SH, "existing_account_lines() {", "\n}")
    assert "existing_account_lines" in _func(SH, "pick_account() {", "\n}")


# --- 3. one rule for which accounts exist ---------------------------------------------

def test_existing_names_include_token_only_accounts(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv(config.STATE_DIR_ENV, str(tmp_path))
    config.save_json(config.PAIRING_FILE, RECORD, config.account_dir("work"))
    (config.account_dir("solo")).mkdir(parents=True)
    (config.account_dir("solo") / config.SDK_TOKEN_FILE).write_text(TOKEN + "\n")
    (tmp_path / config.ACCOUNTS_DIR / "empty").mkdir()
    (tmp_path / config.ACCOUNTS_DIR / "bad name").mkdir()
    assert transfer.existing_names(tmp_path) == ["solo", "work"]
    (tmp_path / config.SDK_TOKEN_FILE).write_text(TOKEN + "\n")
    assert transfer.existing_names(tmp_path) == ["main", "solo", "work"]
    assert all(transfer.account_exists(n, tmp_path) for n in transfer.existing_names(tmp_path))
    assert transfer.main(["names", "--plain"]) == 0
    assert [line.split("\t")[0] for line in capsys.readouterr().out.splitlines()] == ["work"]
    assert transfer.main(["names", "--plain", "--all"]) == 0
    assert [line.split("\t")[0] for line in capsys.readouterr().out.splitlines()] == ["main", "solo", "work"]


def test_powershell_pickers_use_the_add_rule():
    existing = _func(PS1, "function Get-ExistingAccountNames", "\n}")
    assert '"pairing.json"' in existing and '"sdk_token"' in existing
    assert "Get-AccountView -All" in _func(PS1, "function Select-ExistingAccount", "\n}")
    assert "Get-AccountView -All" in _func(PS1, "function Export-Pairing", "\n}")


def test_gui_pickers_use_the_add_rule():
    existing = _func(GUI, "std::vector<Account> ExistingAccounts() {", "\n}\n")
    assert "AccountExists(n)" in existing and 'AccountExists(L"main")' in existing
    for name in ("void ExportPairing() {", "void DeleteAccount() {", "void ReplacePairing() {"):
        body = _func(GUI, name, "\n}\n")
        assert "ExistingAccounts()" in body and "g_state.accounts.empty()" not in body, name


# --- 4 / 5. adding goes through "transfer add" -----------------------------------------

def test_gui_offers_main_only_when_no_main_account_exists():
    body = _func(GUI, "void RunImportDialog(const std::vector<std::wstring>& picked) {", "\n}\n")
    assert 'const bool hasMain = AccountExists(L"main");' in body
    # the existence check runs for main too, not only for a typed name
    on_ok = body[body.index("ds.onOk"):]
    assert on_ok.index("account = choice;") < on_ok.index('if (Exists(AccountDir(account) + L"\\\\pairing.json"))')
    assert 'L" add"' in body and '" import"' not in body and "--force" not in body


def test_powershell_adds_through_transfer_add():
    into = _func(PS1, "function Import-Into", "\r\n}\r\n")
    assert "Invoke-TransferAdd" in into and "Invoke-TransferImport" not in into
    assert "newer tokens" not in into          # adding makes a new account: nothing to overwrite
    add = _func(PS1, "function Invoke-TransferAdd", "\n}")
    assert '"add"' in add and '"--file"' in add


def test_cli_add_takes_several_files_like_add_many(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv(config.STATE_DIR_ENV, str(tmp_path / "state"))
    pairing = tmp_path / "pairing.json"; pairing.write_text(json.dumps(RECORD))
    token = tmp_path / "sdk_token"; token.write_text(TOKEN + "\n")
    assert transfer.main(["--account", "work", "add", "--file", str(token), "--file", str(pairing)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert [(Path(r["file"]).name, r.get("imported")) for r in result["results"]] == [
        ("sdk_token", "token"), ("pairing.json", "pairing")]
    root = tmp_path / "state"
    assert (root / config.PRIMARY_FILE).read_text().strip() == "work"
    # The name is taken now: adding again is refused and nothing is changed.
    assert transfer.main(["--account", "work", "add", "--file", str(token), "--file", str(pairing)]) == 1
    assert "already exists" in json.loads(capsys.readouterr().out)["error"]
    # Nothing usable: the folder made for it goes again.
    junk = tmp_path / "junk"; junk.write_text("hello")
    assert transfer.main(["--account", "new1", "add", "--file", str(junk), "--file", str(junk)]) == 1
    capsys.readouterr()
    assert not (root / config.ACCOUNTS_DIR / "new1").exists()


# --- 6. clipboard cleared only while it holds the credential --------------------------

def test_same_credential_text_ignores_whitespace_only():
    assert transfer.same_credential_text("{\r\n \"a\": 1\r\n}\r\n", '{"a": 1}')
    assert transfer.same_credential_text("\ufeff" + TOKEN + "\n", TOKEN)
    assert not transfer.same_credential_text(TOKEN, TOKEN[:-1] + "B")
    assert not transfer.same_credential_text("", "")


def test_cli_pasted_add_and_import_clear_the_clipboard(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv(config.STATE_DIR_ENV, str(tmp_path / "state"))
    asked = []
    monkeypatch.setattr(transfer, "clear_clipboard_if", lambda text: asked.append(text.strip()) or True)
    pasted = tmp_path / "pasted"; pasted.write_text(TOKEN + "\n")
    assert transfer.main(["--account", "dev1", "add", "--file", str(pasted), "--clear-clipboard"]) == 0
    assert json.loads(capsys.readouterr().out)["clipboard_cleared"] is True
    assert transfer.main(["--account", "dev1", "import", "--expect", "token", "--clear-clipboard", str(pasted)]) == 0
    assert json.loads(capsys.readouterr().out)["clipboard_cleared"] is True
    assert asked == [TOKEN, TOKEN]
    # From a file the owner picked: no clipboard is touched.
    assert transfer.main(["--account", "dev1", "import", "--expect", "token", str(pasted)]) == 0
    assert "clipboard_cleared" not in json.loads(capsys.readouterr().out)
    assert len(asked) == 2


def test_clear_clipboard_if_compares_first(monkeypatch):
    from musegadget import clipboard
    held = {"text": "something else"}
    sets = []
    monkeypatch.setattr(clipboard, "clipboard_get", lambda _p: dict(held))
    monkeypatch.setattr(clipboard, "clipboard_set", lambda p: sets.append(p["text"]) or {"set": 0})
    assert transfer.clear_clipboard_if(TOKEN) is False and sets == []
    held["text"] = TOKEN + "\r\n"
    assert transfer.clear_clipboard_if(TOKEN) is True and sets == [""]


def test_powershell_clears_the_clipboard_only_when_it_still_holds_the_text():
    clear = _func(PS1, "function Clear-ClipboardCredential", "\r\n}\r\n")
    assert "Get-Clipboard -Raw" in clear and "-ceq $want" in clear
    assert clear.index("Get-Clipboard") < clear.index("Set-Clipboard")
    manage = _func(PS1, "function Manage-Account", "\nfunction ")
    assert manage.count("Clear-ClipboardCredential $text") == 2      # 更换令牌 and 替换配对 (pasted)
    assert "Clear-ClipboardCredential $pastedText" in PS1
    assert "$fromClipboard" not in PS1


def test_linux_menu_clears_the_clipboard_after_pasted_changes():
    assert '--file "$tmp/pasted" --clear-clipboard' in SH
    assert "import --expect token --clear-clipboard" in _func(SH, "change_token() {", "\n}")
    replace = _func(SH, "replace_pairing() {", "\n}")
    assert 'clear="--clear-clipboard"' in replace and replace.count("$clear") == 2
    add = _func(SH, "add_account() {", "\n}")
    assert '"$(id -u)" -eq 0' in add       # as root the clipboard option says it may not reach the desktop


def test_gui_clipboard_reads_inside_the_block_and_compares():
    text = _func(GUI, "std::wstring ClipboardText(HWND owner) {", "\n}\n")
    assert "GlobalSize(data) / sizeof(wchar_t)" in text
    clear = _func(GUI, "void ClearClipboardIfHolds(", "\n}\n")
    assert "SameCredentialText(held, text)" in clear
    comment = GUI[GUI.index("ClearClipboardIfHolds(HWND") - 400:GUI.index("ClearClipboardIfHolds(HWND")]
    assert "stays there" in comment       # EmptyClipboard does not reach Win+V history or cloud copies
    add = _func(GUI, "void AddAccount(bool extra) {", "\n}\n")
    assert "SecureZeroMemory(clip.data()" in add


# --- 7. Muse-Gadget.ps1 keeps CRLF ----------------------------------------------------

def test_ps1_is_bom_and_crlf():
    assert PS1_BYTES.startswith(b"\xef\xbb\xbf")
    assert b"\n" not in PS1_BYTES.replace(b"\r\n", b"")
    assert PS1_BYTES.count(b"\r\n") > 1000
    attributes = (ROOT / ".gitattributes").read_text(encoding="utf-8").splitlines()
    assert "Muse-Gadget.ps1 text eol=crlf" in attributes and "*.bat text eol=crlf" in attributes


# --- 2. System UI bars are not alerts ------------------------------------------------

SCREEN = {"id": 1, "type": "app", "package": "com.example.app", "layer": 1, "active": True,
          "bounds": [0, 0, 1080, 2400]}
NAV_BAR = {"id": 8, "type": "app", "package": "com.android.systemui", "layer": 9, "active": False,
           "bounds": [0, 2274, 1080, 2400]}
STATUS_BAR = {"id": 9, "type": "app", "package": "com.android.systemui", "layer": 10, "active": False,
              "bounds": [0, 0, 1080, 80]}
NAV_NODES = [
    {"ref": 1, "class": "ImageView", "id": "com.android.systemui:id/back", "desc": "Back",
     "can": "click", "bounds": [100, 2290, 300, 2390]},
    {"ref": 2, "class": "ImageView", "id": "com.android.systemui:id/home", "desc": "Home",
     "can": "click", "bounds": [440, 2290, 640, 2390]},
    {"ref": 3, "class": "ImageView", "id": "com.android.systemui:id/recent_apps", "desc": "Overview",
     "can": "click", "bounds": [780, 2290, 980, 2390]},
]
USB_DIALOG = {"id": 11, "type": "app", "package": "com.android.systemui", "layer": 11, "active": True,
              "bounds": [80, 900, 1000, 1500]}
USB_NODES = [
    {"ref": 4, "class": "TextView", "id": "android:id/alertTitle", "text": "Allow USB debugging?",
     "bounds": [120, 950, 960, 1020]},
    {"ref": 5, "class": "Button", "id": "android:id/button1", "text": "Allow", "can": "click",
     "bounds": [700, 1400, 960, 1480]},
    {"ref": 6, "class": "Button", "id": "android:id/button2", "text": "Cancel", "can": "click",
     "bounds": [400, 1400, 680, 1480]},
]


class Fake:
    def __init__(self, windows, nodes):
        self.windows, self.nodes, self.finds = windows, nodes, []

    def __call__(self, op, args):
        if op == "windows":
            return {"windows": self.windows}
        if op == "find":
            self.finds.append(args.get("window"))
            return {"nodes": self.nodes.get(args.get("window"), [])}
        return {"ok": True}


@pytest.fixture
def fake_droid():
    def install(fake):
        droid.use(fake)
        return fake
    yield install
    droid.use(None)


def test_navigation_bar_is_not_an_alert(fake_droid):
    fake = fake_droid(Fake([SCREEN, NAV_BAR, STATUS_BAR], {8: NAV_NODES, 9: []}))
    assert droidextra.find_alert() == (None, None)
    assert 8 not in fake.finds and 9 not in fake.finds       # strips are skipped unread
    assert droidextra.alert({}) == {"alert": None}


def test_systemui_window_with_bar_keys_is_not_an_alert(fake_droid):
    # Bounds that do not look like a strip (a gesture-nav overlay): its keys still give it away.
    odd = {**NAV_BAR, "bounds": [0, 1800, 1080, 2400]}
    fake_droid(Fake([SCREEN, odd], {8: NAV_NODES}))
    assert droidextra.find_alert() == (None, None)


def test_landscape_side_bar_is_a_bar():
    screen = {"left": 0, "top": 0, "right": 2400, "bottom": 1080}
    assert droidextra.is_bar({"left": 2270, "top": 0, "right": 2400, "bottom": 1080}, screen)
    assert droidextra.is_bar({"left": 0, "top": 0, "right": 2400, "bottom": 60}, screen)
    assert not droidextra.is_bar({"left": 400, "top": 300, "right": 2000, "bottom": 800}, screen)


def test_systemui_dialog_still_counts(fake_droid):
    fake_droid(Fake([SCREEN, NAV_BAR, USB_DIALOG], {8: NAV_NODES, 11: USB_NODES}))
    found, window = droidextra.find_alert()
    assert window["id"] == 11 and found["title"] == "Allow USB debugging?"
    assert {b["text"]: b["role"] for b in found["buttons"]} == {"Allow": "positive", "Cancel": "negative"}
    assert "com.android.systemui" in droidextra.ALERT_PACKAGES      # intentional: system dialogs


# --- 8 / 9. mock location ------------------------------------------------------------

def test_location_set_clears_on_any_failure_and_repeat_stops_on_security_exception():
    kt = _kt("DeviceExtras.kt")
    location_set = _func(kt, "fun locationSet(", "\n    }\n")
    assert "catch (e: Exception)" in location_set and "locationClear(c)" in location_set
    assert location_set.index("push(c, m)") < location_set.index("mock = m")
    repeat = _func(kt, "private val repeat = object : Runnable {", "\n    }\n")
    assert "catch (e: SecurityException)" in repeat and "locationClear(App.instance)" in repeat
    stop = repeat[repeat.index("catch (e: SecurityException)"):repeat.index("catch (e: Exception)")]
    assert "return\n" in stop                   # no postDelayed after it


def test_mock_location_cleared_when_the_process_starts():
    app = _kt("App.kt")
    on_create = _func(app, "override fun onCreate()", "\n    }\n")
    assert "DeviceExtras.locationClear(this)" in on_create


# --- 10 / 11. MainActivity -----------------------------------------------------------

def test_pending_add_survives_process_death():
    main = _kt("MainActivity.kt")
    save = _func(main, "override fun onSaveInstanceState(", "\n    }\n")
    assert "STATE_PENDING_ADD" in save
    create = _func(main, "override fun onCreate(savedInstanceState: Bundle?) {", "STATE_PAIRING")
    assert "pendingAdd = it.getString(STATE_PENDING_ADD)" in create


def test_settings_token_button_only_changes_an_account_here(tmp_path, monkeypatch):
    main = _kt("MainActivity.kt")
    assert 'Py.call("save_token"' not in main and main.count('Py.call("change_token"') == 2
    button = main[main.index('ui.primary("更换令牌")'):main.index('// The owner\'s note')]
    assert "AlertDialog.Builder" in button and "clearClipboardIf(pasted)" in button
    monkeypatch.setenv(config.STATE_DIR_ENV, str(tmp_path))
    assert "no account work here" in droidapp.change_token("work", TOKEN)["error"]
    assert not (tmp_path / config.ACCOUNTS_DIR / "work").exists()
    assert "no account main here" in droidapp.change_token("", TOKEN)["error"]
    (config.account_dir("work")).mkdir(parents=True)
    (config.account_dir("work") / config.SDK_TOKEN_FILE).write_text("mgst_" + "B" * 43 + "\n")
    assert droidapp.change_token("work", TOKEN) == {"saved": True}
    assert config.sdk_token(config.account_dir("work"), use_env=False) == TOKEN
    assert "error" in droidapp.change_token("work", "nope")


# --- 13. projection slow path ---------------------------------------------------------

def test_projection_slow_path_reuses_its_buffers():
    kt = _kt("ProjectionService.kt")
    body = _func(kt, "private fun toBitmap(img: Image): Bitmap {", "\n    }\n")
    slow = body[body.index("// Some devices"):]
    assert "ByteBuffer.allocate" in slow and "if (slowW != w || slowH != h)" in slow
    assert slow.index("if (slowW != w") < slow.index("ByteBuffer.allocate")
    assert "tight.clear()" in slow
