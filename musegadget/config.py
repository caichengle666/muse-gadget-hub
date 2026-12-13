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

"""Persistent device state: identity and pairing credentials (Windows port).

Adapted from the Linux SDK's config.py: same file names and record shapes,
but the default state dir is %LOCALAPPDATA%\\MuseGadgetWin, the owner lock
uses msvcrt instead of fcntl, and saved files get a restrictive ACL on
Windows (inheritance removed, current user only) instead of mode 0600.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import subprocess
import threading
from pathlib import Path

STATE_DIR_ENV = "MUSEGADGET_STATE_DIR"
IDENTITY_FILE = "identity.json"
PAIRING_FILE = "pairing.json"
SDK_TOKEN_ENV = "MUSEGADGET_SDK_TOKEN"
SDK_TOKEN_FILE = "sdk_token"
OWNER_LOCK_FILE = ".owner.lock"
OWNED_MARK_FILE = ".musegadget-state"
CUSTOM_SERVER_HOSTS_ENV = "MUSEGADGET_CUSTOM_SERVER_HOSTS"
# mgst_ plus 43 canonical base64url characters, as issued by gadgets.muse.ai.
_SDK_TOKEN_RE = re.compile(r"mgst_[A-Za-z0-9_-]{43}")
# A node id as a pairing stores it (identity.py).
NODE_ID_RE = re.compile(r"[a-z]+-[0-9a-f]{6}")

_thread_lock = threading.Lock()


def custom_server_hosts() -> bool:
    return os.environ.get(CUSTOM_SERVER_HOSTS_ENV) == "1"


def default_state_dir() -> Path:
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "MuseGadgetWin"
    return Path.home() / ".local" / "share" / "MuseGadgetWin"


def state_dir() -> Path:
    override = os.environ.get(STATE_DIR_ENV)
    return Path(override) if override else default_state_dir()


def sdk_token(directory: Path | None = None) -> str | None:
    """The SDK token from $MUSEGADGET_SDK_TOKEN or the state dir, if any.

    Raises ValueError for a token that gadgets.muse.ai could not have issued.
    Never printed or logged by callers.
    """
    token = os.environ.get(SDK_TOKEN_ENV, "").strip()
    if not token:
        try:
            token = ((directory or state_dir()) / SDK_TOKEN_FILE).read_text(
                encoding="utf-8").strip()
        except OSError:
            return None
    if not token:
        return None
    if not _SDK_TOKEN_RE.fullmatch(token):
        raise ValueError("the SDK token is not valid; copy it again from gadgets.muse.ai")
    return token


def sdk_token_hint(token: str | None) -> str:
    """Kept in the pairing file only; never printed or logged."""
    return token[:12] if token else "none"


def sdk_token_fingerprint(token: str | None) -> str:
    if not token:
        return "none"
    return f"{len(token)} chars, sha256 {hashlib.sha256(token.encode()).hexdigest()[:8]}"


def load_json(name: str, directory: Path | None = None) -> dict | None:
    path = (directory or state_dir()) / name
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except PermissionError:
        raise
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _restrict_acl(path: Path) -> None:
    """Windows: drop inherited ACLs, grant only the current user. Best effort."""
    if os.name != "nt":
        with contextlib.suppress(OSError):
            os.chmod(path, 0o700 if path.is_dir() else 0o600)
        return
    user = os.environ.get("USERNAME", "")
    if not user:
        return
    grant = f"{user}:(OI)(CI)F" if path.is_dir() else f"{user}:F"
    with contextlib.suppress(OSError):
        subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", grant],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
            check=False,
        )


def _make_dir(directory: Path) -> None:
    if directory.is_dir():
        return
    directory.mkdir(parents=True, exist_ok=True)
    (directory / OWNED_MARK_FILE).touch()
    _restrict_acl(directory)


def save_json(name: str, data: dict, directory: Path | None = None) -> None:
    """Atomically write ``data`` (temp file + replace), ACL-restricted."""
    directory = directory or state_dir()
    _make_dir(directory)
    path = directory / name
    tmp = directory / f".{name}.{secrets.token_hex(8)}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    _restrict_acl(path)


@contextlib.contextmanager
def owner_lock(directory: Path | None = None):
    """Held while a pairing is saved: thread lock + msvcrt file lock."""
    directory = directory or state_dir()
    _make_dir(directory)
    with _thread_lock:
        fd = os.open(directory / OWNER_LOCK_FILE, os.O_RDWR | os.O_CREAT)
        try:
            if os.name == "nt":
                import msvcrt
                with contextlib.suppress(OSError):
                    msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
                try:
                    yield
                finally:
                    with contextlib.suppress(OSError):
                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                yield
        finally:
            os.close(fd)


def save_pairing(record: dict, directory: Path | None = None) -> None:
    """Save a new pairing record with a fresh pairing_id, under the lock."""
    record = {**record, "pairing_id": secrets.token_hex(16)}
    with owner_lock(directory):
        save_json(PAIRING_FILE, record, directory)


def delete_json(name: str, directory: Path | None = None) -> None:
    with contextlib.suppress(OSError):
        ((directory or state_dir()) / name).unlink()


# -- Pairing ownership (adapted from upstream config.py, for service.py) ----

KEEP_FILES = (IDENTITY_FILE, SDK_TOKEN_FILE, OWNER_LOCK_FILE, OWNED_MARK_FILE)
NO_NODE_ID = "Saved pairing has no node id (it was made by an earlier version)."


def pairing_problem(saved: object) -> str | None:
    """Describe an invalid saved pairing without including credential values."""
    if not isinstance(saved, dict) or not all(
        isinstance(saved.get(key), str) and saved[key].strip()
        for key in ("access_token", "refresh_token")
    ):
        return "Saved pairing lacks device tokens."
    stamp = saved.get("access_token_saved_at", 0)
    if type(stamp) not in (int, float) or not 0 <= stamp < float("inf"):
        return "Saved pairing has an invalid token timestamp."
    node_id = saved.get("node_id")
    if not isinstance(node_id, str) or not NODE_ID_RE.fullmatch(node_id):
        return NO_NODE_ID
    return None


def pairing_owner(pairing: object) -> object:
    """What names a pairing's owner whatever its tokens: the id save_pairing()
    gave it, or one its refresh token names (a hash, never the token).
    None: not paired."""
    if not isinstance(pairing, dict):
        return None
    pairing_id = pairing.get("pairing_id")
    if isinstance(pairing_id, str) and pairing_id:
        return pairing_id
    refresh = pairing.get("refresh_token")
    if isinstance(refresh, str) and refresh:
        return "refresh:" + hashlib.sha256(refresh.encode()).hexdigest()
    return None


def pairing_is(owner: object) -> bool:
    """Whether the pairing saved now is still that owner's."""
    try:
        return pairing_owner(load_json(PAIRING_FILE)) == owner
    except OSError:
        return False


def forget_owner(directory: Path | None = None, *, pairing: dict | None = None) -> bool:
    """Unpair: remove the pairing (and owner files) unless paired again meanwhile."""
    directory = directory or state_dir()
    if not directory.is_dir():
        return True
    with owner_lock(directory):
        if pairing is not None and load_json(PAIRING_FILE, directory) != pairing:
            return False
        for entry in directory.iterdir():
            if entry.name in KEEP_FILES or entry.name == PAIRING_FILE:
                continue
            if entry.is_file():
                with contextlib.suppress(OSError):
                    entry.unlink()
        delete_json(PAIRING_FILE, directory)
    return True
