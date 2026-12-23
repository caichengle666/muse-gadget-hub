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

"""TLS context (Windows port).

The Linux SDK audits the system trust store for distrusted roots; on
Windows the OS store is managed by Windows itself, so this port uses the
platform default context (which reads the Windows certificate store via
OpenSSL's default paths / certifi-free system verification in CPython).
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import ssl
import threading
import warnings

log = logging.getLogger(__name__)

# (name, certificate SHA-256, SubjectPublicKeyInfo SHA-256), as in the upstream
# SDK's tls.py. The key hash also catches a reissue of the same root.
# Compromised (CVE-2026-144304): the private keys of eMudhra intermediates under
# emSign ECC Root CA - G3 became public, and Comodo AAA Services root cross-signed
# those intermediates. A CA list that still holds either is used without them.
COMPROMISED_ROOTS = (
    ("emSign ECC Root CA - G3",
     "86a1ecba089c4a8d3bbe2734c612ba341d813e043cf9e8a862cd5c57a36bbe6b",
     "8d417db2dd8bf5e3084d1e3f196d583849d81bdd4c00c70b9d39369e96b8c782"),
    ("Comodo AAA Services root",
     "d7a7a0fb5d7e2731d771e9484ebcdef71d5f0c3e0a2948782bc83ee0ea699ef4",
     "bd153ed7b0434f6886b17bce8bbe84ed340c7132d702a8f4fa318f756ecbd6f3"),
)
_HASH_NAME = re.compile(r"[0-9a-f]{8}\.[0-9]+", re.I)   # OpenSSL CA-directory file names
_audit_lock = threading.Lock()
_audit: tuple[list[str], bytes | None] | None = None    # (names dropped, the DER list without them)

ANDROID_CA_DIRS = ("/system/etc/security/cacerts", "/apex/com.android.conscrypt/cacerts")


class TrustStoreError(Exception):
    pass


def client_context() -> ssl.SSLContext:
    context = ssl.create_default_context()
    if not context.cert_store_stats().get("x509_ca"):
        _load_android_roots(context)    # an Android app: OpenSSL has no default store there
    dropped, cadata = _audited(context)
    if dropped and cadata:
        # The CA list holds a compromised root: trust the same list without it.
        safe = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        safe.load_verify_locations(cadata=cadata)
        return safe
    return context


def compromised_in_store() -> list[str]:
    """Names of compromised roots the CA list on this device holds (and that
    client_context() leaves out), for device.diagnose; [] when none."""
    try:
        context = ssl.create_default_context()
        if not context.cert_store_stats().get("x509_ca"):
            _load_android_roots(context)
        return list(_audited(context)[0])
    except Exception:
        return []


def _spki_sha256(der: bytes) -> str | None:
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            key = x509.load_der_x509_certificate(der).public_key()
        return hashlib.sha256(key.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)).hexdigest()
    except Exception:
        return None


def compromised_name(der: bytes) -> str | None:
    """The name of the compromised root that ``der`` is, or None."""
    cert_hash = hashlib.sha256(der).hexdigest()
    for name, cert_sha256, _ in COMPROMISED_ROOTS:
        if cert_hash == cert_sha256:
            return name
    spki = _spki_sha256(der)
    for name, _, spki_sha256 in COMPROMISED_ROOTS:
        if spki is not None and spki == spki_sha256:
            return name
    return None


def _store_ders(context: ssl.SSLContext) -> list[bytes]:
    """Every root the context trusts: those already loaded (a CA file, Windows'
    store, Android's folder) plus the hash-named files of OpenSSL's CA
    directory, which OpenSSL reads only on demand."""
    ders = list(context.get_ca_certs(binary_form=True))
    paths = ssl.get_default_verify_paths()
    listed = os.environ.get(paths.openssl_capath_env or "") or ""
    folders = listed.split(os.pathsep) if listed else ([paths.capath] if paths.capath else [])
    for folder in folders:
        try:
            names = sorted(n for n in os.listdir(folder) if _HASH_NAME.fullmatch(n))
        except OSError:
            continue
        for name in names:
            store = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            try:
                store.load_verify_locations(cafile=os.path.join(folder, name))
            except (OSError, ssl.SSLError):
                continue
            ders.extend(store.get_ca_certs(binary_form=True))
    return ders


def _audited(context: ssl.SSLContext) -> tuple[list[str], bytes | None]:
    """Once per process: the compromised roots found, and the CA list without them
    (None when nothing had to be dropped)."""
    global _audit
    with _audit_lock:
        if _audit is None:
            try:
                ders = _store_ders(context)
                found, kept, seen = [], [], set()
                for der in ders:
                    if der in seen:
                        continue
                    seen.add(der)
                    name = compromised_name(der)
                    if name:
                        found.append(name)
                    else:
                        kept.append(der)
                found = sorted(set(found))
                if found:
                    log.warning("the CA list on this device trusts %s (CVE-2026-144304); "
                                "connecting without it", ", ".join(found))
                _audit = (found, b"".join(kept) if found and kept else None)
            except Exception as exc:
                log.warning("could not check the CA list: %s", type(exc).__name__)
                _audit = ([], None)
        return _audit


def _load_android_roots(context: ssl.SSLContext, dirs=ANDROID_CA_DIRS) -> int:
    """The phone's own CA certificates (PEM files, one per root)."""
    pem = []
    for folder in dirs:
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            continue
        for name in names:
            try:
                with open(os.path.join(folder, name), encoding="ascii", errors="ignore") as f:
                    text = f.read()
            except OSError:
                continue
            start = text.find("-----BEGIN CERTIFICATE-----")
            if start >= 0:
                pem.append(text[start:])
    if pem:
        context.load_verify_locations(cadata="\n".join(pem))
    return len(pem)
