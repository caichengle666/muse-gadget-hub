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

import os
import ssl

ANDROID_CA_DIRS = ("/system/etc/security/cacerts", "/apex/com.android.conscrypt/cacerts")


class TrustStoreError(Exception):
    pass


def client_context() -> ssl.SSLContext:
    context = ssl.create_default_context()
    if not context.cert_store_stats().get("x509_ca"):
        _load_android_roots(context)    # an Android app: OpenSSL has no default store there
    return context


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
