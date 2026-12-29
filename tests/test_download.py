"""file.download: resume, restart, verification, volumes, cancel, routing, cleanup.

Everything runs against a local HTTP server: ``download.make_connection`` is replaced so
an https URL (any host) reaches it over plain http, and the server records the Host
header each request named (the relay rewrite shows there).
"""

import hashlib
import http.client
import http.server
import json
import os
import threading
import time

import pytest

from musegadget import download, network, server_hosts


class Origin:
    def __init__(self):
        self.files: dict[str, bytes] = {}
        self.etags: dict[str, str] = {}
        self.requests: list[dict] = []
        self.cut_after: int | None = None       # close the connection after this many body bytes
        self.cuts_left = 0
        self.ignore_range = False
        self.no_length = False
        self.slow_s = 0.0
        self.redirects: dict[str, str] = {}
        self.status: dict[str, int] = {}


@pytest.fixture
def origin(monkeypatch, state):
    data = Origin()

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def _serve(self, head_only=False):
            path = self.path.split("?", 1)[0]
            data.requests.append({"path": self.path, "host": self.headers.get("Host"),
                                  "range": self.headers.get("Range")})
            if path in data.redirects:
                self.send_response(302)
                self.send_header("Location", data.redirects[path])
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if path in data.status:
                self.send_response(data.status[path])
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = data.files.get(path)
            if body is None:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            start = 0
            wanted = self.headers.get("Range")
            if wanted and not data.ignore_range:
                start = int(wanted.split("=", 1)[1].split("-", 1)[0])
                if start >= len(body):
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{len(body)}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{len(body) - 1}/{len(body)}")
            else:
                self.send_response(200)
            part = body[start:]
            if data.no_length:
                self.send_header("Connection", "close")
                self.close_connection = True
            else:
                self.send_header("Content-Length", str(len(part)))
            self.send_header("ETag", data.etags.get(path, '"v1"'))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            if head_only:
                return
            limit = len(part)
            if data.cut_after is not None and data.cuts_left > 0:
                data.cuts_left -= 1
                limit = min(limit, data.cut_after)
            sent = 0
            try:
                while sent < limit:
                    piece = part[sent:min(limit, sent + 65536)]
                    self.wfile.write(piece)
                    sent += len(piece)
                    if data.slow_s:
                        time.sleep(data.slow_s)
            except (BrokenPipeError, ConnectionResetError):
                return
            if limit < len(part):
                self.close_connection = True
                self.wfile.flush()
                self.connection.shutdown(2)

        def do_GET(self):
            self._serve()

        def do_HEAD(self):
            self._serve(head_only=True)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    data.unreachable: set = set()

    def connect(scheme, host, port_, proxy):
        if host in data.unreachable:
            class Dead(http.client.HTTPConnection):
                def connect(self):
                    raise ConnectionRefusedError("refused (test)")
            return Dead("127.0.0.1", 9)
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        return conn

    monkeypatch.setattr(download, "make_connection", connect)
    monkeypatch.setattr(download, "BACKOFF_S", (0.01,))
    monkeypatch.setattr(download, "SIDECAR_EVERY_S", 0.0)
    monkeypatch.setattr(download, "_free_bytes", lambda d: 10 ** 13)
    monkeypatch.setattr(network, "_current", None)
    monkeypatch.setattr(network, "_pool", [])
    yield data
    download.stop_all(1)
    server.shutdown()
    server.server_close()
    with download._jobs_lock:
        download._jobs.clear()


def blob(n, seed=1):
    out = bytearray()
    counter = 0
    while len(out) < n:
        out += hashlib.sha256(f"{seed}-{counter}".encode()).digest()
        counter += 1
    return bytes(out[:n])


def sha(b):
    return hashlib.sha256(b).hexdigest()


def get(params):
    return download.download({"wait_ms": 20000, **params})


def leftovers(dest):
    return [p for p in (dest + ".part", dest + ".part.json") if os.path.exists(p)]


def registry(state):
    try:
        return json.loads((state / download.REGISTRY_FILE).read_text())["parts"]
    except OSError:
        return {}


# --- basics ----------------------------------------------------------------------------

def test_download_whole_file_direct(origin, tmp_path, state):
    body = blob(700_000)
    origin.files["/files/a.bin"] = body
    dest = str(tmp_path / "a.bin")
    result = get({"url": "https://api.muse.ai/files/a.bin", "dest": dest, "sha256": sha(body),
                  "size": len(body)})
    assert result["state"] == "done", result
    assert result["via"] == "direct" and result["bytes"] == len(body) == result["total"]
    assert result["sha256"] == sha(body) and result["speed_bps"] >= 0 and "job_id" in result
    assert open(dest, "rb").read() == body
    assert leftovers(dest) == [] and registry(state) == {}
    assert download.status({"job_id": result["job_id"]})["state"] == "done"
    assert [j["job_id"] for j in download.status({})["jobs"]] == [result["job_id"]]


def test_returns_running_at_once_then_finishes(origin, tmp_path):
    origin.files["/f"] = blob(300_000)
    origin.slow_s = 0.02
    dest = str(tmp_path / "f.bin")
    first = download.download({"url": "https://example.org/f", "dest": dest})
    assert first["state"] == "running" and first["job_id"]
    again = download.download({"url": "https://example.org/f", "dest": dest})
    assert again["job_id"] == first["job_id"]          # the same call: the same job
    with pytest.raises(download.DownloadError, match="another download"):
        download.download({"url": "https://example.org/other", "dest": dest})
    final = download.status({"job_id": first["job_id"], "wait_ms": 20000})
    assert final["state"] == "done"
    assert open(dest, "rb").read() == origin.files["/f"]


@pytest.mark.parametrize("params, message", [
    ({"dest": "/tmp/x"}, "url"),
    ({"url": "http://example.org/a", "dest": "/tmp/x"}, "https"),
    ({"url": "ftp://example.org/a", "dest": "/tmp/x"}, "https"),
    ({"url": "https://example.org/a", "dest": "rel/x"}, "absolute"),
    ({"url": "https://example.org/a"}, "absolute"),
    ({"url": "https://example.org/a", "urls": ["https://example.org/b"], "dest": "/tmp/x"}, "not both"),
    ({"url": "https://example.org/a", "dest": "/tmp/x", "sha256": "zz"}, "sha256"),
    ({"url": "https://example.org/a", "dest": "/tmp/x", "size": 10, "max_bytes": 5}, "max_bytes"),
    ({"url": "https://u:p@example.org/a", "dest": "/tmp/x"}, "user name"),
    ({"urls": [], "dest": "/tmp/x"}, "non-empty"),
])
def test_bad_params(params, message):
    with pytest.raises(download.DownloadError, match=message):
        download.parse_params(params)


def test_existing_dest_needs_overwrite(origin, tmp_path):
    dest = tmp_path / "x.bin"
    dest.write_bytes(b"old")
    with pytest.raises(download.DownloadError, match="overwrite"):
        download.download({"url": "https://example.org/x", "dest": str(dest)})
    origin.files["/x"] = b"new content"
    result = get({"url": "https://example.org/x", "dest": str(dest), "overwrite": True})
    assert result["state"] == "done" and dest.read_bytes() == b"new content"


def test_already_there_with_same_sha256(origin, tmp_path):
    body = blob(5000)
    dest = tmp_path / "same.bin"
    dest.write_bytes(body)
    result = get({"url": "https://example.org/same", "dest": str(dest), "sha256": sha(body)})
    assert result["state"] == "done" and result["already"] is True
    assert origin.requests == []


def test_existing_dest_other_sha_without_overwrite_fails(origin, tmp_path):
    dest = tmp_path / "o.bin"
    dest.write_bytes(b"other")
    origin.files["/o"] = b"wanted"
    result = get({"url": "https://example.org/o", "dest": str(dest), "sha256": sha(b"wanted")})
    assert result["state"] == "failed" and "overwrite" in result["error"]
    assert dest.read_bytes() == b"other" and origin.requests == []


# --- resume ----------------------------------------------------------------------------

def interrupted(origin, monkeypatch, url, dest, cut, **extra):
    """A first job cut off after ``cut`` bytes with no retries: the part stays."""
    monkeypatch.setattr(download, "RETRIES", 0)
    origin.cut_after, origin.cuts_left = cut, 1
    first = get({"url": url, "dest": dest, **extra})
    assert first["state"] == "failed" and "resume" in first["error"], first
    assert sorted(leftovers(dest)) == [dest + ".part", dest + ".part.json"]
    assert os.path.getsize(dest + ".part") == cut
    monkeypatch.setattr(download, "RETRIES", 3)
    return first


def test_resume_with_206(origin, tmp_path, monkeypatch, state):
    body = blob(1_000_000)
    origin.files["/files/r"] = body
    dest = str(tmp_path / "r.bin")
    interrupted(origin, monkeypatch, "https://example.org/files/r", dest, 300_000, sha256=sha(body))
    assert dest + ".part" in registry(state)
    origin.requests.clear()
    result = get({"url": "https://example.org/files/r", "dest": dest, "sha256": sha(body)})
    assert result["state"] == "done", result
    assert result["resumed_from"] == 300_000
    assert origin.requests[0]["range"] == "bytes=300000-"
    assert open(dest, "rb").read() == body and leftovers(dest) == []
    assert registry(state) == {}


def test_retries_inside_the_job_resume_too(origin, tmp_path):
    body = blob(600_000)
    origin.files["/r2"] = body
    origin.cut_after, origin.cuts_left = 100_000, 2
    dest = str(tmp_path / "r2.bin")
    result = get({"url": "https://example.org/r2", "dest": dest, "sha256": sha(body)})
    assert result["state"] == "done", result
    assert [r["range"] for r in origin.requests] == [None, "bytes=100000-", "bytes=200000-"]
    assert open(dest, "rb").read() == body


def test_server_ignoring_range_restarts_the_volume(origin, tmp_path, monkeypatch):
    body = blob(500_000)
    origin.files["/n"] = body
    dest = str(tmp_path / "n.bin")
    interrupted(origin, monkeypatch, "https://example.org/n", dest, 200_000, sha256=sha(body))
    origin.ignore_range = True
    origin.requests.clear()
    result = get({"url": "https://example.org/n", "dest": dest, "sha256": sha(body)})
    assert result["state"] == "done", result
    assert origin.requests[0]["range"] == "bytes=200000-"
    assert open(dest, "rb").read() == body


def test_changed_etag_restarts_from_scratch(origin, tmp_path, monkeypatch):
    origin.files["/c"] = blob(400_000, seed=1)
    dest = str(tmp_path / "c.bin")
    interrupted(origin, monkeypatch, "https://example.org/c", dest, 150_000)
    new = blob(450_000, seed=2)
    origin.files["/c"], origin.etags["/c"] = new, '"v2"'
    origin.requests.clear()
    result = get({"url": "https://example.org/c", "dest": dest})
    assert result["state"] == "done", result
    assert [r["range"] for r in origin.requests] == ["bytes=150000-", None]
    assert open(dest, "rb").read() == new


def test_other_params_discard_the_old_part(origin, tmp_path, monkeypatch):
    origin.files["/p1"] = blob(300_000)
    origin.files["/p2"] = blob(200_000, seed=3)
    dest = str(tmp_path / "p.bin")
    interrupted(origin, monkeypatch, "https://example.org/p1", dest, 100_000)
    origin.requests.clear()
    result = get({"url": "https://example.org/p2", "dest": dest})
    assert result["state"] == "done"
    assert origin.requests[0]["range"] is None
    assert open(dest, "rb").read() == origin.files["/p2"]


def test_416_when_the_part_is_already_whole(origin, tmp_path, monkeypatch):
    body = blob(100_000)
    origin.files["/w"] = body
    dest = str(tmp_path / "w.bin")
    # A whole part whose sidecar did not record the end (the job died before finishing).
    worker = download._Worker(download.Job(download.parse_params(
        {"url": "https://example.org/w", "dest": dest})))
    worker.start_fresh()
    with open(dest + ".part", "r+b") as f:
        f.write(body)
    worker.side["volumes"][0]["done"] = len(body)
    worker.save(force=True)
    result = get({"url": "https://example.org/w", "dest": dest, "sha256": sha(body)})
    assert result["state"] == "done", result
    assert origin.requests[0]["range"] == f"bytes={len(body)}-"
    assert open(dest, "rb").read() == body


# --- verification and limits -----------------------------------------------------------

def test_sha256_mismatch_deletes_everything(origin, tmp_path, state):
    origin.files["/s"] = blob(200_000)
    dest = str(tmp_path / "s.bin")
    result = get({"url": "https://example.org/s", "dest": dest, "sha256": "0" * 64})
    assert result["state"] == "failed" and "sha256 mismatch" in result["error"]
    assert not os.path.exists(dest) and leftovers(dest) == [] and registry(state) == {}


def test_size_mismatch_deletes_everything(origin, tmp_path):
    origin.files["/z"] = blob(1000)
    dest = str(tmp_path / "z.bin")
    result = get({"url": "https://example.org/z", "dest": dest, "size": 999})
    assert result["state"] == "failed" and "size" in result["error"]
    assert not os.path.exists(dest) and leftovers(dest) == []
    result = get({"url": "https://example.org/z", "dest": dest, "size": 2000})
    assert result["state"] == "failed" and "size mismatch" in result["error"]
    assert leftovers(dest) == []


def test_max_bytes_from_content_length(origin, tmp_path):
    origin.files["/m"] = blob(50_000)
    dest = str(tmp_path / "m.bin")
    result = get({"url": "https://example.org/m", "dest": dest, "max_bytes": 10_000})
    assert result["state"] == "failed" and "max_bytes" in result["error"]
    assert leftovers(dest) == [] and not os.path.exists(dest)


def test_max_bytes_while_streaming_without_length(origin, tmp_path):
    origin.files["/m2"] = blob(300_000)
    origin.no_length = True
    dest = str(tmp_path / "m2.bin")
    result = get({"url": "https://example.org/m2", "dest": dest, "max_bytes": 100_000})
    assert result["state"] == "failed" and "max_bytes" in result["error"]
    assert leftovers(dest) == []
    ok = get({"url": "https://example.org/m2", "dest": dest})
    assert ok["state"] == "done" and open(dest, "rb").read() == origin.files["/m2"]


def test_disk_space_check(origin, tmp_path, monkeypatch):
    origin.files["/big"] = blob(1000)
    monkeypatch.setattr(download, "_free_bytes", lambda d: download.MIN_FREE_BYTES + 500)
    dest = str(tmp_path / "big.bin")
    result = get({"url": "https://example.org/big", "dest": dest, "size": 1000})
    assert result["state"] == "failed" and "disk space" in result["error"]
    assert origin.requests == []


def test_http_error_fails(origin, tmp_path):
    dest = str(tmp_path / "missing.bin")
    result = get({"url": "https://example.org/missing", "dest": dest})
    assert result["state"] == "failed" and "HTTP 404" in result["error"]


# --- volumes ---------------------------------------------------------------------------

def test_volumes_are_joined_in_order(origin, tmp_path):
    parts = [blob(250_000, seed=s) for s in (1, 2, 3)]
    for i, p in enumerate(parts):
        origin.files[f"/v{i}"] = p
    whole = b"".join(parts)
    urls = [f"https://example.org/v{i}" for i in range(3)]
    dest = str(tmp_path / "vol.bin")
    result = get({"urls": urls, "dest": dest, "sha256": sha(whole), "size": len(whole)})
    assert result["state"] == "done", result
    assert result["volumes"] == 3 and result["volume"] == 2 and result["total"] == len(whole)
    assert [r["path"] for r in origin.requests] == ["/v0", "/v1", "/v2"]
    assert open(dest, "rb").read() == whole


def test_volume_resume_mid_second_volume(origin, tmp_path, monkeypatch):
    parts = [blob(200_000, seed=s) for s in (4, 5)]
    origin.files["/a"], origin.files["/b"] = parts
    whole = b"".join(parts)
    urls = ["https://example.org/a", "https://example.org/b"]
    dest = str(tmp_path / "ab.bin")
    worker = download._Worker(download.Job(download.parse_params({"urls": urls, "dest": dest})))
    worker.start_fresh()
    with open(dest + ".part", "r+b") as f:
        f.write(parts[0] + parts[1][:50_000])
    worker.side["volumes"][0].update(done=200_000, length=200_000, etag='"v1"')
    worker.side["volumes"][1].update(done=50_000, etag='"v1"')
    worker.save(force=True)
    result = get({"urls": urls, "dest": dest, "sha256": sha(whole)})
    assert result["state"] == "done", result
    assert [(r["path"], r["range"]) for r in origin.requests] == [("/b", "bytes=50000-")]
    assert open(dest, "rb").read() == whole


# --- cancel / shutdown -----------------------------------------------------------------

def test_cancel_deletes_the_part(origin, tmp_path, state):
    origin.files["/slow"] = blob(2_000_000)
    origin.slow_s = 0.05
    dest = str(tmp_path / "slow.bin")
    started = download.download({"url": "https://example.org/slow", "dest": dest})
    deadline = time.time() + 10
    while download.status({"job_id": started["job_id"]})["bytes"] == 0 and time.time() < deadline:
        time.sleep(0.02)
    result = download.cancel({"job_id": started["job_id"]})
    assert result["state"] == "cancelled"
    assert leftovers(dest) == [] and not os.path.exists(dest) and registry(state) == {}


def test_cancel_after_a_network_failure_removes_the_kept_part(origin, tmp_path, monkeypatch):
    origin.files["/k"] = blob(300_000)
    dest = str(tmp_path / "k.bin")
    first = interrupted(origin, monkeypatch, "https://example.org/k", dest, 100_000)
    assert download.cancel({"job_id": first["job_id"]})["state"] == "cancelled"
    assert leftovers(dest) == []


def test_shutdown_keeps_the_part_for_resume(origin, tmp_path):
    origin.files["/sd"] = blob(2_000_000)
    origin.slow_s = 0.05
    dest = str(tmp_path / "sd.bin")
    started = download.download({"url": "https://example.org/sd", "dest": dest})
    deadline = time.time() + 10
    while download.status({"job_id": started["job_id"]})["bytes"] == 0 and time.time() < deadline:
        time.sleep(0.02)
    from musegadget import executor
    executor.kill_children()                # the shutdown hook stops downloads too
    final = download.status({"job_id": started["job_id"], "wait_ms": 5000})
    assert final["state"] == "failed" and "shutting down" in final["error"]
    assert sorted(leftovers(dest)) == [dest + ".part", dest + ".part.json"]
    side = json.loads(open(dest + ".part.json").read())
    assert side["volumes"][0]["done"] == os.path.getsize(dest + ".part") > 0


def test_unknown_job():
    with pytest.raises(download.DownloadError, match="no download job"):
        download.status({"job_id": "nope"})
    with pytest.raises(download.DownloadError, match="job_id"):
        download.cancel({})


# --- routing ---------------------------------------------------------------------------

def test_relay_url_rewrites_only_muse_file_links():
    assert download.relay_url("https://api.muse.ai/files/x/y.bin?sig=1", "relay.example.com") == \
        "https://relay.example.com/files/x/y.bin?sig=1"
    assert download.relay_url("https://api.muse.ai/files/x", "relay.example.com:8443") == \
        "https://relay.example.com:8443/files/x"
    for url in ("https://api.muse.ai/fetch_vms", "https://api.muse.ai/filesx/a",
                "https://example.org/files/a", "https://api.muse.ai:8443/files/a",
                "https://api.muse.ai.evil.example/files/a", "http://api.muse.ai/files/a"):
        assert download.relay_url(url, "relay.example.com") is None, url
    assert download.relay_url("https://api.muse.ai/files/x", "") is None
    assert download.relay_url("https://muse.ai/files/x?s=1", "relay.example.com") == \
        "https://relay.example.com/files/x?s=1"
    assert download.relay_url("https://www.muse.ai.evil.example/files/x", "relay.example.com") is None


def test_routes_order(monkeypatch):
    server_hosts.set_relay("relay.example.com")
    monkeypatch.setattr(download, "_proxy_in_use", lambda: "socks5h://127.0.0.1:1080")
    assert download.routes("https://api.muse.ai/files/x") == [
        ("relay", "https://relay.example.com/files/x", "socks5h://127.0.0.1:1080"),
        ("proxy", "https://api.muse.ai/files/x", "socks5h://127.0.0.1:1080"),
        ("direct", "https://api.muse.ai/files/x", "")]
    assert [r[0] for r in download.routes("https://example.org/files/x")] == ["proxy", "direct"]
    monkeypatch.setattr(download, "_proxy_in_use", lambda: "")
    assert [r[0] for r in download.routes("https://api.muse.ai/files/x")] == ["relay", "direct"]


def test_proxy_in_use_reads_the_pool(monkeypatch):
    monkeypatch.setattr(network, "_current", network.Entry("direct"))
    assert download._proxy_in_use() == ""
    monkeypatch.setattr(network, "_current", network.Entry("http://127.0.0.1:8080"))
    assert download._proxy_in_use() == "http://127.0.0.1:8080"


def test_download_through_the_relay(origin, tmp_path):
    server_hosts.set_relay("relay.example.com")
    body = blob(120_000)
    origin.files["/files/abc"] = body
    dest = str(tmp_path / "relay.bin")
    result = get({"url": "https://api.muse.ai/files/abc?sig=9", "dest": dest, "sha256": sha(body)})
    assert result["state"] == "done" and result["via"] == "relay"
    assert origin.requests[0]["host"] == "relay.example.com"
    assert origin.requests[0]["path"] == "/files/abc?sig=9"


def test_relay_down_falls_back_to_direct(origin, tmp_path):
    server_hosts.set_relay("relay.example.com")
    origin.unreachable.add("relay.example.com")
    body = blob(10_000)
    origin.files["/files/d"] = body
    dest = str(tmp_path / "d.bin")
    result = get({"url": "https://api.muse.ai/files/d", "dest": dest})
    assert result["state"] == "done" and result["via"] == "direct"
    assert origin.requests[0]["host"] == "api.muse.ai"


def test_relay_without_files_route_falls_back(origin, tmp_path, monkeypatch):
    server_hosts.set_relay("relay.example.com")
    hosts = []

    def connect(scheme, host, port, proxy):
        hosts.append(host)
        return original(scheme, host, port, proxy)
    original = download.make_connection
    monkeypatch.setattr(download, "make_connection", connect)
    origin.status["/files/old"] = 404       # both answer 404 here: relay first, then direct
    result = get({"url": "https://api.muse.ai/files/old", "dest": str(tmp_path / "o.bin")})
    assert hosts == ["relay.example.com", "api.muse.ai"]
    assert result["state"] == "failed" and "404" in result["error"]


def test_redirects_stay_on_https(origin, tmp_path):
    body = blob(3000)
    origin.files["/real"] = body
    origin.redirects["/go"] = "https://cdn.example.net/real"
    dest = str(tmp_path / "go.bin")
    result = get({"url": "https://example.org/go", "dest": dest})
    assert result["state"] == "done" and open(dest, "rb").read() == body
    assert origin.requests[1]["host"] == "cdn.example.net"
    origin.redirects["/bad"] = "http://cdn.example.net/real"
    result = get({"url": "https://example.org/bad", "dest": str(tmp_path / "bad.bin")})
    assert result["state"] == "failed" and "https" in result["error"]
    origin.redirects["/loop"] = "https://example.org/loop"
    result = get({"url": "https://example.org/loop", "dest": str(tmp_path / "loop.bin")})
    assert result["state"] == "failed" and "redirects" in result["error"]


def test_dest_part_symlink_is_refused(origin, tmp_path):
    if os.name == "nt":
        pytest.skip("POSIX symlink check")
    origin.files["/l"] = b"data"
    target = tmp_path / "victim"
    target.write_bytes(b"keep")
    dest = str(tmp_path / "l.bin")
    os.symlink(target, dest + ".part")
    result = get({"url": "https://example.org/l", "dest": dest})
    assert result["state"] == "failed"
    assert target.read_bytes() == b"keep"


# --- startup cleanup -------------------------------------------------------------------

def test_cleanup_removes_only_stale_registered_parts(tmp_path, state):
    old = str(tmp_path / "old.bin")
    fresh = str(tmp_path / "fresh.bin")
    stranger = tmp_path / "stranger.bin.part"
    for dest in (old, fresh):
        open(dest + ".part", "wb").write(b"x")
        open(dest + ".part.json", "wb").write(b"{}")
        download._register(dest + ".part")
    stranger.write_bytes(b"not ours")
    past = time.time() - download.STALE_S - 60
    os.utime(old + ".part", (past, past))
    os.utime(old + ".part.json", (past, past))
    removed = download.cleanup_stale()
    assert sorted(removed) == sorted([old + ".part", old + ".part.json"])
    assert os.path.exists(fresh + ".part") and stranger.exists()
    assert list(registry(state)) == [fresh + ".part"]


# --- wiring ----------------------------------------------------------------------------

def test_commands_are_registered_everywhere():
    from musegadget import executor, outcome
    for specs in (executor.WINDOWS_SPECS, executor.LINUX_SPECS, executor.LINUX_DESKTOP_SPECS,
                  executor.ANDROID_SPECS):
        for name in download.SPECS:
            assert name in specs, name
    for kwargs in ({"windows": True}, {"windows": False}, {"windows": False, "android": True},
                   {"windows": False, "desktop": True}):
        assert set(download.OPERATIONS) <= set(executor.handlers(**kwargs))
    assert not set(download.SPECS) & outcome.ACTION_COMMANDS
    assert "dest" in executor.WINDOWS_SPECS["file.download"]["required"]


def test_executor_runs_it(origin, tmp_path, state):
    from musegadget.executor import Executor
    ex = Executor(windows=False, desktop=False, android=False)
    bad = ex.run("file.download", {"url": "http://example.org/a", "dest": str(tmp_path / "a")})
    assert bad["ok"] is False and "https" in bad["error"]
    origin.files["/e"] = b"hello"
    good = ex.run("file.download", {"url": "https://example.org/e", "dest": str(tmp_path / "e"),
                                    "wait_ms": 10000})
    assert good["ok"] and good["payload"]["state"] == "done"
    listed = ex.run("file.download_status", {})
    assert listed["ok"] and listed["payload"]["jobs"]


def test_guard_on_file_write_covers_file_download():
    from musegadget import guard
    assert guard.Guard(argv=("x",)).covers("file.download")
    assert not guard.Guard(argv=("x",), commands=("system.run",)).covers("file.download")


def test_phone_path_rule_applies_to_dest(tmp_path):
    from musegadget.platforms.android import droidguard
    rules = droidguard.parse({"rules": [{"commands": ["file.*"], "path": [str(tmp_path / "private")]}]})
    assert droidguard.refusal("file.download", {"url": "https://e.org/a",
                                                "dest": str(tmp_path / "private" / "a")}, rules)
    assert droidguard.refusal("file.download", {"url": "https://e.org/a",
                                                "dest": str(tmp_path / "ok" / "a")}, rules) == ""


def test_many_cuts_with_progress_still_finish(origin, tmp_path, monkeypatch):
    monkeypatch.setattr(download, "RETRIES", 1)
    body = blob(600_000)
    origin.files["/many"] = body
    origin.cut_after, origin.cuts_left = 100_000, 4
    dest = str(tmp_path / "many.bin")
    result = get({"url": "https://example.org/many", "dest": dest, "sha256": sha(body)})
    assert result["state"] == "done", result
    assert len(origin.requests) == 5 and open(dest, "rb").read() == body
