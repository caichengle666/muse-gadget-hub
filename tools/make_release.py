#!/usr/bin/env python3
"""Build the release zips from the tracked files (git ls-files).

    python tools/make_release.py --out dist [--gui Muse-Gadget-Gui.exe] [--zadig zadig.exe]

muse-gadget-windows.zip: the Python package, the PowerShell menu and scripts,
    the control center (Muse-Gadget-Gui.exe) and Zadig.
muse-gadget-linux.zip:   the same package without anything Windows-only
    (no .exe, .ps1, .bat; no Zadig: Linux pairs through the kernel's HCI socket).

Both unpack in place over an install (musegadget.updater): files at the zip
root, as before. Clients up to 0.2.3 only know muse-gadget-windows.zip (and
muse-gadget-hub.zip), so every release keeps uploading the Windows zip.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Never shipped: sources of other artifacts and repo tooling.
EXCLUDE_DIRS = ("android/", "windows/", ".github/", "tools/")
EXCLUDE_FILES = {".gitignore", "install.ps1", "install.sh"}   # one-line installers, fetched from main
WINDOWS_ONLY = re.compile(r"(\.ps1|\.bat|\.exe)$", re.I)
LINUX_ONLY = {"muse-gadget.sh"}
REQUIRED = ("windaemon.py", "musegadget/__init__.py", "musegadget/update_helper.py", "requirements.txt")
FONT_SHA256 = "c6cb5a93abaa9edc8ee7463b7ebb7f42d618d40e6ed2f7a5371c97b0b64767c0"   # NotoSansSC-Bold.otf, noto-cjk Sans2.004
FONT_NAME = "fonts/NotoSansSC-Bold.otf"
FONT_LICENSE = "fonts/OFL.txt"
ZADIG_SHA256 = "4ecaa95df3da3621486a043aef8b3050b8bafe7c901402871e816229ef82039b"   # zadig-2.9.exe


def build_time() -> tuple:
    """File time stamped on every zip entry: the release commit's time (UTC+8, the users'
    clock; zip times carry no zone), so a rebuild of the same commit gives the same zip."""
    import datetime
    try:
        out = subprocess.run(["git", "log", "-1", "--format=%ct"], cwd=ROOT, check=True,
                             capture_output=True).stdout.decode().strip()
        stamp = int(out)
    except (OSError, subprocess.CalledProcessError, ValueError):
        stamp = int(time.time())
    when = datetime.datetime.fromtimestamp(stamp, datetime.timezone(datetime.timedelta(hours=8)))
    return max(when.timetuple()[:6], (1980, 1, 1, 0, 0, 0))


def tracked() -> list[str]:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, check=True, capture_output=True).stdout
    names = [n for n in out.decode().split("\0") if n]
    return sorted(n for n in names
                  if not n.startswith(EXCLUDE_DIRS) and n not in EXCLUDE_FILES and (ROOT / n).is_file())


def version() -> str:
    text = (ROOT / "musegadget" / "__init__.py").read_text(encoding="utf-8")
    return re.search(r'__version__\s*=\s*"([^"]+)"', text).group(1)


# PEP 440 normalized form, lowercase: 0.2.9, 0.2.9rc1, 0.2.9a2, 0.2.9.post1, 0.2.9.dev3.
# 0.2.9RC1 or 0.2.9-rc1 would be read as pre-releases by the updater but missed by the
# release workflow's pre-release check, so they are refused here.
NORMALIZED_VERSION = re.compile(r"(0|[1-9]\d*)(\.(0|[1-9]\d*))*((a|b|rc)(0|[1-9]\d*))?"
                                r"(\.post(0|[1-9]\d*))?(\.dev(0|[1-9]\d*))?")


def check_version(text: str, tag: str | None = None) -> str:
    """The version as released: PEP 440 normalized and lowercase; with ``tag``, the tag
    must be exactly v<version>. Raises SystemExit with the reason."""
    if not NORMALIZED_VERSION.fullmatch(text):
        raise SystemExit(f"__version__ {text!r} is not a normalized lowercase PEP 440 version "
                         "(e.g. 0.2.9 or 0.2.9rc1)")
    if tag is not None and tag != f"v{text}":
        raise SystemExit(f"tag {tag} does not match __version__ {text} (expected v{text})")
    return text


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 16), b""):
            h.update(block)
    return h.hexdigest()


BUILD_FILE = "musegadget/build.json"


def build_info() -> bytes:
    """Which commit a package was built from, so the same version number rebuilt
    can be told apart (device.health "build"). The commit's own date keeps zips
    reproducible."""
    def git(*args):
        return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True,
                              text=True).stdout.strip()
    try:
        info = {"commit": git("rev-parse", "--short=12", "HEAD"),
                "date": git("show", "-s", "--format=%cI", "HEAD")}
    except (OSError, subprocess.CalledProcessError):
        info = {"commit": "unknown"}
    return (json.dumps(info, ensure_ascii=False) + "\n").encode("utf-8")


def write_zip(target: Path, files: list[tuple[str, "Path | bytes"]]) -> None:
    stamp = build_time()
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for name, path in sorted(files, key=lambda item: item[0]):
            info = zipfile.ZipInfo(name, stamp)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (0o755 if name.endswith((".sh", ".exe")) else 0o644) << 16
            z.writestr(info, path if isinstance(path, bytes) else path.read_bytes())


def build(out: Path, gui: Path | None, zadig: Path | None, require_extras: bool,
          font: Path | None = None, font_license: Path | None = None) -> dict:
    names = tracked()
    for needed in REQUIRED:
        if needed not in names:
            raise SystemExit(f"missing {needed}")
    if require_extras and (gui is None or zadig is None):
        raise SystemExit("--gui and --zadig are required for a release")
    if zadig is not None and sha256(zadig) != ZADIG_SHA256:
        raise SystemExit("zadig.exe does not match the pinned sha256")
    if require_extras and (font is None or font_license is None):
        raise SystemExit("--font and --font-license are required for a release")
    if font is not None and sha256(font) != FONT_SHA256:
        raise SystemExit("the font does not match the pinned sha256")
    out.mkdir(parents=True, exist_ok=True)
    windows = [(n, ROOT / n) for n in names if n not in LINUX_ONLY]
    if gui is not None:
        windows.append(("Muse-Gadget-Gui.exe", gui))
    if zadig is not None:
        windows.append(("zadig.exe", zadig))
    linux = [(n, ROOT / n) for n in names if not WINDOWS_ONLY.search(n) and not n.startswith("examples/guard.ps1")]
    if font is not None:
        extra = [(FONT_NAME, font)] + ([(FONT_LICENSE, font_license)] if font_license else [])
        windows += extra
        linux += extra
    stamp = build_info()
    windows.append((BUILD_FILE, stamp))
    linux.append((BUILD_FILE, stamp))
    result = {}
    for asset, files in (("muse-gadget-windows.zip", windows), ("muse-gadget-linux.zip", linux)):
        target = out / asset
        write_zip(target, files)
        result[asset] = (len(files), target.stat().st_size, sha256(target))
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default="dist")
    ap.add_argument("--gui", type=Path)
    ap.add_argument("--zadig", type=Path)
    ap.add_argument("--font", type=Path, help="NotoSansSC-Bold.otf (the indicator's font)")
    ap.add_argument("--font-license", type=Path, help="its OFL text")
    ap.add_argument("--release", action="store_true", help="require the GUI, Zadig and the font")
    ap.add_argument("--print-version", action="store_true",
                    help="print __version__ after checking it is normalized (and matches --tag)")
    ap.add_argument("--tag", help="the release tag; must be v<__version__>")
    args = ap.parse_args(argv)
    if args.print_version:
        print(check_version(version(), args.tag))
        return 0
    if args.release or args.tag:
        check_version(version(), args.tag)
    for asset, (count, size, digest) in build(Path(args.out), args.gui, args.zadig, args.release,
                                                 args.font, args.font_license).items():
        print(f"{asset}: {count} files, {size} bytes, sha256 {digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
