"""browser.*: against a small fake of Chrome's browser-level DevTools socket."""

import base64
import io
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from PIL import Image
from websockets.sync.server import serve

from musegadget import browser
from musegadget.browser import BrowserError

PROBE = "document.visibilityState + document.hasFocus()"


class FakeChrome:
    """One browser WebSocket with flattened page sessions; an HTTP side that
    only has /json/version (port mode); ``prompt`` plays the attach-mode
    Allow prompt: None allows, "deny" closes, "hang" never answers,
    "reject" refuses the handshake; ``delay`` holds the handshake."""

    def __init__(self):
        self.tabs = [{"id": "AAAA1111", "title": "Shop", "url": "https://shop.example/"},
                     {"id": "BBBB2222", "title": "Mail", "url": "https://mail.example/inbox"}]
        self.focused = "AAAA1111"
        self.calls, self.dialog, self.doc = [], None, 1
        self.locate = {"found": True, "visible": True, "x": 50, "y": 60,
                       "rect": {"x": 40, "y": 50, "width": 20, "height": 20},
                       "tag": "button#go", "text": "Go", "covered_by": None}
        self.value, self.navigate_to, self.click_opens = "", None, None
        self.sessions, self.conns, self.dials = {}, [], 0
        self.prompt, self.delay = None, 0.0
        self.ws = serve(self._ws, "127.0.0.1", 0, process_request=self._handshake)
        self.ws_port = self.ws.socket.getsockname()[1]
        self.ws_url = f"ws://127.0.0.1:{self.ws_port}/devtools/browser/abc"
        threading.Thread(target=self.ws.serve_forever, daemon=True).start()
        chrome = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path != "/json/version":
                    return self.send_error(404)
                data = json.dumps({"Browser": "Chrome/140.0", "webSocketDebuggerUrl": chrome.ws_url}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.http.server_address[1]
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def close(self):
        self.http.shutdown()
        self.ws.shutdown()

    def drop(self):
        """Chrome quit or the user revoked: close every connection."""
        for connection in self.conns:
            connection.close()
        self.sessions.clear()

    def _handshake(self, connection, request):
        self.dials += 1
        time.sleep(self.delay)
        if self.prompt == "reject":
            return connection.respond(403, "Forbidden\n")
        return None

    def _evaluate(self, expression):
        if expression == "location.href":
            return self.tabs[0]["url"]
        if expression.startswith("({url: location.href"):
            return {"url": self.tabs[0]["url"], "title": self.tabs[0]["title"], "ready": "complete"}
        if expression.startswith("window.__museDoc"):
            return self.doc
        if "const visible" in expression:
            if self.navigate_to:
                self.tabs[0]["url"] = self.navigate_to
            return self.locate
        if "document.activeElement" in expression:
            return self.value
        if expression.startswith("({x: scrollX"):
            return {"x": 0, "y": 300}
        if expression.startswith("({x: innerWidth"):
            return {"x": 400, "y": 300}
        if expression.startswith("({x: 0, y: 0, width: innerWidth"):
            return {"x": 0, "y": 0, "width": 800, "height": 600}
        if expression == "throw":
            raise ValueError("boom")
        if expression == "big":
            return "x" * (browser.MAX_RESULT_CHARS + 10)
        return {"echo": expression}

    def _ws(self, connection):
        self.conns.append(connection)
        for raw in connection:
            message = json.loads(raw)
            method, params, sid = message["method"], message.get("params", {}), message.get("sessionId")
            self.calls.append((method, params))
            if self.prompt == "deny":
                return connection.close()
            if self.prompt == "hang":
                continue
            tag = {"sessionId": sid} if sid else {}

            def send(body):
                connection.send(json.dumps({**body, **tag}))
            if sid and sid not in self.sessions:
                send({"id": message["id"], "error": {"code": -32001, "message": "Session with given id not found."}})
                continue
            try:
                result = self._answer(method, params, sid, send)
            except LookupError as exc:
                send({"id": message["id"], "error": {"code": -32000, "message": str(exc)}})
                continue
            if result is not None:
                send({"id": message["id"], "result": result})

    def _answer(self, method, params, sid, send):
        """The result, or None when the fake sends its own answer (or none)."""
        dialog_event = {"method": "Page.javascriptDialogOpening", "params": self.dialog}
        if method == "Browser.getVersion":
            return {"product": "Chrome/150.0"}
        if method == "Target.getTargets":
            return {"targetInfos": [{"targetId": t["id"], "type": "page", "title": t["title"], "url": t["url"]}
                                    for t in self.tabs] + [{"targetId": "sw", "type": "service_worker"}]}
        if method == "Target.attachToTarget":
            assert params["flatten"] is True
            new = f"S{len(self.sessions)}-{time.monotonic_ns()}"
            self.sessions[new] = params["targetId"]
            return {"sessionId": new}
        if method == "Target.createTarget":
            self.tabs.insert(0, {"id": f"NEW{len(self.tabs)}", "title": "", "url": params["url"]})
            return {"targetId": self.tabs[0]["id"]}
        if method == "Target.closeTarget":
            self.tabs = [t for t in self.tabs if t["id"] != params["targetId"]]
            return {"success": True}
        if method == "Target.activateTarget":
            self.focused = params["targetId"]
            return {}
        if method == "Page.enable" and self.dialog:
            send(dialog_event)
        elif method == "Runtime.evaluate":
            if params["expression"] == PROBE:
                focus = self.sessions[sid] == self.focused
                return {"result": {"type": "string", "value": "visibletrue" if focus else "hiddenfalse"}}
            if self.dialog:
                send(dialog_event)
                return None                     # a dialog blocks the page: no answer
            try:
                return {"result": {"type": "object", "value": self._evaluate(params["expression"])}}
            except ValueError:
                return {"result": {"type": "object"}, "exceptionDetails": {
                    "text": "Uncaught", "exception": {"description": "Error: boom"}}}
        elif method == "Page.navigate":
            if "bad" in params["url"]:
                return {"frameId": "f", "errorText": "net::ERR_NAME_NOT_RESOLVED"}
            self.tabs[0]["url"], self.doc = params["url"], self.doc + 1
            return {"frameId": "f", "loaderId": "l"}
        elif method == "Page.getNavigationHistory":
            return {"currentIndex": 0, "entries": [{"id": 7, "url": "a"}]}
        elif method == "Input.dispatchMouseEvent" and params["type"] == "mouseReleased" and self.click_opens:
            self.dialog, self.click_opens = self.click_opens, None
        elif method == "Input.insertText":
            self.value += params["text"]
        elif method == "Page.captureScreenshot":
            buffer = io.BytesIO()
            Image.new("RGB", (800, 600), (10, 120, 200)).save(buffer, "PNG")
            return {"data": base64.b64encode(buffer.getvalue()).decode()}
        elif method == "Page.handleJavaScriptDialog":
            if not self.dialog:
                raise LookupError("No dialog is showing")
            self.dialog = None
        return {}

    def active_port_file(self, root, port=None):
        """Write DevToolsActivePort as Chrome does, under a fake LOCALAPPDATA."""
        directory = root / "Google" / "Chrome" / "User Data"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "DevToolsActivePort").write_text(f"{port or self.ws_port}\n/devtools/browser/abc")


def _reset(endpoint):
    if browser._conn:
        browser._conn.close()
    browser._conn, browser._endpoint = None, endpoint
    browser._started_port = None


@pytest.fixture
def chrome():
    fake = FakeChrome()
    _reset(("port", fake.port))
    yield fake
    _reset(("port", browser.DEFAULT_PORT))
    fake.close()


@pytest.fixture
def user_chrome(chrome, tmp_path, monkeypatch):
    """The fake as the user's own Chrome with remote debugging on."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(browser, "LINUX", False)    # Windows layout (test_browser_linux has Linux's)
    chrome.active_port_file(tmp_path)
    return chrome


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_tabs_list_pick_open_close(chrome):
    listed = browser.tabs({})["tabs"]
    assert [t["title"] for t in listed] == ["Shop", "Mail"]     # pages only, focused first
    chrome.focused = "BBBB2222"
    targets = browser.connection()[0].targets()
    assert [t["title"] for t in targets] == ["Mail", "Shop"]
    assert browser.pick_tab(targets, "1")["id"] == "AAAA1111"
    assert browser.pick_tab(targets, "inbox")["id"] == "BBBB2222"
    assert browser.pick_tab(targets, "AAAA11")["id"] == "AAAA1111"
    with pytest.raises(BrowserError, match="no tab matching"):
        browser.pick_tab(targets, "nothing")
    opened = browser.tabs({"action": "open", "url": "example.org"})
    assert opened["opened"]["url"] == "https://example.org"
    closed = browser.tabs({"action": "close", "tab": "Mail"})
    assert closed["closed"]["id"] == "BBBB2222" and len(closed["tabs"]) == 2
    browser.tabs({"action": "activate", "tab": "Shop"})
    assert chrome.focused == "AAAA1111" and chrome.dials == 1     # one connection for all of it


def test_no_browser_says_to_start_one():
    _reset(("port", _free_port()))
    with pytest.raises(BrowserError, match="browser.start"):
        browser.tabs({})


def test_eval_returns_values_errors_and_cuts_big_results(chrome):
    assert browser.eval_js({"expression": "1+1"})["value"] == {"echo": "1+1"}
    with pytest.raises(BrowserError, match="Error: boom"):
        browser.eval_js({"expression": "throw"})
    big = browser.eval_js({"expression": "big"})
    assert big["truncated"] and len(big["value"]) == browser.MAX_RESULT_CHARS


def test_navigate_waits_for_the_new_document(chrome):
    state = browser.navigate({"url": "news.example"})
    assert state["url"] == "https://news.example" and state["ready"] == "complete"
    assert "timed_out" not in state
    with pytest.raises(BrowserError, match="ERR_NAME_NOT_RESOLVED"):
        browser.navigate({"url": "bad.example"})
    with pytest.raises(BrowserError, match="no page to go back"):
        browser.navigate({"history": "back"})
    with pytest.raises(BrowserError, match="url or history"):
        browser.navigate({})


def test_click_dispatches_trusted_events_at_the_element(chrome):
    chrome.navigate_to = "https://shop.example/cart"
    result = browser.page_input({"action": "click", "selector": "#go"})
    mouse = [p for m, p in chrome.calls if m == "Input.dispatchMouseEvent"]
    assert [m["type"] for m in mouse] == ["mouseMoved", "mousePressed", "mouseReleased"]
    assert mouse[1]["x"] == 50 and mouse[1]["y"] == 60 and mouse[1]["button"] == "left"
    assert result["target"]["tag"] == "button#go"
    assert result["navigated_to"] == "https://shop.example/cart"


def test_covered_or_missing_targets_are_reported(chrome):
    chrome.locate = {**chrome.locate, "covered_by": "div.modal"}
    with pytest.raises(BrowserError, match="covered by div.modal"):
        browser.page_input({"action": "click", "selector": "#go"})
    forced = browser.page_input({"action": "click", "selector": "#go", "force": True})
    assert forced["covered_by"] == "div.modal"
    chrome.locate = {"found": False}
    with pytest.raises(BrowserError, match="no element matches"):
        browser.page_input({"action": "click", "selector": "#nope"})


def test_type_verifies_and_keys_and_scroll(chrome):
    typed = browser.page_input({"action": "type", "selector": "#q", "text": "你好 world"})
    assert typed["typed"] == 8 and typed["verified"] is True
    browser.page_input({"action": "keys", "keys": "ctrl+a"})
    keys = [p for m, p in chrome.calls if m == "Input.dispatchKeyEvent"]
    assert [(k["type"], k["key"], k["modifiers"]) for k in keys] == [
        ("rawKeyDown", "Control", 2), ("rawKeyDown", "a", 2), ("keyUp", "a", 2), ("keyUp", "Control", 0)]
    scrolled = browser.page_input({"action": "scroll", "dy": 300})
    assert scrolled["scroll"] == {"x": 0, "y": 300}


def test_key_events_type_characters_only_without_ctrl():
    enter = browser.key_events("enter")
    assert enter[0]["text"] == "\r" and enter[0]["windowsVirtualKeyCode"] == 13
    shifted = browser.key_events("shift+a")
    assert shifted[1]["text"] == "A" and shifted[1]["modifiers"] == 8
    with pytest.raises(BrowserError):
        browser.key_events("hyper+x")


def test_screenshot_scales_against_css_pixels(chrome):
    shot = browser.screenshot({"max_width": 400})
    assert shot["width"] == 400 and shot["scale"] == 0.5
    assert Image.open(io.BytesIO(base64.b64decode(shot["data_b64"]))).size == (400, 300)


def test_dialog_blocks_commands_and_is_answered(chrome):
    chrome.dialog = {"type": "confirm", "message": "Leave?", "defaultPrompt": ""}
    with pytest.raises(browser.DialogOpen, match="confirm dialog"):
        browser.eval_js({"expression": "1"})
    answered = browser.dialog({"accept": False})
    assert answered["accepted"] is False and answered["answered"]["message"] == "Leave?"
    assert chrome.dialog is None
    assert browser.eval_js({"expression": "1"})["value"] == {"echo": "1"}    # the same session goes on
    with pytest.raises(BrowserError, match="no dialog"):
        browser.dialog({})
    browser._conn.pages["AAAA1111"].dialog = {"type": "alert"}     # closed while we missed it
    with pytest.raises(BrowserError, match="no dialog"):
        browser.dialog({})
    assert browser.eval_js({"expression": "4"})["value"] == {"echo": "4"}


def test_a_dialog_opened_by_the_click_is_reported_not_an_error(chrome):
    chrome.click_opens = {"type": "alert", "message": "Saved", "defaultPrompt": ""}
    result = browser.page_input({"action": "click", "x": 10, "y": 10})
    assert result["dialog"]["message"] == "Saved" and result["target"] == {"x": 10.0, "y": 10.0}


def test_start_reuses_a_listening_browser_or_launches_one(chrome, tmp_path, monkeypatch):
    started = browser.start({"port": chrome.port, "url": "example.org"})
    assert started["reused"] is True and started["mode"] == "port" and started["browser"] == "Chrome/150.0"
    assert ("Target.createTarget", {"url": "https://example.org"}) in chrome.calls
    assert browser.start({"port": chrome.port})["reused"] is True and chrome.dials == 1
    find_browser = browser.find_browser
    monkeypatch.setattr(browser.config, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(browser, "find_browser", lambda which: ("chrome", "C:/chrome.exe"))
    launched, port = [], _free_port()

    def spawn(args):
        launched.append(args)
        monkeypatch.setattr(browser, "version", lambda port: {"webSocketDebuggerUrl": chrome.ws_url})
    result = browser.start({"port": port, "url": "example.org"}, spawn=spawn, sleep=lambda s: None)
    assert result["reused"] is False and result["port"] == port and launched[0][-1] == "https://example.org"
    assert f"--user-data-dir={tmp_path / 'browser-profiles' / 'muse'}" in launched[0]
    assert not any("allow-origins" in a for a in launched[0])
    with pytest.raises(BrowserError, match="plain name"):
        browser.profile_dir("../x")
    monkeypatch.setattr(browser.shutil, "which", lambda name: None)
    with pytest.raises(BrowserError, match="not installed"):
        find_browser("edge", exists=lambda p: False)


def test_attach_reads_devtools_active_port_and_keeps_one_connection(user_chrome):
    started = browser.start({"attach": True})
    assert started["mode"] == "attach" and started["reused"] is False and "port" not in started
    assert [t["title"] for t in started["tabs"]] == ["Shop", "Mail"]
    assert browser.eval_js({"expression": "1"})["value"] == {"echo": "1"}
    browser.screenshot({})
    assert browser.start({"attach": True})["reused"] is True
    assert user_chrome.dials == 1                 # one Allow prompt for everything
    with pytest.raises(BrowserError, match="drop port"):
        browser.start({"attach": True, "port": 9333})


def test_attach_without_remote_debugging_says_where_to_turn_it_on(chrome, tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(browser, "LINUX", False)    # Windows layout (test_browser_linux has Linux's)
    monkeypatch.setattr(browser, "debug_ports_from_processes", lambda: [])
    monkeypatch.setattr(browser, "SCAN_PORTS", range(0))
    with pytest.raises(BrowserError, match=r"not on: no DevToolsActivePort.*open chrome://inspect/#remote-debugging"):
        browser.start({"attach": True})
    with pytest.raises(BrowserError, match=r"edge://inspect"):
        browser.start({"attach": True, "browser": "edge"})
    chrome.active_port_file(tmp_path, port=_free_port())     # stale file: Chrome is gone
    with pytest.raises(BrowserError, match="not running"):
        browser.start({"attach": True})


@pytest.mark.parametrize("prompt, error", [("deny", "declined"), ("reject", "refused"),
                                           ("hang", "not allowed within")])
def test_attach_denied_refused_or_never_allowed(user_chrome, monkeypatch, prompt, error):
    monkeypatch.setattr(browser, "ATTACH_WAIT_S", 0.5)
    user_chrome.prompt = prompt
    with pytest.raises(BrowserError, match=f"{error}.*chrome://inspect/#remote-debugging"):
        browser.start({"attach": True})
    user_chrome.prompt = None
    assert browser.start({"attach": True})["reused"] is False     # Allow on the next try works


def test_attach_handshake_held_past_the_wait_times_out(user_chrome, monkeypatch):
    monkeypatch.setattr(browser, "ATTACH_WAIT_S", 0.3)
    user_chrome.delay = 1.0
    with pytest.raises(BrowserError, match="not allowed within"):
        browser.start({"attach": True})


def test_a_closed_connection_is_dialed_again_on_the_next_command(user_chrome):
    browser.start({"attach": True})
    user_chrome.drop()
    deadline = time.monotonic() + 2
    while browser._conn.alive and time.monotonic() < deadline:
        time.sleep(0.01)
    assert browser._conn.alive is False           # noticed while idle
    assert browser.eval_js({"expression": "2"})["value"] == {"echo": "2"}
    assert user_chrome.dials == 2


def test_a_lost_session_is_attached_again(chrome):
    browser.eval_js({"expression": "1"})
    chrome.sessions.clear()                       # the browser forgot the session
    assert browser.eval_js({"expression": "3"})["value"] == {"echo": "3"}
    attaches = [p for m, p in chrome.calls if m == "Target.attachToTarget"]
    assert len(attaches) >= 3 and chrome.dials == 1


def test_concurrent_commands_dial_once(user_chrome):
    _reset(("attach", *browser.user_data_dir("chrome")))
    user_chrome.delay = 0.3                       # the user takes a moment to click Allow
    results, errors = [], []

    def run():
        try:
            results.append(browser.tabs({}))
        except Exception as exc:                 # pragma: no cover - reported below
            errors.append(exc)
    threads = [threading.Thread(target=run) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors and len(results) == 5 and user_chrome.dials == 1


def test_attach_without_active_port_uses_the_debugging_port(chrome, tmp_path, monkeypatch):
    """Brave/Chrome started with a fixed --remote-debugging-port write no DevToolsActivePort."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(browser, "LINUX", False)
    monkeypatch.setattr(browser, "debug_ports_from_processes", lambda: [("chrome", chrome.port)])
    monkeypatch.setattr(browser, "SCAN_PORTS", range(0))
    started = browser.start({"attach": True})
    assert started["mode"] == "attach" and started["port"] == chrome.port
    assert started["found_by"] == "command line"
    assert browser.tabs({})["tabs"][0]["title"] == "Shop"


def test_attach_finds_the_port_browser_start_used(chrome, tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(browser, "LINUX", False)
    monkeypatch.setattr(browser, "debug_ports_from_processes", lambda: [])
    monkeypatch.setattr(browser, "SCAN_PORTS", range(0))
    assert browser.start({"port": chrome.port})["mode"] == "port"
    started = browser.start({"attach": True})
    assert (started["mode"], started["port"], started["found_by"]) == ("attach", chrome.port, "browser.start")
    assert started["reused"] is True and chrome.dials == 1      # the same connection


def test_failed_attach_keeps_the_browser_we_had(chrome, tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(browser, "LINUX", False)
    monkeypatch.setattr(browser, "debug_ports_from_processes", lambda: [])
    monkeypatch.setattr(browser, "SCAN_PORTS", range(0))
    browser.start({"port": chrome.port})
    browser._started_port = None
    with pytest.raises(BrowserError, match="not on"):
        browser.start({"attach": True})
    assert browser._endpoint == ("port", chrome.port)
    assert browser.tabs({})["tabs"][0]["title"] == "Shop"       # still the port browser
    chrome.active_port_file(tmp_path, port=_free_port())        # stale file: dial fails
    with pytest.raises(BrowserError, match="not running"):
        browser.start({"attach": True})
    assert browser._endpoint == ("port", chrome.port) and browser._conn.alive
    assert browser.tabs({})["tabs"][0]["title"] == "Shop"


def test_find_debug_port_order_and_other_browsers(monkeypatch):
    up = {9223, 9224, 9300}
    def probe(port):
        if port not in up:
            raise BrowserError("no")
    monkeypatch.setattr(browser, "LINUX", True)
    monkeypatch.setattr(browser, "_started_port", None)
    # Brave asked; Chrome owns 9223, Brave runs on 9300 (outside the scan)
    procs = [("chrome", 9223), ("brave", 9300)]
    assert browser.find_debug_port("brave", procs, probe) == ("brave", 9300, "command line")
    # no process info: the scan skips nothing and finds 9223
    assert browser.find_debug_port("brave", [], probe) == ("brave", 9223, "scan")
    # Chrome's port is not taken for Brave
    assert browser.find_debug_port("brave", [("chrome", 9223)], probe) == ("brave", 9224, "scan")
    assert browser.find_debug_port("brave", [], lambda p: (_ for _ in ()).throw(BrowserError("x"))) is None


def test_exe_names():
    assert browser._exe_name("/opt/brave.com/brave/brave") == "brave"
    assert browser._exe_name("/usr/lib/chromium/chromium") == "chromium"
    assert browser._exe_name("/opt/google/chrome/chrome") == "chrome"
    assert browser._exe_name(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe") == "edge"
    assert browser._exe_name("/usr/bin/firefox") is None
