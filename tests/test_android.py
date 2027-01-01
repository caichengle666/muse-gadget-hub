"""Android: the command set, the bridge, the commands' checks, pairing and accounts."""
import base64
import json

import pytest

from musegadget import config, device_guide, executor, host
from musegadget.platforms.android import droid, droidapp, droidcmds
from musegadget.platforms.android.droid import DroidError
from musegadget.executor import Executor

TOKEN = "mgst_" + "A" * 43


class FakeBridge:
    def __init__(self, answers=None):
        self.calls = []
        self.answers = answers or {}

    def __call__(self, op, args):
        if op == "windows" and "windows" not in self.answers:
            return {"windows": []}         # input.* guard lookups: not part of what these check
        self.calls.append((op, args))
        answer = self.answers.get(op, {"ok": True})
        return answer(args) if callable(answer) else answer


@pytest.fixture
def bridge(monkeypatch):
    fake = FakeBridge()
    droid.use(fake)
    yield fake
    droid.use(None)


@pytest.fixture
def android(monkeypatch):
    monkeypatch.setattr(host, "WINDOWS", False)
    monkeypatch.setattr(host, "ANDROID", True)


def test_android_command_set_fits_registration():
    specs = Executor(windows=False, android=True).specs(node_id="gadget-abcdef", display_name="phone")
    assert {"ui.windows", "ui.tree", "ui.find", "ui.act", "ui.wait", "screen.capture",
            "input.touch", "input.keyboard", "app.list", "app.start", "clipboard.get",
            "clipboard.set", "system.run", "file.read", "device.health", "code.run",
            "trigger.start", "trigger.list", "trigger.stop"} <= set(specs)
    assert {"screen.ocr", "screen.find_image", "input.sequence", "routine.save", "routine.run",
            "routine.list", "routine.delete"} <= set(specs)
    assert not {"device.update", "input.mouse", "browser.start"} & set(specs)
    assert "notification" in specs["trigger.start"]["description"]
    assert "no root" in specs["system.run"]["description"]


def test_android_guide(android):
    guide = device_guide.default_guide()
    assert guide.startswith("# Android phone gadget")
    assert len(guide.encode()) <= device_guide.MAX_BYTES
    assert host.name() == "android"


def test_bridge_errors_and_absence(bridge):
    bridge.answers["tree"] = {"error": "accessibility service is off"}
    with pytest.raises(DroidError, match="accessibility service is off"):
        droid.call("tree")
    droid.use(None)
    with pytest.raises(DroidError, match="not running inside the Android app"):
        droid.call("ping")
    assert droid.available() is False


def test_bridge_drops_none_args(bridge):
    droid.call("find", text="OK", window=None)
    assert bridge.calls == [("find", {"text": "OK"})]


def test_executor_runs_android_commands(bridge):
    bridge.answers["apps"] = {"apps": [{"package": "com.tencent.mm", "label": "微信"}]}
    result = Executor(windows=False, android=True).run("app.list", {"query": "微信"})
    assert result["ok"] and result["payload"]["apps"][0]["label"] == "微信"
    assert "duration_ms" in result["payload"]
    bridge.answers["windows"] = {"error": "accessibility service is off"}
    failed = Executor(windows=False, android=True).run("ui.windows", {})
    assert failed == {"ok": False, "error": "accessibility service is off"}


def test_health_carries_phone_info(bridge):
    bridge.answers["info"] = {"android": "14", "model": "Pixel 8"}
    health = executor.device_health(windows=False, android=True)
    assert health["phone"]["model"] == "Pixel 8"
    assert "root" not in health and "update" not in str(sorted(health))


@pytest.mark.parametrize("params, message", [
    ({}, "give x/y or ref"),
    ({"x": 1}, "give both x and y"),
    ({"x": 1, "y": 2, "ref": 3}, "not both"),
    ({"action": "spin", "x": 1, "y": 2}, "action must be"),
    ({"action": "swipe", "x": 1, "y": 2}, "needs end_x"),
])
def test_touch_checks(bridge, params, message):
    with pytest.raises(DroidError, match=message):
        droidcmds.touch(params)
    assert not bridge.calls


def test_touch_scales_image_coordinates(bridge):
    droidcmds.touch({"x": 100, "y": 50, "scale": 0.5, "origin_x": 10, "origin_y": 20})
    op, args = bridge.calls[0]
    assert op == "gesture" and args["strokes"][0]["points"] == [[210, 120]]


def test_touch_gestures(bridge):
    droidcmds.touch({"action": "drag", "x": 1, "y": 2, "end_x": 30, "end_y": 40})
    drag = bridge.calls[-1][1]["strokes"]
    assert drag[0]["points"] == [[1, 2], [1, 2], [30, 40]] and drag[0]["duration_ms"] == 1500
    droidcmds.touch({"action": "double", "x": 5, "y": 6})
    double = bridge.calls[-1][1]["strokes"]
    assert len(double) == 2 and double[1]["start_ms"] > double[0]["duration_ms"]
    bridge.answers["center"] = {"x": 70, "y": 80}
    out = droidcmds.touch({"ref": 4, "action": "long"})
    assert out["x"] == 70 and bridge.calls[-1][1]["strokes"][0]["duration_ms"] == 800


def test_keyboard(bridge):
    with pytest.raises(DroidError, match="give text or keys"):
        droidcmds.keyboard({})
    with pytest.raises(DroidError, match="keys must be"):
        droidcmds.keyboard({"keys": "ctrl+c"})
    droidcmds.keyboard({"keys": "Delete"})
    droidcmds.keyboard({"text": "你好"})
    assert bridge.calls == [("key", {"key": "backspace"}), ("type", {"text": "你好"})]


def test_find_needs_a_criterion(bridge):
    with pytest.raises(DroidError, match="give text, desc, id or class_name"):
        droidcmds.find({"package": "com.x"})
    droidcmds.find({"text": "发送", "max": 99999})
    assert bridge.calls[0][1] == {"text": "发送", "max": droidcmds.MAX_NODES, "budget_ms": 20000}


def test_act_checks(bridge):
    with pytest.raises(DroidError, match="action must be"):
        droidcmds.act({"ref": 1, "action": "explode"})
    with pytest.raises(DroidError, match="set_text needs text"):
        droidcmds.act({"ref": 1, "action": "set_text"})
    droidcmds.act({"ref": 1, "action": "set_text", "text": "hi"})
    assert bridge.calls[-1] == ("act", {"ref": 1, "action": "set_text", "text": "hi"})


def test_wait_polls_until_found_or_timeout(bridge):
    seen = iter([[], [], [{"text": "OK"}]])
    bridge.answers["find"] = lambda args: {"nodes": [{"ref": 9, "text": "OK"}]} if args.get("add") \
        else {"nodes": next(seen)}
    clock = iter(range(100))
    out = droidcmds.wait({"text": "OK"}, clock=lambda: next(clock), sleep=lambda s: None)
    assert out["ok"] and out["checks"] == 3 and out["element"] == {"ref": 9, "text": "OK"}
    assert out["matched"] == {"kind": "element", "ref": 9, "text": "OK"} and out["gone"] is False
    bridge.answers["find"] = {"nodes": [{"ref": 1}]}
    clock = iter(range(0, 100000, 1000))
    with pytest.raises(DroidError, match=r"timed out after \d+ ms waiting for element .* to disappear"):
        droidcmds.wait({"text": "OK", "gone": True, "timeout_ms": 2000},
                       clock=lambda: next(clock) / 1000, sleep=lambda s: None)


def test_capture_area_and_save(bridge, tmp_path):
    jpeg = b"\xff\xd8fake"
    bridge.answers["screenshot"] = lambda args: {"data_b64": base64.b64encode(jpeg).decode(),
                                                 "width": 10, "height": 10, "area": args.get("area")}
    with pytest.raises(DroidError, match="an area needs"):
        droidcmds.capture({"x": 5})
    out = droidcmds.capture({"x": 1, "y": 2, "width": 30, "height": 40,
                             "save_path": str(tmp_path / "s.jpg")})
    assert (tmp_path / "s.jpg").read_bytes() == jpeg and "data_b64" not in out
    assert bridge.calls[-1][1]["area"] == {"x": 1, "y": 2, "width": 30, "height": 40}
    assert bridge.calls[-1][1].get("grid") is None


def test_capture_grid_uses_phone_density(bridge, monkeypatch, tmp_path):
    bridge.answers["info"] = {"screen": {"width": 1080, "height": 2400, "density_dpi": 440}}
    bridge.answers["screenshot"] = lambda args: {"data_b64": "", "scale": 1.0}
    out = droidcmds.capture({"grid": "lines"})
    sent = bridge.calls[-1][1]["grid"]
    assert sent == {"cell": sent["cell"], "cols": 9, "rows": sent["rows"]}      # old plan, unchanged
    assert out["grid"]["cols"] == 9 and out["grid"]["labels"].startswith("A1-")
    droidcmds.capture({"grid": "lines", "x": 900, "y": 0, "width": 500, "height": 300})
    assert bridge.calls[-1][1]["grid"]["cols"] * bridge.calls[-1][1]["grid"]["cell"] >= 180
    out = droidcmds.capture({})                                     # default: labelled points
    sent = bridge.calls[-1][1]["grid"]
    assert sent["mode"] == "points" and (sent["width"], sent["height"]) == (1080, 2400)
    assert sent["points"] and sent["labels"][0][4] == "200,200" and "xs" not in sent
    assert out["grid"]["mode"] == "points" and out["grid"]["step_x"] == 200
    with pytest.raises(DroidError, match="not both"):
        droidcmds.capture({"grid_step": 100, "grid_cols": 4})
    assert "grid" not in droidcmds.capture({"grid": False})
    assert out["image_id"].startswith("cap-") and "data_b64" not in out     # held in memory
    assert droidcmds.capture({"image_id": out["image_id"]})["scale"] == 1.0
    assert "data_b64" in droidcmds.capture({"inline": True})


def test_app_and_clipboard_checks(bridge):
    with pytest.raises(DroidError):
        droidcmds.app_start({})
    with pytest.raises(DroidError):
        droidcmds.clipboard_set({"text": 5})
    droidcmds.app_start({"uri": "https://example.com"})
    assert bridge.calls[-1] == ("launch", {"uri": "https://example.com"})


# --- pairing and accounts ---------------------------------------------------------

def test_accounts_tokens_and_forget(state):
    state.mkdir()
    droidapp.setup(str(state))
    assert droidapp.accounts() == []          # nothing saved yet: no account shown
    assert "error" in droidapp.save_token("", "nope")
    assert droidapp.save_token("", TOKEN) == {"saved": True}
    assert droidapp.save_token("work", TOKEN) == {"saved": True}
    names = [(a["name"], a["sdk_token"]) for a in droidapp.accounts()]
    assert names == [("main", True), ("work", True)]
    config.save_json(config.PAIRING_FILE, {"access_token": "a"}, state)
    assert droidapp.forget("") == {"forgotten": True}
    assert config.load_json(config.PAIRING_FILE, state) is None


def test_import_file_takes_token_and_pairing(state):
    state.mkdir()
    droidapp.setup(str(state))
    record = {"access_token": "a", "refresh_token": "r", "access_token_saved_at": 1,
              "node_id": "gadget-928b24", "pairing_id": "p1"}
    assert "error" in droidapp.import_file("", "hello")
    assert "error" in droidapp.import_file("", json.dumps({"access_token": "a"}))
    assert droidapp.import_file("", "\ufeff" + TOKEN + "\r\n") == {"imported": "token"}
    assert droidapp.import_file("", json.dumps(record)) == {"imported": "pairing", "node_id": "gadget-928b24"}
    assert config.load_json(config.PAIRING_FILE, state) == record
    assert droidapp.import_file("", json.dumps(record))["imported"] == "pairing"   # the same one again
    assert droidapp.import_file("", json.dumps({**record, "pairing_id": "p2"})) == {"error": "already paired"}
    assert droidapp.accounts()[0]["sdk_token"] is True


def test_export_pairing_and_token_round_trip(state):
    state.mkdir()
    droidapp.setup(str(state))
    record = {"access_token": "a", "refresh_token": "r", "access_token_saved_at": 1,
              "node_id": "gadget-928b24", "pairing_id": "p1"}
    assert droidapp.import_file("", json.dumps(record))["imported"] == "pairing"
    assert droidapp.import_file("", TOKEN)["imported"] == "token"

    pairing = droidapp.export_file("", "pairing")
    token = droidapp.export_file("", "token")
    assert pairing["filename"] == "pairing.json"
    assert json.loads(pairing["text"]) == record
    assert token == {"filename": "sdk_token", "mime": "text/plain", "text": TOKEN + "\n"}
    assert droidapp.import_file("copy", pairing["text"])["imported"] == "pairing"
    assert droidapp.import_file("copy", token["text"])["imported"] == "token"
    assert droidapp.export_file("", "unknown")["error"]


def test_pair_start_needs_token_and_runs_setup(state, bridge):
    state.mkdir()
    droidapp.setup(str(state))
    assert "no SDK token" in droidapp.pair_start()["error"]
    droidapp.save_token("", TOKEN)
    ready = droidapp.pair_start()
    try:
        assert ready["name"].startswith("MuseGadget-") and ready["node_id"].endswith(ready["serial"].lower())
        assert droidapp.pair_status()["phase"] == "waiting"
        droidapp.pair_mtu(185)
        assert droidapp._current()[1].mtu() == 185
        answers = droidapp.pair_mg_control(bytes([10]))
        assert base64.b64decode(answers[1])[0] == 16
        assert droidapp.pair_mg_control(bytes([3])) == []
        assert droidapp.pair_confirm() is False      # nothing to confirm yet
    finally:
        droidapp.pair_stop()
    assert droidapp.pair_status() == {"phase": "idle"}
    config.save_json(config.PAIRING_FILE, {"access_token": "a"}, state)
    assert droidapp.pair_start() == {"error": "already paired"}


def test_transport_sends_through_bridge(bridge):
    transport = droidapp._Transport()
    transport.send_packets([b"\x01\x02"])
    transport.disconnect(0.3)
    assert bridge.calls == [("ble_notify", {"packets": ["AQI="]}),
                            ("ble_disconnect", {"delay_ms": 300})]


def test_run_needs_a_pairing(state):
    state.mkdir()
    droidapp.setup(str(state))
    assert droidapp.run("phone") == {"error": "not paired"}
    assert droidapp.running() is False


def test_run_works_on_a_thread_without_a_loop(state, monkeypatch):
    """The app calls run() from its service thread, which has no current event loop."""
    import asyncio
    import threading
    from musegadget import service

    class FakeService:
        def __init__(self, **kwargs):
            self.done = asyncio.Event()

        async def run(self):
            await self.done.wait()

        def stop(self):
            self.done.set()

    monkeypatch.setattr(service, "Service", FakeService)
    monkeypatch.setattr(config, "pairing_problem", lambda data: None)
    monkeypatch.setattr(droidapp.identity, "load_or_create", lambda d: None)
    state.mkdir()
    (state / config.PAIRING_FILE).write_text("{}")
    droidapp.setup(str(state))
    result = {}
    worker = threading.Thread(target=lambda: result.update(droidapp.run("phone")))
    worker.start()
    for _ in range(200):
        if droidapp.running():
            break
        worker.join(0.01)
    droidapp.stop()
    worker.join(5)
    assert result == {"stopped": True}


def _self_signed_pem() -> str:
    import datetime
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Test Root")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(1)
            .not_valid_before(now).not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    return cert.public_bytes(serialization.Encoding.PEM).decode()


def test_android_roots_load_from_pem_files(tmp_path):
    import ssl
    from musegadget import tls
    (tmp_path / "a1b2c3d4.0").write_text("Certificate:\n  text dump\n" + _self_signed_pem())
    (tmp_path / "junk").write_text("nothing")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    assert tls._load_android_roots(context, (str(tmp_path), "/missing")) == 1
    assert context.cert_store_stats()["x509_ca"] == 1


def test_device_names(state):
    droidapp.setup(str(state))
    assert droidapp.device()["saved"] == {}
    assert "error" in droidapp.save_device(model_name="手机")
    assert droidapp.save_device("我的手机", "", "Pixel 8") == {"saved": {"display_name": "我的手机",
                                                                       "model_name": "Pixel 8"}}
    assert droidapp.device()["saved"]["model_name"] == "Pixel 8"


# --- staying online and updating ------------------------------------------------

def test_apk_update_checks_and_downloads(state, tmp_path, monkeypatch):
    from tests.test_updater import fake_get
    state.mkdir()
    droidapp.setup(str(state))
    monkeypatch.setattr(droidapp, "__version__", "0.1.0")
    apk = b"PK-apk-bytes"
    get = fake_get(apk, tag="v0.3.0", asset=droidapp.APK_ASSET)
    out = droidapp.apk_update(str(tmp_path), get=get)
    assert out["newer"] is True and "path" not in out
    out = droidapp.apk_update(str(tmp_path), download=True, get=get)
    assert open(out["path"], "rb").read() == apk
    assert "error" in droidapp.apk_update(str(tmp_path), get=fake_get(apk, asset="other.zip"))
    monkeypatch.setattr(droidapp, "__version__", "0.3.0")
    assert droidapp.apk_update(str(tmp_path), download=True, get=get) == {
        "current": "0.3.0", "latest": "0.3.0", "newer": False, "notes": "改进"}


def test_poke_cuts_a_retry_wait_short():
    import asyncio
    import time
    from musegadget.service import Service

    service = Service.__new__(Service)
    service._stop, service._poke = asyncio.Event(), asyncio.Event()

    async def go():
        asyncio.get_running_loop().call_later(0.05, service.poke)
        started = time.monotonic()
        await service._sleep(5)
        return time.monotonic() - started
    assert asyncio.run(go()) < 1


def test_apk_asset_follows_the_process_bitness():
    assert droidapp.apk_asset(8) == "muse-gadget-android.apk"
    assert droidapp.apk_asset(4) == "muse-gadget-android-armv7.apk"
    assert droidapp.apk_asset() in (droidapp.APK_ASSET, droidapp.APK_ASSET_32)


def test_set_primary_writes_primary_txt(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(droidapp, "accounts", lambda: [
        {"name": "main", "paired": True}, {"name": "b", "paired": True}, {"name": "c", "paired": False}])
    assert droidapp.set_primary("b") == {"primary": "b"}
    assert config.primary_account(tmp_path) == "b"
    assert droidapp.set_primary("")["primary"] == "main"
    assert droidapp.set_primary("c") == {"error": "not paired"}
    assert "error" in droidapp.set_primary("zz")
    assert config.primary_account(tmp_path) == "main"


def test_delete_account_uses_transfer_delete(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "state_dir", lambda: tmp_path)
    seen = []
    monkeypatch.setattr(droidapp.transfer, "delete", lambda name, root: seen.append((name, root)) or {"deleted": name})
    assert droidapp.delete_account("b") == {"deleted": "b"}
    assert droidapp.delete_account("") == {"deleted": "main"}
    assert seen == [("b", tmp_path), ("main", tmp_path)]


def test_host_detects_android_on_python_3_11(monkeypatch):
    """Chaquopy's Python 3.11 (32-bit APK) reports sys.platform == "linux"."""
    import importlib
    import sys as _sys
    from musegadget import host as _host
    monkeypatch.setattr(_sys, "platform", "linux")
    monkeypatch.setenv("ANDROID_ROOT", "/system")
    monkeypatch.setenv("ANDROID_DATA", "/data")
    assert importlib.reload(_host).ANDROID is True
    monkeypatch.delenv("ANDROID_ROOT")
    monkeypatch.delenv("ANDROID_DATA")
    if not hasattr(_sys, "getandroidapilevel"):
        assert importlib.reload(_host).ANDROID is False
    monkeypatch.undo()
    importlib.reload(_host)


def test_deleted_main_account_is_not_listed(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "state_dir", lambda: tmp_path)
    assert droidapp.accounts() == []                                  # fresh install
    (tmp_path / config.ACCOUNTS_DIR / "empty").mkdir(parents=True)
    assert droidapp.accounts() == []                                  # a bare folder is no account
    from token_wizard import save_token
    save_token(tmp_path / config.ACCOUNTS_DIR / "longwang6", TOKEN)
    assert [a["name"] for a in droidapp.accounts()] == ["longwang6"]  # main empty: hidden


def test_clear_log(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "state_dir", lambda: tmp_path)
    (tmp_path / droidapp.LOG_FILE).write_text("x" * 100)
    (tmp_path / (droidapp.LOG_FILE + ".1")).write_text("y" * 50)
    r = droidapp.clear_log()
    assert r["cleared"] and r["freed_bytes"] >= 150
    assert not (tmp_path / (droidapp.LOG_FILE + ".1")).exists()
    assert (tmp_path / droidapp.LOG_FILE).stat().st_size < 100


def test_redact_removes_tokens_and_proxy_credentials():
    text = ("Authorization: Bearer abcdefgh12345678 sdk mgst_" + "B" * 43 + "\n"
            "proxy http://bob:pa55word@10.0.0.2:8080 socks5://u:p@h:1080\n"
            '{"access_token": "at-123", "refresh_token": "rt-456"} token=xyz\n'
            "secret " + "a1b2c3d4" * 5 + " jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.c2lnbmF0dXJl\n"
            "[12:00:01] musegadget.service: connected path /storage/emulated/0/Android/data/x")
    out = droidapp.redact(text)
    for secret in ("abcdefgh12345678", "B" * 43, "bob", "pa55word", "u:p@", "at-123", "rt-456",
                   "xyz", "a1b2c3d4" * 5, "eyJhbGci"):
        assert secret not in out
    assert "10.0.0.2:8080" in out and "http://***:***@" in out      # host kept, user:pass gone
    assert "[12:00:01] musegadget.service: connected" in out          # ordinary lines kept
    assert "/storage/emulated/0/Android/data/x" in out                # paths are not secrets
    assert droidapp.redact("") == ""


def test_export_log_joins_rotations_and_redacts(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setattr(config, "state_dir", lambda: state)
    (state / (droidapp.LOG_FILE + ".2")).write_text("oldest\n")
    (state / (droidapp.LOG_FILE + ".1")).write_text("older token=" + TOKEN + "\n")
    (state / droidapp.LOG_FILE).write_text("newest http://a:b@proxy:3128\n")
    r = droidapp.export_log(str(tmp_path / "out"), summary='{"refresh_token": "zzz9"}')
    path = r["path"]
    assert path.endswith(".txt") and "muse-gadget-log-" in path
    body = open(path, encoding="utf-8").read()
    assert body.index("oldest") < body.index("older") < body.index("newest")
    assert TOKEN not in body and "a:b@" not in body and "zzz9" not in body
    assert "proxy:3128" in body and "自检" in body
    blocked = tmp_path / "file"
    blocked.write_text("")
    assert "error" in droidapp.export_log(str(blocked / "sub"))       # not a folder: error, no raise


class _FakeSock:
    def close(self):
        pass


def _rows(result):
    return {r["key"]: r for r in result["rows"]}


@pytest.fixture(autouse=True)
def _no_env_proxy(monkeypatch):
    for name in ("https_proxy", "HTTPS_PROXY"):
        monkeypatch.delenv(name, raising=False)


def test_self_check_rows_without_proxy(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "state_dir", lambda: tmp_path)
    calls = []
    monkeypatch.setattr(droidapp.socket, "create_connection", lambda *a, **k: calls.append(a) or _FakeSock())
    phone = {"accessibility_connected": True, "battery_unrestricted": False, "all_files": True,
             "sdk": 33, "notifications": False, "screenshot_available": False,
             "projection_granted": True, "projection_alive": False}
    r = droidapp.self_check(json.dumps(phone), "")
    rows = _rows(r)
    assert not calls                                                   # no proxy: nothing contacted
    assert rows["accessibility"]["level"] == "ok" and rows["accessibility"]["hint"] == ""
    assert rows["battery"]["level"] == "warn" and rows["battery"]["fix"] == "battery"
    assert rows["notifications"]["level"] == "warn"
    assert rows["proxy"]["level"] == "ok"
    assert rows["accounts"]["level"] == "bad"                          # no account yet
    assert "失效" in rows["screenshots"]["detail"]
    assert r["level"] == "bad"
    old = _rows(droidapp.self_check({"accessibility_enabled": True, "sdk": 28}, ""))
    assert "notifications" not in old and "storage" not in old         # 13+ only; absent key
    assert old["accessibility"]["level"] == "bad"


def test_self_check_tcp_connects_to_the_proxy(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "state_dir", lambda: tmp_path)
    seen = []

    def connect(address, timeout=None):
        seen.append((address, timeout))
        if address[0] == "bad.example":
            raise ConnectionRefusedError("no")
        return _FakeSock()
    monkeypatch.setattr(droidapp.socket, "create_connection", connect)
    ok = _rows(droidapp.self_check({}, "http://user:pw@good.example:3128"))["proxy"]
    assert ok["level"] == "ok" and seen == [(("good.example", 3128), droidapp.PROXY_TIMEOUT_S)]
    assert "pw" not in json.dumps(ok)
    bad = _rows(droidapp.self_check({}, "socks5://bad.example:1080"))["proxy"]
    assert bad["level"] == "bad" and bad["fix"] == "proxy"
    mixed = _rows(droidapp.self_check({}, "bad.example:1, good.example:2"))["proxy"]
    assert mixed["level"] == "warn"
    assert _rows(droidapp.self_check({}, "ftp://x:1"))["proxy"]["level"] == "bad"   # unusable


def test_self_check_counts_online_accounts(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(droidapp, "status", lambda: {"running": True, "accounts": [{"name": "a"}, {"name": "b"}],
                                                     "online": ["a"]})
    row = _rows(droidapp.self_check({}, ""))["accounts"]
    assert row["level"] == "warn" and row["detail"].startswith("1/2")
    monkeypatch.setattr(droidapp, "status", lambda: {"running": True, "accounts": [{"name": "a"}], "online": ["a"]})
    assert _rows(droidapp.self_check({}, ""))["accounts"]["level"] == "ok"


def _fake_daemon(state, monkeypatch, on_load=None, after_stop=None):
    import asyncio
    from musegadget import service

    class FakeService:
        ran = False

        def __init__(self, **kwargs):
            self.done = asyncio.Event()

        async def run(self):
            FakeService.ran = True
            await self.done.wait()
            if after_stop:
                after_stop()

        def stop(self):
            self.done.set()

    monkeypatch.setattr(service, "Service", FakeService)
    monkeypatch.setattr(config, "pairing_problem", lambda data: None)
    monkeypatch.setattr(droidapp.identity, "load_or_create", lambda d: on_load() if on_load else None)
    state.mkdir()
    (state / config.PAIRING_FILE).write_text("{}")
    droidapp.setup(str(state))
    return FakeService


def test_stop_while_run_is_starting_keeps_it_offline(state, monkeypatch):
    """stop() before run() has a loop (the app's 重启守护 / service destroyed during start):
    that run must not go online afterwards beside the next one."""
    fake = _fake_daemon(state, monkeypatch, on_load=droidapp.stop)
    assert droidapp.run("phone") == {"stopped": True}
    assert fake.ran is False and droidapp.running() is False
    # The next run (the restart) is not affected by the earlier stop.
    import threading
    monkeypatch.setattr(droidapp.identity, "load_or_create", lambda d: None)
    result = {}
    worker = threading.Thread(target=lambda: result.update(droidapp.run("phone")))
    worker.start()
    for _ in range(200):
        if droidapp.running():
            break
        worker.join(0.01)
    assert droidapp.running() is True
    droidapp.stop()
    worker.join(5)
    assert result == {"stopped": True} and fake.ran is True


def test_an_ending_run_leaves_a_newer_runs_entry(state, monkeypatch):
    """The old run's cleanup must not clear the entry a newer run registered meanwhile,
    or stop() / network_up() could no longer reach the newer one."""
    import threading
    newer = object()
    fake = _fake_daemon(state, monkeypatch,
                        after_stop=lambda: droidapp._run.update(loop=newer, services=[]))
    worker = threading.Thread(target=lambda: droidapp.run("phone"))
    worker.start()
    for _ in range(200):
        if droidapp.running():
            break
        worker.join(0.01)
    droidapp.stop()
    worker.join(5)
    try:
        assert fake.ran and droidapp._run.get("loop") is newer
    finally:
        droidapp._run.clear()


def test_redact_quoted_values_and_base64_with_a_leading_slash():
    out = droidapp.redact('password="hello world" next \'secret\': \'a b\', "token": "" end')
    assert "hello" not in out and "world" not in out and "a b" not in out
    assert 'password="***" next' in out and "'secret': '***'," in out and out.endswith("end")
    b64 = "/9j/4AAQSkZJRgABAQAAAQABAAD2wBDAAgGBgcGBQgHBwc1234"
    assert b64 not in droidapp.redact("key " + b64)
    path = "/storage/emulated/0/Download/muse-gadget-log-20261221-152100"
    assert droidapp.redact("saved " + path + ".txt") == "saved " + path + ".txt"


def test_kotlin_apk_asset_matches_python_and_never_calls_python():
    from pathlib import Path
    hub = Path(__file__).resolve().parents[1] / "android/app/src/main/java/com/musegadget/hub"
    src = (hub / "ApkUpdate.kt").read_text(encoding="utf-8")
    start = src.index("fun assetName()")
    body = src[start:src.index("\n\n", start)]
    assert "Py." not in body                       # runs on the main thread and in InstallReceiver
    assert f'"{droidapp.APK_ASSET_32}"' in body and f'"{droidapp.APK_ASSET}"' in body
    assert "is64Bit()" in body
    assert droidapp.apk_asset(4) == droidapp.APK_ASSET_32 and droidapp.apk_asset(8) == droidapp.APK_ASSET


def test_android_pinch_two_fingers_around_the_point(bridge):
    bridge.answers["info"] = {"screen": {"width": 1080, "height": 2400}}
    bridge.answers["fingers"] = {"done": True, "fingers": 2, "slices": 3}
    out = droidcmds.touch({"action": "pinch", "x": 540, "y": 1200, "scale_factor": 2,
                           "check_foreground": False})
    op, args = [c for c in bridge.calls if c[0] == "fingers"][0]
    a, b = args["fingers"]
    assert a[0][0] == 0 and a[-1][0] == 60 + 500 + 120
    assert a[0][1] < 540 < b[0][1] and a[0][2] < 1200 < b[0][2]
    assert abs((540 - a[-1][1]) - 2 * (540 - a[0][1])) <= 1       # twice as far apart
    assert out["pinched"] == 2 and out["fingers"] == 2 and "note" not in out
    out = droidcmds.touch({"action": "pinch", "x": 540, "y": 1200, "scale_factor": 0.5,
                           "check_foreground": False})
    a, _ = bridge.calls[-1][1]["fingers"]
    assert 540 - a[-1][1] < 540 - a[0][1]                            # closer together
    out = droidcmds.touch({"action": "pinch", "x": 270, "y": 600, "scale": 0.5,
                           "check_foreground": False})
    assert "scale_factor" in out["note"]
    a, b = bridge.calls[-1][1]["fingers"]
    assert (a[0][1] + b[0][1]) // 2 == 540                           # image pixels / scale


def test_android_multi_fingers_keep_their_timing(bridge):
    bridge.answers["fingers"] = {"done": True, "fingers": 2, "slices": 2}
    droidcmds.touch({"action": "multi", "check_foreground": False, "fingers": [
        [{"x": 100, "y": 100, "t_ms": 0}, {"x": 100, "y": 100, "t_ms": 800}],
        [[300, 300, 200], [500, 300, 600]]]})
    assert bridge.calls[-1] == ("fingers", {"fingers": [[[0, 100, 100], [800, 100, 100]],
                                                        [[200, 300, 300], [600, 500, 300]]]})
    with pytest.raises(DroidError, match="go back"):
        droidcmds.touch({"action": "multi", "check_foreground": False,
                         "fingers": [[[0, 0, 500], [0, 0, 100]]]})
    with pytest.raises(DroidError, match="fingers is required"):
        droidcmds.touch({"action": "multi", "check_foreground": False})
    with pytest.raises(DroidError, match="at most 10"):
        droidcmds.touch({"action": "multi", "check_foreground": False,
                         "fingers": [[[0, 0, 0]]] * 11})


def test_media_keys_on_every_platform(bridge):
    from musegadget import focusguard
    from musegadget.platforms.linux import xinput
    from musegadget.platforms.windows import uia
    assert focusguard.media_key("VolumeUp") == "volume_up" and focusguard.media_key("ctrl+s") == ""
    assert focusguard.all_media(["mute", "play_pause"]) and not focusguard.all_media(["mute", "enter"])
    assert uia.parse_key_combo("volume_up") == [0xAF] and uia.parse_key_combo("playpause") == [0xB3]
    assert 0xAF in uia.EXTENDED_VKS
    pytest.importorskip("Xlib")
    assert xinput.key_keysym("mute") == xinput.key_keysym("XF86AudioMute") != 0
    # Android: no typing check (no "windows" lookup needed), canonical name sent.
    bridge.answers["key"] = {"done": True, "volume": 5, "volume_max": 15}
    out = droidcmds.keyboard({"keys": "VolumeUp"})
    assert bridge.calls[-1] == ("key", {"key": "volume_up"}) and out["volume"] == 5
