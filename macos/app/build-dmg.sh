#!/usr/bin/env bash
# Build Muse Gadget.app and a .dmg on a Mac (GitHub Actions runs this: .github/workflows/macos.yml).
#   bash macos/app/build-dmg.sh            -> build/Muse-Gadget-<version>-macos-<arch>.dmg
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
PY="${PYTHON:-python3}"
"$PY" -m pip install -q --disable-pip-version-check -r requirements.txt -r macos/app/requirements-app.txt
"$PY" macos/app/make-icon.py
rm -rf build/dist build/work build/dmg
"$PY" -m PyInstaller --noconfirm --clean macos/app/MuseGadget.spec --distpath build/dist --workpath build/work
APP="build/dist/Muse Gadget.app"
# Ad-hoc signature: Gatekeeper asks once (right-click > Open); no Apple developer account needed.
codesign --force --deep --sign - "$APP"
codesign --verify --deep --strict "$APP"
# Smoke test: the frozen runtime imports the whole program.
"$APP/Contents/MacOS/Muse Gadget" -c "import musegadget.executor, musegadget.platforms.macos.mble, musegadget.platforms.macos.mpair, windaemon; print('import ok')"
VERSION="$("$PY" -c 'import re;print(re.search(r"__version__ = \"(.+?)\"", open("musegadget/__init__.py").read()).group(1))')"
ARCH="$(uname -m)"
mkdir -p build/dmg
cp -R "$APP" build/dmg/
ln -s /Applications build/dmg/Applications
DMG="build/Muse-Gadget-$VERSION-macos-$ARCH.dmg"
hdiutil create -volname "Muse Gadget" -srcfolder build/dmg -ov -format UDZO "$DMG"
echo "built $DMG"
