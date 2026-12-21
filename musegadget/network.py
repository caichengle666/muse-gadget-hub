# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# Licensed under the Apache License, Version 2.0 (the "License"); you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Proxy pool and online check (Windows port).

The PC is already on a LAN; it only needs to reach Muse, directly or
through a proxy where direct access is blocked. proxy.txt (or --proxy)
may list several, one per line: ``http://host:port``,
``socks5://[user:pass@]host:port`` or ``direct``. Each is timed by opening
a tunnel to the Muse server; the fastest that works is used. When a
connection through it fails or times out, ``failover()`` times the rest
and moves to the fastest of them; a failed one sits out ``BENCH_S``. A
live connection is never dropped just because another proxy got faster.

The proxy carries only this program's own traffic to Muse and GitHub
(the API, the Noise WSS link, device.update), never programs it starts.
SOCKS proxies resolve host names themselves.
"""

from __future__ import annotations

import http.client
import logging
import os
import socket
import ssl
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

PROXY_FILE = "proxy.txt"
DIRECT = "direct"
SCHEMES = ("http", "https", "socks5", "socks5h")
DEFAULT_PORTS = {"http": 8080, "https": 443, "socks5": 1080, "socks5h": 1080}
PROBE_HOST = ("api.muse.ai", 443)   # set_target() switches it to the Noise host
PROBE_TIMEOUT_S = 5.0
BENCH_S = 300.0                     # a proxy that failed is skipped this long
RERANK_S = 600.0                    # between connections, time them again after this


class ProxyError(ValueError):
    """A proxy setting cannot be used."""


@dataclass
class Entry:
    url: str                        # "direct", http(s)://..., socks5h://...
    latency_ms: int | None = None   # last timing; None: not timed or failed
    error: str = ""
    failed_at: float = float("-inf")

    @property
    def kind(self) -> str:
        return DIRECT if self.url == DIRECT else scheme(self.url)

    def benched(self, now: float) -> bool:
        return now - self.failed_at < BENCH_S


_lock = threading.RLock()
_pool: list[Entry] = []
_current: Entry | None = None
_target: tuple[str, int] = PROBE_HOST
_generation = 0                     # bumps on every switch, so cached openers rebuild
_chosen_at = float("-inf")


def scheme(proxy: str) -> str:
    return proxy.split("://", 1)[0].lower() if "://" in proxy else "http"


def normalize(line: str) -> str:
    """One proxy line as the URL used everywhere; ProxyError when unusable."""
    line = line.strip()
    if line.lower() == DIRECT:
        return DIRECT
    url = line if "://" in line else f"http://{line}"
    kind = scheme(url)
    if kind not in SCHEMES:
        raise ProxyError(f"proxy {shown(line)}: only http://, https://, socks5:// or direct")
    parsed = urllib.parse.urlsplit(url)
    try:
        port = parsed.port or DEFAULT_PORTS[kind]
    except ValueError:
        raise ProxyError(f"bad port in proxy {shown(line)}") from None
    if not parsed.hostname:
        raise ProxyError(f"no host in proxy {shown(line)}")
    if parsed.username is not None and parsed.password is None:
        raise ProxyError(f"proxy {shown(line)} has a user name but no password (user:pass@)")
    auth = parsed.netloc.rpartition("@")[0]
    host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
    kind = "socks5h" if kind == "socks5" else kind
    return f"{kind}://{auth + '@' if auth else ''}{host}:{port}"


def shown(proxy: str) -> str:
    """The proxy with its password hidden, for logs and replies."""
    if not proxy or proxy == DIRECT:
        return proxy
    parsed = urllib.parse.urlsplit(proxy if "://" in proxy else f"http://{proxy}")
    if parsed.password is None:
        return proxy
    netloc = f"{parsed.username}:***@{parsed.netloc.rpartition('@')[2]}"
    return urllib.parse.urlunsplit(parsed._replace(netloc=netloc))


def read_lines(arg: str = "", base_dir: Path | None = None) -> list[str]:
    """The proxy lines in force: --proxy (comma separated), else proxy.txt, else the environment."""
    if arg.strip():
        return [p.strip() for p in arg.split(",") if p.strip()]
    if base_dir is not None:
        try:
            text = (base_dir / PROXY_FILE).read_text(encoding="utf-8-sig")
        except OSError:
            text = ""
        lines = [line.split(" #", 1)[0].strip() for line in text.splitlines()
                 if not line.lstrip().startswith("#")]
        lines = [line for line in lines if line]
        if lines:
            return lines
    env = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY") or ""
    return [env] if env else []


def apply_proxy(arg: str = "", base_dir: Path | None = None, probe: bool = True) -> str:
    """Load the pool, time it and pick the fastest; return the one in use ("" for none)."""
    global _pool, _current, _generation
    urls: list[str] = []
    for line in read_lines(arg, base_dir):
        url = normalize(line)
        if url not in urls:
            urls.append(url)
    with _lock:
        _pool = [Entry(u) for u in urls]
        _current = _pool[0] if _pool else None
        _generation += 1
    if probe and len(_pool) > 1:
        choose()
    return current()


def set_target(host: str, port: int = 443) -> None:
    """Time proxies against this server (the Noise host the long connection uses)."""
    global _target
    _target = (host, port)


def target() -> tuple[str, int]:
    """The server proxies are timed against (host, port)."""
    return _target


def current() -> str:
    """The proxy in use: its URL, "direct", or "" when no proxy is configured."""
    with _lock:
        return _current.url if _current is not None else ""


def generation() -> int:
    return _generation


def pool() -> list[dict]:
    """Every proxy with its last timing, for device.health."""
    with _lock:
        now = time.monotonic()
        return [{"proxy": shown(e.url), "in_use": e is _current,
                 **({"latency_ms": e.latency_ms} if e.latency_ms is not None else {}),
                 **({"error": e.error} if e.error else {}),
                 **({"skipped_s": int(BENCH_S - (now - e.failed_at))} if e.benched(now) else {})}
                for e in _pool]


def _probe(entry: Entry) -> None:
    started = time.monotonic()
    try:
        tunnel(entry.url, *_target, timeout=PROBE_TIMEOUT_S).close()
    except OSError as exc:
        entry.latency_ms, entry.error = None, str(exc) or type(exc).__name__
        entry.failed_at = time.monotonic()
        return
    entry.latency_ms, entry.error = int((time.monotonic() - started) * 1000), ""


def probe_current() -> list[dict]:
    """Measure the active proxy once without changing the live connection."""
    with _lock:
        entry = _current
    if entry is not None:
        _probe(entry)
    return pool()


def choose(exclude: Entry | None = None) -> str:
    """Time every proxy not sitting out (in parallel) and switch to the fastest."""
    global _current, _generation, _chosen_at
    _chosen_at = time.monotonic()
    with _lock:
        now = time.monotonic()
        candidates = [e for e in _pool if e is not exclude and not e.benched(now)]
        if not candidates:     # every one failed lately: try them all again
            candidates = [e for e in _pool if e is not exclude] or list(_pool)
    if not candidates:
        return current()
    with ThreadPoolExecutor(max_workers=min(8, len(candidates))) as workers:
        list(workers.map(_probe, candidates))
    working = sorted((e for e in candidates if e.latency_ms is not None),
                     key=lambda e: e.latency_ms)
    with _lock:
        best = working[0] if working else candidates[0]
        if best is not _current:
            log.info("proxy: switching to %s (%s)", shown(best.url),
                     f"{best.latency_ms} ms" if best.latency_ms is not None else "none answered")
            _current = best
            _generation += 1
    return current()


def rerank_if_stale() -> str:
    """Between connections: with several proxies, pick the fastest again now and then."""
    if len(_pool) > 1 and time.monotonic() - _chosen_at >= RERANK_S:
        return choose()
    return current()


def _entry(url: str) -> Entry | None:
    return next((e for e in _pool if e.url == url), None)


def check(used: str | None = None) -> str:
    """After a connection that had been working dropped: keep the proxy if it still
    answers. ``used``: the proxy that connection went through; when another
    account already moved the pool off it, the one now in use is kept."""
    with _lock:
        entry = _current
        if used is not None and (entry is None or entry.url != used):
            return current()
    if entry is None or len(_pool) < 2:
        return current()
    _probe(entry)
    return current() if entry.latency_ms is not None else failover(entry.error, entry.url)


def failover(reason: str = "", used: str | None = None) -> str:
    """The connection through ``used`` (default: the current proxy) failed or timed
    out: bench it and, when it is still the one in use, move on. When another
    account's failover already switched away from it, the proxy now in use stays."""
    with _lock:
        failed = _current if used is None else _entry(used)
        if failed is None or len(_pool) < 2:
            return current()
        failed.failed_at = time.monotonic()
        failed.latency_ms, failed.error = None, reason or "connection failed"
        if failed is not _current:
            log.info("proxy %s failed (%s); already switched to %s", shown(failed.url),
                     failed.error, shown(current()))
            return current()
    log.warning("proxy %s failed (%s); trying the others", shown(failed.url), failed.error)
    return choose(exclude=failed)


def tunnel(url: str, host: str, port: int, timeout: float) -> socket.socket:
    """A TCP connection to host:port through ``url`` (an https:// proxy: to the proxy only)."""
    if not url or url == DIRECT:
        return socket.create_connection((host, port), timeout=timeout)
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme == "https":
        return socket.create_connection((parsed.hostname, parsed.port), timeout=timeout)
    try:
        from python_socks import ProxyError as Refused, ProxyType
        from python_socks.sync import Proxy
    except ImportError:
        raise OSError("proxies need the python-socks package: "
                      "python -m pip install python-socks[asyncio]") from None
    unquote = urllib.parse.unquote
    kind = ProxyType.HTTP if parsed.scheme == "http" else ProxyType.SOCKS5
    try:
        sock = Proxy(kind, parsed.hostname, parsed.port,
                     unquote(parsed.username) if parsed.username is not None else None,
                     unquote(parsed.password) if parsed.password is not None else None,
                     rdns=True).connect(host, port, timeout=timeout)
    except (Refused, TimeoutError, ValueError) as exc:     # ValueError: a login python-socks refuses
        raise OSError(f"proxy {shown(url)} could not reach {host}:{port}: {exc}") from None
    sock.settimeout(timeout)
    return sock


def open_socket(host: str, port: int, timeout: float) -> socket.socket:
    """A TCP connection to host:port through the proxy in use."""
    return tunnel(current(), host, port, timeout)


def ws_proxy():
    """websockets' ``proxy`` argument for the proxy in use (None: connect directly)."""
    url = current()
    return None if not url or url == DIRECT else url


class _TunnelHTTPSConnection(http.client.HTTPSConnection):
    def connect(self):
        timeout = self.timeout if isinstance(self.timeout, (int, float)) else 30
        sock = open_socket(self.host, self.port, timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


class _TunnelHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_TunnelHTTPSConnection, req, context=self._context)


def opener(context: ssl.SSLContext | None = None, *handlers) -> urllib.request.OpenerDirector:
    """urllib's opener for the proxy in use. Build a new one after ``generation()`` changes."""
    if context is None:
        from musegadget import tls
        context = tls.client_context()
    url = current()
    if url.startswith("https://"):
        proxies = urllib.request.ProxyHandler({"https": url})
        return urllib.request.build_opener(proxies, urllib.request.HTTPSHandler(context=context),
                                           *handlers)
    return urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                       _TunnelHTTPSHandler(context=context), *handlers)


def is_online(timeout: float = 5.0) -> bool:
    from musegadget import server_hosts
    try:
        open_socket(*server_hosts.probe_host(), timeout=timeout).close()
        return True
    except OSError:
        return False


def current_connection_entry() -> dict:
    return {"ssid": "", "security": "", "connected": is_online()}
