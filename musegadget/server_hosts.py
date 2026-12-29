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

"""The servers the device sends its account and VM credentials to.

Pairing names them (provision_v2's api_url, api_url_v2 and noise_host), so the
client takes only the ones the Muse app sends, exactly as it sends them: other
names under the same domains aren't Muse's API or its Noise ingress.
``MUSEGADGET_CUSTOM_SERVER_HOSTS=1`` (``config.custom_server_hosts()``) lifts
the check for development. A missing or empty value means the default and
always passes. The ESP32 firmware's ``muse_server_hosts.h`` takes the same.

The owner's relay (optional, their own, never a public one): ``relay.txt``
next to ``proxy.txt`` (or ``MUSEGADGET_RELAY``, which wins when set) names one
domain, ``host`` or ``host:port``. Empty, the default, changes nothing. Set,
the hosts above are still what pairing must name and is checked against; only
when connecting are the official API and Noise host sent to the relay instead:

    https://api.muse.ai/<path>            -> https://<relay>/api/<path>
    https://hatch-api.meta.ai/<path>      -> https://<relay>/hatch-api/<path>
    wss://hatch.metaaivm.com/v1/noise?... -> wss://<relay>/v1/noise?...
    https://muse.ai/files/<path>          -> https://<relay>/files/<path>   (file.download; api.muse.ai too)

TLS is verified against the relay's name as usual, and the Noise handshake
and keys are the same end to end, so the relay passes ciphertext it can
neither read nor change. A connection may go only to an official host or to
the relay named here (``connect_allowed``).
"""

from __future__ import annotations

import ipaddress
import logging
import os
import re
import urllib.parse
from pathlib import Path

from musegadget import config

log = logging.getLogger(__name__)

# An API base: the origin alone, since API paths are appended to it.
API_URLS = (
    "https://api.muse.ai",        # api_url_v2, and the default
    "https://hatch-api.meta.ai",  # api_url, which only older firmware reads
)
# The Noise host: a bare hostname, dialled on port 443.
NOISE_HOST = "hatch.metaaivm.com"
NOISE_HOSTS = (NOISE_HOST,)


def _listed(value: object, allowed: tuple[str, ...]) -> bool:
    if not value:
        return True
    if not isinstance(value, str):
        return False
    return config.custom_server_hosts() or value in allowed


def api_allowed(url: object) -> bool:
    return _listed(url, API_URLS)


def noise_allowed(host: object) -> bool:
    return _listed(host, NOISE_HOSTS)


def noise_host(saved: object) -> str:
    """The Noise host to dial: ``saved``, or the default for none or one not allowed."""
    if not noise_allowed(saved):
        log.warning("saved Noise host not allowed; using the default")
        return NOISE_HOST
    return saved if isinstance(saved, str) and saved else NOISE_HOST


# --- The owner's relay ------------------------------------------------------------------

RELAY_FILE = "relay.txt"
RELAY_ENV = "MUSEGADGET_RELAY"
RELAY_API_PREFIX = "/api"       # https://<relay>/api/<path> carries https://api.muse.ai/<path>
RELAYED_API = "https://api.muse.ai"
# The older API host some pairings name (api_url): https://<relay>/hatch-api/<path>.
RELAY_LEGACY_PREFIX = "/hatch-api"
RELAYED_LEGACY_API = "https://hatch-api.meta.ai"
# Public file links (file.download): https://<relay>/files/<path> carries
# https://api.muse.ai/files/<path>, same path and query (relay-worker/worker.js).
RELAY_FILES_PREFIX = "/files"
# Muse public file links live on https://muse.ai/files/... (api.muse.ai/files/ too);
# the relay forwards /files/... to FILES_ORIGIN (relay-worker/worker.js).
FILES_ORIGIN = "https://muse.ai"
FILES_HOSTS = ("muse.ai", "api.muse.ai")
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_OFFICIAL_HOSTS = frozenset(urllib.parse.urlsplit(u).hostname for u in API_URLS) | set(NOISE_HOSTS)

_relay = ""


class RelayError(ValueError):
    """A relay setting cannot be used."""


def normalize_relay(text: object) -> str:
    """The relay as ``host`` or ``host:port`` (lowercase); "" for none. RelayError when unusable.

    A bare domain only: no scheme, path, query, user name or brackets. An IPv4
    address is taken only whole; a name needs a dot and a non-numeric last label.
    """
    if text is None:
        return ""
    if not isinstance(text, str):
        raise RelayError("the relay must be a domain")
    value = text.strip().lower()
    if not value:
        return ""
    shown = value[:80]
    if not value.isascii() or any(c in value for c in "/\\?#@[] \t\r\n%"):
        raise RelayError(f"relay {shown!r}: a bare domain only (no https://, path or user name)")
    host, colon, port = value.partition(":")
    if colon:
        if not (port.isdigit() and len(port) <= 5 and 0 < int(port) <= 65535):
            raise RelayError(f"relay {shown!r}: the port must be 1-65535")
        port = str(int(port))
    host = host.rstrip(".") if host.endswith(".") and not host.endswith("..") else host
    if not host or len(host) > 253:
        raise RelayError(f"relay {shown!r}: no domain")
    labels = host.split(".")
    if all(label.isdigit() for label in labels if label):
        try:
            host = str(ipaddress.IPv4Address(host))
        except ValueError:
            raise RelayError(f"relay {shown!r}: not a domain or IPv4 address") from None
    else:
        if len(labels) < 2 or not all(_LABEL.fullmatch(label) for label in labels):
            raise RelayError(f"relay {shown!r}: not a domain (letters, digits, - and dots)")
        if labels[-1].isdigit() or (len(labels) >= 4 and all(l.isdigit() for l in labels[:3])):
            raise RelayError(f"relay {shown!r}: not a domain or IPv4 address")
    if host in _OFFICIAL_HOSTS:
        raise RelayError(f"relay {shown!r}: that is a Muse server, not a relay; leave it empty")
    return f"{host}:{port}" if colon and port != "443" else host


def read_relay(arg: str | None = None, base_dir: Path | None = None) -> str:
    """The relay setting in force, unvalidated: MUSEGADGET_RELAY when set (even empty),
    else ``arg`` (the app's setting) when given, "" (or blanks) meaning no relay, else
    relay.txt's first line (``arg`` None: the PC programs, which have no setting)."""
    env = os.environ.get(RELAY_ENV)
    if env is not None:
        return env
    if arg is not None:
        return arg.strip()
    if base_dir is not None:
        try:
            text = (Path(base_dir) / RELAY_FILE).read_text(encoding="utf-8-sig")
        except OSError:
            text = ""
        for line in text.splitlines():
            line = line.split(" #", 1)[0].strip()
            if line and not line.startswith("#"):
                return line
    return ""


def apply_relay(arg: str | None = None, base_dir: Path | None = None) -> str:
    """Load the relay setting; return it ("" for none). RelayError (and no relay) when unusable."""
    global _relay
    _relay = ""
    value = normalize_relay(read_relay(arg, base_dir))
    _relay = value
    if value:
        log.info("relay: %s", value)
    return value


def set_relay(value: str) -> str:
    """Use this relay ("" for none), validated."""
    global _relay
    _relay = normalize_relay(value)
    return _relay


def relay() -> str:
    """The relay in use (``host`` or ``host:port``), or "" for the official servers."""
    return _relay


def _host_port(netloc: str) -> tuple[str, int]:
    host, colon, port = netloc.partition(":")
    return host, int(port) if colon else 443


def relay_host_port() -> tuple[str, int] | None:
    return _host_port(_relay) if _relay else None


def api_connect_root(root: str) -> str:
    """Where API requests for ``root`` go: the relay's /api for the Muse API when a relay
    is set, else ``root`` unchanged."""
    if _relay and root.rstrip("/") == RELAYED_API:
        return f"https://{_relay}{RELAY_API_PREFIX}"
    if _relay and root.rstrip("/") == RELAYED_LEGACY_API:
        return f"https://{_relay}{RELAY_LEGACY_PREFIX}"
    return root


def noise_connect_host(host: str) -> str:
    """The host the Noise link dials for ``host``: the relay for the official Noise host
    when a relay is set, else ``host`` unchanged."""
    if _relay and host == NOISE_HOST:
        return _relay
    return host


def connect_target(noise: str) -> tuple[str, int]:
    """(host, port) the Noise link for ``noise`` connects to, for proxy timing."""
    dialled = noise_connect_host(noise)
    return _host_port(dialled) if dialled == _relay else (dialled, 443)


def probe_host() -> tuple[str, int]:
    """What the online check and proxy timing connect to."""
    return relay_host_port() or ("api.muse.ai", 443)


def connect_allowed(url: str) -> bool:
    """An https/wss URL this client may send credentials to: an official server
    (the allow list above), or exactly the relay in use. Nothing else."""
    if config.custom_server_hosts():
        return True
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port or 443
    except ValueError:
        return False
    if parts.scheme not in ("https", "wss") or parts.username is not None or not parts.hostname:
        return False
    host = parts.hostname
    if _relay and (host, port) == _host_port(_relay) and parts.netloc.lower() in (_relay, f"{_relay}:443"):
        return True
    if port != 443 or parts.netloc.lower() not in (host, f"{host}:443"):
        return False
    if parts.scheme == "wss":
        return host in NOISE_HOSTS
    return f"https://{host}" in API_URLS
