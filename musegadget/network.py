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

"""Online check (Windows port).

The PC is already on a LAN; pairing only needs to know the Muse API is
reachable, directly or through the https_proxy environment variable
(only needed where direct access to Muse is blocked).
"""

from __future__ import annotations

import os
import socket
import urllib.parse
from pathlib import Path

PROXY_FILE = "proxy.txt"


def apply_proxy(arg: str = "", base_dir: Path | None = None) -> str:
    """Pick the proxy and export it for urllib and websockets; return it.

    Order: the --proxy argument, then the first non-comment line of
    proxy.txt in ``base_dir`` (the program folder), then the environment.
    """
    proxy = arg.strip()
    if not proxy and base_dir is not None:
        try:
            lines = (base_dir / PROXY_FILE).read_text(encoding="utf-8-sig").splitlines()
        except OSError:
            lines = []
        proxy = next((line.strip() for line in lines
                      if line.strip() and not line.lstrip().startswith("#")), "")
    if proxy:
        os.environ["https_proxy"] = proxy
        os.environ["http_proxy"] = proxy
    return os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY") or ""


def _proxy() -> tuple[str, int] | None:
    raw = (os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
           or os.environ.get("http_proxy") or "")
    if not raw:
        return None
    parsed = urllib.parse.urlsplit(raw if "://" in raw else f"http://{raw}")
    if parsed.hostname:
        return parsed.hostname, parsed.port or 8080
    return None


def is_online(timeout: float = 5.0) -> bool:
    target = _proxy() or ("api.muse.ai", 443)
    try:
        with socket.create_connection(target, timeout=timeout):
            return True
    except OSError:
        return False


def current_connection_entry() -> dict:
    return {"ssid": "", "security": "", "connected": is_online()}
