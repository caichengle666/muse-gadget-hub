#!/usr/bin/env python3
"""Muse Gadget Linux control window (GTK 3, PyGObject).

Runs as the desktop user. Everything that reads or changes the state dir goes through
helper.py, started once per window (pkexec when the state dir belongs to root, which is
the normal Linux install: one password prompt per window). The window never blocks the
GTK main loop: helper replies and pairing output arrive on a reader thread and are
handed over with GLib.idle_add.

Sections follow the Mac control window and the numbered menu (muse-gadget.sh):
状态, 账号, 运行, 权限, 设置, 日志与文件.

Launch: linux/muse-gadget-gui.sh (sets up .venv like the menu), or
``python3 linux/app/main.py``.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

APP = Path(__file__).resolve().parent
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

import gui_state as gs  # noqa: E402
from gui_client import HelperClient  # noqa: E402

try:
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import GLib, Gtk, Pango  # noqa: E402
except (ImportError, ValueError) as _exc:          # pragma: no cover - checked by the launcher
    sys.stderr.write("需要 PyGObject 和 GTK 3：\n"
                     "  Ubuntu/Debian：sudo apt install python3-gi gir1.2-gtk-3.0\n"
                     "  Fedora：sudo dnf install python3-gobject gtk3\n"
                     f"({_exc})\n")
    raise SystemExit(2)

REFRESH_S = 3
COLOURS = {"success": "#2e7d32", "warning": "#b26a00", "red": "#c62828", "green": "#2e7d32",
           "hint": "#757575", "info": "#1565c0"}


def dispatch(fn, *args) -> None:
    """Run fn(*args) on the GTK thread (from any thread)."""
    def once():
        fn(*args)
        return False
    GLib.idle_add(once)


def esc(text) -> str:
    return GLib.markup_escape_text(str(text))


def coloured(text: str, colour: str, bold: bool = False) -> str:
    body = f'<span foreground="{COLOURS.get(colour, colour)}">{esc(text)}</span>'
    return f"<b>{body}</b>" if bold else body


def label(text: str = "", markup: bool = False, wrap: bool = True, xalign: float = 0.0,
          selectable: bool = False, dim: bool = False) -> Gtk.Label:
    lab = Gtk.Label()
    if markup:
        lab.set_markup(text)
    else:
        lab.set_text(text)
    lab.set_xalign(xalign)
    lab.set_line_wrap(wrap)
    if wrap:
        lab.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
    lab.set_selectable(selectable)
    if dim:
        lab.get_style_context().add_class("dim-label")
    return lab


def card(title: str) -> tuple:
    """(frame, inner vbox)."""
    frame = Gtk.Frame()
    frame.set_label_widget(label(f"<b>{esc(title)}</b>", markup=True, wrap=False))
    frame.set_label_align(0.02, 0.5)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    box.set_border_width(12)
    frame.add(box)
    return frame, box


def button(text: str, handler, *args) -> Gtk.Button:
    b = Gtk.Button(label=text)
    b.connect("clicked", lambda _b: handler(*args))
    return b


def page() -> tuple:
    scroll = Gtk.ScrolledWindow()
    scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
    box.set_border_width(16)
    scroll.add(box)
    return scroll, box


def text_of(view: Gtk.TextView) -> str:
    buf = view.get_buffer()
    return buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)


class Dashboard:
    def __init__(self, program: Path, state: Path, fake_status: dict | None = None) -> None:
        self.program, self.state = program, state
        self.st: dict | None = None
        self.client: HelperClient | None = None
        self.status_busy = False
        self.updating = False
        self.accounts_digest = None
        self.pair_win = None
        self.log_win = None
        self.fake = fake_status
        self._build()

    # -- window ------------------------------------------------------------------------------------

    def _build(self) -> None:
        win = self.window = Gtk.Window(title="Muse Gadget")
        win.set_default_size(920, 660)
        win.set_icon_name("bluetooth")
        win.connect("delete-event", self.on_close)
        header = Gtk.HeaderBar(title="Muse Gadget", subtitle="Linux 控制窗口")
        header.set_show_close_button(True)
        refresh = Gtk.Button.new_from_icon_name("view-refresh-symbolic", Gtk.IconSize.BUTTON)
        refresh.set_tooltip_text("刷新")
        refresh.connect("clicked", lambda _b: self.refresh())
        header.pack_end(refresh)
        win.set_titlebar(header)
        self.header = header

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        win.add(outer)
        self.notice = Gtk.InfoBar()
        self.notice.set_show_close_button(True)
        self.notice.connect("response", lambda bar, _r: bar.hide())
        self.notice_label = label()
        self.notice.get_content_area().add(self.notice_label)
        self.notice.set_no_show_all(True)
        outer.pack_start(self.notice, False, False, 0)

        self.authbar = Gtk.InfoBar(message_type=Gtk.MessageType.WARNING)
        self.auth_label = label()
        self.authbar.get_content_area().add(self.auth_label)
        self.authbar.add_button("授权", 1)
        self.authbar.connect("response", lambda _b, _r: self.start_helper())
        self.authbar.set_no_show_all(True)
        outer.pack_start(self.authbar, False, False, 0)

        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        outer.pack_start(body, True, True, 0)
        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        side = Gtk.StackSidebar()
        side.set_stack(self.stack)
        side.set_size_request(150, -1)
        body.pack_start(side, False, False, 0)
        body.pack_start(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL), False, False, 0)
        body.pack_start(self.stack, True, True, 0)
        for name, title, build in (("status", "状态", self._page_status), ("accounts", "账号", self._page_accounts),
                                   ("run", "运行", self._page_run), ("perm", "权限", self._page_permissions),
                                   ("settings", "设置", self._page_settings), ("files", "日志与文件", self._page_files)):
            self.stack.add_titled(build(), name, title)

    def set_notice(self, text: str, kind: str = "info", seconds: int = 10) -> None:
        types = {"success": Gtk.MessageType.INFO, "info": Gtk.MessageType.INFO,
                 "warning": Gtk.MessageType.WARNING, "error": Gtk.MessageType.ERROR}
        self.notice.set_message_type(types.get(kind, Gtk.MessageType.INFO))
        self.notice_label.set_text(text)
        self.notice.show()
        self.notice_label.show()
        stamp = self._notice_stamp = time.monotonic()
        if seconds:
            GLib.timeout_add_seconds(seconds, lambda: (stamp == self._notice_stamp and self.notice.hide()) and False)

    # -- 状态 -----------------------------------------------------------------------------------------

    def _page_status(self):
        scroll, box = page()
        self.headline = label(markup=True)
        self.headline.get_style_context().add_class("title-2")
        box.pack_start(self.headline, False, False, 0)
        frame, inner = card("设备总览")
        grid = Gtk.Grid(column_spacing=18, row_spacing=8)
        inner.pack_start(grid, False, False, 0)
        self.status_cells = {}
        for row, (key, title) in enumerate((("primary", "当前账号（主账号）"), ("accounts", "账号"),
                                            ("daemon", "守护进程"), ("autostart", "开机自启"),
                                            ("version", "版本"), ("host", "电脑名"),
                                            ("network", "网络"), ("state", "状态目录"))):
            grid.attach(label(title, dim=True, wrap=False), 0, row, 1, 1)
            cell = label(selectable=True)
            cell.set_hexpand(True)
            grid.attach(cell, 1, row, 1, 1)
            self.status_cells[key] = cell
        buttons = Gtk.Box(spacing=8)
        self.status_toggle = button("启动守护进程", self.toggle_daemon)
        buttons.pack_start(self.status_toggle, False, False, 0)
        buttons.pack_start(button("添加账号", self.add_account), False, False, 0)
        inner.pack_start(buttons, False, False, 4)
        box.pack_start(frame, False, False, 0)
        box.pack_start(label("第一次使用：在「账号」里添加账号（蓝牙配对），再到「运行」里打开开机自启。"
                             "国内直连不通时，先在「设置 › 网络」填中转域名或代理，再配对。", dim=True), False, False, 0)
        return scroll

    # -- 账号 -----------------------------------------------------------------------------------------

    def _page_accounts(self):
        scroll, box = page()
        top = Gtk.Box(spacing=8)
        top.pack_start(button("添加账号", self.add_account), False, False, 0)
        top.pack_start(button("设备名称", self.edit_device), False, False, 0)
        box.pack_start(top, False, False, 0)
        frame, inner = card("这台电脑上的账号")
        self.account_list = Gtk.ListBox()
        self.account_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.account_list.connect("row-selected", lambda *_: self._account_buttons())
        inner.pack_start(self.account_list, False, False, 0)
        self.account_empty = label("还没有账号。点「添加账号」：粘贴另一台设备导出的 pairing.json，或用 SDK token 蓝牙配对。", dim=True)
        inner.pack_start(self.account_empty, False, False, 0)
        acts = Gtk.FlowBox()
        acts.set_selection_mode(Gtk.SelectionMode.NONE)
        acts.set_max_children_per_line(8)
        self.account_actions = {}
        for key, text, handler in (("pair", "蓝牙配对", self.pair_selected), ("primary", "设为主账号", self.set_primary),
                                   ("note", "备注", self.edit_note), ("token", "更换 SDK 令牌", self.change_token),
                                   ("replace", "替换配对", self.replace_pairing), ("export", "导出", self.export_account),
                                   ("forget", "忘记配对", self.forget_account), ("delete", "删除", self.delete_account)):
            b = button(text, handler)
            self.account_actions[key] = b
            acts.add(b)
        inner.pack_start(acts, False, False, 0)
        box.pack_start(frame, False, False, 0)
        box.pack_start(label("导入、替换或删除账号后，守护进程在运行的话会自动重启，所有账号一起上线。"
                             "同一份配对只能一台设备在线：导入到别的设备后，要在这台电脑忘记它。", dim=True), False, False, 0)
        return scroll

    def _selected(self) -> dict | None:
        row = self.account_list.get_selected_row()
        accounts = (self.st or {}).get("accounts", [])
        if row is None or row.get_index() >= len(accounts):
            return accounts[0] if len(accounts) == 1 else None
        return accounts[row.get_index()]

    def _account_buttons(self) -> None:
        acc = self._selected()
        paired = bool(acc) and acc.get("state") == "paired"
        for key, b in self.account_actions.items():
            if key == "pair":
                b.set_sensitive(bool(acc) and acc.get("state") != "paired")
            elif key in ("primary", "replace", "forget"):
                b.set_sensitive(paired)
            else:
                b.set_sensitive(bool(acc))

    def _fill_accounts(self) -> None:
        st = self.st or {}
        accounts = st.get("accounts", [])
        running = bool((st.get("daemon") or {}).get("running"))
        digest = json.dumps([accounts, running], sort_keys=True)
        if digest == self.accounts_digest:
            return
        self.accounts_digest = digest
        selected = self._selected()
        keep = selected.get("name") if selected else ""
        for child in self.account_list.get_children():
            self.account_list.remove(child)
        for acc in accounts:
            row = Gtk.ListBoxRow()
            line = Gtk.Box(spacing=10)
            line.set_border_width(6)
            line.pack_start(label(gs.account_line(acc), wrap=True), True, True, 0)
            for tag in gs.account_tags(acc, running):
                colour = {"主账号": "info", "在线": "success", "离线": "warning"}.get(tag, "hint")
                line.pack_start(label(coloured(tag, colour, bold=True), markup=True, wrap=False), False, False, 0)
            row.add(line)
            self.account_list.add(row)
            if acc.get("name") == keep:
                self.account_list.select_row(row)
        self.account_list.show_all()
        self.account_empty.set_visible(not accounts)
        self._account_buttons()

    # -- 运行 -----------------------------------------------------------------------------------------

    def _page_run(self):
        scroll, box = page()
        frame, inner = card("守护进程")
        self.run_state = label(markup=True)
        inner.pack_start(self.run_state, False, False, 0)
        row = Gtk.Box(spacing=8)
        self.run_toggle = button("启动守护进程", self.toggle_daemon)
        row.pack_start(self.run_toggle, False, False, 0)
        row.pack_start(button("重启", self.call_simple, "daemon_restart", {}, "正在重启守护进程…"), False, False, 0)
        inner.pack_start(row, False, False, 0)
        box.pack_start(frame, False, False, 0)

        frame, inner = card("开机自启")
        line = Gtk.Box(spacing=12)
        self.autostart_switch = Gtk.Switch()
        self.autostart_switch.connect("notify::active", self.on_autostart)
        line.pack_start(self.autostart_switch, False, False, 0)
        self.autostart_text = label()
        line.pack_start(self.autostart_text, True, True, 0)
        inner.pack_start(line, False, False, 0)
        inner.pack_start(label("打开 = 安装 systemd 服务 muse-gadget.service 并启动，开机不用登录就运行；"
                               "关闭 = 停用并删除这个服务（和菜单 10、11 一样）。", dim=True), False, False, 0)
        box.pack_start(frame, False, False, 0)

        frame, inner = card("运行日志")
        self.run_log_text = label(selectable=True)
        inner.pack_start(self.run_log_text, False, False, 0)
        row = Gtk.Box(spacing=8)
        row.pack_start(button("打开运行日志", self.open_log), False, False, 0)
        row.pack_start(button("清除", self.clear_log), False, False, 0)
        inner.pack_start(row, False, False, 0)
        box.pack_start(frame, False, False, 0)
        return scroll

    # -- 权限 -----------------------------------------------------------------------------------------

    def _page_permissions(self):
        scroll, box = page()
        frame, inner = card("权限")
        grid = Gtk.Grid(column_spacing=16, row_spacing=12)
        inner.pack_start(grid, False, False, 0)
        self.perm_cells, self.media_switches = {}, {}
        for i, (key, title, what) in enumerate((("camera", "摄像头", "拍照、录像"),
                                                ("microphone", "麦克风", "录音、录像的声音"),
                                                ("bluetooth", "蓝牙", "配对（只在配对时用，配完还给系统）"))):
            head = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            head.pack_start(label(f"<b>{esc(title)}</b>", markup=True, wrap=False), False, False, 0)
            head.pack_start(label(what, dim=True, wrap=False), False, False, 0)
            grid.attach(head, 0, i, 1, 1)
            cell = label(markup=True)
            cell.set_hexpand(True)
            grid.attach(cell, 1, i, 1, 1)
            self.perm_cells[key] = cell
            if key in ("camera", "microphone"):
                sw_box = Gtk.Box(spacing=8)
                sw_box.pack_start(label(gs.MEDIA_SWITCH_LABEL, wrap=False), False, False, 0)
                sw = Gtk.Switch()
                sw.set_valign(Gtk.Align.CENTER)
                option = f"{key}.enabled"
                sw.connect("notify::active", self.on_option, option, title)
                sw_box.pack_start(sw, False, False, 0)
                grid.attach(sw_box, 2, i, 1, 1)
                self.media_switches[option] = sw
        inner.pack_start(label(gs.MEDIA_NOTE, dim=True), False, False, 0)
        box.pack_start(frame, False, False, 0)
        return scroll

    def _fill_permissions(self) -> None:
        for key, _title, _what, text, colour in gs.permission_rows(gs.camera_devices(), gs.capture_devices(),
                                                                    gs.bluetooth_adapters()):
            self.perm_cells[key].set_markup(coloured(text, colour))

    # -- 设置 -----------------------------------------------------------------------------------------

    def _page_settings(self):
        scroll, box = page()
        frame, inner = card("操作提示")
        self.option_switches = {}
        for key, text in gs.OPTION_LABELS:
            line = Gtk.Box(spacing=12)
            sw = Gtk.Switch()
            sw.set_valign(Gtk.Align.CENTER)
            sw.connect("notify::active", self.on_option, key, text.split("（")[0])
            line.pack_start(sw, False, False, 0)
            line.pack_start(label(text), True, True, 0)
            inner.pack_start(line, False, False, 0)
            self.option_switches[key] = sw
        inner.pack_start(label("立即生效，不用重启守护进程。", dim=True), False, False, 0)
        box.pack_start(frame, False, False, 0)

        frame, inner = card("网络：代理 / 中转域名")
        self.network_text = label(selectable=True)
        inner.pack_start(self.network_text, False, False, 0)
        inner.pack_start(label("中转域名（自备的 Cloudflare Worker，国内可代替代理）：只填域名，例如 relay.example.com（可带 :端口），"
                               "不要 https://。部署代码在程序目录 relay-worker 文件夹。留空 = 直连官方。"), False, False, 0)
        self.relay_entry = Gtk.Entry()
        self.relay_entry.set_placeholder_text("relay.example.com")
        inner.pack_start(self.relay_entry, False, False, 0)
        inner.pack_start(label("代理：一行一条，http://地址:端口 或 socks5://用户名:密码@地址:端口，多条自动选最快。留空 = 不用代理。"),
                         False, False, 0)
        self.proxy_view = Gtk.TextView()
        self.proxy_view.set_monospace(True)
        self.proxy_view.set_size_request(-1, 70)
        pframe = Gtk.Frame()
        pframe.add(self.proxy_view)
        inner.pack_start(pframe, False, False, 0)
        row = Gtk.Box(spacing=8)
        row.pack_start(button("保存网络设置", self.save_network), False, False, 0)
        row.pack_start(button("重新读取", self.load_network), False, False, 0)
        inner.pack_start(row, False, False, 0)
        box.pack_start(frame, False, False, 0)

        frame, inner = card("自定义命令")
        self.commands_text = label(selectable=True)
        inner.pack_start(self.commands_text, False, False, 0)
        inner.pack_start(label("每个命令放一个 JSON 文件，文件名就是命令名，格式见 README。改完重启守护进程才生效。", dim=True),
                         False, False, 0)
        box.pack_start(frame, False, False, 0)
        return scroll

    # -- 日志与文件 ------------------------------------------------------------------------------------

    def _page_files(self):
        scroll, box = page()
        frame, inner = card("日志与文件")
        self.files_grid = Gtk.Grid(column_spacing=14, row_spacing=8)
        inner.pack_start(self.files_grid, False, False, 0)
        self.file_rows = {}
        for i, (key, title) in enumerate((("log", "运行日志"), ("state", "状态目录（配对、令牌、设置）"),
                                          ("commands", "自定义命令文件夹"), ("program", "程序目录"),
                                          ("proxy", "代理 proxy.txt"), ("relay", "中转 relay.txt"))):
            self.files_grid.attach(label(title, dim=True, wrap=False), 0, i, 1, 1)
            path = label(selectable=True)
            path.set_hexpand(True)
            self.files_grid.attach(path, 1, i, 1, 1)
            b = button("打开", self.open_path, key)
            self.files_grid.attach(b, 2, i, 1, 1)
            self.file_rows[key] = (path, b)
        inner.pack_start(label("状态目录默认只有 root 能读：运行日志用上面的「打开运行日志」（经管理员授权读取），"
                               "里面的配对和令牌像密码一样保管。", dim=True), False, False, 0)
        row = Gtk.Box(spacing=8)
        row.pack_start(button("打开运行日志", self.open_log), False, False, 0)
        row.pack_start(button("清除运行日志", self.clear_log), False, False, 0)
        inner.pack_start(row, False, False, 0)
        box.pack_start(frame, False, False, 0)
        return scroll

    # -- helper session ----------------------------------------------------------------------------

    def start_helper(self) -> None:
        if self.fake is not None:
            return
        if self.client is not None and self.client.alive():
            return
        as_root = gs.needs_root(self.state)
        python = gs.helper_python(self.program, sys.executable)
        try:
            cmd = gs.helper_command(self.program, self.state, python, as_root)
        except FileNotFoundError:
            self.show_auth("找不到 pkexec（polkit）。请安装 polkit（如 sudo apt install pkexec），"
                           "或在终端用 sudo 运行菜单：sudo ./muse-gadget.sh")
            return
        self.authbar.hide()
        if as_root:
            self.set_notice("需要管理员授权：Muse Gadget 的状态在 /var/lib/muse-gadget，只有 root 能读写。", "info", 8)
        self.client = HelperClient(cmd, dispatch, on_event=self.on_event, on_exit=self.on_helper_exit)
        try:
            self.client.start()
        except OSError as exc:
            self.show_auth(f"后台助手启动失败：{exc}")
            return
        self.refresh()

    def show_auth(self, text: str) -> None:
        self.auth_label.set_text(text)
        self.auth_label.show()
        self.authbar.show()

    def on_helper_exit(self, code) -> None:
        self.status_busy = False
        if self.closing:
            return
        self.show_auth(gs.helper_exit_text(code) + "　点「授权」重新连接。")
        if self.pair_win is not None:
            self.pair_win.finish("配对已中断：后台助手退出。")

    closing = False

    def on_close(self, *_a) -> bool:
        if self.pair_win is not None and self.pair_win.active:
            if not self.confirm("关闭窗口", "配对还没完成，关闭窗口会取消配对。仍要关闭吗？", "关闭"):
                return True
        self.closing = True
        if self.client is not None:
            self.client.close()
        Gtk.main_quit()
        return False

    def call(self, action: str, args: dict | None = None, callback=None) -> None:
        if self.client is None or not self.client.alive():
            self.show_auth("还没有连接后台助手（需要管理员授权）。点「授权」。")
            if callback:
                callback({"error": "后台助手没有运行。"})
            return
        self.client.call(action, args or {}, callback)

    def call_simple(self, action: str, args: dict, busy: str = "", done=None) -> None:
        if busy:
            self.set_notice(busy, "info", 0)

        def finished(r):
            if "error" in r:
                self.set_notice(r["error"], "error", 15)
            else:
                self.set_notice(r.get("message") or "完成。", "success")
                if done:
                    done(r)
            self.refresh()
        self.call(action, args, finished)

    def refresh(self) -> bool:
        if self.fake is not None:
            self.apply_status(self.fake)
            return True
        if self.status_busy or self.client is None or not self.client.alive():
            self._fill_permissions()
            return True
        self.status_busy = True

        def got(r):
            self.status_busy = False
            if "error" not in r:
                self.apply_status(r)
        self.call("status", {}, got)
        return True

    def on_event(self, event: dict) -> None:
        kind = event.get("event")
        if kind == "ready":
            self.authbar.hide()
            self.refresh()
        elif kind in ("pair", "pair_done") and self.pair_win is not None:
            self.pair_win.on_event(event)
            if kind == "pair_done":
                self.refresh()

    # -- status → widgets ---------------------------------------------------------------------------

    def apply_status(self, st: dict) -> None:
        self.st = st
        self.updating = True
        try:
            head, colour = gs.status_line(st)
            self.headline.set_markup(f'<span size="x-large">{coloured(head, colour, bold=True)}</span>')
            self.header.set_subtitle(head)
            d = st.get("daemon") or {}
            accounts = st.get("accounts", [])
            paired = [a for a in accounts if a.get("state") == "paired"]
            cells = self.status_cells
            cells["primary"].set_text(gs.primary_text(st))
            cells["accounts"].set_text(f"{len(paired)} 个已配对" + (
                f"，{len(accounts) - len(paired)} 个{gs.UNFINISHED_NOTE}" if len(accounts) > len(paired) else ""))
            if d.get("running"):
                since = ""
                if d.get("started_at"):
                    since = "，启动于 " + time.strftime("%m-%d %H:%M", time.localtime(d["started_at"]))
                cells["daemon"].set_text(f"运行中（PID {', '.join(map(str, d.get('pids', [])))}{since}）")
            else:
                cells["daemon"].set_text("未运行")
            cells["autostart"].set_text(gs.autostart_line(st).split("：", 1)[1])
            cells["version"].set_text(gs.version_text(st))
            cells["host"].set_text(st.get("hostname") or "—")
            cells["network"].set_text(gs.network_text(st))
            cells["state"].set_text(st.get("state_dir", ""))
            toggle = "停止守护进程" if d.get("running") else "启动守护进程"
            self.status_toggle.set_label(toggle)
            self.run_toggle.set_label(toggle)
            self.run_state.set_markup(coloured("运行中" if d.get("running") else "未运行",
                                               "success" if d.get("running") else "warning", bold=True)
                                      + esc("　" + gs.autostart_line(st)))
            self.autostart_switch.set_active(bool(d.get("unit_installed")))
            self.autostart_text.set_text(gs.autostart_line(st))
            size = st.get("log_size", -1)
            self.run_log_text.set_text(st.get("paths", {}).get("log", "") + (
                "（还没有日志，守护进程运行后才有）" if size < 0 else f"（{size // 1024} KB）"))
            options = st.get("options") or {}
            for key, sw in list(self.option_switches.items()) + list(self.media_switches.items()):
                sw.set_active(bool(options.get(key)))
            self.network_text.set_text(gs.network_text(st))
            if not self.network_loaded:
                self.load_network()
            paths = st.get("paths") or {}
            self.commands_text.set_text(paths.get("commands", ""))
            for key, (lab, b) in self.file_rows.items():
                p = paths.get(key, "")
                lab.set_text(p)
                target = Path(p) if p else None
                b.set_sensitive(bool(target) and (target.exists() or target.parent.exists())
                                and os.access(target if target.exists() else target.parent, os.R_OK))
            self._fill_accounts()
            self._fill_permissions()
        finally:
            self.updating = False

    network_loaded = False

    def load_network(self) -> None:
        net = (self.st or {}).get("network") or {}
        self.relay_entry.set_text(net.get("relay", ""))
        self.proxy_view.get_buffer().set_text("\n".join(net.get("proxies") or []))
        self.network_loaded = True

    # -- 运行 actions ---------------------------------------------------------------------------------

    def toggle_daemon(self) -> None:
        d = (self.st or {}).get("daemon") or {}
        if d.get("running"):
            if not self.confirm("确认停止守护进程", "停止守护进程会中断这台电脑与 Muse 的连接和远程控制。\n\n仍要停止吗？", "停止"):
                return
            self.call_simple("daemon_stop", {}, "正在停止守护进程…")
        else:
            if not (self.st or {}).get("accounts"):
                self.set_notice("还没有账号：先在「账号」里添加账号再启动。", "warning")
                return
            self.call_simple("daemon_start", {}, "正在启动守护进程…")

    def on_autostart(self, sw, _pspec) -> None:
        if self.updating:
            return
        on = sw.get_active()
        if on:
            self.call_simple("autostart_install", {}, "正在安装开机自启…")
        else:
            if not self.confirm("确认卸载开机自启", "卸载后，开机时不再自动启动守护进程，正在运行的守护进程也会停止。\n\n确定卸载吗？", "卸载"):
                self.updating = True
                sw.set_active(True)
                self.updating = False
                return
            self.call_simple("autostart_remove", {}, "正在卸载开机自启…")

    def on_option(self, sw, _pspec, key: str, name: str) -> None:
        if self.updating:
            return
        on = sw.get_active()

        def done(r):
            if "error" in r:
                self.set_notice(r["error"], "error", 15)
            else:
                self.set_notice(gs.toggle_option_notice(name, bool(r.get("value"))), "success")
            self.refresh()
        self.call("option", {"key": key, "value": on}, done)

    def save_network(self) -> None:
        relay, error = gs.check_relay(self.relay_entry.get_text())
        proxy = text_of(self.proxy_view)
        error = error or gs.check_proxy_text(proxy)
        if error:
            self.set_notice("没保存：" + error, "error", 15)
            return

        def done(r):
            if "error" in r:
                self.set_notice(r["error"], "error", 15)
                return
            self.set_notice("已保存网络设置。" + ("重启守护进程后生效。" if r.get("running") else "下次启动生效；配对也会用它。"),
                            "success")
            self.network_loaded = False
            self.refresh()
        self.call("network", {"proxy": proxy, "relay": relay}, done)

    def open_log(self) -> None:
        if self.log_win is None:
            self.log_win = LogWindow(self)
        self.log_win.show()
        self.log_win.reload()

    def clear_log(self) -> None:
        path = (self.st or {}).get("paths", {}).get("log", "windaemon.log")
        if not self.confirm("清除运行日志", f"清空运行日志？\n\n{path}\n\n已有的记录会被删除，之后的新记录照常写入。", "清除"):
            return
        self.call_simple("log_clear", {}, "", done=lambda r: self.log_win and self.log_win.reload())

    def open_path(self, key: str) -> None:
        p = (self.st or {}).get("paths", {}).get(key, "")
        if not p:
            return
        target = Path(p) if Path(p).exists() else Path(p).parent
        try:
            subprocess.Popen(["xdg-open", str(target)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        except OSError:
            self.set_notice(f"打不开（需要 xdg-open）：{target}", "error")

    # -- 账号 actions ---------------------------------------------------------------------------------

    def _need_account(self) -> dict | None:
        acc = self._selected()
        if acc is None:
            self.set_notice("先在列表里选一个账号。", "warning")
        return acc

    def add_account(self) -> None:
        st = self.st or {}
        if self.client is None and self.fake is None:
            self.start_helper()
            return
        has = bool(st.get("accounts")) or bool(st.get("main_has_token"))
        if has:
            self.call("suggest_name", {}, lambda r: self._add_dialog(True, r.get("name", "dev1")))
        else:
            self._add_dialog(False, gs.MAIN_ACCOUNT)

    def _add_dialog(self, extra: bool, suggested: str) -> None:
        st = self.st or {}
        running = bool((st.get("daemon") or {}).get("running"))
        accounts = st.get("accounts", [])
        dlg = Gtk.Dialog(title="添加账号", transient_for=self.window, modal=True)
        dlg.add_button("取消", Gtk.ResponseType.CANCEL)
        dlg.add_button("导入", 1)
        dlg.add_button("蓝牙配对", 2)
        area = dlg.get_content_area()
        area.set_spacing(8)
        area.set_border_width(14)
        area.pack_start(label("把账号加到这台电脑：粘贴另一台设备导出的 pairing.json（可连同 SDK token）后点「导入」；"
                              "或只填这个账号的 SDK token（Muse App › 设置 › 设备 › 开发者模式），点「蓝牙配对」，"
                              "再用这个账号的手机 Muse App 添加设备。"), False, False, 0)
        name_entry = None
        if extra:
            area.pack_start(label("账号名称（字母、数字、- 或 _）"), False, False, 0)
            name_entry = Gtk.Entry(text=suggested)
            area.pack_start(name_entry, False, False, 0)
        else:
            area.pack_start(label("这是这台电脑的第一个账号（main）。", dim=True), False, False, 0)
        area.pack_start(label("粘贴 pairing.json 的全部内容或 SDK token（mgst_ 开头）："), False, False, 0)
        view = Gtk.TextView()
        view.set_monospace(True)
        view.set_wrap_mode(Gtk.WrapMode.CHAR)
        sc = Gtk.ScrolledWindow()
        sc.set_size_request(520, 150)
        sc.add(view)
        area.pack_start(sc, True, True, 0)
        area.pack_start(button("选择文件…", self._load_file_into, view, dlg), False, False, 0)
        after = Gtk.CheckButton(label="配对成功后在后台重启守护进程，让账号立即上线" if running else "配对成功后在后台启动守护进程")
        after.set_active(True)
        area.pack_start(after, False, False, 0)
        err = label(markup=True)
        area.pack_start(err, False, False, 0)
        dlg.show_all()
        while True:
            resp = dlg.run()
            if resp not in (1, 2):
                dlg.destroy()
                return
            name = name_entry.get_text().strip() if name_entry else gs.MAIN_ACCOUNT
            text = text_of(view)
            json_text, token, perr = gs.paste_parts(text) if text.strip() else ("", "", "")
            resume = any(a.get("name") == name and a.get("state") == "unfinished" for a in accounts)
            existing = [a.get("name") for a in accounts if not (a.get("name") == name and resume)]
            if resp == 2:
                if json_text:
                    error = "蓝牙配对只要 SDK token；pairing.json 请点「导入」。"
                else:
                    saved = resume or (not extra and bool(st.get("main_has_token")))
                    error = perr or gs.check_pair_form(extra, name, token, saved, existing)
            else:
                if extra and not gs.valid_account_name(name):
                    error = "账号名称只能用 1–32 个字母、数字、- 或 _，且不能叫 main。"
                elif extra and name in existing:
                    error = f"已经有叫 {name} 的账号了。添加不会覆盖已有账号；要换它的配对，请用“替换配对”。"
                elif not text.strip():
                    error = "请粘贴 pairing.json 的全部内容或 SDK token，或者点「选择文件…」。"
                else:
                    error = perr
            if error:
                err.set_markup(coloured(error, "red"))
                continue
            start_after = after.get_active()
            dlg.destroy()
            break
        if resp == 2:
            self.start_pairing(name, token, start_after)
            return

        def done(r):
            if "error" in r:
                self.set_notice(r["error"], "error", 20)
                return
            self.refresh()
            if r.get("pairing"):
                text = f"已添加账号 {name}。导入后请在原来的设备上停用这个账号（同一份配对只能一台设备在线）。"
                if r.get("restarted"):
                    text += "已重启守护进程，几秒后上线。"
                elif r.get("token_error"):
                    text += "SDK token 没保存：" + r["token_error"]
                else:
                    text += "到「运行」启动守护进程，或打开开机自启。"
                self.set_notice(text, "success", 20)
            elif r.get("token"):
                if self.confirm("添加账号", f"已为 {name} 保存 SDK token。现在用蓝牙配对它吗？", "蓝牙配对"):
                    self.start_pairing(name, "", start_after)
                else:
                    self.set_notice(f"已为 {name} 保存 SDK token。以后在「账号」里选它点「蓝牙配对」。", "info")
        self.call("add", {"name": name, "text": text}, done)

    def _load_file_into(self, view: Gtk.TextView, parent) -> None:
        chooser = Gtk.FileChooserDialog(title="选择 pairing.json 或 sdk_token 文件", transient_for=parent,
                                        action=Gtk.FileChooserAction.OPEN)
        chooser.add_buttons("取消", Gtk.ResponseType.CANCEL, "打开", Gtk.ResponseType.OK)
        path = chooser.get_filename() if chooser.run() == Gtk.ResponseType.OK else None
        chooser.destroy()
        if not path:
            return
        try:
            with open(path, encoding="utf-8-sig") as f:
                text = f.read(256 * 1024)
        except (OSError, UnicodeDecodeError) as exc:
            self.message("读不了这个文件", f"{path}\n\n{exc}")
            return
        buf = view.get_buffer()
        old = text_of(view).strip()
        buf.set_text((old + "\n" if old else "") + text.strip())

    def start_pairing(self, account: str, token: str, start_after: bool) -> None:
        if self.pair_win is not None and self.pair_win.active:
            self.set_notice("上一次配对还没结束。", "warning")
            self.pair_win.present()
            return
        if self.pair_win is not None:
            self.pair_win.destroy()
        self.pair_win = PairWindow(self, account)
        self.pair_win.present()

        def started(r):
            if "error" in r:
                self.pair_win.finish(f"配对没有开始：{r['error']}")
                self.refresh()
        self.call("pair_start", {"account": account, "token": token, "start_after": start_after}, started)

    def pair_selected(self) -> None:
        acc = self._need_account()
        if acc is None:
            return
        name = acc["name"]
        values = self.form("蓝牙配对", f"用蓝牙把 {gs.format_account(name, acc.get('label', ''))} 配对到这台电脑。"
                           "用这个账号的手机 Muse App 添加设备。",
                           [dict(kind="secure", label="SDK token（留空则使用已保存的 token）"),
                            dict(kind="check", label="配对成功后在后台启动守护进程", checked=True)], "开始配对",
                           lambda v: gs.check_pair_form(False, name, v[0], True, []))
        if values is not None:
            self.start_pairing(name, values[0].strip(), values[1])

    def set_primary(self) -> None:
        acc = self._need_account()
        if acc is None:
            return
        paired = [a for a in (self.st or {}).get("accounts", []) if a.get("state") == "paired"]
        if len(paired) < 2:
            self.set_notice("只有一个账号时不需要设置主账号。")
            return
        label_ = gs.format_account(acc["name"], acc.get("label", ""), acc.get("note", ""))
        self.call_simple("primary", {"name": acc["name"]}, "",
                         done=lambda r: self.set_notice(f"主账号已改为 {label_}，几秒内生效，不用重启。", "success"))

    def edit_note(self) -> None:
        acc = self._need_account()
        if acc is None:
            return
        values = self.form("账号备注", f"{gs.format_account(acc['name'], acc.get('label', ''))} 的备注，显示在账号名字旁边（最多 32 字；留空 = 删除）。",
                           [dict(kind="text", label="备注", value=acc.get("note", ""))], "保存",
                           lambda v: gs.check_note(v[0])[1])
        if values is not None:
            self.call_simple("note", {"name": acc["name"], "text": values[0]}, "",
                             done=lambda r: self.set_notice("已保存，守护进程在运行的话几秒内显示。", "success"))

    def change_token(self) -> None:
        acc = self._need_account()
        if acc is None:
            return
        values = self.form("更换 SDK 令牌", f"粘贴 {acc['name']} 的新 SDK token（mgst_ 开头，共 48 位）。",
                           [dict(kind="secure", label="SDK token")], "保存",
                           lambda v: "" if gs.valid_token(v[0]) else "SDK token 格式不对：应以 mgst_ 开头，共 48 位。")
        if values is not None:
            self.call_simple("set_token", {"name": acc["name"], "token": values[0].strip()}, "",
                             done=lambda r: self.set_notice(f"已更换 {acc['name']} 的 SDK token。", "success"))

    def replace_pairing(self) -> None:
        acc = self._need_account()
        if acc is None:
            return
        name = acc["name"]
        if not self.confirm("替换配对", f"确定替换 {name} 的配对吗？\n\n它会断开，原来的配对被另一台设备导出的 pairing.json 覆盖（令牌保留）。", "继续"):
            return
        values = self.form("替换配对", "粘贴 pairing.json 的全部内容（从 { 到 }），或点「选择文件…」。",
                           [dict(kind="textview", label="pairing.json", file=True)], "替换",
                           lambda v: (lambda p: p[2] or ("" if p[0] else "请粘贴 pairing.json 的全部内容。"))(gs.paste_parts(v[0])))
        if values is None:
            return

        def done(r, force=False):
            if "error" in r:
                if r.get("newer") and not force and self.confirm(
                        "仍要替换？", "这台电脑上这份配对的令牌更新（旧令牌可能已作废）。仍用文件里的覆盖吗？", "仍要覆盖"):
                    self.call("replace", {"name": name, "text": values[0], "force": True}, lambda r2: done(r2, True))
                    return
                self.set_notice(r["error"], "error", 20)
                return
            self.set_notice(f"已替换 {name} 的配对。" + ("已重启守护进程。" if r.get("restarted") else ""), "success")
            self.refresh()
        self.call("replace", {"name": name, "text": values[0]}, done)

    def export_account(self) -> None:
        acc = self._need_account()
        if acc is None:
            return
        name = acc["name"]
        chooser = Gtk.FileChooserDialog(title=f"导出 {name}：选择保存的文件夹", transient_for=self.window,
                                        action=Gtk.FileChooserAction.SELECT_FOLDER)
        chooser.add_buttons("取消", Gtk.ResponseType.CANCEL, "导出到这里", Gtk.ResponseType.OK)
        chooser.set_current_folder(str(Path.home()))
        folder = chooser.get_filename() if chooser.run() == Gtk.ResponseType.OK else None
        chooser.destroy()
        if not folder:
            return

        def got(r):
            if "error" in r:
                self.set_notice(r["error"], "error", 15)
                return
            names = gs.export_names(name)
            written = []
            try:
                for kind in ("pairing", "token"):
                    if kind in r:
                        path = Path(folder) / names[kind]
                        if path.exists() and not self.confirm("导出配对", f"已存在：\n{path}\n\n覆盖它吗？", "覆盖"):
                            continue
                        gs.write_private(path, r[kind])
                        written.append(path.name)
            except OSError as exc:
                self.set_notice(f"导出失败：{exc}", "error", 15)
                return
            if not written:
                return
            only = "" if "pairing" in r else "（这个账号还没有配对，只有 sdk_token；到新设备上用它蓝牙配对）"
            self.message("已导出", f"已导出到：{folder}\n  {'、'.join(written)}{only}\n\n"
                         "里面是这个账号的登录凭据，像密码一样保管，导入新设备后把文件删掉。")
            if "pairing" in r and self.confirm(
                    "忘记配对", f"要在新设备导入后用，现在就在这台电脑忘记 {name} 的配对吗（同一份配对不能两边同时在线）？",
                    "忘记", "保留"):
                self.call_simple("forget", {"name": name}, "",
                                 done=lambda r2: self.set_notice(f"已在这台电脑忘记 {name}。", "success"))
        self.call("export", {"name": name}, got)

    def forget_account(self) -> None:
        acc = self._need_account()
        if acc is None:
            return
        name = acc["name"]
        if not self.confirm("忘记配对", f"忘记 {name} 的配对？保留令牌，之后可重新配对。Muse 云端的设备记录不受影响。", "忘记"):
            return
        self.call_simple("forget", {"name": name}, "",
                         done=lambda r: self.set_notice("已忘记，可以重新配对。", "success"))

    def delete_account(self) -> None:
        acc = self._need_account()
        if acc is None:
            return
        name = acc["name"]
        if not self.confirm("删除账号", f"删除 {name} 在这台电脑上的配对和令牌？无法撤销（除非导出过）。", "删除"):
            return

        def done(r):
            text = f"已删除 {name}。Muse App 里的设备记录要在 App 里另外移除。"
            if r.get("primary"):
                text += f"主账号改为 {r['primary']}。"
            if r.get("restarted"):
                text += "守护进程已重启。"
            elif r.get("stopped"):
                text += "没有账号了，守护进程已停止。"
            self.set_notice(text, "success", 15)
        self.call_simple("delete", {"name": name}, "", done=done)

    def edit_device(self) -> None:
        dev = (self.st or {}).get("device") or {}
        values = self.form("设备名称", "只改 Muse 里显示的名字，不改系统主机名。留空 = 默认。",
                           [dict(kind="text", label=f"显示名称（中文可以，最多 64 字；默认 {(self.st or {}).get('hostname') or '电脑名'}）",
                                 value=dev.get("display_name", "")),
                            dict(kind="text", label=f"型号 ID（小写字母、数字、-；默认 {gs.DEFAULT_MODEL_ID}）",
                                 value=dev.get("model_id", "")),
                            dict(kind="text", label=f"型号名称（只能英文，不能有引号和反斜杠；默认 {gs.DEFAULT_MODEL_NAME}）",
                                 value=dev.get("model_name", ""))], "保存",
                           lambda v: gs.check_device(*v))
        if values is None:
            return
        self.call_simple("device", dict(zip(("display_name", "model_id", "model_name"), values)), "",
                         done=lambda r: self.set_notice(
                             "已保存。" + ("重启守护进程后生效。" if r.get("running") else "下次启动生效。"), "success"))

    # -- dialogs -------------------------------------------------------------------------------------

    def confirm(self, title: str, text: str, ok: str, cancel: str = "取消") -> bool:
        dlg = Gtk.MessageDialog(transient_for=self.window, modal=True, message_type=Gtk.MessageType.QUESTION,
                                buttons=Gtk.ButtonsType.NONE, text=title)
        dlg.format_secondary_text(text)
        dlg.add_button(cancel, Gtk.ResponseType.CANCEL)
        dlg.add_button(ok, Gtk.ResponseType.OK)
        ok_ = dlg.run() == Gtk.ResponseType.OK
        dlg.destroy()
        return ok_

    def message(self, title: str, text: str) -> None:
        dlg = Gtk.MessageDialog(transient_for=self.window, modal=True, message_type=Gtk.MessageType.INFO,
                                buttons=Gtk.ButtonsType.OK, text=title)
        dlg.format_secondary_text(text)
        dlg.run()
        dlg.destroy()

    def form(self, title: str, intro: str, fields: list, ok: str, validate=None):
        """A small modal form; the values (str, or bool for checks) or None."""
        dlg = Gtk.Dialog(title=title, transient_for=self.window, modal=True)
        dlg.add_button("取消", Gtk.ResponseType.CANCEL)
        dlg.add_button(ok, Gtk.ResponseType.OK)
        dlg.set_default_response(Gtk.ResponseType.OK)
        area = dlg.get_content_area()
        area.set_spacing(8)
        area.set_border_width(14)
        if intro:
            area.pack_start(label(intro), False, False, 0)
        getters = []
        for f in fields:
            kind = f.get("kind", "text")
            if kind == "check":
                w = Gtk.CheckButton(label=f.get("label", ""))
                w.set_active(bool(f.get("checked")))
                area.pack_start(w, False, False, 0)
                getters.append(w.get_active)
                continue
            area.pack_start(label(f.get("label", "")), False, False, 0)
            if kind == "textview":
                view = Gtk.TextView()
                view.set_monospace(True)
                view.set_wrap_mode(Gtk.WrapMode.CHAR)
                sc = Gtk.ScrolledWindow()
                sc.set_size_request(480, 140)
                sc.add(view)
                area.pack_start(sc, True, True, 0)
                if f.get("file"):
                    area.pack_start(button("选择文件…", self._load_file_into, view, dlg), False, False, 0)
                getters.append(lambda v=view: text_of(v))
            else:
                entry = Gtk.Entry(text=f.get("value", ""))
                entry.set_activates_default(True)
                if kind == "secure":
                    entry.set_visibility(False)
                area.pack_start(entry, False, False, 0)
                getters.append(entry.get_text)
        err = label(markup=True)
        area.pack_start(err, False, False, 0)
        dlg.show_all()
        while True:
            if dlg.run() != Gtk.ResponseType.OK:
                dlg.destroy()
                return None
            values = [g() for g in getters]
            error = validate(values) if validate else ""
            if error:
                err.set_markup(coloured(error, "red"))
                continue
            dlg.destroy()
            return values


class PairWindow:
    """The pairing output: winpair.py's lines, 确认配对 / 取消配对."""

    def __init__(self, app: Dashboard, account: str) -> None:
        self.app, self.account = app, account
        self.active = True
        self.phase = "starting"
        win = self.win = Gtk.Window(title="添加账号：配对中" if account != gs.MAIN_ACCOUNT else "配对中",
                                    transient_for=app.window)
        win.set_default_size(680, 440)
        win.connect("delete-event", self.on_delete)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_border_width(12)
        win.add(box)
        self.status = label(markup=True)
        self.status.set_markup(coloured(gs.pair_status("starting"), "info", bold=True))
        box.pack_start(self.status, False, False, 0)
        self.hint = label("手机 Muse App › 添加设备 › 点 MuseGadget-XXXXXX（10 分钟内有效）。"
                          "App 要求确认时，点“确认配对”（相当于在设备上按一下）。")
        box.pack_start(self.hint, False, False, 0)
        self.view = Gtk.TextView(editable=False, cursor_visible=False)
        self.view.set_monospace(True)
        self.view.set_wrap_mode(Gtk.WrapMode.CHAR)
        sc = self.scroll = Gtk.ScrolledWindow()
        sc.add(self.view)
        box.pack_start(sc, True, True, 0)
        row = Gtk.Box(spacing=8)
        self.confirm_btn = button("确认配对", self.confirm)
        self.confirm_btn.get_style_context().add_class("suggested-action")
        self.confirm_btn.set_sensitive(False)
        self.cancel_btn = button("取消配对", self.cancel)
        self.close_btn = button("关闭", self.close)
        self.close_btn.set_sensitive(False)
        row.pack_start(self.confirm_btn, False, False, 0)
        row.pack_start(self.cancel_btn, False, False, 0)
        row.pack_end(self.close_btn, False, False, 0)
        box.pack_start(row, False, False, 0)
        win.show_all()

    def present(self) -> None:
        self.win.present()

    def destroy(self) -> None:
        self.win.destroy()

    def append(self, line: str) -> None:
        buf = self.view.get_buffer()
        buf.insert(buf.get_end_iter(), line + "\n")
        mark = buf.create_mark(None, buf.get_end_iter(), False)
        self.view.scroll_mark_onscreen(mark)
        buf.delete_mark(mark)

    def on_event(self, event: dict) -> None:
        if event.get("event") == "pair":
            self.append(event.get("line", ""))
            phase = event.get("phase") or self.phase
            if event.get("name"):
                self.hint.set_text(f"手机 Muse App › 添加设备 › 点「{event['name']}」。10 分钟内有效。"
                                   "App 要求确认时，点“确认配对”（相当于在设备上按一下）。")
            if phase != self.phase:
                self.phase = phase
                self.status.set_markup(coloured(gs.pair_status(phase), "warning" if phase == "confirm" else "info",
                                                bold=True))
                self.confirm_btn.set_sensitive(phase == "confirm")
                if phase == "confirm":
                    self.win.present()
                    self.win.set_urgency_hint(True)
            return
        # pair_done
        result = event.get("result")
        if event.get("removed"):
            self.append(f"已删除这次配对新建的账号文件夹 {event.get('account')}，可以用同一个名字重新添加。")
        if result == "paired":
            extra = {"started": "已在后台启动守护进程，几秒后上线。",
                     "restarted": "已重启守护进程，所有账号一起上线。"}.get(event.get("daemon"),
                                                                    "到「运行」启动守护进程，或打开开机自启。")
            self.finish("配对成功。" + extra, "success")
            self.app.set_notice(f"{event.get('account')} 配对成功。" + extra, "success", 20)
        elif result == "cancelled":
            self.finish("已取消配对。", "info")
        else:
            self.finish(gs.pair_status("", event.get("text") or "未知原因"), "red")
            self.app.set_notice("配对没有完成。", "warning", 15)

    def finish(self, text: str, colour: str = "red") -> None:
        self.active = False
        self.status.set_markup(coloured(text, colour, bold=True))
        self.append(text)
        self.confirm_btn.set_sensitive(False)
        self.cancel_btn.set_sensitive(False)
        self.close_btn.set_sensitive(True)
        self.win.set_urgency_hint(False)

    def confirm(self) -> None:
        def done(r):
            if "error" in r:
                self.status.set_markup(coloured(r["error"], "warning", bold=True))
            else:
                self.status.set_markup(coloured("已发送确认…", "info", bold=True))
                self.append("已确认，正在完成配对…")
                self.confirm_btn.set_sensitive(False)
        self.app.call("pair_confirm", {}, done)

    def cancel(self) -> bool:
        if not self.active:
            return True
        if not self.app.confirm("取消配对", "配对还没完成，确定取消吗？", "取消配对", "继续配对"):
            return False
        self.status.set_markup(coloured("正在取消…", "info", bold=True))
        self.app.call("pair_cancel", {}, lambda r: None)
        return True

    def close(self) -> None:
        self.win.hide()

    def on_delete(self, *_a) -> bool:
        if self.active:
            self.cancel()
            return True
        self.win.hide()
        return True


class LogWindow:
    def __init__(self, app: Dashboard) -> None:
        self.app = app
        win = self.win = Gtk.Window(title="运行日志", transient_for=app.window)
        win.set_default_size(860, 520)
        win.connect("delete-event", lambda *_a: win.hide() or True)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_border_width(10)
        win.add(box)
        self.path = label(selectable=True, dim=True)
        box.pack_start(self.path, False, False, 0)
        self.view = Gtk.TextView(editable=False)
        self.view.set_monospace(True)
        sc = Gtk.ScrolledWindow()
        sc.add(self.view)
        box.pack_start(sc, True, True, 0)
        row = Gtk.Box(spacing=8)
        row.pack_start(button("刷新", self.reload), False, False, 0)
        row.pack_start(button("清除", app.clear_log), False, False, 0)
        row.pack_end(button("关闭", win.hide), False, False, 0)
        box.pack_start(row, False, False, 0)

    def show(self) -> None:
        self.win.show_all()
        self.win.present()

    def reload(self) -> None:
        def got(r):
            if "error" in r:
                self.view.get_buffer().set_text(r["error"])
                return
            self.path.set_text(f"{r.get('path', '')}（最近 300 行）")
            self.view.get_buffer().set_text(r.get("text") or "还没有日志（守护进程运行后才有）。")
            buf = self.view.get_buffer()
            mark = buf.create_mark(None, buf.get_end_iter(), False)
            self.view.scroll_mark_onscreen(mark)
        self.app.call("log_tail", {"lines": 300}, got)


def main(argv: list | None = None) -> int:
    ap = argparse.ArgumentParser(description="Muse Gadget Linux control window")
    ap.add_argument("--state-dir", default="", help="state dir (default $MUSEGADGET_STATE_DIR or /var/lib/muse-gadget)")
    ap.add_argument("--fake-status", default="", help=argparse.SUPPRESS)      # smoke tests: draw from a JSON file
    ap.add_argument("--page", default="", help=argparse.SUPPRESS)
    ap.add_argument("--screenshot", default="", help=argparse.SUPPRESS)       # save a PNG and quit
    args = ap.parse_args(argv)
    state = Path(args.state_dir) if args.state_dir else gs.state_dir()
    fake = None
    if args.fake_status:
        with open(args.fake_status, encoding="utf-8") as f:
            fake = json.load(f)
    app = Dashboard(gs.program_dir(), state, fake)
    app.window.show_all()
    if args.page:
        app.stack.set_visible_child_name(args.page)
    if fake is None:
        GLib.idle_add(lambda: app.start_helper() and False)
    else:
        app.refresh()
    GLib.timeout_add_seconds(REFRESH_S, app.refresh)
    if args.screenshot:
        def shot():
            from gi.repository import Gdk
            win = app.window.get_window()
            w, h = win.get_width(), win.get_height()
            pix = Gdk.pixbuf_get_from_window(win, 0, 0, w, h)
            pix.savev(args.screenshot, "png", [], [])
            app.closing = True
            Gtk.main_quit()
            return False
        GLib.timeout_add(1500, shot)
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
