# Copyright (c) muse-gadget-hub contributors
# Licensed under the Apache License, Version 2.0.
"""First-run SDK token wizard.

If no SDK token is configured (env MUSEGADGET_SDK_TOKEN or
<state>/sdk_token), prompt for it with masked input, validate the
48-character mgst_ format, and save it into the state dir with
restricted permissions. Never echoes or logs the token value.
"""
from __future__ import annotations

import getpass
import os
import re
import subprocess
import sys
from pathlib import Path

TOKEN_RE = re.compile(r"mgst_[A-Za-z0-9_-]{43}")


def valid_token(token: str) -> bool:
    return bool(TOKEN_RE.fullmatch(token.strip()))


def save_token(state: Path, token: str) -> Path:
    state.mkdir(parents=True, exist_ok=True)
    path = state / "sdk_token"
    path.write_text(token.strip() + "\n", encoding="utf-8")
    if os.name == "nt":
        user = os.environ.get("USERNAME", "")
        if user:
            try:        # best effort; no console window under pythonw
                subprocess.run(
                    ["icacls", str(path), "/inheritance:r",
                     "/grant:r", f"{user}:(R,W)"],
                    stdin=subprocess.DEVNULL, capture_output=True, check=False,
                    timeout=15, creationflags=0x08000000)    # CREATE_NO_WINDOW
            except (OSError, subprocess.SubprocessError):
                pass
    else:
        path.chmod(0o600)
    return path


def ensure_sdk_token(state: Path, token_file: str = "",
                     prompt: bool = True, use_env: bool = True) -> str | None:
    """Return the configured SDK token, prompting on first run.

    Order: --token-file, $MUSEGADGET_SDK_TOKEN (unless not ``use_env``),
    <state>/sdk_token, then an interactive masked prompt (only on a TTY).
    """
    from musegadget import config

    if token_file:
        token = Path(token_file).read_text(encoding="utf-8").strip()
        if not valid_token(token):
            raise ValueError(f"--token-file {token_file} does not contain "
                             "a valid 48-character mgst_ SDK token")
        save_token(state, token)
        return token
    token = config.sdk_token(state, use_env)
    if token:
        return token
    # pythonw (the autostart task) has no stdin at all.
    if not prompt or sys.stdin is None or not sys.stdin.isatty():
        return None
    print("No Muse SDK token configured yet.")
    print("Get one: Muse app > Settings > Devices > Developer mode,")
    print("or https://gadgets.muse.ai (SDK token). It is 48 chars,")
    print("starts with mgst_. Paste it below (input is hidden);")
    print("leave empty to continue without a token (pairing may be refused).")
    for _ in range(3):
        token = getpass.getpass("SDK token: ").strip()
        if not token:
            return None
        if valid_token(token):
            save_token(state, token)
            print(f"Saved to {state / 'sdk_token'} (restricted permissions).")
            return token
        print("That does not look like a 48-character mgst_ token; try again.")
    return None
