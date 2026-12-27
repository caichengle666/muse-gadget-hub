# Linux 平台开发文档

## 模块
- `xsession.py`：选定要驱动的 X 显示与 cookie（xrdp/VNC/本机桌面）。
- `xinput.py`：input.mouse / input.keyboard（X11 用 XTEST）。
- `xpost.py`：input.post，不抢前台给窗口发输入。
- `xscreen.py`：screen.capture（mss/XShm，退回 xlib）。
- `xwindows.py`：ui.windows / ui.window（EWMH）。
- `xatspi.py`：AT-SPI 读控件树（pyatspi）。
- `xapps.py`：app.start。
- `xsteps.py`、`xobserve.py`、`xwatch.py`：input.sequence、观察、触发器（X11 用 XTEST，Wayland 用 uinput）。
- `xhuman.py`：人类输入感知（XInput2；Wayland 用 evdev）。
- `wayland/`：Wayland 会话：`session.py` 探测，`seat.py`/`keymap.py` 走 uinput 注入，`capture.py` 截图（portal/合成器），`clip.py` 剪贴板，`compositor.py`、`dbus_helper.py`。

## 构建与安装
- 纯 Python，依赖见 `requirements.txt`。发版由 `.github/workflows/release.yml` 打 linux zip。
- 一键安装：`install.sh`（默认原地更新已装位置：进程 → systemd unit → 启动器 → /opt；`--version vX` 装指定版本含预发布）。

## 测试
- `python3 -m venv /tmp/mgh-venv && /tmp/mgh-venv/bin/pip install pytest -r requirements.txt`，`python -m pytest -q`。X11/Wayland 部分用 mock 测，真机见验证文档。

## 关键约定
- 动作不加确认等待：未要求 observe 时结果 `done/sent`；未知/失效 ref → `ref_stale`。
- 注入的输入不能被 `xhuman.py` 当成人类操作。
- 指示器：Linux 暂为空实现（`indicator.NullBackend`），接口 `show/hide/set_enabled` 已留。
- device.guide 字节上限见 `tests/` 中 guide 大小测试；README 只写功能用法。

## 真机验证
- `docs/VERIFY-outcome-human.md`（Wayland、人类干扰、Linux 菜单 12/13 仍待测）。

## 已知坑
- Wayland 无全局截图/注入标准接口，依赖 portal 或 uinput 权限（input 组）。
- 多个 X 显示并存时以 `xsession.py` 选择为准。
