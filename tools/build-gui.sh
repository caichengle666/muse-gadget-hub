#!/usr/bin/env bash
# Cross-compiles windows/Muse-Gadget-Gui.cpp to Muse-Gadget-Gui.exe on Linux x86_64
# with a pinned llvm-mingw (used by CI and release). Same flags as windows/build-gui.bat.
set -euo pipefail
cd "$(dirname "$0")/.."
VERSION=20261215
NAME="llvm-mingw-${VERSION}-ucrt-ubuntu-22.04-x86_64"
SHA256=7f4e94c4c3a22644d55d161c15c3c0cb4aae2373a83af87e460bb8c0af7058be
TOOLS="${LLVM_MINGW_DIR:-${RUNNER_TEMP:-/tmp}/${NAME}}"
if [ ! -x "${TOOLS}/bin/x86_64-w64-mingw32-g++" ]; then
  archive="${RUNNER_TEMP:-/tmp}/${NAME}.tar.xz"
  curl -fsSL -o "$archive" "https://github.com/mstorsjo/llvm-mingw/releases/download/${VERSION}/${NAME}.tar.xz"
  echo "${SHA256}  ${archive}" | sha256sum -c -
  tar -xJf "$archive" -C "$(dirname "$TOOLS")"
fi
BIN="${TOOLS}/bin"
"${BIN}/x86_64-w64-mingw32-windres" --target=pe-x86-64 -I windows -i windows/Muse-Gadget-Gui.rc -O coff -o windows/Muse-Gadget-Gui.res
"${BIN}/x86_64-w64-mingw32-g++" -std=c++17 -O2 -Wall -Wextra -Werror -Wshadow -municode -mwindows -static \
  windows/Muse-Gadget-Gui.cpp windows/Muse-Gadget-Gui.res -o Muse-Gadget-Gui.exe \
  -lgdiplus -lcomctl32 -lgdi32 -luser32 -lshell32 -lmsimg32 -ladvapi32 -lole32 -lsetupapi -lbcrypt -lurlmon -luuid
rm -f windows/Muse-Gadget-Gui.res
ls -l Muse-Gadget-Gui.exe
