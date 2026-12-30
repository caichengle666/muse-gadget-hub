"""CI only: open the real control window on sample data and save each page as a PNG
(build/screens/*.png), so the macOS job checks the AppKit code for real and shows how
it looks.   python macos/app/render-dashboard.py
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def _write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False), encoding="utf-8")


def sample(base: Path) -> tuple[Path, Path]:
    now = time.time()
    state, program = base / "state", base / "program"
    _write(program / "musegadget" / "__init__.py", '__version__ = "0.2.19"\n')
    pairing = lambda node: {"node_id": node, "device_id": "dev", "access_token": "x", "refresh_token": "r",
                            "access_token_saved_at": 1}
    _write(state / "pairing.json", pairing("pc-abcdef"))
    _write(state / "accounts" / "work" / "pairing.json", pairing("pc-123456"))
    _write(state / "accounts" / "work" / "muse.json", {"muse_name": "小弟"})
    _write(state / "notes.json", {"main": "书房那台"})
    _write(state / "control-status.json", {
        "updated_at": now - 2, "control": {"holder": "work", "left_s": 12},
        "accounts": [
            {"name": "main", "muse_name": "大哥", "connected": True, "primary": True,
             "recent_commands": [{"command": "screen.capture", "ok": True, "duration_ms": 42}]},
            {"name": "work", "muse_name": "", "connected": False, "primary": False,
             "recent_commands": [{"command": "input.mouse", "ok": False, "duration_ms": 7,
                                  "error": "Accessibility denied"}]}]})
    _write(state / "daemon-status.json", {
        "updated_at": now - 1, "pid": 4242, "started_at": now - 3725, "version": "0.2.19",
        "hostname": "MacBook", "proxy": "socks5://127.0.0.1:7890", "relay": "relay.example.com",
        "proxies": [{"in_use": True, "latency_ms": 85}]})
    _write(state / "ai-chat.json", {"messages": [
        {"from_account": "work", "to_account": "main", "from_label": "work", "to_label": "main",
         "time": "Tue 2026-12-29 2:31 PM CST (UTC+08:00)", "ok": False, "error": "offline", "text": "第二条", "seq": 20},
        {"from_account": "main", "to_account": "work", "from_label": "main", "to_label": "work",
         "time": "Tue 2026-12-29 2:30 PM CST (UTC+08:00)", "ok": True, "text": "你好\n第二行", "seq": 10}]})
    return state, program


class Host:
    def __init__(self, program, state):
        self.program, self._state = program, state
        self.pairing, self.pair_ui, self.pair_result, self.pair_start_after = None, False, "", True

    def state_dir(self):
        return self._state

    def login_installed(self):
        return False

    def __getattr__(self, name):          # actions are never pressed here
        return lambda *a, **k: 0


def main() -> int:
    import AppKit
    from PyObjCTools import AppHelper  # noqa: F401
    from macos.app import dashboard, dashboard_state as ds
    out = ROOT / "build" / "screens"
    out.mkdir(parents=True, exist_ok=True)
    base = Path(tempfile.mkdtemp())
    state, program = sample(base)
    app = AppKit.NSApplication.sharedApplication()
    dashboard.Dashboard.refresh_now = lambda self: None
    board = dashboard.Dashboard(Host(program, state))
    board.show()
    board.window.setFrame_display_(((0, 0), (1080, 760)), True)
    snap = ds.read_snapshot(state, program, daemon_pids=[4242], alive=lambda pid: pid == 4242)
    facts = {"screen_recording": False, "accessibility": True, "process": "/Applications/Muse Gadget.app"}

    def pump(seconds=0.4):
        until = AppKit.NSDate.dateWithTimeIntervalSinceNow_(seconds)
        while True:
            event = app.nextEventMatchingMask_untilDate_inMode_dequeue_(
                AppKit.NSEventMaskAny, until, AppKit.NSDefaultRunLoopMode, True)
            if event is None:
                break
            app.sendEvent_(event)

    def shot(name):
        pump()
        view = board.window.contentView()
        rect = view.bounds()
        rep = view.bitmapImageRepForCachingDisplayInRect_(rect)
        view.cacheDisplayInRect_toBitmapImageRep_(rect, rep)
        data = rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {})
        data.writeToFile_atomically_(str(out / f"{name}.png"), True)
        print("saved", name)

    def pages(suffix=""):
        board._apply(snap, facts, 3)
        for page in ("home", "accounts", "chat", "settings"):
            board.nav(page)
            board._apply(snap, facts, 3)
            shot(page + suffix)
        keys = [t.key for t in ds.chat_threads(snap.chat, board.settings.seen)]
        if keys:
            board.nav("chat")
            board.open_thread(keys[0])
            shot("chat-thread" + suffix)

    for mode, suffix in ((ds.MODE_LIGHT, ""), (ds.MODE_DARK, "-dark")):    # <page>.png, <page>-dark.png
        board.settings.mode = mode
        board.apply_theme()
        board.last_digest = None
        pages(suffix)

    return 0


if __name__ == "__main__":
    sys.exit(main())
