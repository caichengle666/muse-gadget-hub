"""Robustness ported from muse-gadget-everywhere and the upstream SDK: quick
reconnect after a healthy link drops, invoke de-duplication, token renewal that
survives an interruption, crash reports, device.diagnose, the CA check and the
device report."""

import asyncio
import datetime
import io
import json
import os
import ssl
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

import pytest

from musegadget import (config, control, crashreport, diagnose, devicereport, link_client,
                        linkstatus, muse_api, service as service_mod, tls)
from musegadget.platforms.android import droidapp
from musegadget.identity import Identity
from musegadget.link_client import InvokeCache, Outcome
from musegadget.service import Backoff, Rotation, Service

ROOT = Path(__file__).resolve().parent.parent
EMSIGN = ROOT / "tests" / "data" / "emsign-ecc-root-ca-g3.pem"
PAIRING = {"access_token": "a", "refresh_token": "r", "access_token_saved_at": 1,
           "node_id": "gadget-abc123", "pairing_id": "p1"}


class Probe:
    def __init__(self):
        self.calls = []

    def run(self, name, params, timeout_ms):
        self.calls.append(name)
        return {"ok": True, "payload": {"n": len(self.calls)}}

    def specs(self, **_):
        return {}


def _service(directory, executor=None):
    return Service(identity=Identity("02:00:00:ab:c1:23"), executor=executor or Probe(),
                   directory=directory)


@pytest.fixture(autouse=True)
def clean():
    control.reset()
    linkstatus.clear()
    yield
    control.reset()
    linkstatus.clear()
    crashreport._root = None
    crashreport._sending = False


# 1. Reconnect about a second after a healthy link drops ----------------------

def test_a_healthy_link_that_dropped_reconnects_in_about_a_second():
    backoff = Backoff(failures=5)
    assert service_mod.reconnect_delay(Outcome.CLOSED, True, backoff) == service_mod.HEALTHY_RECONNECT_S == 1.0
    assert backoff.failures == 5            # the backoff is untouched


def test_a_link_that_never_came_up_backs_off():
    backoff = Backoff()
    delays = [service_mod.reconnect_delay(Outcome.CLOSED, False, backoff) for _ in range(4)]
    assert delays == [2.0, 4.0, 8.0, 16.0]
    backoff = Backoff(floor=service_mod.AUTH_BACKOFF_MIN_S)
    assert service_mod.reconnect_delay(Outcome.AUTH_REJECTED, True, backoff) >= 15.0


# 2. Invoke de-duplication -----------------------------------------------------

def _session(run_command, cache=None):
    session = link_client.LinkSession(
        noise_host="muse.test", vm_id="vm", vm_auth_token="t",
        device=link_client.DeviceDescription("gadget-abc123", "pc", "1", {}),
        run_command=run_command, invoke_cache=cache)
    sent = []

    async def send(message):
        sent.append(message)
    session.send = send
    return session, sent


def test_a_repeated_invoke_is_answered_from_the_cache_not_run_again():
    probe = Probe()
    cache = InvokeCache()

    async def body():
        first, sent1 = _session(probe.run, cache)
        await first._invoke({"id": "i1", "command": "input.keyboard", "params": {}})
        # The result got lost; Muse sends the same id again on the next session.
        second, sent2 = _session(probe.run, cache)
        await second._invoke({"id": "i1", "command": "input.keyboard", "params": {}})
        return sent1, sent2

    sent1, sent2 = asyncio.run(body())
    assert probe.calls == ["input.keyboard"]
    assert sent1 == sent2 == [{"method": "link.result", "id": "i1", "ok": True, "payload": {"n": 1}}]


def test_a_repeat_while_the_first_still_runs_waits_for_that_run():
    release = threading.Event()
    calls = []

    def slow(name, params, timeout_ms):
        calls.append(name)
        release.wait(5)
        return {"ok": True, "payload": {}}

    async def body():
        session, sent = _session(slow)
        a = asyncio.ensure_future(session._invoke({"id": "x", "command": "app.start", "params": {}}))
        await asyncio.sleep(0.05)
        b = asyncio.ensure_future(session._invoke({"id": "x", "command": "app.start", "params": {}}))
        await asyncio.sleep(0.05)
        release.set()
        await asyncio.gather(a, b)
        return sent

    sent = asyncio.run(body())
    assert calls == ["app.start"]
    assert len(sent) == 2 and all(m["id"] == "x" and m["ok"] for m in sent)


def test_a_session_that_ends_mid_command_leaves_the_result_for_the_repeat():
    release = threading.Event()
    calls = []

    def slow(name, params, timeout_ms):
        calls.append(name)
        release.wait(5)
        return {"ok": True, "payload": {"done": True}}

    cache = InvokeCache()

    async def body():
        first, _ = _session(slow, cache)
        task = asyncio.ensure_future(first._invoke({"id": "y", "command": "input.touch", "params": {}}))
        await asyncio.sleep(0.05)
        task.cancel()                       # the session ended
        await asyncio.gather(task, return_exceptions=True)
        second, sent = _session(slow, cache)
        repeat = asyncio.ensure_future(second._invoke({"id": "y", "command": "input.touch", "params": {}}))
        await asyncio.sleep(0.05)
        release.set()
        await repeat
        return sent

    sent = asyncio.run(body())
    assert calls == ["input.touch"]
    assert sent == [{"method": "link.result", "id": "y", "ok": True, "payload": {"done": True}}]


def test_invoke_cache_is_bounded_and_ages_out():
    now = [0.0]
    cache = InvokeCache(size=3, ttl=600, clock=lambda: now[0])
    for i in range(5):
        cache.finish(str(i), "c", {"ok": True})
    assert len(cache) == 3 and cache.get("0", "c") is None and cache.get("4", "c") == {"ok": True}
    now[0] = 601
    assert cache.get("4", "c") is None and len(cache) == 0
    cache.finish("z", "a", {"ok": True})
    assert cache.get("z", "other") is None          # another command under that id runs
    cache.finish("z", "a", None)                    # not run: forgotten
    assert cache.get("z", "a") is None


def test_the_service_keeps_one_cache_across_sessions(state):
    svc = _service(state)
    assert svc._invoke_cache is svc._invoke_cache
    assert isinstance(svc._invoke_cache, InvokeCache)


# 3. Token renewal that survives an interruption --------------------------------

def test_refresh_status_says_whether_the_token_may_have_rotated(monkeypatch):
    import http.client
    import urllib.error

    def raising(exc):
        def post(*a, **k):
            raise exc
        return post

    monkeypatch.setattr(muse_api, "_post_refresh", raising(urllib.error.URLError("refused")))
    assert muse_api.refresh_device_token("r", "gadget-abc123") == (None, None)
    monkeypatch.setattr(muse_api, "_post_refresh", raising(TimeoutError("read timed out")))
    assert muse_api.refresh_device_token("r", "gadget-abc123") == (None, muse_api.NO_ANSWER)
    monkeypatch.setattr(muse_api, "_post_refresh", raising(http.client.RemoteDisconnected("x")))
    assert muse_api.refresh_device_token("r", "gadget-abc123")[1] == muse_api.NO_ANSWER
    assert muse_api.may_have_rotated(muse_api.NO_ANSWER) and muse_api.may_have_rotated(502)
    assert not any(muse_api.may_have_rotated(s) for s in (None, 401, 404, 503, 302))


def _refresh(monkeypatch, fn):
    monkeypatch.setattr(muse_api, "refresh_device_token", fn)


def test_the_rotation_is_journalled_before_the_request_goes(state, monkeypatch):
    config.save_json(config.PAIRING_FILE, PAIRING, state)
    seen = {}

    def refresh(token, *a, **k):
        seen["journal"] = config.rotation_journal(PAIRING, state)
        return {"access_token": "a2", "refresh_token": "r2"}, 200

    _refresh(monkeypatch, refresh)
    rotated = asyncio.run(_service(state)._maybe_refresh(dict(PAIRING), force=True))
    assert rotated["refresh_token"] == "r2"
    assert seen["journal"]["refresh_token_hash"] == config.token_hash("r")
    assert "r" not in json.dumps(seen["journal"]).replace("refresh_token_hash", "").replace("started_at", "")
    assert not (state / config.ROTATION_FILE).exists()      # saved: journal closed
    assert config.load_json(config.PAIRING_FILE, state)["refresh_token"] == "r2"


def test_an_unanswered_renewal_is_not_sent_again_at_once_even_after_a_restart(state, monkeypatch):
    config.save_json(config.PAIRING_FILE, PAIRING, state)
    calls = []

    def lost(*a, **k):
        calls.append(1)
        return None, muse_api.NO_ANSWER

    _refresh(monkeypatch, lost)
    assert asyncio.run(_service(state)._maybe_refresh(dict(PAIRING), force=True)) is None
    assert calls == [1] and (state / config.ROTATION_FILE).exists()
    # A restart (a new Service) within TOKEN_RETRY_S: the same token is held back.
    due = {**PAIRING, "access_token_saved_at": 1}
    assert asyncio.run(_service(state)._maybe_refresh(due)) == due
    assert asyncio.run(_service(state)._maybe_refresh(due, force=True)) is None
    assert calls == [1]
    assert (state / config.PAIRING_FILE).is_file()
    # Later it goes again; the server takes the token one rotation behind.
    real = time.time
    monkeypatch.setattr(service_mod.time, "time", lambda: real() + service_mod.TOKEN_RETRY_S + 1)
    _refresh(monkeypatch, lambda *a, **k: ({"access_token": "a3", "refresh_token": "r3"}, 200))
    assert asyncio.run(_service(state)._maybe_refresh(due, force=True))["refresh_token"] == "r3"
    assert not (state / config.ROTATION_FILE).exists()


def test_a_refusal_after_a_cut_renewal_does_not_unpair_at_once(state, monkeypatch):
    config.save_json(config.PAIRING_FILE, PAIRING, state)
    config.save_json(config.ROTATION_FILE, {"refresh_token_hash": config.token_hash("r"),
                                            "started_at": int(time.time()) - 3600}, state)
    _refresh(monkeypatch, lambda *a, **k: (None, 401))
    svc = _service(state)
    assert asyncio.run(svc._maybe_refresh(dict(PAIRING), force=True)) is None
    assert (state / config.PAIRING_FILE).is_file()
    journal = config.rotation_journal(PAIRING, state)
    assert journal and "refused_at" in journal        # kept, but no longer holds the token back


def test_a_plain_refusal_closes_the_journal(state, monkeypatch):
    config.save_json(config.PAIRING_FILE, PAIRING, state)
    _refresh(monkeypatch, lambda *a, **k: (None, 401))
    asyncio.run(_service(state)._maybe_refresh(dict(PAIRING), force=True))
    assert not (state / config.ROTATION_FILE).exists()


def test_a_connection_error_before_sending_closes_the_journal(state, monkeypatch):
    config.save_json(config.PAIRING_FILE, PAIRING, state)
    _refresh(monkeypatch, lambda *a, **k: (None, None))
    assert asyncio.run(_service(state)._maybe_refresh(dict(PAIRING))) == PAIRING
    assert not (state / config.ROTATION_FILE).exists()


def test_a_stop_during_the_renewal_still_saves_the_rotated_tokens(state, monkeypatch):
    config.save_json(config.PAIRING_FILE, PAIRING, state)
    monkeypatch.setattr(service_mod, "ROTATION_STOP_WAIT_S", 0.05)
    answer = threading.Event()

    def slow(*a, **k):
        answer.wait(5)
        return {"access_token": "a2", "refresh_token": "r2"}, 200

    _refresh(monkeypatch, slow)
    svc = _service(state)

    async def body():
        task = asyncio.ensure_future(svc._maybe_refresh(dict(PAIRING), force=True))
        await asyncio.sleep(0.05)
        svc.stop()
        return await task

    assert asyncio.run(body()) is None          # gave up waiting
    assert config.load_json(config.PAIRING_FILE, state)["refresh_token"] == "r"
    answer.set()                                # the answer lands after all
    for _ in range(100):
        if config.load_json(config.PAIRING_FILE, state)["refresh_token"] == "r2":
            break
        time.sleep(0.02)
    assert config.load_json(config.PAIRING_FILE, state)["refresh_token"] == "r2"
    assert not (state / config.ROTATION_FILE).exists()


def test_rotate_tokens_does_not_save_over_a_new_pairing(state, monkeypatch):
    config.save_json(config.PAIRING_FILE, PAIRING, state)

    def repaired(*a, **k):
        config.save_json(config.PAIRING_FILE, {**PAIRING, "pairing_id": "p2"}, state)
        return {"access_token": "a2", "refresh_token": "r2"}, 200

    _refresh(monkeypatch, repaired)
    outcome, rotated, _, _ = service_mod.rotate_tokens(dict(PAIRING), "gadget-abc123", "https://x", None, state)
    assert outcome is Rotation.REPLACED and rotated is None
    assert config.load_json(config.PAIRING_FILE, state)["pairing_id"] == "p2"


def test_save_json_is_atomic_and_leaves_no_temp_files(state, monkeypatch):
    config.save_json(config.PAIRING_FILE, PAIRING, state)

    def broken_dump(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(config.json, "dump", broken_dump)
    with pytest.raises(OSError):
        config.save_json(config.PAIRING_FILE, {**PAIRING, "refresh_token": "half"}, state)
    monkeypatch.undo()
    assert config.load_json(config.PAIRING_FILE, state) == PAIRING
    assert [p.name for p in state.iterdir() if p.name.endswith(".tmp")] == []


def test_unpairing_removes_the_rotation_journal(state):
    config.save_json(config.PAIRING_FILE, PAIRING, state)
    config.save_json(config.ROTATION_FILE, {"refresh_token_hash": "x"}, state)
    assert config.forget_owner(state, pairing=PAIRING)
    assert not (state / config.ROTATION_FILE).exists()


# 4. Crash reports ---------------------------------------------------------------

def _boom():
    raise ValueError("secret value /home/someone/token.txt")


def test_a_crash_is_reported_once_on_the_next_run_without_its_message(state):
    with pytest.raises(ValueError):
        with crashreport.watch_run("1.0", state):
            _boom()
    assert crashreport.claim_pending(state) is None     # not before the next run
    report = crashreport.begin_run("1.1", state)
    assert report["reason"] == "unhandled_exception" and report["version"] == "1.0"
    assert report["fault"]["cause"] == "ValueError"
    assert report["fault"]["detail"].startswith("test_robustness.py:") and "_boom" in report["fault"]["detail"]
    assert "secret" not in json.dumps(report) and "/home" not in json.dumps(report)
    message = crashreport.claim_pending(state)
    assert message == {"method": "link.error_report", "report": report}
    assert crashreport.claim_pending(state) is None     # another session doesn't send it too
    crashreport.sent(state)
    assert crashreport.claim_pending(state) is None
    assert crashreport.last_crash(state)["sent"] is True


def test_a_failed_send_keeps_the_report(state):
    crashreport.begin_run("1", state)
    try:
        _boom()
    except ValueError as exc:
        crashreport.record_fault(exc, state)
    assert crashreport.claim_pending(state) is not None
    crashreport.release()
    assert crashreport.claim_pending(state)["report"]["fault"]["cause"] == "ValueError"


def test_a_clean_stop_or_an_update_is_not_a_crash(state):
    with crashreport.watch_run("1.0", state):
        pass
    assert crashreport.begin_run("1.0", state) is None
    # The run vanished (an update ended the process): no fault, nothing to tell.
    assert crashreport.begin_run("1.1", state) is None
    assert crashreport.last_crash(state) is None


def test_a_vanished_run_counts_only_when_asked(state):
    crashreport.begin_run("1.0", state)
    saved = config.load_json(crashreport.RECORD_FILE, state)
    saved["run"]["pid"] = 2 ** 22 + 12345            # no such process
    saved["run"]["boot"] = "boot-a"
    config.save_json(crashreport.RECORD_FILE, saved, state)
    original = crashreport._boot_marker
    crashreport._boot_marker = lambda: "boot-a"
    try:
        assert crashreport.begin_run("1.0", state, unclean_counts=True)["reason"] == "unclean_exit"
    finally:
        crashreport._boot_marker = original


def test_the_android_apps_jvm_crash_is_reported(state):
    state.mkdir(parents=True, exist_ok=True)
    (state / crashreport.JVM_CRASH_FILE).write_text(json.dumps(
        {"cause": "IllegalStateException", "detail": "MainActivity.kt:42 in onCreate"}), encoding="utf-8")
    report = crashreport.begin_run("0.2.13", state)
    assert report["fault"] == {"cause": "IllegalStateException", "detail": "MainActivity.kt:42 in onCreate"}
    assert not (state / crashreport.JVM_CRASH_FILE).exists()


def test_supervise_records_a_loop_crash_and_the_session_sends_it(state):
    crashreport.begin_run("1", state)

    class Fake:
        account = "main"

        def __init__(self):
            self._stop = asyncio.Event()
            self.runs = 0

        async def run(self):
            self.runs += 1
            if self.runs == 1:
                raise KeyError("x")
            self._stop.set()

    fake = Fake()
    service_mod.RESTART_MIN_S, old = 0.01, service_mod.RESTART_MIN_S
    try:
        asyncio.run(service_mod.supervise(fake))
    finally:
        service_mod.RESTART_MIN_S = old
    sent = []

    class Session:
        async def send(self, message):
            sent.append(message)

    asyncio.run(Service._report_crash(Session()))
    assert sent and sent[0]["method"] == "link.error_report"
    assert sent[0]["report"]["fault"]["cause"] == "KeyError"
    assert crashreport.claim_pending(state) is None


def test_device_health_shows_the_last_crash(state):
    from musegadget import executor
    crashreport.begin_run("1", state)
    try:
        _boom()
    except ValueError as exc:
        crashreport.record_fault(exc, state)
    health = executor.device_health(windows=False)
    assert health["last_crash"]["fault"]["cause"] == "ValueError"


def test_crash_reports_can_be_turned_off(state, monkeypatch):
    monkeypatch.setenv(crashreport.ENABLE_ENV, "0")
    with pytest.raises(ValueError):
        with crashreport.watch_run("1", state):
            _boom()
    assert not (state / crashreport.RECORD_FILE).exists()


# 5. device.diagnose ---------------------------------------------------------------

def test_diagnose_lists_checks_with_fixes(state):
    config.save_json(config.PAIRING_FILE, PAIRING, state)
    config.save_json(config.ROTATION_FILE, {"refresh_token_hash": config.token_hash("r"),
                                            "started_at": 1}, state)
    linkstatus.attempt("main")
    linkstatus.failed("main", "api", "no answer")
    result = diagnose.run()
    by = {c["check"]: c for c in result["checks"]}
    assert set(by) >= {"link[main]", "proxy", "ca_roots", "token[main]", "state_dir", "crashes"}
    assert by["token[main]"]["status"] == "warn" and by["token[main]"]["fix"]
    assert by["link[main]"]["status"] in ("warn", "problem") and "proxy" in by["link[main]"]["fix"]
    assert by["state_dir"]["status"] == "ok" and by["state_dir"]["fix"] == ""
    assert all(c["status"] in ("ok", "warn", "problem") for c in result["checks"])


def test_diagnose_runs_once_at_a_time(state, monkeypatch):
    started = threading.Event()
    release = threading.Event()
    runs = []

    def slow():
        runs.append(1)
        started.set()
        release.wait(5)
        return {"ok": True, "summary": "x", "checks": []}

    monkeypatch.setattr(diagnose, "_checklist", slow)
    results = []
    first = threading.Thread(target=lambda: results.append(diagnose.run()))
    first.start()
    started.wait(5)
    second = threading.Thread(target=lambda: results.append(diagnose.run()))
    second.start()
    time.sleep(0.1)
    release.set()
    first.join(5)
    second.join(5)
    assert runs == [1]
    assert len(results) == 2 and any(r.get("shared") for r in results)


def test_diagnose_is_a_listed_command(state):
    from musegadget.executor import Executor
    for flags in ({"windows": True}, {"windows": False}, {"windows": False, "android": True}):
        assert "device.diagnose" in Executor(**flags).builtins
    out = Executor(windows=False).run("device.diagnose", {})
    assert out["ok"] is True and "checks" in out["payload"]


# 6. Compromised CA roots ------------------------------------------------------------

def _good_root_pem() -> bytes:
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
    return cert.public_bytes(serialization.Encoding.PEM)


def test_the_emsign_root_is_recognised():
    der = ssl.PEM_cert_to_DER_cert(EMSIGN.read_text().split("\n", 2)[2])
    assert tls.compromised_name(der) == "emSign ECC Root CA - G3"


def test_client_context_leaves_a_compromised_root_out(tmp_path, monkeypatch):
    bundle = tmp_path / "cacert.pem"
    bundle.write_bytes(EMSIGN.read_bytes() + b"\n" + _good_root_pem())
    monkeypatch.setenv("SSL_CERT_FILE", str(bundle))
    monkeypatch.setenv("SSL_CERT_DIR", str(tmp_path / "none"))
    monkeypatch.setattr(tls, "_audit", None)
    context = tls.client_context()
    names = [dict(x[0] for x in c["subject"]).get("commonName") for c in context.get_ca_certs()]
    assert names == ["Test Root"]
    assert tls.compromised_in_store() == ["emSign ECC Root CA - G3"]
    monkeypatch.setattr(tls, "_audit", None)


def _check(*args, env=None):
    return subprocess.run([sys.executable, str(ROOT / "tools" / "check_ca_roots.py"), *map(str, args)],
                          capture_output=True, text=True, env={**os.environ, **(env or {})})


def test_the_ca_check_fails_on_a_packaged_compromised_root(tmp_path):
    good = tmp_path / "good.pem"
    good.write_bytes(_good_root_pem())
    assert _check(good).returncode == 0
    assert _check(EMSIGN).returncode == 1
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as z:
        z.writestr("certifi/cacert.pem", EMSIGN.read_bytes())
    apk = tmp_path / "app.apk"
    with zipfile.ZipFile(apk, "w") as z:
        z.writestr("assets/chaquopy/requirements-common.imy", inner.getvalue())
    result = _check(apk)
    assert result.returncode == 1 and "emSign ECC Root CA - G3" in result.stdout
    empty = tmp_path / "empty.zip"
    with zipfile.ZipFile(empty, "w") as z:
        z.writestr("x.txt", "x")
    assert _check(empty).returncode == 1
    assert _check(empty, "--allow-none").returncode == 0


def test_the_ca_check_reads_webpki_roots_from_cargo_lock(tmp_path):
    lock = tmp_path / "Cargo.lock"
    lock.write_text('[[package]]\nname = "webpki-roots"\nversion = "9.9.9"\n', encoding="utf-8")
    home = tmp_path / "cargo"
    src = home / "registry" / "src" / "index" / "webpki-roots-9.9.9" / "src"
    src.mkdir(parents=True)
    (src / "lib.rs").write_text("  * Subject: CN=Good Root\nTrustAnchor {\n", encoding="utf-8")
    assert _check(lock, env={"CARGO_HOME": str(home)}).returncode == 0
    (src / "lib.rs").write_text("  * Subject: CN=emSign ECC Root CA - G3 O=eMudhra\nTrustAnchor {\n",
                                encoding="utf-8")
    assert _check(lock, env={"CARGO_HOME": str(home)}).returncode == 1


# 7. Report this device ------------------------------------------------------------

def test_the_device_report_holds_no_identifiers(state):
    config.save_json(config.PAIRING_FILE, {**PAIRING, "access_token": "mgst_" + "A" * 43}, state)
    linkstatus.attempt("work-account")
    linkstatus.failed("work-account", "api", "10.1.2.3 refused gadget-abc123")
    crashreport.begin_run("1", state)
    report = devicereport.report()
    text = report["text"]
    for secret in ("gadget-abc123", "10.1.2.3", "work-account", "mgst_", "\"r\""):
        assert secret not in text, secret
    assert "link[1]: " in text and "Diagnosis:" in text
    assert report["url"].startswith("https://github.com/caichengle666/muse-gadget-hub/issues/new?")
    assert "template=device_report.yml" in report["url"] and len(report["url"]) <= devicereport.MAX_URL


def test_the_issue_template_has_the_fields_the_link_fills():
    template = (ROOT / ".github" / "ISSUE_TEMPLATE" / "device_report.yml").read_text(encoding="utf-8")
    for field in ("id: device", "id: version", "id: app_report"):
        assert field in template


# 8. Android: the proxy set in Android ---------------------------------------------

def test_the_android_proxy_is_used_when_the_app_has_none(monkeypatch):
    monkeypatch.delenv("https_proxy", raising=False)
    monkeypatch.delenv("HTTPS_PROXY", raising=False)
    props = {"http.proxyHost": "192.168.1.5", "http.proxyPort": "3128"}
    assert droidapp._use_android_proxy(props.get) == "http://192.168.1.5:3128"
    assert os.environ["https_proxy"] == "http://192.168.1.5:3128"
    monkeypatch.setenv("https_proxy", "http://mine:1")
    assert droidapp._use_android_proxy(props.get) is None       # an explicit one wins
    monkeypatch.delenv("https_proxy")
    assert droidapp._use_android_proxy({}.get) is None
