"""Make the installed wheels carry an arm64 slice, for the Apple silicon app built on an
Intel Mac (macos.yml dmg-arm64-cross; run with the universal2 python.org Python).

Every installed distribution with a Mach-O file that has no arm64 slice gets its x86_64 and
arm64 wheels of the same version (both for macOS 13 at most, like the native builds) fused
into one universal2 wheel with delocate-merge, installed over it. PyInstaller then thins the
app to arm64 (MUSEGADGET_TARGET_ARCH=arm64). Exits 1 when something still lacks arm64.
"""
import glob
import importlib.metadata as md
import os
import subprocess
import sys
import tempfile

PY = f"{sys.version_info.major}.{sys.version_info.minor}"
# Build tools that never go into the app (delocate ships x86_64 test objects).
SKIP = {"delocate", "pip", "setuptools", "wheel"}
MACHO = (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xce\xfa\xed\xfe")


def archs(path):
    out = subprocess.run(["lipo", "-archs", path], capture_output=True, text=True)
    return set(out.stdout.split()) if out.returncode == 0 else set()


def thin_files(dist):
    bad = []
    for f in dist.files or ():
        path = str(f.locate())
        if not os.path.isfile(path) or os.path.islink(path) or os.path.getsize(path) < 4096:
            continue
        with open(path, "rb") as h:
            if h.read(4) not in MACHO:
                continue
        if "arm64" not in archs(path):
            bad.append(path)
    return bad


def lacking():
    found = {}
    for dist in md.distributions():
        if (dist.metadata["Name"] or "").lower() in SKIP:
            continue
        bad = thin_files(dist)
        if bad:
            found[dist.metadata["Name"]] = (dist.version, bad)
    return found


def download(name, version, arch, dest):
    subprocess.run([sys.executable, "-m", "pip", "download", "-q", "--no-deps", "--only-binary=:all:",
                    "--platform", f"macosx_13_0_{arch}", "--python-version", PY, "-d", dest,
                    f"{name}=={version}"], check=True)
    wheels = glob.glob(os.path.join(dest, "*.whl"))
    assert len(wheels) == 1, wheels
    return wheels[0]


def main():
    todo = lacking()
    print("without arm64:", {k: v[0] for k, v in todo.items()})
    for name, (version, files) in todo.items():
        with tempfile.TemporaryDirectory() as tmp:
            x86 = download(name, version, "x86_64", os.path.join(tmp, "x86"))
            arm = download(name, version, "arm64", os.path.join(tmp, "arm"))
            out = os.path.join(tmp, "fused")
            subprocess.run(["delocate-merge", "-w", out, x86, arm], check=True)
            fused = glob.glob(os.path.join(out, "*.whl"))
            print(name, version, "->", [os.path.basename(w) for w in fused])
            subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--force-reinstall", "--no-deps",
                            *fused], check=True)
    left = lacking()
    if left:
        print("still without arm64:", left)
        sys.exit(1)
    print("every installed Mach-O file has an arm64 slice")


if __name__ == "__main__":
    main()
