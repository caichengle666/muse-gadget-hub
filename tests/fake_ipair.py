"""A stand-in for the mg-ipair helper (tools/ipair) in tests: same command line and
JSON lines. FAKE_IPAIR_MODE picks the outcome: ok (default), denied, no_usbmuxd, crash,
hang, locked_then_ok."""

import json
import os
import sys
import time

SECRET = "FAKE-PRIVATE-KEY-BYTES-c2VjcmV0c2VjcmV0c2VjcmV0c2VjcmV0c2VjcmV0"
DEVICES = [
    {"udid": "00008103-000641111AD0801E", "connection": "usb", "name": "蔡总的 iPad", "model": "iPad13,4",
     "version": "26.7.3", "build": "23H31", "device_class": "iPad", "pair_record": True, "trusted": True,
     "developer_mode": False},
    {"udid": "00008110-AAAA", "connection": "network", "name": "Wi-Fi iPhone", "model": "iPhone14,2",
     "version": "27.2.1"},
]


def say(**msg):
    print(json.dumps(msg, ensure_ascii=False), flush=True)


def main(argv):
    mode = os.environ.get("FAKE_IPAIR_MODE", "ok")
    cmd = argv[0] if argv else ""
    if mode == "crash":
        sys.stderr.write("thread 'main' panicked at src/main.rs:1:1\n")
        return 101
    if mode == "hang":
        time.sleep(30)
        return 0
    if mode == "no_usbmuxd":
        say(event="result", ok=False, error_code="no_usbmuxd", error="usbmuxd not reachable: refused")
        return 1
    if cmd == "list":
        say(event="result", ok=True, devices=DEVICES)
        return 0
    if cmd == "pair":
        args = dict(zip(argv[1::2], argv[2::2]))
        say(event="progress", step="find", message="looking")
        if mode == "locked_then_ok":
            say(event="progress", step="unlock", message="unlock the device")
        say(event="progress", step="trust", message="tap Trust")
        if mode == "denied":
            say(event="result", ok=False, error_code="denied", error="Don't Trust was tapped on the device")
            return 1
        say(event="progress", step="trusted", message="trusted")
        kind = args.get("--kind", "rp")
        if kind == "rp":
            say(event="progress", step="rp_pair", message="pairing")
            say(event="progress", step="rp_verify", message="verify")
        say(event="progress", step="write", message="saving")
        body = ('<?xml version="1.0" encoding="UTF-8"?>\n<plist version="1.0"><dict>'
                f"<key>private_key</key><data>{SECRET}</data></dict></plist>\n")
        with open(args["--out"], "w", encoding="utf-8") as f:
            f.write(body)
        os.chmod(args["--out"], 0o600)
        say(event="result", ok=True, kind=kind, path=args["--out"], bytes=len(body.encode()),
            device={"udid": args.get("--udid"), "name": "蔡总的 iPad", "model": "iPad13,4", "version": "26.7.3"},
            developer_mode=False, wifi_debugging=True, host_label="MuseGadget-abcdef")
        return 0
    say(event="result", ok=False, error_code="usage", error="bad")
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
