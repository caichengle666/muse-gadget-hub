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

import ssl


class TrustStoreError(Exception):
    pass


def client_context() -> ssl.SSLContext:
    return ssl.create_default_context()
