#!/usr/bin/env python3
"""Fail a build that packages a compromised CA root (CVE-2026-144304).

The private keys of eMudhra intermediates under "emSign ECC Root CA - G3" leaked,
and "Comodo AAA Services root" cross-signed them: a TLS client that trusts either
can be shown a forged certificate for any server, the Muse link included.

    python3 tools/check_ca_roots.py PATH...

Each PATH may be:

* a PEM bundle (cacert.pem, a CA folder's file), checked certificate by certificate
  by SHA-256 of the certificate and of its public key, as musegadget/tls.py does;
* a zip, wheel or APK (nested archives too, such as Chaquopy's requirements zip),
  whose PEM files are checked the same way;
* a folder, walked for all of the above;
* ``--python``: the bundles the running Python would use (certifi when installed,
  and OpenSSL's default CA file);
* a Rust ``Cargo.lock``: the webpki-roots it locks is looked up in the cargo
  registry (``CARGO_HOME``) and its source checked for the roots by name; a
  version on the deny list fails at once.

Exits 1 when a compromised root is found, or when nothing could be checked
(unless ``--allow-none``), 0 otherwise, and prints a JSON summary.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import ssl
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from musegadget.tls import COMPROMISED_ROOTS, compromised_name  # noqa: E402

PEM = re.compile(rb"-----BEGIN CERTIFICATE-----(.+?)-----END CERTIFICATE-----", re.S)
# Names as webpki-roots' generated source writes them (its comments carry the subject).
WEBPKI_NAMES = ("CN=emSign ECC Root CA - G3", "CN=AAA Certificate Services")
# webpki-roots versions known to embed a compromised root (none so far).
WEBPKI_DENY: set[str] = set()
ARCHIVES = (".zip", ".whl", ".apk", ".aar", ".jar", ".imy")


def scan_pem(data: bytes) -> tuple[int, list[str]]:
    count, found = 0, []
    for body in PEM.findall(data):
        try:
            der = base64.b64decode(b"".join(body.split()))
        except ValueError:
            continue
        count += 1
        name = compromised_name(der)
        if name:
            found.append(name)
    return count, found


def scan_archive(data: bytes, label: str, out: dict) -> None:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        return
    for info in archive.infolist():
        name = info.filename
        lower = name.lower()
        if lower.endswith((".pem", ".crt", ".cer")) or "cacert" in lower:
            count, found = scan_pem(archive.read(info))
            if count:
                out[f"{label}!{name}"] = {"certificates": count, "compromised": found}
        elif lower.endswith(ARCHIVES):
            scan_archive(archive.read(info), f"{label}!{name}", out)


def scan_path(path: Path, out: dict) -> None:
    if path.is_dir():
        for child in sorted(path.rglob("*")):
            if child.is_file() and (child.suffix.lower() in (".pem", ".crt") + ARCHIVES
                                    or child.name == "Cargo.lock"):
                scan_path(child, out)
        return
    if path.name == "Cargo.lock":
        scan_cargo_lock(path, out)
        return
    data = path.read_bytes()
    if path.suffix.lower() in ARCHIVES:
        scan_archive(data, str(path), out)
        return
    count, found = scan_pem(data)
    if count:
        out[str(path)] = {"certificates": count, "compromised": found}


def scan_cargo_lock(path: Path, out: dict) -> None:
    text = path.read_text(encoding="utf-8")
    versions = re.findall(r'name = "webpki-roots"\s*\nversion = "([^"]+)"', text)
    for version in versions:
        label = f"{path}!webpki-roots {version}"
        if version in WEBPKI_DENY:
            out[label] = {"certificates": None, "compromised": ["deny-listed version"]}
            continue
        home = Path(os.environ.get("CARGO_HOME") or Path.home() / ".cargo")
        sources = sorted(home.glob(f"registry/src/*/webpki-roots-{version}/src/lib.rs"))
        if not sources:
            out[label] = {"certificates": None, "compromised": [],
                          "note": "source not in the cargo registry (run cargo fetch first)"}
            continue
        lib = sources[0].read_text(encoding="utf-8", errors="replace")
        found = [name for name in WEBPKI_NAMES if f"Subject: {name}" in lib]
        out[label] = {"certificates": lib.count("TrustAnchor {"), "compromised": found}


def python_bundles() -> list[Path]:
    paths = []
    try:
        import certifi
        paths.append(Path(certifi.where()))
    except ImportError:
        pass
    default = ssl.get_default_verify_paths().cafile
    if default and os.path.isfile(default):
        paths.append(Path(default))
    return paths


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    allow_none = "--allow-none" in argv
    argv = [a for a in argv if a != "--allow-none"]
    out: dict = {}
    for arg in argv:
        targets = python_bundles() if arg == "--python" else [Path(arg)]
        for target in targets:
            if not target.exists():
                out[str(target)] = {"certificates": None, "compromised": [], "note": "missing"}
                continue
            scan_path(target, out)
    bad = {k: v["compromised"] for k, v in out.items() if v["compromised"]}
    checked = [k for k, v in out.items() if v.get("certificates")]
    print(json.dumps({"checked": len(checked), "compromised": bad,
                      "roots": [name for name, _, _ in COMPROMISED_ROOTS], "detail": out}, indent=2))
    if bad:
        print("::error::a compromised CA root is packaged: " + json.dumps(bad), file=sys.stderr)
        return 1
    if not checked and not allow_none:
        print("::error::no CA bundle was found to check", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
