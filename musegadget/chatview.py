"""对话 in a terminal (menu item 13 on Linux and Windows): the AI 对话 log as a group chat.

Same look as the Android and Windows 对话 pages, in text: a conversation list
(全部 + one row per account pair, newest first, unread counts), then a thread
with each sender's avatar letter on its fixed colour, shown name, 主账号/辅助账号,
the text, and "→ 接收方 · time · ✓/✗". Read marks are the last ``seq`` seen per
thread, kept in ``chat-seen.json`` in the state dir.

    python -m musegadget.chatview          # interactive
    python -m musegadget.chatview --all    # print 全部 once and exit
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from musegadget import config, msglog

ALL = "*"
SEEN_FILE = "chat-seen.json"
# Same eight colours and rule as Android (Chat.kt), Windows and iOS.
COLORS = [0x6366F1, 0xEC4899, 0x22C55E, 0xF97316, 0x06B6D4, 0xA855F7, 0xEAB308, 0xEF4444]


def color_of(account: str) -> int:
    """Java's String.hashCode over UTF-16 code units, as Android, Windows and iOS do."""
    data = account.encode("utf-16-le")
    h = 0
    for i in range(0, len(data), 2):
        h = (h * 31 + int.from_bytes(data[i:i + 2], "little")) & 0xFFFFFFFF
    return COLORS[(h & 0x7FFFFFFF) % len(COLORS)]


_VT: list = []


def _windows_vt() -> bool:
    """Windows console: turn on ANSI colour handling once; False (plain text) if it will not."""
    if not _VT:
        ok = False
        try:
            import ctypes
            kernel = ctypes.windll.kernel32
            handle = kernel.GetStdHandle(-11)                   # STD_OUTPUT_HANDLE
            mode = ctypes.c_uint32()
            if kernel.GetConsoleMode(handle, ctypes.byref(mode)):
                ok = bool(mode.value & 0x0004) or bool(kernel.SetConsoleMode(handle, mode.value | 0x0004))
        except Exception:
            ok = False
        _VT.append(ok)
    return _VT[0]


def _tty() -> bool:
    if not sys.stdout.isatty() or os.environ.get("NO_COLOR") is not None:
        return False
    return _windows_vt() if os.name == "nt" else True


def paint(text: str, rgb: int, bold: bool = False, bg: bool = False) -> str:
    if not _tty():
        return text
    r, g, b = (rgb >> 16) & 0xFF, (rgb >> 8) & 0xFF, rgb & 0xFF
    code = f"{48 if bg else 38};2;{r};{g};{b}"
    if bg:
        code += ";38;2;255;255;255"
    return f"\033[{'1;' if bold else ''}{code}m{text}\033[0m"


def dim(text: str) -> str:
    return f"\033[2m{text}\033[0m" if _tty() else text


def people(root: Path) -> dict:
    """{account: {label, note, role}} for the accounts on this machine now."""
    names = [n for n, _ in config.accounts(root)]
    primary = config.effective_primary(names, root)
    return {a["name"]: {"label": a["label"], "note": a["note"],
                        "role": "主账号" if a["name"] == primary else "辅助账号"}
            for a in config.account_view(names, root)}


def named(entry: dict, now: dict) -> dict:
    """``entry`` with from_name/to_name, note and role as shown now (saved ones for gone accounts)."""
    out = dict(entry)
    for side in ("from", "to"):
        account = out.get(f"{side}_account") or ""
        p = now.get(account)
        if p:
            out[f"{side}_label"] = p["label"] or out.get(f"{side}_label") or account
            out[f"{side}_note"], out[f"{side}_role"] = p["note"], p["role"]
        out[f"{side}_name"] = out.get(f"{side}_label") or account or "?"
    return out


def pair_key(a: str, b: str) -> str:
    return f"{a}|{b}" if a <= b else f"{b}|{a}"


def short_time(t: str) -> str:
    return t[5:10] + " " + t[11:16] if len(t) >= 16 else t


def _seen_path(root: Path) -> Path:
    return root / SEEN_FILE


def load_seen(root: Path) -> dict:
    try:
        data = json.loads(_seen_path(root).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def mark_seen(root: Path, key: str, seq: int) -> None:
    seen = load_seen(root)
    if seq > int(seen.get(key, 0) or 0):
        seen[key] = seq
        try:
            _seen_path(root).write_text(json.dumps(seen), encoding="utf-8")
        except OSError:
            pass


def _seq(e: dict) -> int:
    return e["seq"] if isinstance(e.get("seq"), int) else 0


def unread(entries: list, seen: dict, key: str) -> int:
    floor = max(int(seen.get(ALL, 0) or 0), int(seen.get(key, 0) or 0)) if key != ALL else int(seen.get(ALL, 0) or 0)
    return sum(1 for e in entries if _seq(e) > floor)


def threads(entries: list, seen: dict) -> list:
    """[(key, title, newest entry, unread)] — 全部 first, then pairs newest first."""
    out = [(ALL, "全部", entries[0] if entries else None, unread(entries, seen, ALL))]
    by_pair: dict = {}
    for e in entries:      # newest first
        by_pair.setdefault(pair_key(e.get("from_account", ""), e.get("to_account", "")), []).append(e)
    for key, items in by_pair.items():
        a, b = key.split("|", 1)
        first = items[0]
        names = {first.get("from_account"): first["from_name"], first.get("to_account"): first["to_name"]}
        roles = {first.get("from_account"): first.get("from_role"), first.get("to_account"): first.get("to_role")}
        left, right = (a, b) if roles.get(a) == "主账号" or roles.get(b) != "主账号" else (b, a)
        title = f"{names.get(left, left)} ⇄ {names.get(right, right)}"
        out.append((key, title, first, unread(items, seen, key)))
    return out


def render_thread(items: list, only: str = "") -> str:
    """``items`` newest first -> text, oldest at the top, grouped by sender."""
    lines, last = [], None
    for e in reversed(items):
        if only and only not in (e.get("from_account"), e.get("to_account")):
            continue
        sender = e.get("from_account") or ""
        rgb = color_of(sender)
        if sender != last:
            lines.append("")
            tag = f" [{e.get('from_role')}]" if e.get("from_role") else ""
            note = f" · {e.get('from_note')}" if e.get("from_note") else ""
            lines.append(paint(f" {(e['from_name'] or '?')[0]} ", rgb, bold=True, bg=True) + " "
                         + paint(e["from_name"], rgb, bold=True) + dim(note + tag))
            last = sender
        for part in (e.get("text") or "").splitlines() or [""]:
            lines.append("    │ " + part)
        mark = "✓ 已送达" if e.get("ok") else "✗ 未送达"
        why = f"（{e.get('error')}）" if not e.get("ok") and e.get("error") else ""
        role = f"（{e.get('to_role')}）" if e.get("to_role") else ""
        lines.append("    " + dim(f"→ {e['to_name']}{role} · {short_time(e.get('time', ''))} · ") + (
            paint(mark, 0x22C55E) if e.get("ok") else paint(mark + why, 0xEF4444)))
    return "\n".join(lines).lstrip("\n") or "（还没有消息）"


def load(root: Path) -> list:
    msglog.use_dir(root)
    now = people(root)
    return [named(e, now) for e in msglog.recent()]


def interactive(root: Path) -> None:
    while True:
        entries = load(root)
        seen = load_seen(root)
        rows = threads(entries, seen)
        print("\n========== 对话 ==========")
        for i, (key, title, newest, n) in enumerate(rows, 1):
            preview = ""
            if newest:
                preview = f"{newest['from_name']}：{(newest.get('text') or '').splitlines()[0] if newest.get('text') else ''}"
                preview = preview[:30] + ("…" if len(preview) > 30 else "")
            badge = paint(f" {n} ", 0xEF4444, bg=True) if n else ""
            when = short_time(newest.get("time", "")) if newest else ""
            print(f" {i:>2}  {title}  {badge}\n      {dim(preview + ('  ' + when if when else ''))}")
        print("  c  清空全部对话    0  返回")
        pick = input("选会话编号后回车：").strip()
        if pick == "0" or pick == "":
            return
        if pick.lower() == "c":
            if input("确定清空本机全部对话？输入 y 确认：").strip().lower() == "y":
                print(f"已清空 {msglog.clear()['cleared']} 条。")
            continue
        if not pick.isdigit() or not 1 <= int(pick) <= len(rows):
            print("没有这个会话。")
            continue
        key, title, _, _ = rows[int(pick) - 1]
        items = entries if key == ALL else [
            e for e in entries if pair_key(e.get("from_account", ""), e.get("to_account", "")) == key]
        only = ""
        if key == ALL:
            accounts = sorted({e.get(s) for e in entries for s in ("from_account", "to_account") if e.get(s)})
            if accounts:
                names = {e.get(f"{s}_account"): e[f"{s}_name"] for e in entries for s in ("from", "to")}
                print("按账号筛选（直接回车 = 不筛选）：" + "  ".join(
                    f"{i}={names.get(a, a)}" for i, a in enumerate(accounts, 1)))
                f = input("> ").strip()
                if f.isdigit() and 1 <= int(f) <= len(accounts):
                    only = accounts[int(f) - 1]
        print(f"\n—— {title} ——")
        print(render_thread(items, only))
        if items:
            mark_seen(root, key, max(_seq(e) for e in items))
        input("\n按回车返回会话列表")


def main(argv: list | None = None) -> int:
    ap = argparse.ArgumentParser(prog="musegadget.chatview", description="对话 (AI 对话 log) in a terminal")
    ap.add_argument("--all", action="store_true", help="print 全部 once and exit")
    args = ap.parse_args(argv)
    root = config.state_dir()
    if args.all:
        print(render_thread(load(root)))
        return 0
    try:
        interactive(root)
    except (EOFError, KeyboardInterrupt):
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
