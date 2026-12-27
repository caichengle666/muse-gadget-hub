# Windows 平台开发文档

写给改 Windows 端代码的开发者。用户功能说明见仓库根 `README.md`。

## 目录与模块职责

| 位置 | 职责 |
|------|------|
| `windaemon.py`（仓库根） | 守护进程入口（Windows/Linux 通用）：读状态目录（`%LOCALAPPDATA%\MuseGadgetWin`，可用 `--state-dir` / `MUSEGADGET_STATE_DIR` 覆盖），为每个账号建连接，启动 `humaninput`。 |
| `winpair.py` | 蓝牙配对（WinUSB / Zadig），只在配对时用。 |
| `musegadget/executor.py` | 所有命令的总入口：拦截规则、人类干扰检查、`outcome`、指示器 `begin/end`、结果大小限制、`device.health`。 |
| `platforms/windows/uia.py` | UI Automation 读树 / 查找（`ui.tree`、`ui.find`），`SendInput` 封装（`_send_input`，带注入标记），`_mouse_click`（点击 + 平滑移动）。 |
| `platforms/windows/uia_actions.py` | `ui.act` / `ui.wait` / `ui.element_at`：优先走控件自身的 UIA pattern，click / type 退回真实输入。 |
| `platforms/windows/winmgr.py` | 纯 Win32 窗口：`ui.window`、窗口列表、前台窗口、点击目标检查（focusguard 的 Windows 数据源），排除壳窗口和指示器。 |
| `platforms/windows/humanhook.py` | 低级键鼠钩子（WH_MOUSE_LL / WH_KEYBOARD_LL）独立线程，给 `musegadget/humaninput.py` 报真人输入。 |
| `platforms/windows/dxgi.py` | DXGI 桌面复制，快速重复读屏（触发器、observe）；不可用时退回 GDI。 |
| `platforms/windows/background.py` | 后台窗口：PrintWindow 截图、`input.post` 窗口消息。 |
| `platforms/windows/surfaces.py` / `prune.py` | ui.* 读哪些窗口（弹出菜单、对话框）；裁剪 UIA 树。 |
| `platforms/windows/session.py` | 会话状态（锁屏、RDP、DPI）与保持唤醒。 |
| `platforms/windows/indicator_win.py` | 操作提示浮层：守护侧 `WindowsIndicator` + 独立子进程（窗口、绘制）。逻辑层在 `musegadget/indicator.py`。 |
| `musegadget/focusguard.py` | 三平台共用的输入守卫：只往正在操作的窗口打字 / 点击，规则和文案在此，窗口数据由 winmgr 提供。 |
| `musegadget/humaninput.py` / `outcome.py` | 人类干扰判定；动作三态结果（`sending()` 是发送点标记）。 |
| `musegadget/options.py` | 状态目录 `options.json`：`indicator.enabled`、`mouse.smooth`，GUI 与守护共用，按 mtime 重读。 |
| `musegadget/smoothmove.py` | 平滑移动鼠标（纯 Python，平台传入读 / 设光标的函数）。 |
| `windows/` | C++ 控制中心 `Muse-Gadget-Gui.cpp`（自绘 UI，读写状态目录的 json 文件，不直接调用守护）、资源、`build-gui.bat`。 |
| `Muse-Gadget.ps1` / `install*.ps1` | 菜单、安装、登录自启。 |

## 构建与运行

- Python 依赖：`pip install -r requirements.txt`（Windows 额外装 pyusb、libusb-package、comtypes）。
- 前台运行守护：`python windaemon.py`（日志直接输出）；或控制中心「设置 › 启动方式 › 前台启动」。
- 构建 GUI：在仓库根运行 `windows\build-gui.bat`，需要 x86_64 的 MinGW-w64（`x86_64-w64-mingw32-g++` / `windres`），编译参数带 `-Wall -Wextra -Werror`，警告即失败。产物 `Muse-Gadget-Gui.exe`。
- 指示器子进程可单独调试：`python -m musegadget.platforms.windows.indicator_win --parent <某个存活进程 PID>`，然后在 stdin 里逐行输入 `{"cmd":"show","title":"Muse 正在操作","text":"测试"}`。

## 测试方法

- 单元测试：`python -m pytest -q`（仓库根）。没有 Windows 也能跑：Win32 调用一律 mock（`ctypes.windll` 打桩、`_send_input` 替换、假子进程），测的是逻辑、协议和像素合成。
- 只在 Linux 沙盒开发时：`python3 -m venv /tmp/mgh-venv && /tmp/mgh-venv/bin/pip install pytest -r requirements.txt`。
- GUI 只有源码级测试（`tests/test_gui_self_restart.py` 等读 `.cpp` 文本），编译必须在 Windows / MinGW 上做。
- 真机验证一律按 `docs/VERIFY-*.md` 的表格逐项执行，并把结果栏从「未验证」改成实际结果、日期、系统版本。

## 关键约定

- **注入标记**：Muse 发的每个 `SendInput` 事件在 `dwExtraInfo` 填 `uia.MUSE_INPUT_MAGIC = 0x4D555345`（"MUSE"），humanhook 据此跳过。`SetCursorPos`、`keybd_event` 等没有标记的注入必须包在 `humaninput.injecting()` 里，否则会被当成真人、触发 `human_interference`。
- **发送点**：任何真正发输入或改设备的地方，发之前调用 `outcome.sending()`；它决定失败时是 `not_sent` 还是 `unknown`，也是指示器显示的时机。
- **不加确认等待**：不为确认动作额外等待、截图或读树；只用调用方要求的 `observe`、已有的回读 `verified`。平滑移动也不加任何等待确认。
- **ref_stale**：ref 对应的元素自被找到后变了（文字、角色、移动或尺寸变化超过 8 px）就拒绝，`not_sent` + `ref_stale`，除非 `stale_ok`；`get_text` 从不拒绝。
- **guide 字节上限**：`device.guide` 总上限 2048 字节（UTF-8）；`WINDOWS_GUIDE` 必须 ≤ 2048 − 512 = 1536 字节（留给 capabilities），`tests/test_device_guide.py` 检查。加新命令时先压缩现有文字，细节写进命令 spec 而不是 guide。`link.register`（全部 spec）也有总大小上限（`tests/test_executor.py`）。
- **截图排除与降级**：指示器窗口隐藏时设 `WDA_EXCLUDEFROMCAPTURE (0x11)` 并读回确认；build < 19041 或读回不符就不设（避免 WDA_MONITOR 黑块），改为 `screen.capture` 取图前 `hide_now`（等 ack）、取图后 `restore`，`device.health.indicator` 报 `degraded`。指示器任何故障都不能影响命令。
- **指示器是五个窗口**：四个边框细条窗口（七彩流动，显示时 `ANIM_TIMER` 50 ms 重画）+ 右下角卡片窗口，类名 / 属性都是 `MuseGadgetIndicator`；显示、淡出、隐藏、截图排除必须五个一起处理（`Overlay.windows()`）。
- **指示器不是窗口**：类名 / 属性 `MuseGadgetIndicator`。新增枚举窗口、取前台窗口、找弹窗的代码必须用 `winmgr.is_indicator()` 或 `INDICATOR_CLASS` 排除它。
- **指示器不泄露内容**：文案只写命令和目标；打字只写「输入文本（N 字）」，网址只写域名。新增动作命令时在 `indicator.describe()` 加一条并补测试。
- **平滑移动**：`options.json` 的 `mouse.smooth`（默认关），约 0.2 秒、最多 16 步缓动，最后一步落在目标，之后照旧精确定位并检查光标。作用于 `ui.act` 点击和 `input.mouse`（paced）；`input.sequence` 保持即时。
- **设置文件**：GUI 与守护通过状态目录的 json 文件交流（`options.json`、`notes.json`、`device.json` 等），写入要原子（临时文件 + 替换），守护按 mtime 或定时重读，不需要重启。

## 真机验证入口

- `docs/VERIFY-outcome-human.md`：动作三态结果、人类干扰感知（Windows / Linux / 安卓）。
- `docs/VERIFY-outcome-human-ios.md`：iPhone 部分。
- `docs/VERIFY-indicator.md`：操作提示浮层、平滑移动鼠标。

## 已知坑

- `pythonw` 下没有控制台：子进程用 `CREATE_NO_WINDOW`；需要管道的子进程（指示器）优先用同目录的 `python.exe` 启动。
- ctypes 在 64 位下必须给句柄类函数设 `restype` / `argtypes`（`c_void_p` / `HWND`），否则句柄被截成 32 位。
- `WS_EX_TRANSPARENT` 只在 `WS_EX_LAYERED` 下真正穿透；`UpdateLayeredWindow` 需要预乘 alpha，GDI 画字会把 alpha 写成 0，要自己重算。
- 先设 display affinity 再显示窗口，否则第一帧可能被截到。
- DPI：守护和子进程都要 Per-Monitor v2，否则坐标和缩放在多显示器 / 高 DPI 下错位；`screen.capture` 的 `scale` / `origin` 要原样传回 `input.mouse`。
- 锁屏、断开的远程桌面、UAC 安全桌面下 GUI 命令全部失效（黑图、SendInput 被拒、空 UIA 树），先看 `device.health.session`。
- 以普通权限运行的守护无法操作管理员窗口（UIPI）。
- 某些 GPU 绘制的窗口 PrintWindow 回黑图；后台截图会在结果里说明。
- 低级钩子回调超时会被系统静默摘除：humanhook 定时比对 GetLastInputInfo 并重装。
- 独占全屏程序可能盖住置顶窗口（包括指示器）；远程桌面 / 锁屏下指示器行为未验证。
