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

"""File reads, listings and chunked writes (Windows port).

Adapted from the Linux SDK's fileops.py: same JSON request/result shapes,
plus a ``list`` operation, and Windows guards (no os.fchmod / O_NOFOLLOW).
The executor calls read/write/list in-process as the signed-in user;
``python -m musegadget.fileops`` still works for one JSON request.

Writes land in a hidden partial file next to the target and publish it
atomically once the final chunk arrives and its SHA-256 matches. Without
overwrite, publication refuses any existing destination directory entry; on a
filesystem without hard links, see ``_publish_without_link`` for the limit.
"""

from __future__ import annotations

import base64
import contextlib
from datetime import datetime
import errno
import hashlib
import json
import os
import stat
import sys

MAX_CHUNK_BYTES = 64 * 1024

# link() errors meaning the filesystem can't make hard links at all: FAT and
# exFAT give EPERM, some network and FUSE mounts EOPNOTSUPP/ENOTSUP or ENOSYS,
# and EMLINK for the partial, which has only one name, means one is the limit.
_NO_HARD_LINKS = frozenset(
    {errno.EPERM, errno.EMLINK, errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP}
)
# The same on Windows, by winerror: ERROR_INVALID_FUNCTION (FAT/exFAT),
# ERROR_NOT_SUPPORTED (some shares), ERROR_TOO_MANY_LINKS.
_NO_HARD_LINKS_WINERROR = frozenset({1, 50, 1142})
# file.list answers in one control message (256 KiB); entries past this JSON
# budget are dropped and truncated is set, as past MAX_LIST_ENTRIES.
MAX_LIST_ENTRIES = 1000
MAX_LIST_BYTES = 200 * 1024


class FileOpError(Exception):
    pass


def _partial_path(path: str) -> str:
    head, tail = os.path.split(path)
    return os.path.join(head, f".{tail}.musegadget-partial")


def _require_absolute(path: object) -> str:
    if not isinstance(path, str) or not os.path.isabs(path):
        raise FileOpError("path must be an absolute path")
    return path


def _protected_roots() -> list[str]:
    """Folders Muse may never write into: the state dir (guard.json, pairings, tokens)
    and the program's own code. Writing there would let it rewrite its own rules."""
    roots = []
    try:
        from musegadget import config
        roots.append(str(config.state_dir()))
    except Exception:
        pass
    roots.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # program dir
    return [_fold(os.path.realpath(r)) for r in roots if r]


def _fold(path: str) -> str:
    """A path as the file system compares it. macOS (APFS/HFS+) is case-insensitive
    by default but normcase leaves case there, so fold it ourselves."""
    path = os.path.normcase(path)
    return path.casefold() if sys.platform == "darwin" else path


def require_writable(path: object) -> str:
    """An absolute path outside the protected folders (resolved through symlinks)."""
    path = _require_absolute(path)
    head, tail = os.path.split(os.path.abspath(path))
    real = _fold(os.path.join(os.path.realpath(head), tail))
    for root in _protected_roots():
        if real == root or real.startswith(root.rstrip(os.sep) + os.sep):
            raise FileOpError("refused: Muse may not write into the gadget's own folders "
                              "(its rules, pairings and code)")
    return path


def _publish_without_link(partial: str, path: str) -> None:
    """Rename partial to path, refusing an existing entry, without link().

    O_EXCL reserves the name atomically and never follows a symlink, so an
    existing entry still raises FileExistsError. Unlike link(), the rename()
    that fills the reservation would replace anything another process puts at
    that name between the two calls, by deleting the empty placeholder or
    renaming over it.
    """
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        reserved = os.fstat(fd)
    finally:
        os.close(fd)
    try:
        os.replace(partial, path)
    except OSError:
        # Remove the placeholder, unless something else has taken the name.
        with contextlib.suppress(OSError):
            current = os.lstat(path)
            if (current.st_dev, current.st_ino) == (reserved.st_dev, reserved.st_ino):
                os.unlink(path)
        raise


def _hard_link(src: str, dst: str) -> None:
    # Windows' link() never follows symlinks and rejects follow_symlinks=False
    # on some Pythons; elsewhere ask for it explicitly (3.14 follows by default).
    if os.name == "nt":
        os.link(src, dst)
    else:
        os.link(src, dst, follow_symlinks=False)


def _no_hard_links(exc: OSError) -> bool:
    return (exc.errno in _NO_HARD_LINKS
            or getattr(exc, "winerror", None) in _NO_HARD_LINKS_WINERROR)


def read_image(path: str, max_width=None) -> dict:
    """A picture file as one JPEG that fits a reply, like screen.capture: no
    64 KiB chunks to stitch back together."""
    from musegadget import screen
    try:
        from PIL import Image
    except ImportError as exc:
        raise FileOpError(f"image=true needs Pillow ({exc})") from None
    try:
        with Image.open(path) as picture:
            picture.load()
            width, height = picture.size
            max_w = max(64, min(int(max_width or screen.DEFAULT_MAX_WIDTH), screen.MAX_MAX_WIDTH))
            jpeg, w, h, scale, quality = screen.encode_jpeg_capped(
                picture, max_w, screen.DEFAULT_QUALITY, screen.DEFAULT_MAX_BYTES)
    except Image.DecompressionBombError as exc:
        raise FileOpError(f"picture too large to open ({exc})") from None
    except (OSError, ValueError) as exc:
        raise FileOpError(f"not a picture Pillow can open: {exc}") from None
    return {"path": path, "size": os.path.getsize(path), "format": "jpeg",
            "width": w, "height": h, "original": {"width": width, "height": height},
            "scale": round(scale, 4), "quality": quality,
            "data_b64": base64.b64encode(jpeg).decode("ascii")}


def read(request: dict) -> dict:
    path = _require_absolute(request.get("path"))
    if request.get("image"):
        return read_image(path, request.get("max_width"))
    offset = int(request.get("offset") or 0)
    limit = min(int(request.get("limit") or MAX_CHUNK_BYTES), MAX_CHUNK_BYTES)
    if offset < 0 or limit <= 0:
        raise FileOpError("offset must be >= 0 and limit > 0")
    with open(path, "rb") as f:
        size = os.fstat(f.fileno()).st_size
        f.seek(offset)
        # procfs reports zero and sysfs often reports a page, regardless of
        # the content length. Look ahead one byte to find the actual EOF.
        data = f.read(limit + 1)
    eof = len(data) <= limit
    data = data[:limit]
    next_offset = offset + len(data)
    return {
        "path": path,
        "size": size,
        "offset": offset,
        "next_offset": next_offset,
        "eof": eof,
        "data_b64": base64.b64encode(data).decode("ascii"),
    }


def local_time(timestamp: float) -> str:
    """ISO 8601 in the PC's local zone, e.g. 2026-12-13T21:20:05+08:00."""
    return datetime.fromtimestamp(timestamp).astimezone().isoformat(timespec="seconds")


def chunk_bytes(request: dict) -> bytes:
    """A write chunk from data_b64, or from text (UTF-8, as is)."""
    text, data_b64 = request.get("text"), request.get("data_b64")
    if text is not None and data_b64:
        raise FileOpError("give text or data_b64, not both")
    if text is not None:
        if not isinstance(text, str):
            raise FileOpError("text must be a string")
        return text.encode("utf-8")
    return base64.b64decode(data_b64 or "", validate=True)


def _open_partial(partial: str, flags: int) -> int:
    """Open the partial file, never through a symlink on POSIX: the daemon may run
    as root and write into a directory others can write to, where a symlink put
    at the partial's name would aim the write (and the chmod) at another file."""
    if os.name != "nt":
        flags |= getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_BINARY", 0)     # Windows: no CRLF / Ctrl-Z translation
    try:
        return os.open(partial, flags, 0o600)
    except OSError as exc:
        if os.name != "nt" and exc.errno == errno.ELOOP:
            raise FileOpError(f"{partial} is a symlink; refusing to write through it") from None
        raise


def write(request: dict) -> dict:
    path = require_writable(request.get("path"))
    offset = int(request.get("offset") or 0)
    data = chunk_bytes(request)
    if len(data) > MAX_CHUNK_BYTES:
        raise FileOpError(f"chunk larger than {MAX_CHUNK_BYTES} bytes")
    partial = _partial_path(path)
    if offset == 0:
        if request.get("create_parents"):
            os.makedirs(os.path.dirname(path), exist_ok=True)
        # Keep the content private while it arrives: the final mode, which
        # may be wider, is applied just before the rename.
        fd = _open_partial(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
        if hasattr(os, "fchmod"):  # not on Windows
            os.fchmod(fd, 0o600)  # a partial left by an earlier write keeps its mode
    else:
        try:
            fd = _open_partial(partial, os.O_WRONLY)
        except FileNotFoundError:
            raise FileOpError("no write in progress; start at offset 0") from None
    with os.fdopen(fd, "wb") as f:
        size = f.seek(0, os.SEEK_END)
        if offset != size:
            raise FileOpError(f"expected offset {size}, got {offset}")
        f.write(data)
        written = f.tell()
    if not request.get("final"):
        return {"path": path, "received": written, "complete": False}

    digest = hashlib.sha256()
    with os.fdopen(_open_partial(partial, os.O_RDONLY), "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    expected = request.get("sha256")
    if expected is not None and not isinstance(expected, str):
        os.unlink(partial)
        raise FileOpError("sha256 must be a hex string")
    if expected and expected.lower() != digest.hexdigest():
        os.unlink(partial)
        raise FileOpError("sha256 mismatch; write discarded")
    # Keep the permission bits of the file being replaced, such as 0600 or
    # 0755, but not its setuid, setgid or sticky bits. A new file gets 0644,
    # less the umask.
    if os.name != "nt":  # Windows has no POSIX mode bits to preserve
        try:
            mode = stat.S_IMODE(os.stat(path).st_mode) & 0o777
        except OSError:
            umask = os.umask(0)
            os.umask(umask)
            mode = 0o644 & ~umask
        # On the file itself, never through a symlink put in its place.
        fd = _open_partial(partial, os.O_RDONLY)
        try:
            os.fchmod(fd, mode)
        finally:
            os.close(fd)
    if request.get("overwrite", True):
        os.replace(partial, path)
    else:
        # Both names are in the same directory. link() atomically refuses an
        # existing entry (including a dangling symlink); an exists()/rename()
        # pair would let another writer's file be replaced between the calls.
        # Like rename(), publish the partial entry itself, never a symlink's
        # target (Python 3.14 changed link()'s default to follow it).
        try:
            try:
                _hard_link(partial, path)
            except OSError as exc:
                if not _no_hard_links(exc):
                    raise
                _publish_without_link(partial, path)
        except FileExistsError:
            raise FileOpError("file exists and overwrite is false") from None
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(partial)
    return {"path": path, "size": written, "sha256": digest.hexdigest(), "complete": True}


def list_dir(request: dict) -> dict:
    path = _require_absolute(request.get("path"))
    entries = []
    with os.scandir(path) as it:
        for entry in it:
            try:
                st = entry.stat(follow_symlinks=False)
                entries.append({
                    "name": entry.name,
                    "is_dir": entry.is_dir(follow_symlinks=False),
                    "size": st.st_size,
                    "modified": local_time(st.st_mtime),
                })
            except OSError:
                entries.append({"name": entry.name, "is_dir": False,
                                "size": None, "modified": None})
    entries.sort(key=lambda e: (not e["is_dir"], e["name"].lower()))
    kept, used = [], 0
    for entry in entries[:MAX_LIST_ENTRIES]:
        used += len(json.dumps(entry)) + 1
        if used > MAX_LIST_BYTES:
            break
        kept.append(entry)
    return {"path": path, "entries": kept, "total": len(entries),
            "truncated": len(kept) < len(entries)}


OPERATIONS = {"read": read, "write": write, "list": list_dir}


def main() -> int:
    try:
        request = json.load(sys.stdin)
        result = {"ok": True, "payload": OPERATIONS[request["op"]](request)}
    except (FileOpError, OSError, ValueError, KeyError) as exc:
        result = {"ok": False, "error": str(exc) or type(exc).__name__}
    json.dump(result, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
