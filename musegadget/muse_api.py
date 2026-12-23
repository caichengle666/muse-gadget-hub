# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Client for the Muse device API: leased VM lookup."""

from __future__ import annotations

import http.client
import ipaddress
import json
import logging
import platform
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from musegadget import __version__, network, server_hosts, tls

log = logging.getLogger(__name__)

# Why the last call in this thread failed (for the link status; never a token).
_failure = threading.local()


def _fail(reason: str) -> None:
    _failure.reason = reason


def with_error(fn, *args, **kwargs):
    """``(fn(*args, **kwargs), why it failed or None)``, run in one thread."""
    _failure.reason = None
    try:
        return fn(*args, **kwargs), _failure.reason
    finally:
        _failure.reason = None

API_BASE = "https://api.muse.ai"
FETCH_PATH = "/fetch_vms"
REFRESH_PATH = "/device_token/refresh"
FETCH_TIMEOUT_S = 15   # the VM lookup's socket timeout (callers may bound the whole lookup by it)
MAX_REDIRECTS = 5      # followed within the origin, as on the ESP32
_DEFAULT_PORTS = {"http": 80, "ws": 80, "https": 443, "wss": 443}


def api_root(api_url_v2: str = "") -> str:
    """The URL that API paths are appended to: ``api_url_v2``, or the Muse API.

    ``api_url`` is ignored. Only older firmware reads it, adding ``/hatch``.
    A base this client doesn't allow (``server_hosts``) gives the Muse API.
    """
    if not server_hosts.api_allowed(api_url_v2):
        log.warning("saved Muse API server not allowed; using the default")
        api_url_v2 = ""
    return (api_url_v2 or API_BASE).rstrip("/")


# A URL's host and port as written: an IPv6 literal in brackets, or a name with
# no brackets, colons or user name; then an optional port.
_NETLOC = re.compile(r"(?:\[([^\[\]@]*)\]|([^\[\]:@]+))(?::[0-9]*)?")


def _origin(url: str) -> tuple[str, str, int] | None:
    """``url``'s scheme, host and port, normalized, or None if it has no origin.

    The host is read from the URL itself, not from ``urlsplit``'s ``hostname``:
    Pythons before the bracketed-host check take ``api.muse.ai`` as the host
    of ``https://[api.muse.ai].evil.example``. Brackets hold only an IPv6
    address. A URL with a user name, or without a host, has no origin.
    """
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    m = _NETLOC.fullmatch(parts.netloc)
    if scheme not in _DEFAULT_PORTS or not m:
        return None
    if m.group(1) is not None:
        try:
            host = ipaddress.IPv6Address(m.group(1)).compressed
        except ValueError:
            return None
    else:
        host = m.group(2).lower()
    return scheme, host, port if port is not None else _DEFAULT_PORTS[scheme]


def _request_url(root: str, path: str) -> str:
    """``root + path`` as sent: through the owner's relay when one is set
    (server_hosts.api_connect_root). ValueError for a URL the relay mode refuses."""
    url = server_hosts.api_connect_root(root) + path
    if server_hosts.relay() and not server_hosts.connect_allowed(url):
        raise ValueError("Muse API server not allowed with the relay set")
    return url


def same_origin(url: str, target: str) -> bool:
    """True when ``target`` has ``url``'s scheme, host and port.

    Every request that carries a token follows a redirect only this far, as
    the ESP32 does (``vm_api.c``): never to another host or port, nor from
    https to http.
    """
    here = _origin(url)
    return here is not None and here == _origin(target)


class _RedirectWithinOrigin(urllib.request.HTTPRedirectHandler):
    """Repeats a request at a redirect's target only within its origin.

    A GET follows any redirect there, and a POST only a 307 or 308, which
    repeat it with its body, for at most five redirects in all. Any other
    redirect, or one urllib can't parse, ends as an ``HTTPError`` with its
    3xx status before anything goes to the target: a failure worth retrying,
    never a rejected token.
    """

    def http_error_302(self, req, fp, code, msg, headers):
        # urllib parses Location before redirect_request sees it. A ValueError
        # there, or while following, is a redirect not followed, not a crash.
        try:
            return super().http_error_302(req, fp, code, msg, headers)
        except ValueError as exc:
            log.warning("HTTP %d: couldn't follow the redirect: %s", code, type(exc).__name__)
            return None

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        method = req.get_method()
        followed = getattr(req, "redirects_followed", 0)
        if not same_origin(req.full_url, newurl):
            log.warning("HTTP %d: not following a redirect to another origin", code)
            return None
        if method != "GET" and code not in (307, 308):
            log.warning("HTTP %d: not following a redirect of a %s", code, method)
            return None
        if followed >= MAX_REDIRECTS:
            log.warning("HTTP %d: not following more than %d redirects", code, MAX_REDIRECTS)
            return None
        # A proxy's credential belongs to the proxy: the proxy handler adds it
        # again if the new request goes through one.
        headers = {k: v for k, v in req.headers.items() if k.lower() != "proxy-authorization"}
        new = urllib.request.Request(newurl, data=req.data, headers=headers, method=method,
                                     origin_req_host=req.origin_req_host, unverifiable=True)
        new.redirects_followed = followed + 1
        return new


_opener: urllib.request.OpenerDirector | None = None
_opener_generation = -1
_opener_lock = threading.Lock()


def _open(req: urllib.request.Request, timeout: float):
    """Send ``req`` through the one opener every API request uses: the shared
    TLS context, and redirects only within the origin. It reads the proxy
    in use, built again whenever the proxy pool switches."""
    global _opener, _opener_generation
    with _opener_lock:
        if _opener is None or _opener_generation != network.generation():
            _opener_generation = network.generation()
            _opener = network.opener(tls.client_context(), _RedirectWithinOrigin())
    return _opener.open(req, timeout=timeout)


def user_agent() -> str:
    details = []
    try:
        model = Path("/proc/device-tree/model").read_text(errors="replace")
        model = model.replace("\x00", "").strip()
        if model:
            details.append(model)
    except OSError:
        pass
    details.append(f"{platform.system()} {platform.machine()}".strip())
    return (
        f"musegadget/{__version__} ({'; '.join(d for d in details if d)}) "
        f"Python/{platform.python_version()}"
    )


_VM_LABEL = re.compile(r"[A-Za-z0-9-]+")


def vm_session_id(vm: dict) -> str:
    """The VM id a session names for this fetch_vms entry: its vm_id, else the first host label of its vm_url
    (wss://<id>.<domain>/: letters, digits and dashes only), as the ESP32 derives it (esp32/main/vm_connect.h). A
    VM's name is never an id. "": none to take, so no session can name it."""
    vm_id = vm.get("vm_id")
    if isinstance(vm_id, str) and vm_id:
        return vm_id
    url = vm.get("vm_url")
    if not isinstance(url, str) or "://" not in url:
        return ""
    host = url.split("://", 1)[1]
    label, dot, _ = host.partition(".")
    return label if dot and _VM_LABEL.fullmatch(label) else ""


def fetch_vms_with_status(
    access_token: str, root: str = api_root()
) -> tuple[list[dict], int | None]:
    """Leased VMs for the device token, plus the HTTP status if one arrived.

    Returns ``(vms, status)``; ``status`` is ``None`` when no HTTP response
    was obtained. A 401 means the device token was rejected, which a retry
    won't fix; a ``None`` status is a transport failure worth retrying.
    """
    try:
        url = _request_url(root, FETCH_PATH)
    except ValueError as exc:
        log.error("VM fetch failed: %s", exc)
        _fail(f"VM fetch: {exc}")
        return [], None
    req = urllib.request.Request(url, method="GET")
    req.add_header("Authorization", f"Bearer {access_token}")
    req.add_header("X-API-Version", "1.0.0")
    req.add_header("User-Agent", user_agent())
    try:
        with _open(req, FETCH_TIMEOUT_S) as resp:
            status = resp.getcode()
            data = json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        log.error("VM fetch failed: HTTP %d", exc.code)
        _fail(f"VM fetch HTTP {exc.code}")
        return [], exc.code
    except (urllib.error.URLError, http.client.HTTPException, json.JSONDecodeError, UnicodeError, OSError) as exc:
        log.error("VM fetch failed: %s", exc)
        _fail(f"VM fetch: {type(exc).__name__}: {exc}")
        return [], None

    if not isinstance(data, dict):
        log.error("VM fetch: unexpected response type %s", type(data).__name__)
        _fail("VM fetch: unexpected response")
        return [], status
    if data.get("error_title") or data.get("backend_error_code"):
        log.error("VM fetch error: %s %s",
                  data.get("error_title") or "", data.get("backend_error_code") or "")
        _fail(f"VM fetch error: {data.get('error_title') or ''} {data.get('backend_error_code') or ''}".strip())
        return [], status
    vm_list = data.get("vm_list")
    if not isinstance(vm_list, list):
        log.error("VM fetch: missing vm_list")
        _fail("VM fetch: no vm_list")
        return [], status

    vms = []
    for entry in vm_list:
        if not isinstance(entry, dict):
            continue
        vm_url = entry.get("vm_ws_url") or entry.get("vm_url")
        vm_token = entry.get("vm_auth_token")
        if vm_url and vm_token:
            vms.append({
                "vm_url": vm_url,
                "vm_auth_token": vm_token,
                "vm_name": entry.get("vm_name", ""),
                "vm_id": entry.get("vm_id", ""),
                "is_default": bool(entry.get("default", False)),
            })
    log.info("VM fetch: %d VMs", len(vms))
    return vms, status


def _post_refresh(
    auth_header: str, device_id: str, root: str, sdk_token: str | None,
) -> dict | None:
    body = {"device_id": device_id}
    if sdk_token:
        body["sdk_token"] = sdk_token
    req = urllib.request.Request(
        _request_url(root, REFRESH_PATH),
        data=json.dumps(body).encode(),
        method="POST",
    )
    req.add_header("Authorization", auth_header)
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", user_agent())
    with _open(req, 15) as resp:
        data = json.loads(resp.read())
    if isinstance(data, dict) and isinstance(data.get("payload"), dict):
        data = data["payload"]
    if isinstance(data, dict) and data.get("access_token") and data.get("refresh_token"):
        return data
    log.warning("token refresh response missing tokens")
    return None


# refresh_device_token()'s status when the request went and no usable answer came back.
NO_ANSWER = 0


def may_have_rotated(status: int | None) -> bool:
    """Whether a refresh that ended with ``status`` and no tokens may still have
    rotated the pair on the server, so its refresh token may now be one behind
    (the server takes a token one rotation behind, never two). A request that
    never reached the API whole (None), a 3xx/4xx and a 503 (the API did not use
    the token) can't have; no usable answer (NO_ANSWER) and any other 5xx can."""
    if status is None or 300 <= status < 500 or status == 503:
        return False
    return status == NO_ANSWER or status >= 500


def refresh_device_token(
    refresh_token: str, device_id: str, root: str = api_root(),
    sdk_token: str | None = None,
) -> tuple[dict | None, int | None]:
    """Rotate the device token pair with the refresh token.

    Returns ``(tokens, status)``: ``tokens`` is None on failure, and
    ``status`` is the HTTP status that ended the attempt, None when the request
    never reached the API whole (connecting, TLS, the proxy, sending), or
    NO_ANSWER when it went and no usable answer came back (may_have_rotated()).
    A 401 means the refresh token was refused. One attempt only: a request that
    may have reached the API is never sent again here, as each one the server
    takes rotates the pair.

    The access token is never presented, as on the ESP32: the server can
    accept it and answer 200 with replacement tokens that every endpoint then
    rejects, which would overwrite working credentials.
    """
    # Apps now hand over refresh tokens that already carry the hatch_refresh:
    # prefix; doubling it makes the server reject it. Same rule as the ESP32.
    raw_refresh = refresh_token.rsplit(":", 1)[-1]
    try:
        tokens = _post_refresh(f"Bearer hatch_refresh:{raw_refresh}", device_id, root, sdk_token)
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            log.warning("token refresh rejected: device must be paired again")
        else:
            log.warning("token refresh failed: HTTP %d", exc.code)
        _fail(f"token refresh HTTP {exc.code}")
        return None, exc.code
    except (json.JSONDecodeError, UnicodeError) as exc:
        # The answer came and could not be read: the request went, and may have rotated the pair.
        log.warning("token refresh got no answer it could use: %s", type(exc).__name__)
        _fail(f"token refresh: no usable answer ({type(exc).__name__})")
        return None, NO_ANSWER
    except (urllib.error.URLError, ValueError) as exc:
        # urllib raises URLError only while it connects and sends, and a ValueError
        # here is a request that could not be built: the API never had it whole.
        log.warning("token refresh failed: %s", exc)
        _fail(f"token refresh: {type(exc).__name__}: {exc}")
        return None, None
    except Exception as exc:
        # While waiting for the answer or reading it (or something unexpected):
        # the request may have gone, and may have rotated the pair.
        log.warning("token refresh got no answer it could use: %s", type(exc).__name__)
        _fail(f"token refresh: no usable answer ({type(exc).__name__})")
        return None, NO_ANSWER
    if not tokens:
        _fail("token refresh: answer without tokens")
        return None, NO_ANSWER
    return tokens, 200
