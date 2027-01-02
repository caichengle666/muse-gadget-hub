#!/usr/bin/env bash
# Build Muse Gadget.app and a .dmg on a Mac (GitHub Actions runs this: .github/workflows/macos.yml).
#   bash macos/app/build-dmg.sh            -> build/Muse-Gadget-<version>-macos-<arch>.dmg
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
PY="${PYTHON:-python3}"
# MUSEGADGET_TARGET_ARCH=arm64 on an Intel Mac: cross build (macos.yml dmg-arm64-cross). The
# wheels were already fused to universal2 (tools/mac_fuse_arm64.py), so pip must not touch them,
# and the arm64 app cannot be started here (no Rosetta the other way round): no smoke test.
ARCH="${MUSEGADGET_TARGET_ARCH:-$(uname -m)}"
CROSS=0
[ "$ARCH" = "$(uname -m)" ] || CROSS=1
export MUSEGADGET_TARGET_ARCH="${MUSEGADGET_TARGET_ARCH:-}"
if [ "$CROSS" = 0 ]; then
  "$PY" -m pip install -q --disable-pip-version-check -r requirements.txt -r macos/app/requirements-app.txt
fi
"$PY" macos/app/make-icon.py
rm -rf build/dist build/work build/dmg
"$PY" -m PyInstaller --noconfirm --clean macos/app/MuseGadget.spec --distpath build/dist --workpath build/work
APP="build/dist/Muse Gadget.app"
# Signature. macOS remembers Screen Recording / Accessibility / Bluetooth for an app by its
# signature: an ad-hoc one ("-") changes with every build, so each update silently loses the
# permissions. With MAC_SIGN_P12 (base64 .p12) + MAC_SIGN_PASSWORD every build is signed by
# the same self-signed certificate and keeps them. Gatekeeper still asks once (not notarized).
IDENTITY="-"
# Every step may fail (a wrong password, an expired or misnamed certificate): set -e must not
# end the build there, so the steps run in a function whose failure falls back to ad-hoc.
sign_self_signed() {
  local kc kcpass hash
  kc="${RUNNER_TEMP:-$ROOT/build}/musegadget-sign.keychain-db"
  kcpass="$(openssl rand -hex 12)" || return 1
  printf '%s' "$MAC_SIGN_P12" | base64 --decode > build/sign.p12 || return 1
  security delete-keychain "$kc" >/dev/null 2>&1 || true
  security create-keychain -p "$kcpass" "$kc" || return 1
  security set-keychain-settings -lut 3600 "$kc" || return 1
  security unlock-keychain -p "$kcpass" "$kc" || return 1
  security import build/sign.p12 -k "$kc" -P "${MAC_SIGN_PASSWORD:-}" -T /usr/bin/codesign || return 1
  security set-key-partition-list -S apple-tool:,apple:,codesign: -s -k "$kcpass" "$kc" >/dev/null || return 1
  security list-keychains -d user -s "$kc" $(security list-keychains -d user | tr -d '"') || return 1
  # no pipe into awk here: with pipefail, awk exiting early would fail the pipeline
  security find-certificate -c "Muse Gadget Self-Signed" -Z "$kc" > build/cert.txt 2>/dev/null || return 1
  hash="$(awk '/SHA-1 hash/ {print $3; exit}' build/cert.txt)"
  [ -n "$hash" ] || { echo "no \"Muse Gadget Self-Signed\" certificate in MAC_SIGN_P12" >&2; return 1; }
  codesign --force --deep --timestamp=none --keychain "$kc" --sign "$hash" "$APP" 2>build/codesign.log || {
    cat build/codesign.log >&2 || true
    return 1
  }
  IDENTITY="$hash"
  echo "signed with Muse Gadget Self-Signed ($hash)"
}
if [ -n "${MAC_SIGN_P12:-}" ]; then
  if ! sign_self_signed; then
    IDENTITY="-"
    echo "::warning::self-signed signing failed; falling back to ad-hoc (permissions will not survive updates)" >&2
  fi
  rm -f build/sign.p12 build/cert.txt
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
# Smoke test: the frozen runtime imports the whole program (native builds only).
if [ "$CROSS" = 1 ]; then
  echo "cross build for $ARCH: the app is not started on this $(uname -m) runner"
else
"$APP/Contents/MacOS/Muse Gadget" -c "import musegadget.executor, musegadget.platforms.macos.mble, musegadget.platforms.macos.mpair, windaemon; import macos.app.menubar, macos.app.dashboard_state, macos.app.dashboard, rumps; import musegadget; assert 'MuseGadget Program' in musegadget.__file__, musegadget.__file__; print('import ok')"
fi
VERSION="$("$PY" -c 'import re;print(re.search(r"__version__ = \"(.+?)\"", open("musegadget/__init__.py").read()).group(1))')"
mkdir -p build/dmg
cp -R "$APP" build/dmg/
ln -s /Applications build/dmg/Applications
DMG="build/Muse-Gadget-$VERSION-macos-$ARCH.dmg"
# hdiutil now and then answers "Resource busy" on CI runners: try again.
for attempt in 1 2 3 4; do
  if hdiutil create -volname "Muse Gadget" -srcfolder build/dmg -ov -format UDZO "$DMG"; then
    break
  fi
  [ "$attempt" -lt 4 ] || exit 1
  echo "hdiutil failed (attempt $attempt); retrying" >&2
  sleep $((attempt * 5))
done
echo "built $DMG"
