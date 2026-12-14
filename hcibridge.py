"""HCI relay bridge: lend this machine's Bluetooth chip to a remote winpair.

Runs on the machine with the radio (any supported adapter on WinUSB). A winpair
on a Bluetooth-less Windows VPS connects over TCP (--bridge host:port) and
drives the chip with raw HCI packets; identity/pairing state land on the VPS,
only HCI frames cross the wire.

Security: anyone who can connect with the token owns the Bluetooth chip for
the session. Use a long random --token, and prefer a private network
(Tailscale/WireGuard) or an SSH tunnel over exposing the port publicly.
"""

from __future__ import annotations

import argparse
import hmac
import socket
import sys
import threading
import time

from hci_transport import (EP_ACL_IN, EP_ACL_OUT, EP_EVENT_IN, FRAME_ACL_IN,
                           FRAME_ACL_OUT, FRAME_AUTH, FRAME_AUTH_FAIL,
                           FRAME_AUTH_OK, FRAME_CMD, FRAME_EVENT,
                           encode_frame, open_device, open_device_auto,
                           read_frame)

AUTH_TIMEOUT_S = 10


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


class Bridge:
    """One authenticated client <-> one HCI device, raw packet forwarding."""

    def __init__(self, dev, token: str):
        self.dev = dev
        self.token = token
        self.client: socket.socket | None = None
        self._send_lock = threading.Lock()
        self.running = True

    def _send(self, ftype: int, payload: bytes) -> None:
        client = self.client
        if client is None:
            return
        try:
            with self._send_lock:
                client.sendall(encode_frame(ftype, payload))
        except Exception:
            pass

    def _usb_reader(self, endpoint: int, ftype: int) -> None:
        while self.running:
            try:
                data = bytes(self.dev.read(endpoint, 1024, timeout=1000))
            except Exception as exc:
                if "tim" in str(exc).lower() or getattr(exc, "errno", None) in (110, 10060):
                    continue
                if self.running:
                    log(f"USB read error ep=0x{endpoint:02X}: {exc}")
                time.sleep(0.5)
                continue
            if data:
                self._send(ftype, data)

    def serve_client(self, conn: socket.socket, addr) -> None:
        log(f"connection from {addr[0]}:{addr[1]}")
        # A client that connects and stays silent must not hold the single
        # accept loop forever.
        conn.settimeout(AUTH_TIMEOUT_S)
        try:
            frame = read_frame(conn)
        except OSError:
            frame = None
        if (not frame or frame[0] != FRAME_AUTH
                or not hmac.compare_digest(frame[1], self.token.encode())):
            log(f"auth FAILED from {addr[0]}:{addr[1]}; closing")
            try:
                conn.sendall(encode_frame(FRAME_AUTH_FAIL, b""))
            except Exception:
                pass
            conn.close()
            return
        log(f"auth ok from {addr[0]}:{addr[1]}; relaying HCI")
        conn.settimeout(None)
        self.client = conn
        conn.sendall(encode_frame(FRAME_AUTH_OK, b""))
        try:
            while self.running:
                frame = read_frame(conn)
                if frame is None:
                    break
                ftype, payload = frame
                if ftype == FRAME_CMD:
                    self.dev.ctrl_transfer(0x20, 0x00, 0, 0, payload)
                elif ftype == FRAME_ACL_OUT:
                    self.dev.write(EP_ACL_OUT, payload, timeout=2000)
        except Exception as exc:
            log(f"client session ended: {exc}")
        finally:
            self.client = None
            conn.close()
            log("client disconnected; waiting for next connection")

    def serve(self, host: str, port: int) -> None:
        threading.Thread(target=self._usb_reader,
                         args=(EP_EVENT_IN, FRAME_EVENT), daemon=True).start()
        threading.Thread(target=self._usb_reader,
                         args=(EP_ACL_IN, FRAME_ACL_IN), daemon=True).start()
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind((host, port))
            srv.listen(1)
            log(f"HCI bridge listening on {host}:{port} (single client, token auth)")
            log("on the VPS run: python .\\winpair.py --bridge <this-host>:"
                f"{port} --bridge-token <same token>")
            while self.running:
                conn, addr = srv.accept()
                self.serve_client(conn, addr)   # one client at a time


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--listen", default="0.0.0.0:19355",
                    help="host:port to listen on (default 0.0.0.0:19355)")
    ap.add_argument("--token", required=True,
                    help="shared secret the VPS winpair must present")
    ap.add_argument("--vid", default="", help="USB vendor id hex; empty = auto-detect known adapters")
    ap.add_argument("--pid", default="", help="USB product id hex; empty = auto-detect")
    args = ap.parse_args()
    if len(args.token) < 8:
        print("--token too short; use at least 8 characters (long random preferred)")
        return 2
    host, _, port = args.listen.rpartition(":")
    if not port.isdigit():
        print("--listen must be host:port")
        return 2
    if args.vid and args.pid:
        dev = open_device(int(args.vid, 16), int(args.pid, 16), log)
        log(f"opened {args.vid}:{args.pid}")
    else:
        dev, _vid, _pid = open_device_auto(log)
    try:
        Bridge(dev, args.token).serve(host or "0.0.0.0", int(port))
    except KeyboardInterrupt:
        log("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
