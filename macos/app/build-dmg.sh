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
# Signature. macOS remembers Screen Recording / Accessibility / Bluetooth for an app by its
# signature: an ad-hoc one ("-") changes with every build, so each update silently loses the
# permissions. With MAC_SIGN_P12 (base64 .p12) + MAC_SIGN_PASSWORD every build is signed by
# the same self-signed certificate and keeps them. Gatekeeper still asks once (not notarized).
IDENTITY="-"
if [ -n "${MAC_SIGN_P12:-}" ]; then
  KC="${RUNNER_TEMP:-$ROOT/build}/musegadget-sign.keychain-db"
  KCPASS="$(openssl rand -hex 12)"
  echo "$MAC_SIGN_P12" | base64 --decode > build/sign.p12
  security create-keychain -p "$KCPASS" "$KC"
  security set-keychain-settings -lut 3600 "$KC"
  security unlock-keychain -p "$KCPASS" "$KC"
  security import build/sign.p12 -k "$KC" -P "$MAC_SIGN_PASSWORD" -T /usr/bin/codesign
  security set-key-partition-list -S apple-tool:,apple:,codesign: -s -k "$KCPASS" "$KC" >/dev/null
  security list-keychains -d user -s "$KC" $(security list-keychains -d user | tr -d '"')
  rm -f build/sign.p12
  HASH="$(security find-certificate -c "Muse Gadget Self-Signed" -Z "$KC" | awk '/SHA-1 hash/ {print $3; exit}')"
  if [ -n "$HASH" ] && codesign --force --deep --timestamp=none --keychain "$KC" --sign "$HASH" "$APP" 2>build/codesign.log; then
    IDENTITY="$HASH"
    echo "signed with Muse Gadget Self-Signed ($HASH)"
  else
    cat build/codesign.log || true
    echo "self-signed signing failed; falling back to ad-hoc" >&2
  fi
fi
if [ "$IDENTITY" = "-" ]; then
  codesign --force --deep --sign - "$APP"
fi
if ! codesign --verify --deep --strict "$APP"; then
  echo "signature did not verify; ad-hoc instead" >&2
  codesign --force --deep --sign - "$APP"
  codesign --verify --deep --strict "$APP"
fi
codesign -d -r- "$APP" 2>&1 | tail -1     # the designated requirement macOS keeps permissions under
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
