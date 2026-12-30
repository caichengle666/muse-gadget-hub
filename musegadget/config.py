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
import logging
import os
import sys
import re
import secrets
import subprocess
import threading
import time
from pathlib import Path

STATE_DIR_ENV = "MUSEGADGET_STATE_DIR"
LINUX_STATE_DIR = "/var/lib/muse-gadget"
IDENTITY_FILE = "identity.json"
PAIRING_FILE = "pairing.json"
# Rotated tokens written beside pairing.json when pairing.json itself could not
# be replaced (a virus scanner or backup holding it); load_pairing() prefers it
# while it is newer and names the same pairing.
PAIRING_SIDECAR = PAIRING_FILE + ".new"
# Journal of a device token rotation under way (service.rotate_tokens): written
# before the refresh request goes, removed once the rotated pair is saved or the
# request provably never used the token. Names the token by hash only.
ROTATION_FILE = ".rotation.json"
SDK_TOKEN_ENV = "MUSEGADGET_SDK_TOKEN"
SDK_TOKEN_FILE = "sdk_token"
OWNER_LOCK_FILE = ".owner.lock"
OWNED_MARK_FILE = ".musegadget-state"
# More Muse accounts on this PC: one folder each under <state>/accounts.
ACCOUNTS_DIR = "accounts"
MAIN_ACCOUNT = "main"
DEVICE_FILE = "device.json"      # the owner's names for this device, shared by every account
PRIMARY_FILE = "primary.txt"     # the owner's choice of primary account, one name
INBOX_FILE = "inbox.json"       # per account: {"chat": id}, where message.send lands by default
# The owner's notes on accounts, {account: note}, shown beside the account's name.
NOTES_FILE = "notes.json"
MAX_NOTE = 32
# Per account folder: the name of the Muse it belongs to, as the VM last said
# ({"muse_name": "小弟"}); accounts are shown by it (display_names).
MUSE_FILE = "muse.json"
_ACCOUNT_RE = re.compile(r"[A-Za-z0-9_-]{1,32}")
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
    if sys.platform == "darwin":    # the signed-in user's (input and screen need their session)
        return Path.home() / "Library" / "Application Support" / "MuseGadget"
    return Path(LINUX_STATE_DIR)     # Linux runs as root, like the official gadget


def state_dir() -> Path:
    override = os.environ.get(STATE_DIR_ENV)
    return Path(override) if override else default_state_dir()


def account_dir(name: str, root: Path | None = None) -> Path:
    """The folder of account ``name``: the state dir itself for the main one."""
    root = root or state_dir()
    if name == MAIN_ACCOUNT:
        return root
    if not _ACCOUNT_RE.fullmatch(name):
        raise ValueError("an account name is 1-32 letters, digits, - or _")
    return root / ACCOUNTS_DIR / name


def accounts(root: Path | None = None) -> list[tuple[str, Path]]:
    """Every account with a pairing file: main first, then the others by name."""
    root = root or state_dir()
    found = [(MAIN_ACCOUNT, root)] if (root / PAIRING_FILE).is_file() else []
    folder = root / ACCOUNTS_DIR
    if folder.is_dir():
        found += [(d.name, d) for d in sorted(folder.iterdir())
                  if d.is_dir() and d.name != MAIN_ACCOUNT
                  and _ACCOUNT_RE.fullmatch(d.name) and (d / PAIRING_FILE).is_file()]
    return found


def primary_account(root: Path | None = None) -> str:
    """The account named in primary.txt in the state dir; empty when none is set."""
    try:
        name = ((root or state_dir()) / PRIMARY_FILE).read_text(encoding="utf-8-sig").strip()
    except OSError:
        return ""
    return name if name == MAIN_ACCOUNT or _ACCOUNT_RE.fullmatch(name) else ""


def next_account(order: list, removed: str, remaining: list) -> str:
    """The account after ``removed`` in ``order`` that is still in ``remaining``,
    wrapping round to the start; empty when none is left. Deleting the primary
    account hands the primary role to it."""
    left = [n for n in order if n in remaining and n != removed]
    if not left:
        return ""
    if removed not in order:
        return left[0]
    start = order.index(removed)
    for n in order[start + 1:] + order[:start]:
        if n in left:
            return n
    return left[0]


def effective_primary(names: list, root: Path | None = None) -> str:
    """The primary account as the daemon picks it: primary.txt when it names one
    of ``names``, else the first."""
    chosen = primary_account(root)
    return chosen if chosen in names else (names[0] if names else "")


def check_note(note: str) -> str:
    """An account note, trimmed; ValueError for one too long or with control characters."""
    note = (note or "").strip()
    if len(note) > MAX_NOTE or any(ord(ch) < 32 or ord(ch) == 127 for ch in note):
        raise ValueError(f"a note is at most {MAX_NOTE} characters without control characters")
    return note


def account_notes(root: Path | None = None) -> dict:
    """notes.json in the state dir: {account: note}; bad entries are skipped."""
    try:
        data = json.loads(((root or state_dir()) / NOTES_FILE).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    out = {}
    if isinstance(data, dict):
        for name, note in data.items():
            if not isinstance(name, str) or not isinstance(note, str):
                continue
            if name != MAIN_ACCOUNT and not _ACCOUNT_RE.fullmatch(name):
                continue
            try:
                note = check_note(note)
            except ValueError:
                continue
            if note:
                out[name] = note
    return out


def set_account_note(name: str, note: str, root: Path | None = None) -> dict:
    """Give account ``name`` a note (empty removes it); the notes after."""
    root = root or state_dir()
    if name != MAIN_ACCOUNT and not _ACCOUNT_RE.fullmatch(name or ""):
        raise ValueError("an account name is 1-32 letters, digits, - or _")
    note = check_note(note)
    with owner_lock(root):      # read, change and write as one: two notes set at once both stay
        notes = account_notes(root)
        if note:
            notes[name] = note
        else:
            notes.pop(name, None)
        save_json(NOTES_FILE, notes, root)
    return notes


def muse_name(directory: Path) -> str:
    """The Muse's name last read for the account in ``directory``; empty when unknown."""
    try:
        name = (load_json(MUSE_FILE, directory) or {}).get("muse_name", "")
    except OSError:
        return ""
    if not isinstance(name, str):
        return ""
    name = "".join(ch for ch in name if ord(ch) >= 32 and ord(ch) != 127).strip()
    return name[:64]


def save_muse_name(name: str, directory: Path) -> None:
    """Keep the Muse's name for when the daemon is stopped; only written when it changed."""
    name = (name or "").strip()
    if name and name != muse_name(directory):
        save_json(MUSE_FILE, {"muse_name": name}, directory)


def display_names(entries: list) -> dict:
    """{account: shown} for (account, Muse name) in account order: the Muse's name,
    else the account id; a name shown for several accounts gets 1, 2, 3... after it
    (小弟1, 小弟2), in that order. Every platform shows accounts by this rule."""
    base = [(n, (muse or "").strip() or n) for n, muse in entries]
    counts: dict = {}
    for _, shown in base:
        counts[shown] = counts.get(shown, 0) + 1
    seen: dict = {}
    out = {}
    for n, shown in base:
        if counts[shown] > 1:
            seen[shown] = seen.get(shown, 0) + 1
            shown = f"{shown}{seen[shown]}"
        out[n] = shown
    return out


def account_view(names: list, root: Path | None = None) -> list:
    """For screens: each account's id, shown name, Muse name and the owner's note."""
    root = root or state_dir()
    muse = {n: muse_name(account_dir(n, root)) for n in names}
    shown = display_names([(n, muse[n]) for n in names])
    notes = account_notes(root)
    return [{"name": n, "label": shown[n], "muse_name": muse[n], "note": notes.get(n, "")}
            for n in names]


def sdk_token(directory: Path | None = None, use_env: bool = True) -> str | None:
    """The SDK token from $MUSEGADGET_SDK_TOKEN (unless not ``use_env``) or the
    state dir, if any.

    Raises ValueError for a token that gadgets.muse.ai could not have issued.
    Never printed or logged by callers.
    """
    token = os.environ.get(SDK_TOKEN_ENV, "").strip() if use_env else ""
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
        data = json.loads(path.read_text(encoding="utf-8-sig"))     # a BOM (Notepad) is fine
    except PermissionError:
        raise
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


# Paths whose ACL this process already restricted: save_json replaces a file
# in place (it inherits the folder's ACL), so icacls runs once per path, not on
# every save (each run is a process, and token rotation, notes and triggers save often).
_acl_done: set = set()
CREATE_NO_WINDOW = 0x08000000   # icacls is a console program: no window under pythonw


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
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", grant],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=15, check=False, creationflags=CREATE_NO_WINDOW,
        )


def _restrict_acl_once(path: Path, created: bool) -> None:
    """_restrict_acl for a file just created, or not yet restricted by this process."""
    key = str(path)
    if not created and key in _acl_done:
        return
    try:
        _restrict_acl(path)
    except Exception:       # best effort: a slow icacls must never fail a save
        logging.getLogger(__name__).debug("could not restrict %s", path, exc_info=True)
    _acl_done.add(key)


def _make_dir(directory: Path) -> None:
    if directory.is_dir():
        return
    directory.mkdir(parents=True, exist_ok=True)
    (directory / OWNED_MARK_FILE).touch()
    _restrict_acl(directory)
    _acl_done.add(str(directory))


def save_json(name: str, data: dict, directory: Path | None = None) -> None:
    """Atomically write ``data`` (temp file + replace), ACL-restricted."""
    directory = directory or state_dir()
    _make_dir(directory)
    path = directory / name
    created = not path.exists()
    tmp = directory / f".{name}.{secrets.token_hex(8)}.tmp"
    try:
        # Private from the start (not the umask's 0644): the replace keeps the
        # temp file's mode, so every save, not only the first, stays 0600.
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            if os.name != "nt":
                os.fchmod(f.fileno(), 0o600)
            json.dump(data, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    _sync_dir(directory)
    if os.name != "nt":     # cheap on POSIX: every time (a file copied in keeps its own mode)
        with contextlib.suppress(OSError):
            os.chmod(path, 0o600)
    _restrict_acl_once(path, created)
    # A file replaced from a temp file takes the folder's ACL, and the folder may
    # predate this program (--state-dir): restrict the folder too, once.
    _restrict_acl_once(directory, False)


def _sync_dir(directory: Path) -> None:
    """Make the rename itself durable (POSIX: fsync the folder), so a power cut
    right after save_json returns keeps the new file. Windows has no folder fsync;
    MoveFileEx there is already write-through enough for NTFS metadata."""
    if os.name == "nt":
        return
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


INBOX_READ_RETRY_S = 0.2


def inbox_chat(name: str, root: Path | None = None, sleep=time.sleep) -> str | None:
    """Account ``name``'s inbox chat (message.inbox); None for its main chat.
    A read that fails (Windows: save_json replacing the file right then) is
    tried once more, like pairing_is."""
    data = None
    for attempt in (1, 2):
        try:
            data = load_json(INBOX_FILE, account_dir(name, root))
            break
        except ValueError:
            return None
        except OSError:
            if attempt == 2:
                return None
            sleep(INBOX_READ_RETRY_S)
    chat = (data or {}).get("chat")
    return chat.strip() if isinstance(chat, str) and chat.strip() else None


def set_inbox_chat(name: str, chat: str | None, root: Path | None = None) -> None:
    """Set account ``name``'s inbox chat; None clears it (back to the main chat)."""
    directory = account_dir(name, root)
    if chat:
        save_json(INBOX_FILE, {"chat": chat}, directory)
    else:
        with contextlib.suppress(FileNotFoundError):
            (directory / INBOX_FILE).unlink()


@contextlib.contextmanager
def owner_lock(directory: Path | None = None):
    """Held while a pairing (or another owner file) is saved: a thread lock plus a
    file lock other processes (token_wizard, the menu's transfer import, the
    control center) take too: msvcrt on Windows, flock elsewhere. A file lock
    that cannot be had raises OSError; the save never goes ahead without it."""
    directory = directory or state_dir()
    _make_dir(directory)
    with _thread_lock:
        fd = os.open(directory / OWNER_LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if os.name == "nt":
                import msvcrt
                # LK_LOCK retries for about 10 s, then raises: never go on unlocked.
                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
                try:
                    yield
                finally:
                    with contextlib.suppress(OSError):
                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    with contextlib.suppress(OSError):
                        fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def save_pairing(record: dict, directory: Path | None = None) -> None:
    """Save a new pairing record with a fresh pairing_id, under the lock."""
    record = {**record, "pairing_id": secrets.token_hex(16)}
    with owner_lock(directory):
        save_json(PAIRING_FILE, record, directory)
        # A new pairing (maybe another Muse): the old inbox chat id means nothing there.
        delete_json(INBOX_FILE, directory)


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


PAIRING_READ_RETRY_S = 0.2


def pairing_is(owner: object, directory: Path | None = None, sleep=time.sleep) -> bool:
    """Whether the pairing saved now is still that owner's. A read that fails
    (Windows: a scanner or another process has the file open) is tried once more
    before the answer is no."""
    for attempt in (1, 2):
        try:
            return pairing_owner(load_json(PAIRING_FILE, directory)) == owner
        except OSError:
            if attempt == 2:
                return False
            sleep(PAIRING_READ_RETRY_S)
    return False


# What an unpairing removes from an account's folder. For the main account
# that folder is the state dir itself (notes, primary.txt, kept triggers,
# update state, device names, logs, other accounts), so nothing else is ever
# swept. The identity and SDK token stay (KEEP_FILES): pairing again reuses them.
# The inbox chat id belongs to the Muse paired: pairing another one must not
# send messages to a chat id of the old one.
PAIRING_OWNED_FILES = (PAIRING_FILE, PAIRING_SIDECAR, MUSE_FILE, INBOX_FILE, ROTATION_FILE)


def token_hash(token: object) -> str:
    """What names a token in the device's own records: a SHA-256 prefix, never
    any of its characters."""
    return hashlib.sha256(token.encode()).hexdigest()[:32] if isinstance(token, str) and token else ""


def begin_rotation(pairing: dict, directory: Path | None = None) -> bool:
    """Journal a token rotation of ``pairing`` before its request goes, so a
    stop, crash or power cut before the rotated pair is saved leaves a trace.
    Call under owner_lock(). Returns whether this refresh token was journalled
    already (an earlier rotation of it was cut short or had no answer). Raises
    OSError when the journal can't be written."""
    journaled = rotation_journal(pairing, directory) is not None
    if not journaled:
        save_json(ROTATION_FILE, {"refresh_token_hash": token_hash(pairing.get("refresh_token")),
                                  "started_at": int(time.time())}, directory)
    return journaled


def rotation_journal(pairing: object, directory: Path | None = None) -> dict | None:
    """The journal of a rotation of this pairing's refresh token that was cut
    short or went unanswered, or None (no journal, another token, unreadable)."""
    try:
        record = load_json(ROTATION_FILE, directory)
    except (OSError, ValueError):
        return None
    token = pairing.get("refresh_token") if isinstance(pairing, dict) else None
    if isinstance(record, dict) and token and record.get("refresh_token_hash") == token_hash(token):
        return record
    return None


def end_rotation(directory: Path | None = None) -> None:
    """Close the journal: the rotated pair is saved, or the request provably
    never used the token. A journal a failed delete leaves names a token no
    pairing has any more, so it is harmless."""
    delete_json(ROTATION_FILE, directory)


def forget_owner(directory: Path | None = None, *, pairing: dict | None = None) -> bool:
    """Unpair: remove the pairing (and its Muse's name) unless paired again meanwhile."""
    directory = directory or state_dir()
    if not directory.is_dir():
        return True
    with owner_lock(directory):
        # Its owner, not its tokens: rotated tokens kept only in memory (their
        # save failed) still name the pairing saved here.
        if pairing is not None and pairing_owner(load_json(PAIRING_FILE, directory)) \
                != pairing_owner(pairing):
            return False
        for name in PAIRING_OWNED_FILES:
            delete_json(name, directory)
    return True


def load_pairing(directory: Path | None = None) -> dict | None:
    """pairing.json, or the sidecar of rotated tokens beside it when that names
    the same pairing and is newer (pairing.json could not be replaced then)."""
    main = load_json(PAIRING_FILE, directory)
    if main is None:
        return None
    try:
        side = load_json(PAIRING_SIDECAR, directory)
    except OSError:
        return main
    if not isinstance(side, dict) or pairing_problem(side) is not None:
        return main
    if pairing_owner(side) != pairing_owner(main):
        return main
    if side.get("access_token_saved_at", 0) > main.get("access_token_saved_at", 0):
        return side
    return main


DEVICE_KEYS = ("display_name", "model_id", "model_name")
MAX_DISPLAY_NAME = 64


def check_device(names: dict) -> dict:
    """The owner's device names, trimmed; ValueError for one Muse would refuse.
    Empty values are dropped (the platform default applies)."""
    from musegadget.link_client import DEFAULT_MODEL_ID, DEFAULT_MODEL_NAME, check_model
    out = {k: v.strip() for k, v in names.items()
           if k in DEVICE_KEYS and isinstance(v, str) and v.strip()}
    name = out.get("display_name", "")
    if len(name) > MAX_DISPLAY_NAME or any(ord(ch) < 32 for ch in name):
        raise ValueError(f"display_name must be 1 to {MAX_DISPLAY_NAME} characters without control characters")
    check_model(out.get("model_id", DEFAULT_MODEL_ID), out.get("model_name", DEFAULT_MODEL_NAME), None)
    return out


def device_names(root: Path | None = None) -> dict:
    """device.json's names as Service keyword arguments; {} when missing or invalid."""
    try:
        return check_device(load_json(DEVICE_FILE, root) or {})
    except ValueError as exc:
        logging.getLogger(__name__).warning("%s ignored: %s", DEVICE_FILE, exc)
        return {}
