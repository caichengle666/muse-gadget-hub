"""rc6, Android: refs that survive relayout and find_text (A1, L7), ui.wait parity with
Windows (A2/L2, L10), ui.act's result (A5), BLE advertising vs stop (A3), the pairing
flags per process (A4), importing an older pairing with force (A6) and the link
lines of removed accounts (A7). Kotlin is checked at the source (no Android runtime here)."""
import itertools
import json
import re
from pathlib import Path

import pytest

from musegadget import config, control, linkstatus
from musegadget.platforms.android import droid, droidapp, droidcmds
from musegadget.platforms.android.droid import DroidError

HUB = Path(__file__).resolve().parents[1] / "android/app/src/main/java/com/musegadget/hub"
TOKEN = "mgst_" + "A" * 43


class FakeBridge:
    def __init__(self):
        self.calls = []
        self.answers = {"windows": {"windows": []}}

    def __call__(self, op, args):
        self.calls.append((op, args))
        answer = self.answers.get(op, {"ok": True})
        return answer(args) if callable(answer) else answer


@pytest.fixture
def bridge():
    fake = FakeBridge()
    droid.use(fake)
    yield fake
    droid.use(None)


def ops(bridge, name):
    return [args for op, args in bridge.calls if op == name]


def fake_clock(step=0.25):
    t = [0.0]

    def clock():
        t[0] += step
        return t[0]
    return clock


def kotlin(name: str) -> str:
    return (HUB / name).read_text(encoding="utf-8")


def body(source: str, signature: str) -> str:
    """The text of one Kotlin function (up to the next top-level member)."""
    start = source.index(signature)
    rest = source[start + len(signature):]
    end = re.search(r"\n    (?:@Synchronized\n    )?(?:private |internal )?fun |\n    companion object", rest)
    return rest[:end.start()] if end else rest


# -- A1: position only for a tap; editable text never compared -------------------

def test_nodes_checks_position_only_for_taps():
    src = kotlin("Nodes.kt")
    checked = body(src, "fun checked(")
    assert "byPosition: Boolean = false" in checked
    assert "if (byPosition) moved(n, k)" in checked
    assert "!editable(n, k)" in checked
    assert "n.isEditable" in body(src, "private fun editable(")
    assert "checked(ref, staleOk, byPosition = true)" in body(src, "fun center(")
    act = kotlin("MuseAccessibility.kt")
    # The node actions check without position; the click's tap fallback checks it first.
    assert "byPosition" not in body(act, "fun act(")
    fallback = act[act.index("if (r.isEmpty) false else {"):act.index('via = "gesture"')]
    assert "nodes.checkPosition(ref, staleOk)" in fallback


# -- L7: find_text adds refs, wait polls keep them -----------------------------------

def test_kotlin_find_has_an_add_mode():
    find = body(kotlin("Nodes.kt"), "fun find(")
    assert 'a.optBoolean("add", false)' in find
    assert "if (keepRefs && !addRefs) reset()" in find


def test_find_text_adds_to_the_refs_held(bridge):
    bridge.answers["find"] = {"nodes": [{"ref": 4, "text": "发送", "can": "click", "bounds": [0, 0, 9, 9]}]}
    droidcmds.act({"find_text": "发送"})
    assert ops(bridge, "find")[-1]["add"] is True
    assert "keep" not in ops(bridge, "find")[-1]


def test_wait_polls_without_refs_and_hands_one_out_for_the_hit(bridge):
    seen = iter([[], [{"text": "OK"}]])

    def find(args):
        if args.get("add"):
            return {"nodes": [{"ref": 12, "text": "OK"}]}
        return {"nodes": next(seen)}
    bridge.answers["find"] = find
    out = droidcmds.wait({"text": "OK"}, clock=fake_clock(), sleep=lambda s: None)
    polls = ops(bridge, "find")
    assert [p.get("keep") for p in polls[:2]] == [False, False] and "add" not in polls[0]
    assert polls[-1] == {"max": 1, "add": True, "text": "OK"}
    assert out["element"] == {"ref": 12, "text": "OK"}


def test_wait_keeps_polling_when_the_hit_left_before_its_ref(bridge):
    seen = iter([[{"text": "OK"}], [{"text": "OK"}]])
    adds = iter([[], [{"ref": 3, "text": "OK"}]])
    bridge.answers["find"] = lambda a: {"nodes": next(adds) if a.get("add") else next(seen)}
    out = droidcmds.wait({"text": "OK"}, clock=fake_clock(), sleep=lambda s: None)
    assert out["element"]["ref"] == 3 and out["checks"] == 2


def test_gone_wait_never_hands_out_refs(bridge):
    seen = iter([[{"text": "OK"}], []])
    bridge.answers["find"] = lambda a: {"nodes": next(seen)}
    out = droidcmds.wait({"text": "OK", "gone": True}, clock=fake_clock(), sleep=lambda s: None)
    assert all(p.get("keep") is False for p in ops(bridge, "find"))
    assert out == {"ok": True, "waited_ms": out["waited_ms"], "gone": True, "checks": 2,
                   "was_present": True, "matched": {"kind": "element", "text": "OK"}}


# -- A2/L2: Windows' wording and result shape -----------------------------------------

def test_wait_timeout_is_an_error_worded_as_on_windows(bridge):
    bridge.answers["find"] = {"nodes": []}
    with pytest.raises(DroidError) as err:
        droidcmds.wait({"text": "OK", "timeout_ms": 1000}, clock=fake_clock(), sleep=lambda s: None)
    message = str(err.value)
    assert re.fullmatch(r"timed out after \d+ ms waiting for element \{'text': 'OK'\} to appear", message)


def test_wait_success_shape_matches_windows(bridge):
    bridge.answers["find"] = {"nodes": [{"ref": 2, "text": "OK", "class": "Button"}]}
    out = droidcmds.wait({"text": "OK"}, clock=fake_clock(), sleep=lambda s: None)
    assert out["ok"] is True and out["gone"] is False and isinstance(out["waited_ms"], int)
    assert out["element"] == {"ref": 2, "text": "OK", "class": "Button"}
    assert out["matched"] == {"kind": "element", "ref": 2, "text": "OK", "class": "Button"}
    assert "met" not in out


# -- L10: window alone ---------------------------------------------------------------

def windows_answer(*items):
    return {"windows": [{"id": i, "type": "app", "package": p, "title": t, "layer": 1,
                         "active": False, "bounds": [0, 0, 1, 1]} for i, p, t in items]}


def test_wait_window_alone_by_id_and_by_name(bridge):
    shown = iter([windows_answer(), windows_answer((5, "com.tencent.mm", "微信"))])
    bridge.answers["windows"] = lambda _a: next(shown)
    out = droidcmds.wait({"window": 5}, clock=fake_clock(), sleep=lambda s: None)
    assert out["window"]["id"] == 5 and out["matched"]["kind"] == "window"
    assert not ops(bridge, "find")
    bridge.answers["windows"] = windows_answer((5, "com.tencent.mm", "微信"))
    out = droidcmds.wait({"window": "微信"}, clock=fake_clock(), sleep=lambda s: None)
    assert out["window"]["package"] == "com.tencent.mm"


def test_wait_window_alone_gone_and_timeout(bridge):
    bridge.answers["windows"] = windows_answer((5, "com.x", "X"))
    with pytest.raises(DroidError, match=r"waiting for window \{'window': 'com.x'\} to disappear"):
        droidcmds.wait({"window": "com.x", "gone": True, "timeout_ms": 500},
                       clock=fake_clock(), sleep=lambda s: None)
    bridge.answers["windows"] = windows_answer()
    out = droidcmds.wait({"window": "com.x", "gone": True}, clock=fake_clock(), sleep=lambda s: None)
    assert out["matched"] == {"kind": "window", "window": "com.x"} and out["was_present"] is False


def test_wait_selector_in_a_named_window_that_is_not_open_yet(bridge):
    shown = itertools.chain([windows_answer()], itertools.repeat(windows_answer((8, "com.x", "X"))))
    bridge.answers["windows"] = lambda _a: next(shown)
    bridge.answers["find"] = {"nodes": [{"ref": 1, "text": "OK"}]}
    out = droidcmds.wait({"text": "OK", "window": "com.x"}, clock=fake_clock(), sleep=lambda s: None)
    assert ops(bridge, "find")[0]["window"] == 8 and out["element"]["ref"] == 1


def test_wait_without_any_condition_is_refused(bridge):
    with pytest.raises(DroidError, match="give text, desc, id or class_name"):
        droidcmds.wait({})


# -- A5: ui.act's result --------------------------------------------------------------

def test_act_result_names_the_action_and_element(bridge):
    bridge.answers["act"] = {"done": True, "via": "accessibility", "ref": 3, "snapshot": 2}
    out = droidcmds.act({"ref": 3, "action": "focus"})
    assert out["action"] == "focus" and out["element"] == {"ref": 3} and out["ref"] == 3
    node = {"ref": 4, "text": "发送", "can": "click", "bounds": [0, 0, 9, 9]}
    bridge.answers["find"] = {"nodes": [node]}
    bridge.answers["act"] = {"done": True, "via": "accessibility", "ref": 4, "snapshot": 2}
    out = droidcmds.act({"find_text": "发送"})
    assert out["action"] == "click" and out["element"] == node and out["node"] == node
    assert out["ref"] == 4 and out["snapshot"] == 2


# -- A3: rotate vs stop -----------------------------------------------------------------

def test_ble_rotate_cannot_outlive_stop():
    src = kotlin("GadgetBle.kt")
    assert "private val advLock = Any()" in src
    stop = body(src, "fun stop(")
    assert "synchronized(advLock)" in stop and "session++" in stop
    assert "main.removeCallbacks(it)" in stop and "stopAdvertising()" in stop
    start = body(src, "fun start(")
    assert "val mine = ++session" in start and "if (mine != session || server == null) return" in start
    assert "main.postDelayed(rotate" not in src
    assert "main.post { synchronized(advLock) { stopAdvertising() } }" in src


# -- A4: the pairing flags belong to the process -----------------------------------------

def test_pairing_flags_are_process_wide():
    src = kotlin("MainActivity.kt")
    companion = src[src.index("companion object {"):src.index("private lateinit var updateState")]
    for flag in ("pairing", "pairBusy", "pairCancelled"):
        assert f"@Volatile private var {flag} = false" in companion
        assert len(re.findall(rf"^    private var {flag}\b", src, re.M)) == 0


# -- A6: an older pairing, with force ----------------------------------------------------

def test_import_file_force_overwrites_newer_tokens(state):
    state.mkdir()
    droidapp.setup(str(state))
    newer = {"access_token": "a2", "refresh_token": "r2", "access_token_saved_at": 20,
             "node_id": "gadget-928b24", "pairing_id": "p1"}
    older = {**newer, "access_token": "a1", "refresh_token": "r1", "access_token_saved_at": 10}
    assert droidapp.import_file("", json.dumps(newer))["imported"] == "pairing"
    assert droidapp.import_file("", json.dumps(older)) == {
        "error": "this device already has newer tokens for this pairing"}
    assert droidapp.import_file("", json.dumps(older), True)["imported"] == "pairing"
    assert config.load_json(config.PAIRING_FILE, state)["access_token"] == "a1"


def test_android_import_translates_and_offers_overwrite():
    src = kotlin("MainActivity.kt")
    assert '"this device already has newer tokens for this pairing" ->' in src
    # 添加账号 › 导入 always makes a new account; 替换配对 confirms, then may overwrite newer tokens.
    assert 'Py.call("add_account", acct, list.toString(), force)' in src
    assert 'Py.call("replace_pairing"' in src and '"仍然覆盖"' in src
    assert "addAccount { importByPaste(it) }" in src


# -- A7: removed accounts leave the link lines -------------------------------------------

@pytest.fixture
def fresh_link():
    linkstatus.clear()
    yield
    linkstatus.clear()


def test_status_link_only_for_running_accounts(monkeypatch, fresh_link):
    linkstatus.step("main", "connect")
    linkstatus.step("old", "wait", "5s")
    monkeypatch.setattr(droidapp, "accounts", lambda: [])
    monkeypatch.setattr(control, "connected", lambda: {"main": False})
    monkeypatch.setattr(droidapp, "running", lambda: True)
    assert set(droidapp.status()["link"]) == {"main"}
    monkeypatch.setattr(droidapp, "running", lambda: False)
    assert droidapp.status()["link"] == {}


def test_forget_drops_the_link_entry(state, fresh_link):
    state.mkdir()
    droidapp.setup(str(state))
    assert droidapp.save_token("work", TOKEN) == {"saved": True}
    config.save_json(config.PAIRING_FILE, {"access_token": "a"}, config.account_dir("work", state))
    linkstatus.step("work", "connect")
    linkstatus.step("main", "connect")
    assert "error" not in droidapp.forget("work")
    assert linkstatus.get("work") is None and linkstatus.get("main") is not None
    linkstatus.forget("")           # "" is main
    assert linkstatus.snapshot() == {}


def test_android_add_account_never_overwrites(state):
    state.mkdir()
    droidapp.setup(str(state))
    record = {"access_token": "a", "refresh_token": "r", "access_token_saved_at": 1,
              "node_id": "gadget-928b24", "pairing_id": "p1"}
    assert droidapp.suggest_account() == {"name": ""}             # the first account is main
    done = droidapp.add_account("", json.dumps([json.dumps(record)]))
    assert done["results"][0]["imported"] == "pairing"
    assert droidapp.suggest_account() == {"name": "dev1"}
    again = droidapp.add_account("", json.dumps([json.dumps({**record, "pairing_id": "p2"})]))
    assert "already exists" in again["results"][0]["error"]
    other = {**record, "pairing_id": "p2", "node_id": "gadget-000001"}
    assert droidapp.replace_pairing("", json.dumps(other))["node_id"] == "gadget-000001"
