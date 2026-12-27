# 验证：Windows 操作提示浮层（功能二）与平滑移动鼠标

适用：Windows 10 / 11；Linux X11 桌面见文末。Linux Wayland、iPhone 是空实现（`NullBackend`），安卓见 VERIFY-android-musedive。
状态：单元测试（mock）已通过；Win32 部分在开发沙盒（无 Windows）里无法运行，下表结果栏全部为「未验证」，需在真机上执行。

## 设计要点

### 结构
- `musegadget/indicator.py`：平台无关的逻辑和接口。后端接口 `show(text)` / `hide()` / `set_enabled(bool)` / `state()` / `capture_guard()`；Linux、安卓、iPhone 用 `NullBackend`（全空）。
- `musegadget/platforms/windows/indicator_win.py`：Windows 后端。守护进程一侧 `WindowsIndicator`；浮层本身是独立子进程 `python -m musegadget.platforms.windows.indicator_win --parent <守护 PID>`，纯 ctypes，无新依赖（numpy 已是依赖）。
- 设置：状态目录 `options.json`（`musegadget/options.py`，扁平键 `"indicator.enabled"` 默认 true、`"mouse.smooth"` 默认 false），按文件修改时间重读，控制中心改了即时生效。

### 何时显示
- `Executor._run_command` 对每个动作命令（`outcome.is_action`）调 `indicator.begin()` / `end()`（`finally`，异常也会结束）。只读命令（`screen.capture`、`ui.tree`、`ui.find`、`ui.act get_text`、`browser.tabs list` 等）不进入。
- 浮层在该动作第一次 `outcome.sending()`（真正发输入之前）时出现或换字；被拦截规则、有人在用、参数错误拒绝的动作什么都不显示。
- 最后一个进行中的动作结束后启动 2 秒计时器再隐藏；期间新的动作取消计时器，所以连续动作不闪。同一段文字不重复发送、不重绘。
- 文案由执行层生成：命令 + 目标（控件 name / find_text / ref、窗口标题、应用名取文件名、网址只取域名），最长 32 字截断。输入类（`ui.act type/set_value`、`input.keyboard text`、`input.post text`、`browser.input text`）只显示「输入文本（N 字）」；`keys` 只在全是快捷键 / 命名键（ctrl+s、enter）时显示键名，可能拼出文字的单字母键只显示「按键（N 次）」；`clipboard.set` 不显示内容。

### 子进程与降级
- 守护经 stdin 发 JSON 行：`show {title,text}` / `hide`（约 0.2 秒淡出）/ `hide_now {seq}`（立即隐藏并回 `ack`）/ `restore` / `quit`。子进程 stdout 回 `ready {capture_excluded, build}`、`ack`、`error`。
- 子进程在 stdin 关闭或父进程结束（`OpenProcess(SYNCHRONIZE)` + `WaitForSingleObject`）时自行退出。
- 首次显示时才启动子进程；`indicator.enabled=false` 时从不创建（不启动进程、不建窗口）。运行时关闭（`device.indicator` 或控制中心）会让子进程退出。
- 子进程死掉：下次发送时自动重启并补发当前文字，10 分钟内最多 3 次；超过后停用，`device.health.indicator` 报 `degraded` 及原因。任何浮层异常都被捕获，不影响命令结果。

### 窗口
- `WS_POPUP` + `WS_EX_TOPMOST | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE`；只用 `SWP_NOACTIVATE` / `SW_SHOWNOACTIVATE` 显示；`WM_NCHITTEST` 返回 `HTTRANSPARENT`、`WM_MOUSEACTIVATE` 返回 `MA_NOACTIVATE`。每次 show 都 `SetWindowPos(HWND_TOPMOST, NOMOVE|NOSIZE|NOACTIVATE)` 重申置顶。
- 截图排除：窗口创建后、首次显示前，在 build ≥ 19041 上 `SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE=0x11)` 并用 `GetWindowDisplayAffinity` 读回确认为 0x11。设置失败、读回不符或系统更老 → 不设置（避免 WDA_MONITOR 黑块），`ready.capture_excluded=false`，守护在每次 `screen.capture` 取图前发 `hide_now` 等 ack（最多 0.5 秒）+ 0.05 秒，取图后 `restore`；health 报 `degraded`（`capture: hidden_while_capturing`）。
- 绘制：GDI 把白字画进 32 位自顶向下 DIB（`ANTIALIASED_QUALITY`，黑底白字得到覆盖率），再用 numpy 的 `compose()` 画圆角深色底（不透明度 0.86）、蓝色圆点、把文字覆盖率合成并预乘 alpha（GDI 写的 alpha 为 0，全部由我们重算），`UpdateLayeredWindow(ULW_ALPHA)` 上屏。只在文字、显示器或 DPI 变化时重绘；无帧循环；隐藏淡出用 8 步 25 ms 的定时器，只改 `SourceConstantAlpha`。
- DPI：进程级 Per-Monitor v2（失败退回 `SetProcessDpiAwareness(2)`）；字号、边距按目标显示器 `GetDpiForMonitor` 缩放。
- 全屏边框：四个同类名的细条窗口（`MuseGadgetIndicator`，同样置顶/穿透/不抢焦点/截图排除），贴在该显示器 `rcMonitor`（含任务栏）四边，七彩发光边（实线 3、渐隐 18 逻辑像素），颜色约 4 秒绕屏幕流动一圈（显示时每 50 ms 重画细条，隐藏时停）；卡片窗口在最上面；淡出、hide_now、restore 五个窗口一起。
- 位置：`MonitorFromWindow(GetForegroundWindow(), MONITOR_DEFAULTTOPRIMARY)` 的工作区（`rcWork`，避开任务栏）右下角，边距 16 逻辑像素；无前台窗口时主显示器。`WM_DISPLAYCHANGE`、`WM_SETTINGCHANGE(SPI_SETWORKAREA)`、`WM_DPICHANGED` 时重新绘制并定位。
- 标记：固定类名 `MuseGadgetIndicator` + 窗口属性 `SetPropW("MuseGadgetIndicator")`。`winmgr.list_windows`（focusguard 用的窗口表）、`winmgr.visible_top_levels`（点击后找新弹窗）、`winmgr.window_at`、`winmgr.foreground_info`、`uia._window_hwnd`（ui.tree / ui.find 的前台窗口）都排除它。人类干扰判定只看键鼠钩子，浮层不产生输入，不会被算作人。

### 平滑移动鼠标
- `options.json` 的 `"mouse.smooth"`（默认关；控制中心「设置 › 操作提示」开关）。开时，点击前光标从当前位置约 0.2 秒分步（缓动曲线）移到目标，而不是瞬移；不增加任何确认等待。
- 作用于 `ui.act` 的鼠标点击（`uia._mouse_click`，原来的 `SetCursorPos` 直接定位）和 `input.mouse` 的点击 / 移动 / 拖动起点 / 滚动定位（`raw_input.send_mouse`，paced 时）。`input.sequence` 不受影响（保持即时）。
- 每一步 `SetCursorPos` 都包在 `humaninput.injecting()` 里，整个滑动期间不会被当作人类输入，不触发 `human_interference`。最后一步落在目标点，之后照旧检查光标位置再点击。

## 真机验证步骤

准备：Windows 10 2004+ 或 Windows 11，守护进程运行中（建议前台启动以看日志），记事本打开。

| # | 步骤 | 预期 | 结果 |
|---|------|------|------|
| 1 | `ui.act {"find_text": "文件"}`（记事本里，或任一 `ui.click` 类动作） | 前台窗口所在显示器右下角整屏四周亮起七彩流动发光边框，右下角出现「Muse 正在操作 / 点击『文件』」卡片；约 2 秒后一起淡出 | 未验证 |
| 2 | 连续发 3 个 `input.keyboard {"keys": "right"}`，间隔 <1 秒 | 浮层持续显示不闪，最后一个结束 2 秒后消失 | 未验证 |
| 3 | `input.keyboard {"text": "hello 世界"}` | 浮层显示「输入文本（8 字）」，看不到输入内容 | 未验证 |
| 4 | 浮层显示期间 `screen.capture`（再用 `monitor=1` 和 `window=` 各一次） | 截图里没有浮层；`device.health.indicator.capture` 为 `excluded` | 未验证 |
| 5 | 浮层显示期间按 Alt-Tab、Win-Tab | 列表里没有浮层 | 未验证 |
| 6 | 浮层显示期间检查前台窗口：`device.guide` 的 capabilities 前台窗口 / `ui.tree`（无 window 参数） | 前台仍是记事本，焦点不丢；随后 `input.keyboard text` 正常打进记事本（无 focus_changed） | 未验证 |
| 7 | 把记事本拖到浮层所在位置，点击浮层覆盖的区域 | 点击穿透到下面的窗口 | 未验证 |
| 8 | 浮层显示期间 `screen.capture`（仅只读命令）后不再发动作 | 只读命令不会让浮层出现或延长 | 未验证 |
| 9 | 多显示器：把记事本放到副屏，再做一次点击 | 浮层出现在副屏右下角；拔插 / 改分辨率后再点击，位置仍正确 | 未验证 |
| 10 | 150% / 200% 缩放的显示器上 | 文字清晰不模糊，大小随缩放 | 未验证 |
| 11 | `device.indicator {"enabled": false}` 后再点击 | 返回 `{"enabled": false, "state": "off"}`；不出现浮层，任务管理器里没有 `indicator_win` 的 python 子进程 | 未验证 |
| 12 | 控制中心「设置 › 操作提示」打开浮层开关后点击 | 浮层恢复，无需重启守护 | 未验证 |
| 13 | 任务管理器结束浮层子进程后再点击 | 浮层自动恢复；连杀 4 次后 `device.health.indicator.state` 为 `degraded`，命令照常成功 | 未验证 |
| 14 | 结束守护进程 | 浮层子进程随之退出 | 未验证 |
| 15 | Windows 10 1909 或更早（若有） | 截图前浮层临时隐藏、截图后恢复；health 为 `degraded`、`capture: hidden_while_capturing` | 未验证 |
| 16 | 控制中心打开「平滑移动鼠标」，`ui.act` 点击远处按钮 | 光标约 0.2 秒滑过去再点击；结果 `outcome` 为 `done`，不是 `human_interference` | 未验证 |
| 17 | 同上，`input.mouse {"action": "click", "x": .., "y": ..}` | 同样平滑移动后点击 | 未验证 |
| 18 | 关闭平滑移动后再点击 | 光标瞬移（原行为） | 未验证 |
| 19 | 全屏游戏 / 视频、其他置顶窗口在前时点击 | 浮层仍在最上层（每次 show 重申置顶）；记录实际表现 | 未验证 |
| 20 | 远程桌面会话、锁屏后解锁 | 记录实际表现 | 未验证 |
| 21 | 边框显示时：截图、点击边框处的按钮、全屏视频 / 任务栏、任务管理器看 CPU | 截图里没有边框；点击穿透；边框盖住任务栏边缘但不挡操作；颜色流动顺滑，CPU 占用低 | 未验证 |

## 已知限制

- Win32 代码（窗口、绘制、DPI、截图排除、父进程监视）只在沙盒里用 mock 测了逻辑和像素合成，没有在 Windows 上跑过；第一次真机运行可能需要修 ctypes 细节。
- 截图排除只对走 Windows 截图管线的程序有效（DXGI 桌面复制、GDI、mss）；第三方录屏 / 共享软件行为各异。
- 独占全屏程序、其他 `TOPMOST` 窗口可能盖住浮层；每次 show 会重申置顶，但不保证在所有全屏模式下可见。
- 远程桌面、锁屏、安全桌面（UAC）下行为未知。
- 以管理员运行的窗口前，普通权限守护的浮层仍可显示（置顶不受完整性级别限制），但未验证。
- 降级模式（老系统）下，截图会多约 0.05～0.5 秒，浮层在截图瞬间消失又出现。
- 浮层子进程需要和守护同一个 Python（用 `python.exe` 无控制台启动），首次显示约有几百毫秒启动延迟（加载 numpy），首个动作可能看不到浮层直到它就绪。
- Linux、安卓、iPhone 只有空接口。
- 平滑移动不作用于 `input.sequence`、`input.post`、拖动中途路径（拖动本身已有插值）。

## 单元测试

`tests/test_indicator.py`、`tests/test_smooth_mouse.py`（mock，沙盒 Linux 上运行）：显示/2 秒隐藏/连续不闪/只读不触发/拒绝不显示/输入文本不泄露/关闭时不创建后端/运行时开关/后端异常降级/子进程协议、重启上限、旧系统截图隐藏/像素合成预乘 alpha/布局随 DPI/窗口样式位；平滑移动步数、时长、终点、每步在 `injecting()` 内；Windows guide 字节上限。


## Linux X11 桌面（2026-12-27）

- 后端 `musegadget/platforms/linux/xindicator.py`，与 Windows 同一套画法（`musegadget/indicator_draw.py`）：底部居中一行胶囊「Muse 正在操作 · …」+ 四边七彩光，逻辑（何时显示/隐藏、文案）完全相同。
- 独立线程 + 自己的 X 连接（`xsession.open_private`）；override-redirect 窗口，不进窗口列表、不抢焦点，每秒重新置顶；XShape 输入区域为空，点击穿透。
- 有合成器（`_NET_WM_CM_S0` 有主人）用 32 位 ARGB 半透明；没有就用 bounding shape 只留实心部分。
- X 不能把窗口排除出截图：`capture_guard` 在每次 screen.capture 前隐藏、截完再显示（health `capture=hidden_while_capturing`）。
- Wayland 不显示（普通客户端无法置顶全屏覆盖）。
- 沙盒 Xvfb 已验：无合成器 / xcompmgr 两种都画出胶囊和边框；指针下的窗口是根窗口（点击穿透）；capture_guard 内截图无浮层。真实桌面（GNOME on Xorg、KDE X11、xrdp）结果：未验证。
