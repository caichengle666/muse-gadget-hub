"""device.diagnose: what is fine on this device and what to fix, as a checklist.

Each check is ``{"check", "status": ok|warn|problem, "detail", "fix"}``; ``fix`` is
one plain sentence of what to do, empty when nothing needs doing. The answer's
``ok`` is false when any check is a problem. Nothing in it names a token, a
password or a proxy's credentials.

Only one run at a time: a second call while one is under way waits for it and
gets the same answer (the checks take a few seconds when proxies are tested).
"""

from __future__ import annotations

import os
import shutil
import threading
import time
from pathlib import Path

from musegadget import config, host

PROXY_TIMEOUT_S = 3.0
LOW_DISK_MB = 200
RECENT_CRASH_S = 24 * 3600
WAIT_FOR_RUNNING_S = 30.0

_run_lock = threading.Lock()
_done = threading.Condition()
_running = False
_last: dict | None = None
_generation = 0


def run() -> dict:
    """The checklist; a call while another runs waits for that one's answer."""
    global _running, _last, _generation
    with _done:
        if _running:
            seen = _generation
            _done.wait_for(lambda: _generation != seen, timeout=WAIT_FOR_RUNNING_S)
            if _generation != seen and _last is not None:
                return {**_last, "shared": True}
            return {"ok": False, "busy": True,
                    "summary": "a diagnosis is already running; ask again in a moment"}
        _running = True
    try:
        result = _checklist()
    finally:
        with _done:
            _running = False
    with _done:
        _last = result
        _generation += 1
        _done.notify_all()
    return result


def _checklist() -> dict:
    checks: list[dict] = []

    def add(check: str, status: str, detail: str, fix: str = "") -> None:
        checks.append({"check": check, "status": status, "detail": detail,
                       "fix": "" if status == "ok" else fix})

    for fn in (_link, _proxy, _trust_store, _tokens, _state_dir, _disk, _crash, _stuck, _platform):
        try:
            fn(add)
        except Exception as exc:        # one check failing never hides the others
            add(fn.__name__.lstrip("_"), "warn", f"could not check ({type(exc).__name__})",
                "run device.diagnose again; if it keeps failing, send the log")
    problems = [c for c in checks if c["status"] == "problem"]
    warnings = [c for c in checks if c["status"] == "warn"]
    if problems:
        summary = f"{len(problems)} problem(s): " + "; ".join(c["check"] for c in problems)
    elif warnings:
        summary = f"working, {len(warnings)} thing(s) to look at: " + "; ".join(c["check"] for c in warnings)
    else:
        summary = "everything checked is fine"
    return {"ok": not problems, "summary": summary, "checks": checks,
            "time": time.strftime("%Y-%m-%d %H:%M:%S")}


# -- the checks ----------------------------------------------------------------

_STEP_FIX = {
    "not_paired": "pair this device again (winpair.py, or 配对 in the Android app)",
    "token": "check the network and the proxy; if the device token keeps being refused, pair again",
    "api": "check the network and the proxy setting (device.health proxies)",
    "vm": "check that the Muse is running in the Muse app",
    "connect": "check the network and the proxy setting; a firewall may block wss",
    "handshake": "check the proxy: it must pass TLS through unchanged",
    "register": "wait a minute (a sleeping Muse wakes slowly); if it stays, pair again",
}


def _link(add) -> None:
    from musegadget import control, linkstatus
    snapshot = linkstatus.snapshot()
    connected = control.connected()
    if not snapshot:
        add("link", "warn", "the connection loop has not started",
            "start the daemon (or 启动 in the Android app)")
        return
    for account, entry in sorted(snapshot.items()):
        name = f"link[{account}]"
        if connected.get(account) or entry.get("step") == "online":
            add(name, "ok", "online")
            continue
        error = entry.get("last_error") or {}
        step = error.get("step") or entry.get("step") or ""
        detail = entry.get("text") or step
        status = "problem" if entry.get("failures", 0) >= 3 or step == "not_paired" else "warn"
        add(name, status, detail, _STEP_FIX.get(step, "check the network, or restart the daemon"))


def _proxy(add) -> None:
    from musegadget import network
    pool = network.pool()
    if not pool or (len(pool) == 1 and pool[0].get("proxy") in (None, "", network.DIRECT, "direct")):
        add("proxy", "ok", "no proxy set: direct connection")
        return
    good, bad = [], []
    for entry in pool:
        shown = entry.get("proxy") or "?"
        if entry.get("error"):
            bad.append(f"{shown}: {entry['error']}")
        else:
            good.append(f"{shown}" + (f" {entry['latency_ms']} ms" if entry.get("latency_ms") is not None else ""))
    if not bad:
        add("proxy", "ok", "proxies answer: " + ", ".join(good))
    elif good:
        add("proxy", "warn", "; ".join(bad) + "; working: " + ", ".join(good),
            "fix or remove the proxies that fail")
    else:
        add("proxy", "problem", "; ".join(bad),
            "fix the proxy address, start the proxy program, or remove the proxy setting")


CA_ROOTS_STEPS = {
    "macos": ("Keychain Access > System Roots > the certificate > Trust > When using this "
              "certificate: Never Trust"),
    "windows": ("certmgr.msc (or certlm.msc for the whole PC) > Trusted Root Certification "
                "Authorities > Certificates > the certificate > Properties > Disable all purposes, "
                "or delete it"),
    "linux": ("remove it from the ca-certificates store (or add it to /etc/ca-certificates.conf "
              "with a leading !) and run update-ca-certificates"),
    "android": "Settings > Security > Encryption & credentials > Trusted credentials > System > the certificate > Turn off",
}


def ca_roots_hint(platform: str | None = None) -> str:
    """Safe to ignore: Muse connections already leave the root out. Distrusting it
    everywhere is an optional manual step, said per system."""
    from musegadget import host
    step = CA_ROOTS_STEPS.get(platform or host.name(), CA_ROOTS_STEPS["linux"])
    return ("safe to ignore: connections to Muse already exclude it. Optional, to distrust it for "
            f"every program too: {step}; or update the system so its CA list drops it")


def _trust_store(add) -> None:
    from musegadget import tls
    found = tls.compromised_in_store()
    if found:
        add("ca_roots", "warn", "the CA list trusts " + ", ".join(found)
            + " (CVE-2026-144304); connections to Muse leave it out",
            ca_roots_hint())
    else:
        add("ca_roots", "ok", "no compromised root in the CA list")


def _tokens(add) -> None:
    root = config.state_dir()
    for account, directory in config.accounts(root):
        pairing = config.load_pairing(directory)
        if not pairing:
            continue
        name = f"token[{account}]"
        journal = config.rotation_journal(pairing, directory)
        age = time.time() - float(pairing.get("access_token_saved_at") or 0)
        if journal is not None:
            add(name, "warn", "a device token renewal was interrupted; it is tried again by itself",
                "keep the device online; only if a second renewal in a row fails, pair again")
        elif age > 4 * 3600:
            add(name, "warn", f"device token last renewed {int(age // 3600)} h ago",
                "check the network and the proxy; renewal runs every 3 hours")
        else:
            add(name, "ok", f"device token renewed {int(age // 60)} min ago")


def _state_dir(add) -> None:
    root = config.state_dir()
    probe = Path(root) / f".diagnose.{os.getpid()}.tmp"
    try:
        root.mkdir(parents=True, exist_ok=True)
        probe.write_bytes(b"ok")
        probe.unlink()
        add("state_dir", "ok", "state folder is writable")
    except OSError as exc:
        add("state_dir", "problem", f"state folder is not writable ({type(exc).__name__})",
            "free some space or fix the folder's permissions; renewed tokens can't be saved meanwhile")


def _disk(add) -> None:
    try:
        free = shutil.disk_usage(config.state_dir()).free // (1024 * 1024)
    except OSError:
        return
    if free < LOW_DISK_MB:
        add("disk", "problem", f"{free} MB free where the state is kept",
            "free some disk space")
    else:
        add("disk", "ok", f"{free} MB free")


def _crash(add) -> None:
    from musegadget import crashreport
    crash = crashreport.last_crash()
    if not crash:
        add("crashes", "ok", "no crash recorded")
        return
    fault = crash.get("fault") or {}
    what = " ".join(x for x in (fault.get("cause"), fault.get("detail")) if x) or crash.get("reason", "crash")
    at = crash.get("at")
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(at)) if isinstance(at, (int, float)) else "?"
    recent = isinstance(at, (int, float)) and time.time() - at < RECENT_CRASH_S
    add("crashes", "warn" if recent else "ok", f"last crash {when}: {what}"
        + ("" if crash.get("sent") else " (not reported to Muse yet)"),
        "if it happens again, export the log and report it (Report this device)")


def _stuck(add) -> None:
    from musegadget import deadline
    stuck = deadline.stuck()
    if stuck:
        add("stuck_calls", "warn", f"{len(stuck)} call(s) past their deadline still blocked",
            "restart the daemon if commands stop answering")
    else:
        add("stuck_calls", "ok", "no command is stuck")


def _platform(add) -> None:
    if host.ANDROID:
        from musegadget.platforms.android import droid, droidapp
        try:
            state = droid.call("state")
        except Exception as exc:
            add("phone", "warn", f"the app's bridge did not answer ({type(exc).__name__})",
                "open the Muse Gadget app once")
            return
        rows = droidapp.self_check((state or {}).get("permissions") or {}).get("rows", [])
        for row in rows:
            if row.get("key") in ("proxy", "accounts"):
                continue        # covered above, from the daemon's own view
            level = {"bad": "problem"}.get(row.get("level"), row.get("level") or "warn")
            add(row.get("key") or "phone", level, f"{row.get('name')}: {row.get('detail')}",
                row.get("hint") or "")
    elif host.WINDOWS:
        from musegadget.platforms.windows import session
        facts = session.facts() or {}
        sess = facts.get("session") or {}
        if sess.get("note"):
            add("session", "warn", str(sess.get("note")),
                "sign in at the console (not over RDP) so GUI commands can work")
        else:
            add("session", "ok", "desktop session usable")
