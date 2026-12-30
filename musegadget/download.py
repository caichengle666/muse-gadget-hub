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

"""``file.download``: fetch a large file from a public https URL onto this device.

The device pulls the file itself (no 64 KiB file.write chunks through Muse), in
a background thread, so the command answers at once with a ``job_id`` that
``file.download_status`` and ``file.download_cancel`` take.

* ``urls`` (volumes) are fetched in order into one file. https only, and a
  redirect must stay https (at most ``MAX_REDIRECTS``).
* The bytes go to ``dest + ".part"`` (opened like file.write's partial: never
  through a symlink, binary on Windows), with ``dest + ".part.json"`` beside it
  recording the URLs, size, sha256 and, per volume, the bytes done and the
  server's ETag / Last-Modified. A later call with the same URLs resumes with
  ``Range``; only a 206 whose Content-Range starts where the part ends is
  appended, a 200 restarts that volume, a changed ETag / Last-Modified restarts
  the whole download.
* Network trouble is retried a few times inside the job; after that the job
  fails and the part stays for the next call. A sha256 or size mismatch, a
  cancel, changed parameters or going over ``max_bytes`` delete the part and
  its sidecar at once. ``dest`` appears only after the file is complete and
  verified (fsync, then an atomic rename; without ``overwrite`` an existing
  ``dest`` is never replaced).
* Route: the owner's relay (``server_hosts.relay()``, which the daemon loaded
  from MUSEGADGET_RELAY, the app's setting or relay.txt) for a Muse file link
  (``https://muse.ai/files/...``), connected the way the daemon reaches the
  relay (through the proxy in use, if any); then the proxy in use from the
  network pool; then direct. A connection that fails or times out moves to the
  next. The result names it in ``via``.
* Parts this module creates are listed in ``downloads.json`` in the state dir;
  at daemon start the ones untouched for ``STALE_S`` are deleted
  (``cleanup_stale``). Nothing else on the disk is scanned.
"""

from __future__ import annotations

import base64
import contextlib
import errno
import hashlib
import http.client
import json
import logging
import math
import os
import re
import shutil
import socket
import ssl
import stat
import threading
import time
import urllib.parse
import uuid
from pathlib import Path

from musegadget import control, fileops

log = logging.getLogger(__name__)

PART_SUFFIX = ".part"
SIDECAR_SUFFIX = ".part.json"
REGISTRY_FILE = "downloads.json"
STALE_S = 24 * 3600
DEFAULT_MAX_BYTES = 50 * 1000 ** 3          # 50 GB, all volumes together
MIN_FREE_BYTES = 1000 ** 3                  # keep at least 1 GB free
SPACE_MARGIN = 1.10                         # need the remaining bytes + 10 %
CONNECT_TIMEOUT_S = 15.0
READ_TIMEOUT_S = 60.0                       # idle: no byte for this long
MAX_REDIRECTS = 5
RETRIES = 4                                 # network failures retried inside one job
BACKOFF_S = (2.0, 5.0, 10.0, 20.0)
CHUNK = 1 << 20
SIDECAR_EVERY_BYTES = 8 << 20
SIDECAR_EVERY_S = 2.0
MAX_WAIT_MS = 300_000
MAX_URLS = 100
MAX_URL_LEN = 8192
KEEP_JOBS = 20
USER_AGENT = "muse-gadget-hub file.download"
# The relay answers these when it lacks the /files route or cannot reach Muse: try the next route.
_RELAY_PASS_STATUSES = frozenset({401, 404, 405, 502, 503, 504})
SCHEMES = ("https",)                        # tests may widen this to reach a local server

VIA_RELAY, VIA_PROXY, VIA_DIRECT = "relay", "proxy", "direct"
RUNNING, DONE, FAILED, CANCELLED = "running", "done", "failed", "cancelled"

_SHA256 = re.compile(r"[0-9a-fA-F]{64}")
_CONTENT_RANGE = re.compile(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", re.I)
_CONTENT_RANGE_UNSAT = re.compile(r"bytes\s+\*/(\d+)", re.I)


class DownloadError(Exception):
    """A file.download call that cannot be done as asked (told to Muse as is)."""


class _Network(Exception):
    """A transfer problem worth retrying (connection, timeout, cut off, 5xx)."""


class _Fatal(Exception):
    """The job cannot finish. ``discard``: delete the part and its sidecar."""

    def __init__(self, message: str, discard: bool = False):
        super().__init__(message)
        self.discard = discard


class _RestartAll(Exception):
    """The file changed on the server: start the whole download again."""


class _Stopped(Exception):
    """Cancelled (``cancel`` True) or the daemon is shutting down."""

    def __init__(self, cancel: bool):
        super().__init__("cancelled" if cancel else "stopped: the daemon is shutting down")
        self.cancel = cancel


# --- Parameters ------------------------------------------------------------------------

def _check_url(url: object) -> str:
    if not isinstance(url, str) or not url.strip():
        raise DownloadError("each url must be a non-empty string")
    url = url.strip()
    if len(url) > MAX_URL_LEN:
        raise DownloadError("url too long")
    try:
        parts = urllib.parse.urlsplit(url)
        parts.port
    except ValueError:
        raise DownloadError(f"not a valid url: {url[:200]}") from None
    if parts.scheme.lower() not in SCHEMES:
        raise DownloadError("only https:// urls can be downloaded")
    if not parts.hostname or parts.username is not None or parts.password is not None:
        raise DownloadError("the url needs a host and no user name or password")
    if any(c in url for c in "\r\n\t "):
        raise DownloadError("the url must not contain spaces or line breaks")
    return url


def _int_param(params: dict, name: str, default=None, minimum: int = 0):
    value = params.get(name)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or (isinstance(value, float) and not math.isfinite(value)) or value != int(value):
        raise DownloadError(f"{name} must be a whole number")
    value = int(value)
    if value < minimum:
        raise DownloadError(f"{name} must be >= {minimum}")
    return value


def _bool_param(params: dict, name: str, default: bool) -> bool:
    value = params.get(name)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise DownloadError(f"{name} must be true or false")
    return value


def parse_params(params: dict) -> dict:
    """file.download's parameters, checked; DownloadError when unusable."""
    url, urls = params.get("url"), params.get("urls")
    if url is not None and urls is not None:
        raise DownloadError("give url or urls, not both")
    if urls is None:
        if url is None:
            raise DownloadError("url (or urls) is required")
        urls = [url]
    if not isinstance(urls, list) or not urls:
        raise DownloadError("urls must be a non-empty list of https urls")
    if len(urls) > MAX_URLS:
        raise DownloadError(f"at most {MAX_URLS} urls")
    urls = [_check_url(u) for u in urls]
    try:
        dest = fileops.require_writable(params.get("dest"))
    except fileops.FileOpError as exc:
        raise DownloadError(str(exc).replace("path must", "dest must", 1)) from None
    if dest.endswith(("/", "\\")) or os.path.basename(dest) in ("", ".", ".."):
        raise DownloadError("dest must name a file")
    dest = os.path.normpath(dest)
    sha256 = params.get("sha256")
    if sha256 is not None:
        if not isinstance(sha256, str) or not _SHA256.fullmatch(sha256.strip()):
            raise DownloadError("sha256 must be 64 hex characters")
        sha256 = sha256.strip().lower()
    size = _int_param(params, "size")
    max_bytes = _int_param(params, "max_bytes", DEFAULT_MAX_BYTES, minimum=1)
    if size is not None and size > max_bytes:
        raise DownloadError(f"size {size} is over max_bytes {max_bytes}")
    wait_ms = _int_param(params, "wait_ms", 0)
    return {
        "urls": urls, "dest": dest, "sha256": sha256, "size": size, "max_bytes": max_bytes,
        "overwrite": _bool_param(params, "overwrite", False),
        "create_parents": _bool_param(params, "create_parents", False),
        "wait_ms": min(wait_ms, MAX_WAIT_MS),
    }


# --- Routing ---------------------------------------------------------------------------

def relay_url(url: str, relay: str | None = None) -> str | None:
    """The relay's address for a Muse file link (https://muse.ai/files/..., or on api.muse.ai), or None
    when no relay is set or the url is not one: only that host and path are rewritten."""
    from musegadget import server_hosts
    relay = server_hosts.relay() if relay is None else relay
    if not relay:
        return None
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port or 443
    except ValueError:
        return None
    if (parts.scheme.lower() != "https" or (parts.hostname or "").lower() not in server_hosts.FILES_HOSTS
            or port != 443 or parts.username is not None
            or not parts.path.startswith(server_hosts.RELAY_FILES_PREFIX + "/")):
        return None
    return urllib.parse.urlunsplit(("https", relay, parts.path, parts.query, ""))


def _proxy_in_use() -> str:
    from musegadget import network
    current = network.current()
    return "" if not current or current == network.DIRECT else current


def routes(url: str) -> list[tuple[str, str, str]]:
    """(via, url, proxy) to try in order: relay, the proxy in use, direct."""
    proxy = _proxy_in_use()
    out = []
    relayed = relay_url(url)
    if relayed:
        out.append((VIA_RELAY, relayed, proxy))     # the daemon reaches its relay this way too
    if proxy:
        out.append((VIA_PROXY, url, proxy))
    out.append((VIA_DIRECT, url, ""))
    return out


# --- Transport -------------------------------------------------------------------------

def _context() -> ssl.SSLContext:
    from musegadget import tls
    return tls.client_context()


def _connect_through(proxy: str, host: str, port: int) -> socket.socket:
    """A TCP connection to host:port, through ``proxy`` ("" for none)."""
    from musegadget import network
    if not proxy:
        return socket.create_connection((host, port), timeout=CONNECT_TIMEOUT_S)
    parsed = urllib.parse.urlsplit(proxy)
    if parsed.scheme != "https":
        return network.tunnel(proxy, host, port, timeout=CONNECT_TIMEOUT_S)
    # https:// in proxy.txt: a CONNECT proxy, as urllib's ProxyHandler uses it.
    sock = socket.create_connection((parsed.hostname, parsed.port or 443), timeout=CONNECT_TIMEOUT_S)
    try:
        lines = [f"CONNECT {host}:{port} HTTP/1.1", f"Host: {host}:{port}"]
        if parsed.username is not None:
            login = (f"{urllib.parse.unquote(parsed.username)}:"
                     f"{urllib.parse.unquote(parsed.password or '')}")
            lines.append("Proxy-Authorization: Basic "
                         + base64.b64encode(login.encode()).decode("ascii"))
        sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
        head = b""
        while b"\r\n\r\n" not in head:
            data = sock.recv(4096)
            if not data or len(head) > 65536:
                raise OSError(f"proxy {network.shown(proxy)} closed the CONNECT")
            head += data
        first = head.split(b"\r\n", 1)[0]
        status = first.split()
        if len(status) < 2 or status[1] != b"200":
            shown_line = first[:100].decode("latin-1")
            raise OSError(f"proxy {network.shown(proxy)} refused CONNECT: {shown_line}")
    except BaseException:
        sock.close()
        raise
    return sock


class _Connection(http.client.HTTPSConnection):
    """https to host:port through ``proxy``: connect within 15 s, then 60 s per read."""

    def __init__(self, host: str, port: int, proxy: str, context: ssl.SSLContext):
        super().__init__(host, port, timeout=CONNECT_TIMEOUT_S, context=context)
        self._proxy = proxy
        self._ssl_context = context

    def connect(self):
        sock = _connect_through(self._proxy, self.host, self.port)
        try:
            sock.settimeout(CONNECT_TIMEOUT_S)
            self.sock = self._ssl_context.wrap_socket(sock, server_hostname=self.host)
        except BaseException:
            sock.close()
            raise
        self.sock.settimeout(READ_TIMEOUT_S)


def make_connection(scheme: str, host: str, port: int, proxy: str) -> http.client.HTTPConnection:
    """The connection for one request (tests replace this to reach a local server)."""
    return _Connection(host, port, proxy, _context())


class _Response:
    def __init__(self, conn, resp, url: str):
        self.conn, self.resp, self.url = conn, resp, url
        self.status = resp.status

    def header(self, name: str) -> str | None:
        return self.resp.getheader(name)

    def read(self, n: int) -> bytes:
        return self.resp.read(n)

    def interrupt(self) -> None:
        """From another thread: end a blocked read (it then fails or sees the end)."""
        sock = getattr(self.conn, "sock", None)
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.resp.close()
        with contextlib.suppress(Exception):
            self.conn.close()


def _request_once(url: str, headers: dict, proxy: str, method: str = "GET"):
    parts = urllib.parse.urlsplit(url)
    scheme = parts.scheme.lower()
    port = parts.port or (443 if scheme == "https" else 80)
    conn = make_connection(scheme, parts.hostname, port, proxy)
    path = urllib.parse.urlunsplit(("", "", parts.path or "/", parts.query, ""))
    host_header = parts.hostname if parts.port in (None, 443 if scheme == "https" else 80) \
        else f"{parts.hostname}:{parts.port}"
    try:
        conn.connect()
    except (OSError, http.client.HTTPException) as exc:
        conn.close()
        raise _ConnectFailed(f"{type(exc).__name__}: {exc}") from None
    try:
        conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        conn.putheader("Host", host_header)
        conn.putheader("User-Agent", USER_AGENT)
        conn.putheader("Accept-Encoding", "identity")      # bytes as stored: Range and sha256 hold
        for name, value in headers.items():
            conn.putheader(name, value)
        conn.endheaders()
        resp = conn.getresponse()
    except (OSError, http.client.HTTPException) as exc:
        conn.close()
        raise _Network(f"{type(exc).__name__}: {exc}") from None
    return _Response(conn, resp, url)


class _ConnectFailed(_Network):
    """Could not open the connection at all: the next route is tried."""


def open_url(url: str, headers: dict, proxy: str) -> _Response:
    """GET ``url``, following redirects that stay on https (at most MAX_REDIRECTS).
    ``headers`` (Range...) go with every hop."""
    for _hop in range(MAX_REDIRECTS + 1):
        response = _request_once(url, headers, proxy)
        if response.status not in (301, 302, 303, 307, 308):
            return response
        location = response.header("Location")
        response.close()
        if not location:
            raise _Fatal(f"redirect {response.status} without a Location")
        target = urllib.parse.urljoin(url, location.strip())
        if urllib.parse.urlsplit(target).scheme.lower() not in SCHEMES:
            raise _Fatal("refused a redirect away from https")
        url = target
    raise _Fatal(f"more than {MAX_REDIRECTS} redirects")


# --- Files and the registry ------------------------------------------------------------

def part_path(dest: str) -> str:
    return dest + PART_SUFFIX


def sidecar_path(dest: str) -> str:
    return dest + SIDECAR_SUFFIX


def _unlink(path: str) -> None:
    with contextlib.suppress(FileNotFoundError):
        os.unlink(path)


def _discard(dest: str) -> None:
    _unlink(part_path(dest))
    _unlink(sidecar_path(dest))
    _unregister(part_path(dest))


def _read_sidecar(dest: str) -> dict | None:
    try:
        fd = fileops._open_partial(sidecar_path(dest), os.O_RDONLY)
    except (OSError, fileops.FileOpError):
        return None
    try:
        with os.fdopen(fd, "rb") as f:
            data = json.loads(f.read(1 << 20).decode("utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write_sidecar(dest: str, data: dict) -> None:
    path = sidecar_path(dest)
    head, tail = os.path.split(path)
    tmp = os.path.join(head, f".{tail}.{uuid.uuid4().hex[:8]}.tmp")
    fd = fileops._open_partial(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(json.dumps(data).encode("utf-8"))
        os.replace(tmp, path)
    except BaseException:
        _unlink(tmp)
        raise


_registry_lock = threading.Lock()


def _registry_file() -> Path | None:
    try:
        from musegadget import config
        return config.state_dir() / REGISTRY_FILE
    except Exception:
        return None


def _load_registry(file: Path) -> dict:
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    parts = data.get("parts") if isinstance(data, dict) else None
    return parts if isinstance(parts, dict) else {}


def _save_registry(file: Path, parts: dict) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    tmp = file.with_name(f".{file.name}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(json.dumps({"parts": parts}, indent=1), encoding="utf-8")
    os.replace(tmp, file)


def _register(part: str) -> None:
    file = _registry_file()
    if file is None:
        return
    with _registry_lock:
        parts = _load_registry(file)
        if part not in parts:
            parts[part] = {"created": int(time.time())}
            with contextlib.suppress(OSError):
                _save_registry(file, parts)


def _unregister(part: str) -> None:
    file = _registry_file()
    if file is None:
        return
    with _registry_lock:
        parts = _load_registry(file)
        if parts.pop(part, None) is not None:
            with contextlib.suppress(OSError):
                _save_registry(file, parts)


def cleanup_stale(now: float | None = None, max_age_s: float = STALE_S) -> list[str]:
    """At daemon start: delete the .part (and .part.json) files file.download left that
    have not been written to for ``max_age_s``. Only files in the registry are touched."""
    file = _registry_file()
    if file is None:
        return []
    now = time.time() if now is None else now
    removed = []
    with _registry_lock:
        parts = _load_registry(file)
        keep = {}
        for part, info in parts.items():
            if not isinstance(part, str) or not part.endswith(PART_SUFFIX):
                continue
            dest = part[:-len(PART_SUFFIX)]
            try:
                st = os.lstat(part)
                touched = st.st_mtime
            except OSError:
                st, touched = None, None
            if touched is None:
                with contextlib.suppress(OSError):
                    touched = os.lstat(sidecar_path(dest)).st_mtime
            if touched is None:
                continue            # both gone: drop the entry
            if now - touched < max_age_s:
                keep[part] = info
                continue
            for path in (part, sidecar_path(dest)):
                with contextlib.suppress(OSError):
                    if not stat.S_ISDIR(os.lstat(path).st_mode):
                        os.unlink(path)
                        removed.append(path)
        if keep != parts:
            with contextlib.suppress(OSError):
                _save_registry(file, keep)
    if removed:
        log.info("file.download: removed %d stale partial file(s)", len(removed))
    return removed


def _sha256_file(path: str, stop=None) -> str:
    digest = hashlib.sha256()
    fd = fileops._open_partial(path, os.O_RDONLY) if path.endswith(PART_SUFFIX) \
        else os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    with os.fdopen(fd, "rb") as f:
        for block in iter(lambda: f.read(CHUNK), b""):
            if stop is not None:
                stop()
            digest.update(block)
    return digest.hexdigest()


def _free_bytes(directory: str) -> int | None:
    try:
        return shutil.disk_usage(directory).free
    except OSError:
        return None


def _check_space(directory: str, remaining: int) -> None:
    free = _free_bytes(directory)
    if free is None or remaining <= 0:
        return
    need = int(remaining * SPACE_MARGIN)
    if free < need or free - remaining < MIN_FREE_BYTES:
        raise _Fatal(f"not enough disk space: {remaining} bytes still to download, "
                     f"{free} free (need the size + 10% and 1 GB left over)")


# --- Jobs ------------------------------------------------------------------------------

class Job:
    def __init__(self, spec: dict):
        self.id = uuid.uuid4().hex[:12]
        self.spec = spec
        self.dest = spec["dest"]
        self.account = control.current()   # who started it: only they see and cancel it
        self.state = RUNNING
        self.bytes = 0                  # in the part now (all volumes)
        self.fetched = 0                # downloaded by this job (for the speed)
        self.resumed_from = 0
        self.total = spec["size"]
        self.volume = 0
        self.via = ""
        self.error = ""
        self.already = False
        self.sha256 = ""
        self.started = time.time()
        self._t0 = time.monotonic()
        self.finished_at: float | None = None
        self._cancel = threading.Event()
        self._shutdown = threading.Event()
        self._done = threading.Event()
        self.thread: threading.Thread | None = None
        self.active = None              # the response being read, closed to unblock a stop

    def interrupt(self) -> None:
        active = self.active
        if active is not None:
            active.interrupt()

    def same_request(self, spec: dict) -> bool:
        keys = ("urls", "dest", "sha256", "size", "max_bytes", "overwrite")
        return all(self.spec.get(k) == spec.get(k) for k in keys)

    def stop_check(self) -> None:
        if self._cancel.is_set():
            raise _Stopped(True)
        if self._shutdown.is_set():
            raise _Stopped(False)

    def sleep(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.stop_check()
            time.sleep(min(0.2, max(0.0, end - time.monotonic())))
        self.stop_check()

    def seconds(self) -> float:
        end = self.finished_at if self.finished_at is not None else time.monotonic()
        return max(0.0, end - self._t0)

    def status(self) -> dict:
        seconds = self.seconds()
        out = {"job_id": self.id, "state": self.state, "dest": self.dest,
               "bytes": self.bytes, "seconds": round(seconds, 1),
               "speed_bps": int(self.fetched / seconds) if seconds > 0 else 0,
               "volume": self.volume, "volumes": len(self.spec["urls"])}
        if self.total is not None:
            out["total"] = self.total
        if self.via:
            out["via"] = self.via
        if self.resumed_from:
            out["resumed_from"] = self.resumed_from
        if self.already:
            out["already"] = True
        if self.sha256:
            out["sha256"] = self.sha256
        if self.error:
            out["error"] = self.error
        return out


_jobs: dict[str, Job] = {}
_jobs_lock = threading.Lock()


def _remember_locked(job: Job) -> None:
    """Under _jobs_lock."""
    _jobs[job.id] = job
    finished = [j for j in _jobs.values() if j.state != RUNNING]
    for old in sorted(finished, key=lambda j: j.started)[:max(0, len(_jobs) - KEEP_JOBS)]:
        _jobs.pop(old.id, None)


def _running_for_locked(dest: str, other_than: Job | None = None) -> Job | None:
    """Under _jobs_lock: the running job writing dest (not other_than)."""
    return next((j for j in _jobs.values()
                 if j.state == RUNNING and j is not other_than
                 and os.path.normcase(j.dest) == os.path.normcase(dest)), None)


def _visible(job: Job) -> bool:
    """Each account sees and cancels only its own jobs; a local caller (no account) all."""
    caller = control.current()
    return caller is None or job.account in (caller, None)


class _Worker:
    """One job's transfer, run in its thread."""

    def __init__(self, job: Job):
        self.job = job
        self.spec = job.spec
        self.dest = job.dest
        self.part = part_path(self.dest)
        self.urls = self.spec["urls"]
        self.side: dict = {}
        self.hasher = None              # sha256 of the part so far, when known in order
        self._saved_at = 0.0
        self._saved_bytes = 0

    # Sidecar -------------------------------------------------------------------------
    def fresh_sidecar(self) -> dict:
        return {"version": 1, "urls": self.urls, "size": self.spec["size"],
                "sha256": self.spec["sha256"],
                "volumes": [{"done": 0, "etag": None, "last_modified": None, "length": None}
                            for _ in self.urls]}

    def save(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and (self.job.bytes - self._saved_bytes < SIDECAR_EVERY_BYTES
                          and now - self._saved_at < SIDECAR_EVERY_S):
            return
        _write_sidecar(self.dest, self.side)
        self._saved_at, self._saved_bytes = now, self.job.bytes

    def done_before(self, index: int) -> int:
        return sum(v["done"] for v in self.side["volumes"][:index])

    def truncate(self, length: int) -> None:
        fd = fileops._open_partial(self.part, os.O_WRONLY)
        try:
            os.ftruncate(fd, length)
        finally:
            os.close(fd)

    def start_fresh(self) -> None:
        fd = fileops._open_partial(self.part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        os.close(fd)
        self.side = self.fresh_sidecar()
        self.job.bytes = 0
        self.hasher = hashlib.sha256()
        _register(self.part)
        self.save(force=True)

    def prepare(self) -> None:
        """Resume a part left by the same request, or start a new one."""
        old = _read_sidecar(self.dest)
        try:
            part_size = os.lstat(self.part)
            if not stat.S_ISREG(part_size.st_mode):
                raise _Fatal(f"{self.part} exists and is not a regular file")
            part_size = part_size.st_size
        except FileNotFoundError:
            part_size = None
        same = (old is not None and old.get("urls") == self.urls
                and isinstance(old.get("volumes"), list) and len(old["volumes"]) == len(self.urls))
        # Only the URLs decide (a sha256 or size given now is checked at the end anyway).
        if not same or part_size is None:
            if old is not None or part_size is not None:
                log.info("file.download: discarding a partial download of other urls")
                _discard(self.dest)
            self.start_fresh()
            return
        volumes = []
        for v in old["volumes"]:
            done = v.get("done") if isinstance(v, dict) else None
            volumes.append({"done": done if isinstance(done, int) and done >= 0 else 0,
                            "etag": v.get("etag") if isinstance(v, dict) else None,
                            "last_modified": v.get("last_modified") if isinstance(v, dict) else None,
                            "length": v.get("length") if isinstance(v, dict) else None})
        # Trust the bytes on disk: volumes are contiguous, so what the sidecar claims
        # past the part's end (an update not yet written) is fetched again.
        left = part_size
        for v in volumes:
            v["done"] = min(v["done"], left)
            left -= v["done"]
        kept = sum(v["done"] for v in volumes)
        if kept != part_size:
            self.truncate(kept)
        self.side = {**self.fresh_sidecar(), "volumes": volumes}
        self.job.bytes = self.job.resumed_from = kept
        self.hasher = hashlib.sha256() if kept == 0 else None
        _register(self.part)
        self.save(force=True)
        if kept:
            log.info("file.download %s: resuming at %d bytes", self.job.id, kept)

    # Transfer ------------------------------------------------------------------------
    def run(self) -> None:
        job, spec = self.job, self.spec
        dest = self.dest
        parent = os.path.dirname(dest)
        if spec["create_parents"]:
            os.makedirs(parent, exist_ok=True)
        if not os.path.isdir(parent):
            raise _Fatal(f"the folder {parent} does not exist (create_parents=true makes it)")
        if os.path.lexists(dest):
            if os.path.isdir(dest) and not os.path.islink(dest):
                raise _Fatal("dest is a directory")
            if spec["sha256"] and os.path.isfile(dest) and not os.path.islink(dest):
                if _sha256_file(dest, job.stop_check) == spec["sha256"]:
                    job.already, job.sha256 = True, spec["sha256"]
                    job.bytes = os.path.getsize(dest)
                    job.total = job.bytes
                    return
            if not spec["overwrite"]:
                raise _Fatal("dest exists and overwrite is false")
        if spec["size"] is not None:
            already = 0
            with contextlib.suppress(OSError):
                already = os.lstat(self.part).st_size
            _check_space(parent, spec["size"] - min(already, spec["size"]))
        restarts = 0
        while True:
            try:
                self.prepare()
                for index in range(len(self.urls)):
                    self.fetch_volume(index)
                break
            except _RestartAll:
                restarts += 1
                if restarts > 2:
                    raise _Fatal("the file keeps changing on the server", discard=True) from None
                log.info("file.download %s: the file changed on the server; starting over", job.id)
                _discard(dest)
        self.finish()

    def fetch_volume(self, index: int) -> None:
        job = self.job
        job.volume = index
        failures = restarts = 0
        progress_at_failure = -1
        while True:
            job.stop_check()
            vol = self.side["volumes"][index]
            if vol["length"] is not None and vol["done"] >= vol["length"]:
                return
            try:
                if self.transfer(index):
                    return
                restarts += 1       # the volume was restarted (200 / odd 206 / 416): ask again
                if restarts > 3:
                    raise _Fatal(f"the server keeps answering ranges wrongly (volume {index + 1})",
                                 discard=True)
            except _Network as exc:
                # Count failures in a row: one that came after new bytes starts over at 1.
                failures = 1 if job.bytes > progress_at_failure >= 0 else failures + 1
                progress_at_failure = job.bytes
                with contextlib.suppress(OSError):
                    self.save(force=True)
                if failures > RETRIES:
                    raise _Fatal(f"network: {exc} (the partial file is kept; call again with "
                                 "the same parameters to resume)") from None
                wait = BACKOFF_S[min(failures - 1, len(BACKOFF_S) - 1)]
                log.info("file.download %s: %s; retrying in %.0f s", job.id, exc, wait)
                job.sleep(wait)

    def open_any(self, url: str, headers: dict) -> _Response:
        last = None
        for via, target, proxy in routes(url):
            self.job.stop_check()
            try:
                response = open_url(target, headers, proxy)
            except _ConnectFailed as exc:
                last = exc
                log.info("file.download %s: %s route failed: %s", self.job.id, via, exc)
                continue
            if via == VIA_RELAY and response.status in _RELAY_PASS_STATUSES:
                # A relay without the /files route (an older worker) or one that cannot
                # reach the official host: the next route may still work.
                last = _Network(f"relay answered HTTP {response.status}")
                response.close()
                log.info("file.download %s: %s", self.job.id, last)
                continue
            self.job.via = via
            return response
        raise _Network(str(last) if last else "no route")

    def transfer(self, index: int) -> bool:
        """One request for volume ``index``; True when the volume is complete."""
        job, spec = self.job, self.spec
        vol = self.side["volumes"][index]
        offset = vol["done"]
        headers = {}
        if offset > 0:
            headers["Range"] = f"bytes={offset}-"
        response = self.open_any(self.urls[index], headers)
        job.active = response
        try:
            job.stop_check()
            status = response.status
            etag, modified = response.header("ETag"), response.header("Last-Modified")
            if offset > 0 and status in (200, 206):
                if (vol["etag"] and etag and etag != vol["etag"]) or \
                        (vol["last_modified"] and modified and modified != vol["last_modified"]):
                    raise _RestartAll()
            if status == 416 and offset > 0:
                m = _CONTENT_RANGE_UNSAT.match(response.header("Content-Range") or "")
                if m and int(m.group(1)) == offset:
                    vol["length"] = offset          # it was already whole
                    self.save(force=True)
                    return True
                self.restart_volume(index)
                return False
            if status >= 500 or status == 429:
                raise _Network(f"HTTP {status}")
            if status == 206:
                m = _CONTENT_RANGE.match(response.header("Content-Range") or "")
                if offset == 0 or not m or int(m.group(1)) != offset:
                    log.info("file.download %s: unexpected Content-Range; restarting volume %d",
                             job.id, index)
                    self.restart_volume(index)
                    return False
                length = int(m.group(3)) if m.group(3) != "*" else None
            elif status == 200:
                if offset > 0:
                    log.info("file.download %s: server ignored Range; restarting volume %d",
                             job.id, index)
                    self.restart_volume(index, write=False)
                    offset = 0
                length = response.header("Content-Length")
                length = int(length) if length and length.isdigit() else None
            else:
                raise _Fatal(f"HTTP {status} for volume {index + 1}")
            vol["etag"], vol["last_modified"] = etag, modified
            if length is not None:
                vol["length"] = length
                if len(self.urls) == 1 and spec["size"] is None:
                    job.total = length
                prior = self.done_before(index)
                if prior + length > spec["max_bytes"]:
                    raise _Fatal(f"over max_bytes ({prior + length} > {spec['max_bytes']})",
                                 discard=True)
                if spec["size"] is not None and prior + length > spec["size"]:
                    raise _Fatal(f"the server's file is larger than size ({prior + length} > "
                                 f"{spec['size']})", discard=True)
                if spec["size"] is None or index > 0:
                    _check_space(os.path.dirname(self.dest), length - offset)
            self.save(force=True)
            return self.stream(index, response, length)
        finally:
            job.active = None
            response.close()

    def restart_volume(self, index: int, write: bool = True) -> None:
        start = self.done_before(index)
        self.truncate(start)
        for later in self.side["volumes"][index:]:
            later.update(done=0, etag=None, last_modified=None, length=None)
        self.job.bytes = start
        self.hasher = hashlib.sha256() if start == 0 else None
        if write:
            self.save(force=True)

    def stream(self, index: int, response: _Response, length: int | None) -> bool:
        job, spec = self.job, self.spec
        vol = self.side["volumes"][index]
        fd = fileops._open_partial(self.part, os.O_WRONLY)
        try:
            with os.fdopen(fd, "wb") as f:
                f.seek(self.done_before(index) + vol["done"])
                while True:
                    job.stop_check()
                    try:
                        block = response.read(CHUNK)
                    except (OSError, http.client.HTTPException, AttributeError, ValueError) as exc:
                        f.flush()
                        job.stop_check()        # a stop ended the read
                        raise _Network(f"{type(exc).__name__}: {exc}") from None
                    if not block:
                        job.stop_check()        # a stop may look like the end of the body
                        break
                    if job.bytes + len(block) > spec["max_bytes"]:
                        raise _Fatal(f"over max_bytes ({spec['max_bytes']})", discard=True)
                    if spec["size"] is not None and job.bytes + len(block) > spec["size"]:
                        raise _Fatal(f"more bytes than size ({spec['size']})", discard=True)
                    f.write(block)
                    if self.hasher is not None:
                        self.hasher.update(block)
                    vol["done"] += len(block)
                    job.bytes += len(block)
                    job.fetched += len(block)
                    if job.bytes - self._saved_bytes >= SIDECAR_EVERY_BYTES or \
                            time.monotonic() - self._saved_at >= SIDECAR_EVERY_S:
                        f.flush()
                        self.save(force=True)
                f.flush()
        finally:
            with contextlib.suppress(OSError):
                self.save(force=True)
        if length is not None and vol["done"] < length:
            raise _Network(f"connection closed at {vol['done']} of {length} bytes")
        if length is None:
            vol["length"] = vol["done"]
            self.save(force=True)
        return True

    def finish(self) -> None:
        job, spec = self.job, self.spec
        size = os.lstat(self.part).st_size
        if spec["size"] is not None and size != spec["size"]:
            raise _Fatal(f"size mismatch: got {size} bytes, expected {spec['size']}", discard=True)
        fd = fileops._open_partial(self.part, os.O_RDWR)
        try:
            os.fsync(fd)
            if os.name != "nt" and hasattr(os, "fchmod"):
                try:
                    mode = stat.S_IMODE(os.stat(self.dest).st_mode) & 0o777
                except OSError:
                    umask = os.umask(0)
                    os.umask(umask)
                    mode = 0o644 & ~umask
                os.fchmod(fd, mode)
        finally:
            os.close(fd)
        digest = self.hasher.hexdigest() if self.hasher is not None and job.resumed_from == 0 \
            else _sha256_file(self.part, job.stop_check)
        if spec["sha256"] and digest != spec["sha256"]:
            raise _Fatal(f"sha256 mismatch (got {digest}); download discarded", discard=True)
        if spec["overwrite"]:
            os.replace(self.part, self.dest)
        else:
            try:
                try:
                    fileops._hard_link(self.part, self.dest)
                except OSError as exc:
                    if not fileops._no_hard_links(exc):
                        raise
                    fileops._publish_without_link(self.part, self.dest)
            except FileExistsError:
                raise _Fatal("dest exists and overwrite is false", discard=True) from None
            finally:
                _unlink(self.part)
        _fsync_dir(os.path.dirname(self.dest))
        _unlink(sidecar_path(self.dest))
        _unregister(self.part)
        job.sha256, job.bytes = digest, size
        job.total = size


def _fsync_dir(directory: str) -> None:
    if os.name == "nt":
        return
    with contextlib.suppress(OSError):
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _run_job(job: Job) -> None:
    worker = _Worker(job)
    try:
        worker.run()
        job.state = DONE
        log.info("file.download %s: done, %d bytes via %s", job.id, job.bytes, job.via or "-")
    except _Stopped as exc:
        if exc.cancel:
            _discard(job.dest)
            job.state = CANCELLED
        else:
            job.state, job.error = FAILED, str(exc)
    except _Fatal as exc:
        if exc.discard:
            _discard(job.dest)
        job.state, job.error = FAILED, str(exc)
        log.info("file.download %s failed: %s", job.id, exc)
    except _RestartAll:
        job.state, job.error = FAILED, "the file changed on the server"
    except (OSError, fileops.FileOpError, ValueError) as exc:
        job.state, job.error = FAILED, f"{type(exc).__name__}: {exc}"
        if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
            job.error = "the disk is full (the partial file is kept)"
        log.info("file.download %s failed: %s", job.id, job.error)
    except Exception as exc:        # never lose a thread silently
        log.exception("file.download %s crashed", job.id)
        job.state, job.error = FAILED, f"{type(exc).__name__}: {exc}"
    finally:
        job.finished_at = time.monotonic()
        job._done.set()


# --- Commands --------------------------------------------------------------------------

def download(params: dict) -> dict:
    spec = parse_params(params)
    dest = spec["dest"]
    with _jobs_lock:                # look up and register in one step: one job per dest
        running = _running_for_locked(dest)
        if running is not None:
            if not (running.same_request(spec) and _visible(running)):
                which = f" (job {running.id})" if _visible(running) else ""
                raise DownloadError(f"another download to this dest is running{which}; "
                                    "cancel it first")
            job, existing = running, True   # the same call again: that job
        else:
            if os.path.lexists(dest) and not spec["overwrite"] and not spec["sha256"]:
                raise DownloadError("dest exists and overwrite is false")
            job, existing = Job(spec), False
            job.thread = threading.Thread(target=_run_job, args=(job,), daemon=True,
                                          name=f"file.download-{job.id}")
            _remember_locked(job)
    if not existing:
        try:
            job.thread.start()
        except RuntimeError as exc:     # no thread to be had: the job ends here
            job.state, job.error = FAILED, f"could not start: {exc}"
            job.finished_at = time.monotonic()
            job._done.set()
    if spec["wait_ms"]:
        job._done.wait(spec["wait_ms"] / 1000)
    out = job.status()
    if existing:
        out["existing"] = True
    return out


def _find(job_id: object) -> Job:
    if not isinstance(job_id, str) or not job_id:
        raise DownloadError("job_id is required")
    with _jobs_lock:
        job = _jobs.get(job_id)
    if job is None or not _visible(job):
        raise DownloadError(f"no download job {job_id} (jobs are forgotten when the daemon restarts)")
    return job


def status(params: dict) -> dict:
    job_id = params.get("job_id")
    if job_id in (None, ""):
        with _jobs_lock:
            jobs = sorted((j for j in _jobs.values() if _visible(j)),
                          key=lambda j: j.started, reverse=True)
        return {"jobs": [j.status() for j in jobs]}
    wait_ms = min(_int_param(params, "wait_ms", 0), MAX_WAIT_MS)
    job = _find(job_id)
    if wait_ms:
        job._done.wait(wait_ms / 1000)
    return job.status()


def cancel(params: dict) -> dict:
    job = _find(params.get("job_id"))
    if job.state == RUNNING:
        job._cancel.set()
        job.interrupt()
        job._done.wait(10)
        if job.state == RUNNING:
            return {**job.status(), "note": "cancelling; check file.download_status"}
    elif job.state == FAILED:
        with _jobs_lock:
            newer = _running_for_locked(job.dest, other_than=job)
            if newer is None:
                _discard(job.dest)  # a kept part (network failure) goes too
            job.state = CANCELLED   # (a newer job on this dest keeps its part)
    return job.status()


def stop_all(timeout_s: float = 2.0) -> None:
    """At shutdown: stop every running job (the part stays for a resume)."""
    with _jobs_lock:
        running = [j for j in _jobs.values() if j.state == RUNNING]
    for job in running:
        job._shutdown.set()
        job.interrupt()
    deadline = time.monotonic() + timeout_s
    for job in running:
        job._done.wait(max(0.0, deadline - time.monotonic()))


def running_count() -> int:
    with _jobs_lock:
        return sum(1 for j in _jobs.values() if j.state == RUNNING)


_DEST_DOC = "Absolute destination path of the finished file"

SPECS = {
    "file.download": {
        "description": (
            "Download a large file from a public https URL (or several volumes, joined in "
            "order) straight onto this device, in the background: returns job_id at once "
            "(state running), or the final result if done within wait_ms. Muse file links "
            "go through the owner's relay when one is set, else the proxy, else direct. "
            "Resumes an interrupted download on the same call; dest appears only once "
            "complete (and sha256-checked when given). The same call while its job runs "
            "returns that job with existing=true. Poll file.download_status."),
        "required": {
            "dest": {"type": "string", "description": _DEST_DOC + "."},
        },
        "optional": {
            "url": {"type": "string", "description": "https URL of the file (or urls)."},
            "urls": {"type": "array", "items": {"type": "string"},
                     "description": "Volumes, downloaded in order and joined into one file."},
            "sha256": {"type": "string", "description": "Hex SHA-256 of the whole file."},
            "size": {"type": "integer", "description": "Expected total bytes (checked; enables the disk space check)."},
            "overwrite": {"type": "boolean", "description": "Replace an existing dest. Default false."},
            "create_parents": {"type": "boolean", "description": "Create missing folders. Default false."},
            "max_bytes": {"type": "integer", "description": "Refuse more than this many bytes. Default 50 GB."},
            "wait_ms": {"type": "integer", "description": "Wait up to this long (max 300000) for the end."},
        },
        "timeout_ms": MAX_WAIT_MS + 15_000,
    },
    "file.download_status": {
        "description": ("A file.download job: state running/done/failed/cancelled, bytes, total, "
                        "seconds, speed_bps, via (relay/proxy/direct), volume, error. "
                        "No job_id: recent jobs."),
        "required": {},
        "optional": {
            "job_id": {"type": "string", "description": "The job file.download returned."},
            "wait_ms": {"type": "integer", "description": "Wait up to this long (max 300000) for it to end."},
        },
        "timeout_ms": MAX_WAIT_MS + 15_000,
    },
    "file.download_cancel": {
        "description": "Stop a file.download job and delete its partial file.",
        "required": {
            "job_id": {"type": "string", "description": "The job file.download returned."},
        },
        "optional": {},
    },
}

OPERATIONS = {
    "file.download": download,
    "file.download_status": status,
    "file.download_cancel": cancel,
}
