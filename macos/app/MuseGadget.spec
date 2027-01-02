# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for Muse Gadget.app (macos/app/build-dmg.sh runs it).
import os

from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = os.path.abspath(os.path.join(SPECPATH, "..", ".."))
VERSION = "0.0.0"
with open(os.path.join(ROOT, "musegadget", "__init__.py"), encoding="utf-8") as f:
    for line in f:
        if line.startswith("__version__"):
            VERSION = line.split("=", 1)[1].strip().strip("\"'")

datas, binaries, hidden = [], [], []
for package in ("cryptography", "websockets", "mss", "PIL", "numpy", "psutil", "python_socks", "rumps",
                "objc", "PyObjCTools", "Foundation", "AppKit", "Quartz", "CoreBluetooth", "ApplicationServices", "Vision",
                "HIServices", "usb", "libusb_package", "imageio_ffmpeg"):
    try:
        d, b, h = collect_all(package)
    except Exception as exc:            # optional on this machine
        print(f"spec: {package} not collected ({exc})")
        continue
    datas += d
    binaries += b
    hidden += h
# 给 iPad/iPhone 配对: the mg-ipair helper (tools/ipair, built by macos.yml into build/helpers).
# A binary: it lands next to the frozen runtime (Contents/Frameworks, sys._MEIPASS), where
# musegadget.ipair.find_helper looks, and is signed with the app.
_IPAIR = os.path.join(ROOT, "build", "helpers", "mg-ipair")
if os.path.exists(_IPAIR):
    binaries.append((_IPAIR, "."))
else:
    print("spec: build/helpers/mg-ipair not built: the app will have no iPad/iPhone pairing helper")
hidden += collect_submodules("musegadget") + collect_submodules("macos")
hidden += collect_submodules("encodings")       # every codec (diagnose's LookupError: one was missing)
hidden += ["windaemon", "winpair", "token_wizard", "gatt", "hci_transport", "hci_linux", "hcibridge"]

# The program itself, copied out of the app on first start (launcher.ensure_program).
for item in ("windaemon.py", "winpair.py", "token_wizard.py", "gatt.py", "hci_transport.py", "hci_linux.py",
             "hcibridge.py", "requirements.txt", "musegadget", "macos", "fonts", "relay-worker", "examples",
             "README.md", "LICENSE", "NOTICE"):
    path = os.path.join(ROOT, item)
    if os.path.exists(path):
        datas.append((path, os.path.join("program", item) if os.path.isdir(path) else "program"))

a = Analysis(
    [os.path.join(SPECPATH, "launcher.py")],
    pathex=[ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hidden,
    excludes=["tkinter", "pytest", "comtypes", "Xlib"],
    noarchive=False,
)
# Homebrew's X11/xcb libraries are found through ctypes lookups in Linux-only code (mss's and our
# X11 backends) on runners with Homebrew in /usr/local; a Mac never loads them, and Homebrew's
# builds need a newer macOS than the app's minimum, so leave them out. Only Homebrew's copies:
# Pillow ships its own libxcb in PIL/.dylibs, which its _imaging links and must keep.
_X11_LIBS = ("libX11", "libxcb", "libXau", "libXdmcp", "libXext", "libXfixes", "libXrandr", "libXtst")
_BREW = ("/usr/local/", "/opt/homebrew/")
_dropped = {os.path.basename(e[0]) for e in a.binaries
            if len(e) > 2 and e[2] != "SYMLINK" and str(e[1]).startswith(_BREW)
            and os.path.basename(e[0]).startswith(_X11_LIBS)}
def _gone(entry):    # a dropped Homebrew library, or a link that points at one
    if os.path.basename(entry[0]) in _dropped and str(entry[1]).startswith(_BREW):
        return True
    return len(entry) > 2 and entry[2] == "SYMLINK" and os.path.basename(str(entry[1])) in _dropped
print("spec: leaving out Homebrew X11 libraries:", sorted(_dropped))
a.binaries = [e for e in a.binaries if not _gone(e)]
a.datas = [e for e in a.datas if not _gone(e)]

pyz = PYZ(a.pure)
# MUSEGADGET_TARGET_ARCH=arm64: the Apple silicon app built on an Intel runner (macos.yml
# dmg-arm64-cross; a universal2 Python with fused wheels, PyInstaller thins everything to arm64).
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Muse Gadget", console=False,
          argv_emulation=False, codesign_identity=None, entitlements_file=None,
          target_arch=os.environ.get("MUSEGADGET_TARGET_ARCH") or None)
coll = COLLECT(exe, a.binaries, a.datas, name="Muse Gadget")
app = BUNDLE(
    coll,
    name="Muse Gadget.app",
    icon=os.path.join(SPECPATH, "MuseGadget.icns") if os.path.exists(os.path.join(SPECPATH, "MuseGadget.icns")) else None,
    bundle_identifier="com.musegadget.hub",
    version=VERSION,
    info_plist={
        "CFBundleName": "Muse Gadget",
        "CFBundleDisplayName": "Muse Gadget",
        "CFBundleShortVersionString": VERSION,
        "CFBundleVersion": VERSION,
        "LSUIElement": True,                      # menu bar only, no Dock icon
        "LSMinimumSystemVersion": "13.0",     # every bundled binary is checked <= 13.0 in macos.yml
        "NSHighResolutionCapable": True,
        "NSBluetoothAlwaysUsageDescription": "Muse Gadget pairs this Mac with the Muse app over Bluetooth.",
        "NSBluetoothPeripheralUsageDescription": "Muse Gadget pairs this Mac with the Muse app over Bluetooth.",
        "NSAppleEventsUsageDescription": "Muse Gadget arranges windows (System Events) when Muse asks.",
        # camera.capture / camera.record / audio.record (off until turned on in the dashboard).
        "NSCameraUsageDescription": "Muse Gadget takes photos and videos when Muse asks and you have turned the camera on.",
        "NSMicrophoneUsageDescription": "Muse Gadget records sound when Muse asks and you have turned the microphone on.",
        # macOS 15 silently blocks connections to the local network (a proxy or relay at
        # 192.168.x.x) for an app that does not say why it needs them.
        "NSLocalNetworkUsageDescription": "Muse Gadget connects through the proxy or relay you set, which may be on your local network.",
    },
)
