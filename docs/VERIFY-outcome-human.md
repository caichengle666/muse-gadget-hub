# 验证：动作结果三态 outcome（功能一）与人类干扰感知（功能三）

适用：Windows、Linux（X11 / Wayland）、安卓。iPhone 见 `docs/VERIFY-outcome-human-ios.md`。
Windows 1～11 已由用户在真机上执行（2026-12-26，Windows 11，v0.2.17rc1），结果见表；其余平台的结果栏仍为「未验证」。单元测试（mock）已通过，见文末。

## 设计要点

### outcome
- 共用模块 `musegadget/outcome.py`：常量、`make` / `worst` / `apply` / `sequence_outcome`、动作命令清单 `ACTION_COMMANDS`。
- 所有动作命令都经过 `Executor._run_command`：动作命令一律在 `outcome.tracking()` 里运行，返回前 `outcome.apply()`，成功结果写进 payload，失败结果写在 `ok`/`error` 旁边并在 `error` 末尾附 `[outcome 状态: 原因]`。没有其他返回路径（链路的 `device.guide` 不是动作）。
- 「是否已发出」由发送点决定：每个真正发输入或改设备的地方，在发之前调用 `outcome.sending()`（标记当前线程的 tracker，嵌套时向上传递）。出错时没有标记 → `not_sent`；有标记 → `unknown`。异常可用 `outcome_state` 自己声明（例如 UIA Invoke 辅助线程确认「没点到」、ShellExecuteEx 失败、无窗口管理器）。
- 原因码按异常的 `outcome_reason` 属性，否则按错误文字归类（`ref_stale`、`focus_changed`、`invalid_params`、`not_found`、`unsupported`、`permission` 等）；状态本身不靠文字猜。
- 不加任何新的等待、截图、读树：只用已有的确认——`observe`（调用方要了才有）、打字/写值回读 `verified`、`input.post` 的 `verify`（`window_changed`）、`app.start` 已有的等窗口。没要确认的动作发出即 `done` + `outcome_reason="sent"`（已发出、未确认）。
- `input.sequence`：`Runner.run` 给每步一个结果（`step_outcomes`）：准备阶段（window / expect / ref）失败 → `not_sent`；发送后失败 → `unknown`；未执行的步骤 → `not_sent`（`not_run`，或因有人操作为 `human_interference`）。整批取最差一步；`not_sent` 时 `outcome_stopped_at` 标明停在第几步。`observe` 无变化 → `unknown` + `no_change`。
- 不重放：链路已有按请求 id 的结果缓存（重发只回原结果）。新增：动作命令的 id 另外记 24 小时（4096 条），结果过期后重发 → 不执行，回 `unknown` + `replay_refused`；运行被中断（取消/异常）的动作记为 `unknown` + `connection_lost`，重发不再执行。`service.py` 没有命令重放；X11 连接断开不重试、浏览器只在 session 不存在（未执行）时重发。

### human_input
- 共用模块 `musegadget/humaninput.py`：平台来源在自己的线程里对每次真人输入调用 `note_human()`；动作前检查 `interference()` 只读内存时间戳和线程标志（无系统调用）。
- `active` = 最近 3 秒有真人输入；`device.health.human_input = {active, last_input_age_ms, source, available, note?, exempt?}`。
- 动作命令（`input.post` 除外）在执行前若 active → `not_sent` + `human_interference` + `last_input_age_ms`，什么都不发。`force=true` 放行（各动作 spec 已加 `force`；`browser.input` 原有的 `force` 同时覆盖）。
- `input.sequence` / `routine.run` 运行中每步前检查（expect 等待后再查一次），有人操作即停，已执行步骤按实际结果，未执行步骤 `not_sent` + `human_interference`。触发器（trigger）的步骤不在命令里，不受影响。
- 事件：真人输入从无到有（距上次输入 ≥3 秒）时上报 `human_input_started`，持续输入最多每 10 秒再报一次；只在 Muse 最近 60 秒在这台设备上执行过动作时才报（否则人自己用电脑会刷屏），发给最近一次动作所属账号（`notify` 通道，独立线程发送），同时写入设备日志（`windaemon.log` / 安卓 App 日志，`human_input_started (...) -> account ...`）。
- 豁免接口：`humaninput.exempt(reason)`（上下文）与 `exempt_for(seconds, reason)`，供以后「等用户输入密码」等场景放行。
- 关闭：环境变量 `MUSEGADGET_HUMAN_INPUT=0`（source=`off`，从不拦截）。
- 各平台来源（`source`）：
  - Windows `windows_ll_hooks`：专用线程 + 消息循环装 WH_MOUSE_LL / WH_KEYBOARD_LL；Muse 的所有 SendInput 在 dwExtraInfo 填魔数 `0x4D555345`（"MUSE"），`keybd_event` 也带；SetCursorPos 不带标记，用「正在注入」时间窗排除。定时器每秒比对 GetLastInputInfo，发现钩子漏掉的输入（钩子被系统摘除）就计入并重装。装不上钩子时退回 `windows_last_input_info`（轮询 GetLastInputInfo，减去 Muse 自己发送的时间窗）。
  - Linux X11 `x11_xinput2`：私有 X 连接，根窗口选 XI2 Raw 事件（按键、按钮、移动），按 sourceid 区分：非 XTEST 设备一律算人；XTEST 设备只在 Muse 没在发送时算人（x11vnc 的远程用户走 XTEST）。没有 XI2 时用 MIT-SCREEN-SAVER 空闲时间轮询（`x11_idle_time`）。会话未就绪时每 10 秒重试。
  - Linux Wayland `wayland_evdev`：以 root 读 `/dev/input/event*`，只看键盘、鼠标、触摸板、触摸屏（排除加速度计等），排除 Muse 自己的 uinput 设备（"Muse Gadget virtual …"），每 5 秒重扫热插拔。
  - 安卓 `accessibility_events`（近似）：无障碍服务拿不到原始触摸；`HumanInput.kt` 把点击、长按、文本变化、前台 App 切换算作真人信号，Muse 动作期间及之后 1.5 秒、本 App 自己的事件除外。Python 线程经桥 `human` 读取（Muse 活跃时每 0.25 秒，否则每 1 秒）。
- Kotlin：桥对动作 op（gesture/fingers/act/type/key/launch/clipboard_set）记录「是否已作用到屏幕」（`HumanInput.markActed()` 放在校验之后、执行之前），失败时回 `acted`，Python 据此判 `not_sent` / `unknown`；无障碍配置新增 `typeViewClicked|typeViewLongClicked|typeViewTextChanged` 事件。

## grep 验收：动作命令与返回路径

所有动作命令（`outcome.ACTION_COMMANDS`）都经 `Executor._run_command` → `outcome.apply`，测试 `tests/test_outcome.py::test_every_action_path_carries_an_outcome` 对三个平台的每条动作命令逐一验证下列路径都有 outcome：成功（done）、发出后出错（unknown）、发出前出错（not_sent）、意外异常（not_sent / internal_error）、结果过大（done，`error` 说明过大）、有人在用（not_sent / human_interference，`input.post` 除外）；并确认 spec 带 `force`。

| 命令 | Windows | Linux | 安卓 | 发送点（`outcome.sending()`） | 已有确认 |
|---|---|---|---|---|---|
| `ui.act`（除 `get_text`） | ✓ | ✓ | ✓ | Win: `uia_actions._do` 各模式调用前、`_invoke`、`_click`、`_focus`、`_set_value/_set_range`、`uia._send_input/_mouse_click`；Linux: `xatspi._do` 校验之后；安卓: 桥 `act`（Kotlin 校验节点后标记） | `verified`（写值/打字回读） |
| `ui.window` | ✓ | ✓ | — | Win: `winmgr.ui_window` 校验后、`focus()`；Linux: `xwindows.window` 选中窗口后 | — |
| `input.mouse` | ✓ | ✓ | — | Win: `uia._send_input`、`uia._mouse_click`；Linux: `xinput._move/_button`、Wayland `seat._emit_ptr` | — |
| `input.keyboard` | ✓ | ✓ | ✓ | Win: `uia._send_input`；Linux: `xinput._Keyboard._fake`、`release_modifiers`、`seat._emit_key`、粘贴前；安卓: 桥 `type`/`key` | — |
| `input.touch` | — | — | ✓ | 桥 `gesture`/`fingers` | — |
| `input.post` | ✓ | X11 ✓ | — | Win: `background._post`、`post_text`；Linux: `xpost._send` | `verify` → `window_changed` |
| `input.sequence` | ✓ | ✓ | ✓ | 同上各发送点；每步独立 tracker | `observe` |
| `routine.run` | ✓ | ✓ | ✓ | 同 `input.sequence` | `observe` |
| `app.start` | ✓ | ✓ | ✓ | Win: `apps.app_start` 启动前；Linux: `xapps.app_start`；安卓: 桥 `launch` | 窗口出现 → `confirmed`（Windows） |
| `clipboard.set` | ✓ | ✓ | ✓ | `clipboard.clipboard_set`；安卓: 桥 `clipboard_set` | — |
| `browser.start/navigate/input/eval/dialog/tabs(非 list)` | ✓ | ✓ | — | `browser.Conn.send` 对 `Input.*`、`Page.navigate/reload/navigateToHistoryEntry/handleJavaScriptDialog`、`Target.create/close/activateTarget`；`eval_js` 执行前；`_spawn` 启动浏览器前 | — |

只读命令（`ui.tree`、`ui.find`、`ui.wait`、`ui.element_at`、`ui.windows`、`screen.*`、`device.*`、`browser.screenshot`、`browser.tabs list`、`ui.act get_text`）不带 outcome。

## 真机验证步骤

| # | 平台 | 步骤 | 预期 | 结果 |
|---|---|---|---|---|
| 1 | Windows | `input.mouse {action:"click", ref:<旧 ref>}`，先让界面变化使 ref 过期 | `ok=false`，`outcome=not_sent`，`outcome_reason=ref_stale`，鼠标不动 | ✓ 2026-12-26 Win11 v0.2.17rc1：`not_sent` + `ref_stale` |
| 2 | Windows | 记事本在前台后切到别的窗口，`input.keyboard {text:"x"}` | `not_sent` + `focus_changed`，没有打字 | ✓ 2026-12-26 Win11 v0.2.17rc1：`not_sent` + `focus_changed` |
| 3 | Windows | `input.sequence` 点一个不会改变画面的位置并带 `observe` | `outcome=unknown`，`no_change` | 未验证（2026-12-26 真机上屏幕一直在变，环境原因，没测成） |
| 4 | Windows | Muse 连续执行 `input.sequence`（多步 wait+click）时，人动一下鼠标 | 序列停在下一步，`step_outcomes` 后续为 `not_sent/human_interference`；Muse 收到 `human_input_started`，设备日志有同名一行 | ✓ 2026-12-26 Win11 v0.2.17rc1：人动鼠标后序列停下，`human_interference`，收到 `human_input_started` 事件 |
| 5 | Windows | 人动鼠标后 1 秒内发 `input.mouse` | `not_sent` + `human_interference` + `last_input_age_ms`；`device.health.human_input.active=true`，`source=windows_ll_hooks` | ✓ 2026-12-26 Win11 v0.2.17rc1 |
| 6 | Windows | 人停手 3 秒后再发同一命令 | 正常执行，`done/sent` | ✓ 2026-12-26 Win11 v0.2.17rc1：停手 3 秒后恢复执行 |
| 7 | Windows | 人在动时发 `input.mouse {…, force:true}` | 执行 | ✓ 2026-12-26 Win11 v0.2.17rc1：`force` 照常执行 |
| 8 | Windows | Muse 自己连续点击/打字 20 秒，人不碰 | `human_input.active` 始终 false，无 `human_input_started` | ✓ 2026-12-26 Win11 v0.2.17rc1：Muse 自己的输入不误报，`source=windows_ll_hooks` |
| 9 | Windows | 锁屏 → 输密码解锁 → 等 3 秒 | 最多 3 秒 active，之后 false；无持续干扰 | ✓ 2026-12-26 Win11 v0.2.17rc1：锁屏/解锁最多 3 秒 active |
| 10 | Windows | 远程桌面连接/断开（会话保持） | 连接时最多一次边沿，3 秒后恢复 | 未验证（远程桌面未测） |
| 11 | Windows | 显示/隐藏 Muse 指示器、`ui.window focus`、`screen.capture` | 不触发 active | 未验证（Muse 指示器未实现，无法测） |
| 12 | Linux X11（本地或 xrdp） | 重复 4～8 | 同上，`source=x11_xinput2` | 未验证 |
| 13 | Linux X11 + x11vnc | 通过 VNC 动鼠标 | 计为真人（XTEST 但非 Muse 发送期间） | 未验证 |
| 14 | Linux Wayland（GNOME/KDE，root） | 重复 4～8 | `source=wayland_evdev`；Muse 的 uinput 输入不触发 | 未验证 |
| 15 | 安卓 | Muse 执行 `input.sequence`（多步点按）时，人点一下屏幕上的按钮 / 切换 App | 序列停下，`human_interference`；`source=accessibility_events` | 未验证 |
| 16 | 安卓 | `ui.act {ref:<过期>}` | `not_sent` + `ref_stale`（桥回 `acted=false`） | 未验证 |
| 17 | 安卓 | Muse 自己点按、打字、打开 App | 不触发 active | 未验证 |
| 18 | 任意 | 动作执行中断网，重连后 Muse 重发同一请求 | 返回原结果；不再执行第二次 | 未验证 |

## 已知限制
- `done` + `sent` 只表示已发出，没有确认；需要确认时调用方要 `observe`（或用回读型动作）。
- 原因码部分靠错误文字归类，个别错误可能落到通用 `refused`；状态（not_sent/unknown）不受影响。
- `input.sequence` 整批 `not_sent` 表示「停在第 N 步、后面未执行」，前面的步骤已经执行（按规格）；看 `step_outcomes`。
- 一步带 `repeat` 时中途停下，该步为 `unknown`（部分已发出），`outcome_detail` 写明发了几次。
- 安卓只能近似：看不到纯滑动、未点到控件的触摸、锁屏上的操作；App 自己跳转到另一个 App 会被当成人切换。Muse 动作结束后 1.5 秒内的人工操作会被忽略。空闲时最多 1 秒才读到一次状态，Muse 刚开始操作的第一条命令可能没看到 1 秒内的人工点按。
- Windows：低级钩子在 Python 线程里，系统若因回调超时摘除钩子，靠每秒的 GetLastInputInfo 比对发现并重装，期间最长约 1 秒漏检。其他软件注入的输入（AutoHotkey、远控软件）算作真人。安全桌面（锁屏、UAC）上的输入钩子看不到，只可能由比对计入一次。
- Linux X11：没有 XI2 时用空闲时间轮询（0.25 秒），与 Muse 自己发送时间重叠的真人输入会被当成 Muse 的。Wayland 需要 root 读 `/dev/input`；非 root 时 `available=false`，不拦截。
- `human_input_started` 走 Muse 聊天消息通道并写设备日志，只在 Muse 最近 60 秒操作过本机时发送。
- 触发器（`trigger.start` 的 steps）不因真人输入停下（不在命令里）；所有者自定义命令（drop-in）不带 outcome。
- Kotlin 改动只经 CI 编译，未在真机运行。

## 测试
- `tests/test_outcome.py`、`tests/test_humaninput.py`（mock，断言 not_sent 路径不调用任何输入 API；含每命令每路径验收、<1 ms 开销基准）。
