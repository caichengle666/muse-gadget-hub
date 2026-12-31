"""The window's side of helper.py: one helper process per window, JSON lines both ways.

No GTK here: ``dispatch`` hands every callback to the GUI thread (GLib.idle_add in
main.py; a direct call in tests), so nothing here ever blocks the GTK main loop.
"""

from __future__ import annotations

import itertools
import json
import subprocess
import threading


class HelperClient:
    def __init__(self, command: list, dispatch, on_event=None, on_exit=None) -> None:
        self.command = list(command)
        self.dispatch = dispatch               # dispatch(fn, *args): run fn on the GUI thread
        self.on_event = on_event or (lambda event: None)
        self.on_exit = on_exit or (lambda code: None)
        self.proc: subprocess.Popen | None = None
        self.pending: dict = {}
        self.ids = itertools.count(1)
        self.lock = threading.Lock()
        self.ready = threading.Event()

    def start(self) -> None:
        self.proc = subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, text=True, bufsize=1,
                                     encoding="utf-8", errors="replace")
        threading.Thread(target=self._read, name="helper-client", daemon=True).start()

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def call(self, action: str, args: dict | None = None, callback=None) -> bool:
        """Send one request; ``callback(result)`` runs on the GUI thread. False when the
        helper is not running (the callback then gets an error at once)."""
        if not self.alive():
            if callback:
                self.dispatch(callback, {"error": "后台助手没有运行。"})
            return False
        with self.lock:
            rid = next(self.ids)
            self.pending[rid] = callback
            try:
                self.proc.stdin.write(json.dumps({"id": rid, "action": action, "args": args or {}},
                                                 ensure_ascii=False) + "\n")
                self.proc.stdin.flush()
            except (OSError, ValueError):
                self.pending.pop(rid, None)
                if callback:
                    self.dispatch(callback, {"error": "后台助手已断开。"})
                return False
        return True

    def close(self) -> None:
        proc = self.proc
        if proc is None:
            return
        try:
            proc.stdin.close()          # the helper cancels a pairing and exits
        except (OSError, ValueError):
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass

    def _read(self) -> None:
        proc = self.proc
        for line in proc.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            if "id" in msg and "result" in msg:
                with self.lock:
                    callback = self.pending.pop(msg["id"], None)
                if callback:
                    self.dispatch(callback, msg["result"] if isinstance(msg["result"], dict) else {})
            elif "event" in msg:
                if msg["event"] == "ready":
                    self.ready.set()
                self.dispatch(self.on_event, msg)
        code = proc.wait()
        with self.lock:
            left, self.pending = self.pending, {}
        for callback in left.values():
            if callback:
                self.dispatch(callback, {"error": "后台助手已断开。"})
        self.dispatch(self.on_exit, code)
