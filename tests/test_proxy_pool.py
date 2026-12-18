"""Proxy pool: proxy.txt lines, timing, failover, and urllib/websockets going through it."""

import asyncio
import os
import socket
import struct
import threading

import pytest

from musegadget import network


class Socks5Server:
    """A minimal SOCKS5 server (no auth or user/pass) recording what it was asked for."""

    def __init__(self, user=None, password=None):
        self.user, self.password = user, password
        self.targets = []
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                client, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(client,), daemon=True).start()

    def _handle(self, client):
        def take(n):
            data = b""
            while len(data) < n:
                chunk = client.recv(n - len(data))
                if not chunk:
                    raise ConnectionError
                data += chunk
            return data
        try:
            _ver, count = take(2)
            methods = take(count)
            if self.user:
                assert 2 in methods
                client.sendall(b"\x05\x02")
                _v, ulen = take(2)
                user = take(ulen).decode()
                plen = take(1)[0]
                ok = user == self.user and take(plen).decode() == self.password
                client.sendall(b"\x01" + (b"\x00" if ok else b"\x01"))
                if not ok:
                    return client.close()
            else:
                client.sendall(b"\x05\x00")
            _v, _cmd, _rsv, atyp = take(4)
            if atyp == 3:
                host = take(take(1)[0]).decode()
            elif atyp == 1:
                host = socket.inet_ntoa(take(4))
            else:
                host = socket.inet_ntop(socket.AF_INET6, take(16))
            port = struct.unpack(">H", take(2))[0]
            self.targets.append((host, port))
            upstream = socket.create_connection(("127.0.0.1" if host == "muse.test" else host, port))
            client.sendall(b"\x05\x00\x00\x01" + socket.inet_aton("127.0.0.1") + struct.pack(">H", port))
        except Exception:
            return client.close()
        for a, b in ((client, upstream), (upstream, client)):
            threading.Thread(target=self._pipe, args=(a, b), daemon=True).start()

    @staticmethod
    def _pipe(src, dst):
        try:
            while True:
                data = src.recv(65536)
                if not data:
                    break
                dst.sendall(data)
        except OSError:
            pass
        finally:
            for s in (src, dst):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass


@pytest.fixture
def clean(monkeypatch):
    for name in ("https_proxy", "HTTPS_PROXY", "http_proxy"):
        monkeypatch.delenv(name, raising=False)
    yield
    network.apply_proxy("", probe=False)


def test_proxy_txt_order_and_forms(tmp_path, clean, monkeypatch):
    assert network.apply_proxy("", tmp_path) == ""
    assert network.ws_proxy() is None
    (tmp_path / "proxy.txt").write_text(
        "\ufeff# office\n\nsocks5://me:p%40ss@10.0.0.2   # home box\n10.0.0.1:7890\ndirect\n"
        "socks5://me:p%40ss@10.0.0.2\n", encoding="utf-8")
    assert network.apply_proxy("", tmp_path, probe=False) == "socks5h://me:p%40ss@10.0.0.2:1080"
    assert [e["proxy"] for e in network.pool()] == [
        "socks5h://me:***@10.0.0.2:1080", "http://10.0.0.1:7890", "direct"]
    assert "https_proxy" not in os.environ
    assert network.apply_proxy("http://1.2.3.4:8080", tmp_path) == "http://1.2.3.4:8080"
    assert network.ws_proxy() == "http://1.2.3.4:8080"
    monkeypatch.setenv("HTTPS_PROXY", "http://env:3128")
    assert network.apply_proxy("", tmp_path / "none") == "http://env:3128"
    for bad in ("socks5://:1080", "ftp://x:1", "socks5://me@h:1", "http://h:99999"):
        with pytest.raises(network.ProxyError):
            network.apply_proxy(bad)


def _fake_probe(times):
    def probe(entry):
        ms = times[entry.url]
        if ms is None:
            entry.latency_ms, entry.error = None, "refused"
            entry.failed_at = network.time.monotonic()
        else:
            entry.latency_ms, entry.error = ms, ""
    return probe


def test_pool_picks_fastest_and_fails_over(clean, monkeypatch):
    a, b, c = "http://a:1", "http://b:1", "socks5h://c:1080"
    times = {a: 300, b: 40, c: 90}
    monkeypatch.setattr(network, "_probe", _fake_probe(times))
    assert network.apply_proxy("http://a:1, http://b:1, socks5://c") == b
    gen = network.generation()
    times[c] = None
    assert network.failover("timed out") == a          # b benched, c down now
    assert network.generation() > gen
    states = {e["proxy"]: e for e in network.pool()}
    assert states[b]["error"] == "timed out" and "skipped_s" in states[b]
    assert states[a]["in_use"] and states[c]["error"] == "refused"
    times[c] = 10
    assert network.check() == a                         # a still answers: kept
    times[a] = None
    assert network.check() == c                         # a dead: c (b still benched)


def test_rerank_only_when_stale(clean, monkeypatch):
    a, b = "http://a:1", "http://b:1"
    times = {a: 50, b: 80}
    monkeypatch.setattr(network, "_probe", _fake_probe(times))
    assert network.apply_proxy("http://a:1,http://b:1") == a
    times[a] = 500
    assert network.rerank_if_stale() == a               # just chosen
    monkeypatch.setattr(network, "_chosen_at", network.time.monotonic() - network.RERANK_S)
    assert network.rerank_if_stale() == b


def test_all_failed_tries_them_all_again(clean, monkeypatch):
    a, b = "http://a:1", "http://b:1"
    times = {a: None, b: None}
    monkeypatch.setattr(network, "_probe", _fake_probe(times))
    network.apply_proxy("http://a:1,http://b:1")
    times[a] = 20
    network.failover()
    assert network.failover() == a


def test_single_proxy_probe_updates_rtt_without_switching_route(clean, monkeypatch):
    proxy = "http://only:1"
    network.apply_proxy(proxy, probe=False)
    generation = network.generation()

    def measured(entry):
        entry.latency_ms, entry.error = 23, ""

    monkeypatch.setattr(network, "_probe", measured)
    statuses = network.probe_current()

    assert network.current() == proxy and network.generation() == generation
    assert statuses == [{"proxy": proxy, "in_use": True, "latency_ms": 23}]


def test_real_probe_times_a_working_proxy(clean):
    proxy = Socks5Server()
    target = socket.create_server(("127.0.0.1", 0))
    network.set_target("muse.test", target.getsockname()[1])
    try:
        assert network.apply_proxy(f"http://127.0.0.1:9,socks5://127.0.0.1:{proxy.port}") \
            == f"socks5h://127.0.0.1:{proxy.port}"
        assert network.pool()[0]["error"] and network.pool()[1]["latency_ms"] >= 0
    finally:
        network.set_target(*network.PROBE_HOST)


def test_tcp_through_socks_resolves_names_at_the_proxy(clean):
    echo = socket.create_server(("127.0.0.1", 0))
    port = echo.getsockname()[1]

    def answer():
        conn, _ = echo.accept()
        conn.sendall(conn.recv(10).upper())
        conn.close()
    threading.Thread(target=answer, daemon=True).start()
    proxy = Socks5Server("me", "p@ss")
    network.apply_proxy(f"socks5://me:p%40ss@127.0.0.1:{proxy.port}")
    with network.open_socket("muse.test", port, 5) as sock:
        sock.sendall(b"hello")
        assert sock.recv(10) == b"HELLO"
    assert proxy.targets == [("muse.test", port)]


class ConnectProxy(Socks5Server):
    """A minimal HTTP CONNECT proxy."""

    def _handle(self, client):
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = client.recv(4096)
            if not chunk:
                return client.close()
            data += chunk
        host, port = data.split(b" ")[1].decode().rsplit(":", 1)
        self.targets.append((host, int(port)))
        upstream = socket.create_connection(("127.0.0.1" if host == "muse.test" else host,
                                             int(port)))
        client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
        for a, b in ((client, upstream), (upstream, client)):
            threading.Thread(target=self._pipe, args=(a, b), daemon=True).start()


def test_tcp_through_http_connect_proxy(clean):
    echo = socket.create_server(("127.0.0.1", 0))
    port = echo.getsockname()[1]

    def answer():
        conn, _ = echo.accept()
        conn.sendall(conn.recv(10).upper())
        conn.close()
    threading.Thread(target=answer, daemon=True).start()
    proxy = ConnectProxy()
    network.apply_proxy(f"http://127.0.0.1:{proxy.port}")
    with network.open_socket("muse.test", port, 5) as sock:
        sock.sendall(b"abc")
        assert sock.recv(10) == b"ABC"
    assert proxy.targets == [("muse.test", port)]


def test_wrong_socks_password_is_an_oserror(clean):
    proxy = Socks5Server("me", "right")
    network.apply_proxy(f"socks5://me:wrong@127.0.0.1:{proxy.port}")
    with pytest.raises(OSError):
        network.open_socket("muse.test", 9, 5)


def _self_signed(tmp_path, host):
    import datetime
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(1)
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
            .sign(key, hashes.SHA256()))
    cert_file, key_file = tmp_path / "c.pem", tmp_path / "k.pem"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                           serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    return cert_file, key_file


def test_https_opener_goes_through_the_socks_proxy(tmp_path, clean, monkeypatch):
    import ssl
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Hello(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"via socks")

        def log_message(self, *args):
            pass
    cert, key = _self_signed(tmp_path, "muse.test")
    server = HTTPServer(("127.0.0.1", 0), Hello)
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(cert, key)
    server.socket = server_ctx.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    proxy = Socks5Server()
    network.apply_proxy(f"socks5://127.0.0.1:{proxy.port}")
    monkeypatch.setenv("https_proxy", "http://127.0.0.1:9")   # ignored: the pool decides
    client_ctx = ssl.create_default_context(cafile=str(cert))
    with network.opener(client_ctx).open(f"https://muse.test:{port}/", timeout=5) as resp:
        assert resp.read() == b"via socks"
    assert proxy.targets == [("muse.test", port)]
    server.shutdown()


def test_websocket_goes_through_the_socks_proxy(clean):
    from websockets.asyncio.client import connect
    from websockets.asyncio.server import serve

    proxy = Socks5Server()
    network.apply_proxy(f"socks5://127.0.0.1:{proxy.port}")

    async def main():
        async def echo(ws):
            async for message in ws:
                await ws.send(message)
        async with serve(echo, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            async with connect(f"ws://muse.test:{port}/", proxy=network.ws_proxy(),
                               open_timeout=5) as ws:
                await ws.send("ping")
                return await ws.recv(), port
    reply, port = asyncio.run(main())
    assert reply == "ping" and proxy.targets == [("muse.test", port)]


def test_service_failover_reports_a_switch(clean, monkeypatch):
    from musegadget.service import Service
    times = {"http://a:1": 10, "http://b:1": 20}
    monkeypatch.setattr(network, "_probe", _fake_probe(times))
    network.apply_proxy("http://a:1,http://b:1")
    assert asyncio.run(Service._failover("down")) is True
    assert network.current() == "http://b:1"
    assert asyncio.run(Service._failover("", keep_if_alive=True)) is False
    network.apply_proxy("http://only:1")
    assert asyncio.run(Service._failover("down")) is False
