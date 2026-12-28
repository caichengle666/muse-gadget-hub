"""The owner's own relay domain (server_hosts): optional, empty by default."""

import asyncio
import json

import pytest

from musegadget import executor, link_client, muse_api, network, server_hosts
from musegadget.server_hosts import RelayError, normalize_relay


# --- Validation -----------------------------------------------------------------------

@pytest.mark.parametrize("raw, want", [
    ("", ""), ("   ", ""), (None, ""),
    ("relay.example.com", "relay.example.com"),
    ("  Relay.Example.COM \n", "relay.example.com"),
    ("relay.example.com:8443", "relay.example.com:8443"),
    ("relay.example.com:443", "relay.example.com"),
    ("relay.example.com:08443", "relay.example.com:8443"),
    ("relay.example.com.", "relay.example.com"),
    ("a-b.c-d.example", "a-b.c-d.example"),
    ("123.example.com", "123.example.com"),
    ("203.0.113.7", "203.0.113.7"),
    ("203.0.113.7:8443", "203.0.113.7:8443"),
])
def test_relay_accepted(raw, want):
    assert normalize_relay(raw) == want


@pytest.mark.parametrize("raw", [
    "https://relay.example.com", "http://relay.example.com", "wss://relay.example.com",
    "relay.example.com/", "relay.example.com/api", "relay.example.com?x=1", "relay.example.com#f",
    "user@relay.example.com", "user:pw@relay.example.com", "[::1]", "[2001:db8::1]:443",
    "relay", "localhost", "relay..example.com", ".example.com", "-x.example.com", "x-.example.com",
    "re lay.example.com", "relay_x.example.com", "réłay.example.com", "relay.example.com:0",
    "relay.example.com:65536", "relay.example.com:", "relay.example.com:+1", "relay.example.com:1:2",
    "1.2.3.4abc", "1.2.3.4.5", "1.2.3", "999.1.1.1", "1.2.3.4 junk", "example.123",
    "%72elay.example.com", "relay.example.com\\x", "api.muse.ai", "hatch.metaaivm.com",
    "hatch-api.meta.ai", "API.MUSE.AI:443", "x" * 64 + ".example.com",
])
def test_relay_refused(raw):
    with pytest.raises(RelayError):
        normalize_relay(raw)


def test_relay_refuses_non_strings():
    with pytest.raises(RelayError):
        normalize_relay(42)


# --- Where it is read ---------------------------------------------------------------------

def test_default_is_empty_and_official(tmp_path):
    assert server_hosts.apply_relay(None, tmp_path) == ""
    assert server_hosts.relay() == ""
    assert server_hosts.api_connect_root("https://api.muse.ai") == "https://api.muse.ai"
    assert server_hosts.noise_connect_host("hatch.metaaivm.com") == "hatch.metaaivm.com"
    assert server_hosts.connect_target("hatch.metaaivm.com") == ("hatch.metaaivm.com", 443)
    assert server_hosts.probe_host() == ("api.muse.ai", 443)


def test_relay_file_beside_proxy(tmp_path):
    (tmp_path / server_hosts.RELAY_FILE).write_text(
        "\ufeff# my own relay\n\n  Relay.Example.com:8443  # comment\nother.example.com\n", encoding="utf-8")
    assert server_hosts.apply_relay(None, tmp_path) == "relay.example.com:8443"
    assert server_hosts.relay() == "relay.example.com:8443"


def test_app_setting_beats_file(tmp_path):
    (tmp_path / server_hosts.RELAY_FILE).write_text("file.example.com\n", encoding="utf-8")
    assert server_hosts.apply_relay("app.example.com", tmp_path) == "app.example.com"
    # The app always passes its setting: emptied means no relay, not relay.txt's.
    assert server_hosts.apply_relay("", tmp_path) == ""
    assert server_hosts.apply_relay("  ", tmp_path) == ""
    assert server_hosts.apply_relay(None, tmp_path) == "file.example.com"    # PC programs


def test_env_overrides(tmp_path, monkeypatch):
    (tmp_path / server_hosts.RELAY_FILE).write_text("file.example.com\n", encoding="utf-8")
    monkeypatch.setenv(server_hosts.RELAY_ENV, "Env.Example.com")
    assert server_hosts.apply_relay("app.example.com", tmp_path) == "env.example.com"
    monkeypatch.setenv(server_hosts.RELAY_ENV, "")        # set but empty: the official servers
    assert server_hosts.apply_relay("app.example.com", tmp_path) == ""


def test_bad_setting_raises_and_leaves_no_relay(tmp_path):
    server_hosts.set_relay("good.example.com")
    (tmp_path / server_hosts.RELAY_FILE).write_text("https://bad.example.com/\n", encoding="utf-8")
    with pytest.raises(RelayError):
        server_hosts.apply_relay(None, tmp_path)
    assert server_hosts.relay() == ""


# --- Rewrite at connect time ------------------------------------------------------------

def test_rewrites_both_official_hosts():
    server_hosts.set_relay("relay.example.com")
    assert server_hosts.api_connect_root("https://api.muse.ai") == "https://relay.example.com/api"
    assert server_hosts.api_connect_root("https://api.muse.ai/") == "https://relay.example.com/api"
    assert server_hosts.noise_connect_host("hatch.metaaivm.com") == "relay.example.com"
    assert server_hosts.connect_target("hatch.metaaivm.com") == ("relay.example.com", 443)
    assert server_hosts.probe_host() == ("relay.example.com", 443)
    assert server_hosts.api_connect_root("https://hatch-api.meta.ai") == "https://relay.example.com/hatch-api"
    assert server_hosts.api_connect_root("https://hatch-api.meta.ai/") == "https://relay.example.com/hatch-api"
    # Other names pass unchanged.
    assert server_hosts.noise_connect_host("dev.example") == "dev.example"


def test_rewrite_keeps_the_port():
    server_hosts.set_relay("relay.example.com:8443")
    assert server_hosts.api_connect_root("https://api.muse.ai") == "https://relay.example.com:8443/api"
    assert server_hosts.connect_target("hatch.metaaivm.com") == ("relay.example.com", 8443)
    assert link_client.noise_url(server_hosts.noise_connect_host("hatch.metaaivm.com"), "vm-1") \
        == "wss://relay.example.com:8443/v1/noise?vm_id=vm-1"


def _capture(monkeypatch, body):
    sent = []

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def getcode(self):
            return 200

        def read(self):
            return json.dumps(body).encode()

    def fake_open(req, timeout):
        sent.append(req)
        return Resp()

    monkeypatch.setattr(muse_api, "_open", fake_open)
    return sent


VMS = {"vm_list": [{"vm_url": "wss://vm-1.example/", "vm_auth_token": "v", "vm_id": "vm-1"}]}


def test_api_requests_go_to_the_relay(monkeypatch):
    sent = _capture(monkeypatch, VMS)
    server_hosts.set_relay("relay.example.com")
    vms, status = muse_api.fetch_vms_with_status("tok", muse_api.api_root(""))
    assert status == 200 and vms
    assert sent[0].full_url == "https://relay.example.com/api/fetch_vms"
    assert sent[0].get_header("Authorization") == "Bearer tok"
    sent = _capture(monkeypatch, {"access_token": "a", "refresh_token": "r"})
    tokens, status = muse_api.refresh_device_token("r0", "gadget-abc123", muse_api.api_root(""))
    assert tokens and status == 200
    assert sent[0].full_url == "https://relay.example.com/api/device_token/refresh"


def test_api_requests_unchanged_without_relay(monkeypatch):
    sent = _capture(monkeypatch, VMS)
    muse_api.fetch_vms_with_status("tok", muse_api.api_root(""))
    assert sent[0].full_url == "https://api.muse.ai/fetch_vms"


def test_api_root_stays_official_with_relay():
    """What pairing saves and checks is still the official API, never the relay."""
    server_hosts.set_relay("relay.example.com")
    assert muse_api.api_root("") == "https://api.muse.ai"
    assert muse_api.api_root("https://relay.example.com") == "https://api.muse.ai"


def _session(noise_host, seen):
    async def connect(url, headers):
        seen.append((url, headers))
        raise OSError("stop here")

    return link_client.LinkSession(
        noise_host=noise_host, vm_id="vm-1", vm_auth_token="t",
        device=link_client.DeviceDescription(node_id="gadget-abc123", display_name="pc",
                                             version="1", commands=[]),
        run_command=lambda *a: {}, connect=connect)


def test_noise_link_goes_to_the_relay():
    server_hosts.set_relay("relay.example.com")
    seen = []
    session = _session(server_hosts.noise_host("hatch.metaaivm.com"), seen)
    with pytest.raises(OSError):
        asyncio.run(session.run(asyncio.Event()))
    assert seen[0][0] == "wss://relay.example.com/v1/noise?vm_id=vm-1"
    assert seen[0][1] == {"Authorization": "Bearer t"}


def test_noise_link_unchanged_without_relay():
    seen = []
    session = _session(server_hosts.noise_host(""), seen)
    with pytest.raises(OSError):
        asyncio.run(session.run(asyncio.Event()))
    assert seen[0][0] == "wss://hatch.metaaivm.com/v1/noise?vm_id=vm-1"


def test_relay_mode_refuses_other_noise_hosts():
    server_hosts.set_relay("relay.example.com")
    seen = []
    session = _session("elsewhere.example", seen)
    with pytest.raises(ConnectionError):
        asyncio.run(session.run(asyncio.Event()))
    assert seen == []           # the bearer never left


def test_relay_mode_refuses_other_api_roots(monkeypatch):
    sent = _capture(monkeypatch, VMS)
    server_hosts.set_relay("relay.example.com")
    vms, status = muse_api.fetch_vms_with_status("tok", "https://elsewhere.example")
    assert (vms, status) == ([], None) and sent == []
    tokens, status = muse_api.refresh_device_token("r", "gadget-abc123", "https://elsewhere.example")
    assert (tokens, status) == (None, None) and sent == []


# --- Allow list ------------------------------------------------------------------------------

def test_connect_allowed_is_official_plus_the_relay_only(monkeypatch):
    monkeypatch.delenv("MUSEGADGET_CUSTOM_SERVER_HOSTS", raising=False)
    allowed = ["https://api.muse.ai/fetch_vms", "https://hatch-api.meta.ai/x",
               "wss://hatch.metaaivm.com/v1/noise?vm_id=v", "https://api.muse.ai:443/x"]
    refused = ["https://relay.example.com/api/x", "wss://relay.example.com/v1/noise",
               "https://evil.example/x", "http://api.muse.ai/x", "https://api.muse.ai:8443/x",
               "wss://api.muse.ai/v1/noise", "https://hatch.metaaivm.com/x",
               "https://u@api.muse.ai/x", "https://api.muse.ai.evil.example/x",
               "https://[api.muse.ai].evil.example/x", "ftp://api.muse.ai/"]
    assert all(server_hosts.connect_allowed(u) for u in allowed)
    assert not any(server_hosts.connect_allowed(u) for u in refused)

    server_hosts.set_relay("relay.example.com")
    assert all(server_hosts.connect_allowed(u) for u in allowed)
    assert server_hosts.connect_allowed("https://relay.example.com/api/fetch_vms")
    assert server_hosts.connect_allowed("wss://relay.example.com/v1/noise?vm_id=v")
    assert server_hosts.connect_allowed("https://relay.example.com:443/api/x")
    for url in refused[2:] + ["https://relay.example.com:8443/api/x", "https://x.relay.example.com/",
                              "https://relay.example.com.evil.example/", "https://u@relay.example.com/",
                              "https://other-relay.example.com/"]:
        assert not server_hosts.connect_allowed(url), url

    server_hosts.set_relay("relay.example.com:8443")
    assert server_hosts.connect_allowed("wss://relay.example.com:8443/v1/noise")
    assert not server_hosts.connect_allowed("wss://relay.example.com/v1/noise")


def test_pairing_addresses_still_checked_against_official_only(monkeypatch):
    monkeypatch.delenv("MUSEGADGET_CUSTOM_SERVER_HOSTS", raising=False)
    server_hosts.set_relay("relay.example.com")
    # What the Muse app sends at pairing: official only, the relay is never accepted there.
    assert server_hosts.api_allowed("https://api.muse.ai")
    assert server_hosts.api_allowed("https://hatch-api.meta.ai")
    assert server_hosts.noise_allowed("hatch.metaaivm.com")
    assert server_hosts.api_allowed("")
    assert not server_hosts.api_allowed("https://relay.example.com")
    assert not server_hosts.api_allowed("https://relay.example.com/api")
    assert not server_hosts.noise_allowed("relay.example.com")
    assert not server_hosts.noise_allowed("evil.example")
    assert server_hosts.noise_host("relay.example.com") == "hatch.metaaivm.com"
    assert server_hosts.noise_host("evil.example") == "hatch.metaaivm.com"


def test_ble_setup_refuses_relay_as_pairing_host(monkeypatch):
    """provision_v2 naming the relay is refused exactly as any other unknown host."""
    from musegadget import ble_setup
    import inspect
    src = inspect.getsource(ble_setup)
    assert "server_hosts.api_allowed" in src and "server_hosts.noise_allowed" in src
    server_hosts.set_relay("relay.example.com")
    assert not server_hosts.noise_allowed("relay.example.com")


# --- Proxy and health ---------------------------------------------------------------------

def test_relay_goes_through_the_proxy(monkeypatch):
    server_hosts.set_relay("relay.example.com")
    dialled = []
    monkeypatch.setattr(network, "tunnel", lambda url, host, port, timeout: dialled.append((url, host, port))
                        or type("S", (), {"close": lambda self: None})())
    network.apply_proxy("http://127.0.0.1:7890", probe=False)
    try:
        assert network.is_online()
        assert dialled == [("http://127.0.0.1:7890", "relay.example.com", 443)]
    finally:
        network.apply_proxy("", probe=False)


def test_health_shows_the_relay_domain_only():
    health = executor.device_health(windows=False)
    assert "relay" not in health
    server_hosts.set_relay("relay.example.com")
    assert executor.device_health(windows=False)["relay"] == "relay.example.com"


def test_android_setup_and_status(state):
    from musegadget.platforms.android import droidapp
    out = droidapp.setup(str(state), "", "Relay.Example.com")
    assert out.get("relay") == "relay.example.com" and server_hosts.relay() == "relay.example.com"
    assert droidapp.status()["relay"] == "relay.example.com"
    out = droidapp.setup(str(state), "", "https://bad/")
    assert "error" in out and server_hosts.relay() == ""
    out = droidapp.setup(str(state), "")
    assert "relay" not in out and "error" not in out
    assert "relay" not in droidapp.status()


def test_android_setup_empty_relay_ignores_relay_txt(state):
    """The app's emptied 中转 field means no relay, even with a relay.txt in the state dir."""
    from musegadget.platforms.android import droidapp
    state.mkdir(parents=True, exist_ok=True)
    (state / server_hosts.RELAY_FILE).write_text("file.example.com\n", encoding="utf-8")
    out = droidapp.setup(str(state), "", "")
    assert "relay" not in out and server_hosts.relay() == ""
    out = droidapp.setup(str(state), "")         # no setting passed: relay.txt as before
    assert out.get("relay") == "file.example.com"
    droidapp.setup(str(state), "", "")


def test_android_setup_without_probe_times_nothing(state, monkeypatch):
    """App start (main thread) loads the proxy pool without timing it."""
    from musegadget.platforms.android import droidapp
    timed = []
    monkeypatch.setattr(network, "choose", lambda *a, **k: timed.append(1) or network.current())
    out = droidapp.setup(str(state), "http://127.0.0.1:7891,http://127.0.0.1:7892", None, False)
    assert "error" not in out and not timed
    assert network.current() == "http://127.0.0.1:7891"
    droidapp.setup(str(state), "http://127.0.0.1:7891,http://127.0.0.1:7892", None, True)
    assert timed
    network.apply_proxy("", probe=False)


def test_feedback_set_reports_a_failed_save(state, monkeypatch):
    from musegadget import notices, options
    from musegadget.platforms.android import droidapp

    def broken(key, value):
        raise OSError("disk full")
    with monkeypatch.context() as m:
        m.setattr(options, "set", broken)
        out = droidapp.feedback_set("true")
    assert "disk full" in out["error"] and out["chat"] is False     # the switch shows what is saved
    out = droidapp.feedback_set("true")
    assert "error" not in out and out["chat"] is True
    assert notices.set_chat(False) is None
