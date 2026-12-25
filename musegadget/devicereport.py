"""Report this device: a short, redacted summary for a GitHub device report.

It holds the program's version and build, the platform and OS release (and on
Android the maker, model and Android version), device.diagnose's checks by name
and status only, and the last crash (exception type and file:line only). It never
holds a token, the device or node id, an IP address, a proxy, an account name,
a host name or a user name: details of the checks are left out because they can
name those. The owner sees the whole text before anything is sent.
"""

from __future__ import annotations

import platform
import re
import urllib.parse

from musegadget import __version__, build_info, host

REPO = "caichengle666/muse-gadget-hub"
TEMPLATE = "device_report.yml"
MAX_URL = 7500           # browsers and GitHub take about 8 KB


def text(phone: dict | None = None) -> str:
    """The report as plain text (English, so anyone can read it)."""
    lines = [f"Muse Gadget {__version__}"]
    try:
        commit = str(build_info().get("commit") or "")[:12]
        if commit:
            lines[0] += f" ({commit})"
    except Exception:
        pass
    lines.append(f"Platform: {_platform_line(phone)}")
    lines.append(f"Python: {platform.python_version()} {platform.machine()}")
    try:
        from musegadget import diagnose
        result = diagnose.run()
        lines.append(f"Diagnosis: {'ok' if result.get('ok') else 'problems found'}")
        n = 0
        names: dict[str, str] = {}
        for check in result.get("checks") or ():
            name = str(check.get("check") or "?")
            base, _, account = name.partition("[")
            if account:                     # link[work] -> link[1]: no account names
                if name not in names:
                    n += 1
                    names[name] = f"{base}[{n}]"
                name = names[name]
            lines.append(f"  {name}: {check.get('status')}")
    except Exception as exc:
        lines.append(f"Diagnosis: not available ({type(exc).__name__})")
    try:
        from musegadget import crashreport
        crash = crashreport.last_crash()
        if crash:
            fault = crash.get("fault") or {}
            lines.append("Last crash: " + " ".join(
                str(x) for x in (crash.get("reason"), fault.get("cause"), fault.get("detail"),
                                 crash.get("version")) if x))
    except Exception:
        pass
    return _scrub("\n".join(lines)) + "\n"


def issue_url(report: str, device: str = "", version: str = __version__) -> str:
    """A new-issue link with the device report form filled in."""
    query = {"template": TEMPLATE, "title": f"[Device] {device or _platform_line(None)}",
             "version": version, "device": device, "app_report": report}
    url = f"https://github.com/{REPO}/issues/new?" + urllib.parse.urlencode(query)
    if len(url) > MAX_URL:
        query["app_report"] = report[: max(0, len(report) - (len(url) - MAX_URL) // 3 - 20)] + "\n(cut)"
        url = f"https://github.com/{REPO}/issues/new?" + urllib.parse.urlencode(query)
    return url


def report(phone: dict | str | None = None) -> dict:
    """{text, url, device}: what the app shows, then opens when the owner agrees."""
    if isinstance(phone, str):
        import json
        try:
            phone = json.loads(phone) if phone.strip() else {}
        except ValueError:
            phone = {}
    body = text(phone or None)
    device = _platform_line(phone or None)
    return {"text": body, "device": device, "url": issue_url(body, device)}


def _platform_line(phone: dict | None) -> str:
    if host.ANDROID:
        info = phone or {}
        if not info.get("model"):
            try:
                from musegadget.platforms.android import droid
                info = {**droid.call("info"), **info}
            except Exception:
                pass
        parts = [str(info.get(k)) for k in ("manufacturer", "model") if info.get(k)]
        android = info.get("android")
        sdk = info.get("sdk")
        return " ".join(parts + [f"Android {android}" if android else "Android",
                                 f"(API {sdk})" if sdk else ""]).strip()
    if host.WINDOWS:
        return f"Windows {platform.release()} ({platform.version()})"
    try:
        info = platform.freedesktop_os_release()
        return info.get("PRETTY_NAME") or "Linux"
    except (OSError, AttributeError):
        return f"Linux {platform.release()}"


_IP = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b|\b[0-9a-f]{0,4}(?::[0-9a-f]{0,4}){2,7}\b", re.I)
_IDS = re.compile(r"\b[a-z]+-[0-9a-f]{6}\b|mgst_\S+|\b[0-9a-f]{2}(?::[0-9a-f]{2}){5}\b", re.I)


def _scrub(body: str) -> str:
    """Belt and braces: drop anything that still looks like an address or an id."""
    from musegadget.platforms.android.droidapp import redact
    return _IDS.sub("***", _IP.sub("***", redact(body)))
