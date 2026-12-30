# macOS 平台开发文档

## 模块
- `macsession.py`：按需加载 pyobjc（Quartz / AppKit / ApplicationServices）、权限检测（辅助功能、录屏）、显示器列表（全局坐标，单位是点）、`osascript` 封装、`MacError`。
- `mwindows.py`：ui.windows / ui.window。列表来自 `CGWindowListCopyWindowInfo`（前到后、只取 layer 0）；动作走 System Events（AXRaise、AXMinimized、关闭按钮、位置大小）。最小化窗口不在列表里，`restore` 会按标题在所有程序里找。`TARGET` 和打字/点击前台检查与 Windows、Linux 一致。
- `mscreen.py`：screen.capture，mss 截取指定区域；Retina 图先缩到「点」，所以 scale/origin 直接喂给 input.mouse。
- `minput.py`：input.mouse / input.keyboard，CGEvent 发到 HID tap；文字用 `CGEventKeyboardSetUnicodeString`（任何语言、不受键盘布局影响）；媒体键用 NSEvent systemDefined。组合键名：cmd（command/super/win/meta）、option（alt/opt）、ctrl、shift、fn。
- `mapps.py`：app.start，`open -a` / `open` / 直接运行命令行程序，等前台窗口变化。
- `msteps.py`：input.sequence / routine.* 的 Mac 执行器（`MacRunner`，键名转 macOS 键码，结束时松开所有按住的键和按钮）。
- `mwatch.py`：触发器用的窗口查找、窗口事件、剪贴板（`NSPasteboard.changeCount`）、区域/图片截取。
- `maccess.py`：ui.tree / ui.find / ui.act / ui.wait / ui.element_at，AXUIElement 控件树；ref 记住 pid + 从窗口起的子节点下标路径，角色、名字或位置（>8 点）变了就判为过期（stale_ok 可强行用）。也给触发器的 element 条件和 observe 的文字快照用。
- `mpost.py`：input.post，`CGEventPostToPid` 发给目标程序，不切前台、不动真实鼠标；verify 比较窗口截图前后。很多程序在后台不响应鼠标事件，键盘和文字一般可以。
- `mobserve.py`：input.sequence 的 observe（区域截图直到画面稳定，返回变化区域图片和新出现的控件文字）。
- `mindicator.py`：device.indicator 浮层，子进程里的无边框 NSWindow（状态栏层级、点击穿透、所有桌面空间、NSWindowSharingNone 不进截图）。
- `mble.py` / `mpair.py`：Mac 自带蓝牙（CoreBluetooth 外设模式）配对。
- `mhuman.py`：人类输入感知，轮询 `CGEventSourceSecondsSinceLastEventType`，Muse 自己发送的输入窗口内忽略。

## 和其它平台的接线
- `host.MACOS`、`host.name() == "macos"`；`link_client` 默认型号 `muse-gadget-macos` / `Mac`。
- `executor.MACOS_SPECS` / `MACOS_DESKTOP_SPECS`，`command_specs(..., macos=)`、`handlers(..., macos=)`；`Executor(macos=)`，有图形会话且装了 pyobjc 时 `desktop=True`。
- `config.default_state_dir()`：`~/Library/Application Support/MuseGadget`（以登录用户运行，不是 root）。
- `events.PollWatch`：mac 没有 inotify，文件触发器用轮询对比。
- `clipboard`：pbcopy / pbpaste。
- `device_guide.MAC_GUIDE`；`device.health` 里 `mac_desktop` 给出权限状态，`_mac_facts` 读 sysctl。
- `winpair.py`：mac 走 libusb（和 Windows 一样的 pyusb 路径），需要 USB 蓝牙适配器和 sudo。

## 控制面板（Muse Gadget.app 的窗口）
- `macos/app/dashboard.py`：原生 AppKit 窗口，功能、文字和 Windows 的 `windows/Muse-Gadget-Gui.cpp` 一致。侧栏四页：
  - **设备总览**：主题色渐变的状态卡（守护进程状态、在线账号数、键鼠控制者；启动/停止、重启、刷新；网络代理 + 测速 + 中转、守护进程 PID + 已运行时长、最近心跳），账号卡（主账号/辅助账号、备注、实时在线），每个账号的最近命令，**权限**卡（录屏与系统录音、辅助功能、蓝牙的实时状态，「请求」和「打开设置」分别打开 `x-apple.systempreferences:…Privacy_ScreenCapture / Privacy_Accessibility / Privacy_Bluetooth`，显示 `macsession.permission_owner()`），对话预览。
  - **对话**：`ai-chat.json` 里本机账号之间的消息，会话列表（全部 + 每对账号）、全部里按账号筛选、未读数（`ui-theme.ini` 的 `[chat] seen:<key>`，和 Windows 同一规则）、「以下为新消息」、清空、返回。
  - **账号管理**：配对主账号 / 添加账号（Mac 自带蓝牙，`menubar.App.begin_pairing` → `mpair.PairingRun`，输出流到窗口底部的输出面板，手机要求确认时点「确认配对」），导入配对（多选文件）/ 粘贴导入 / 导出配对（可选导出后本机停用），删除账号（主账号自动交给下一个），账号备注，设置主账号，修改设备名称。导入导出删除都走 `musegadget.transfer`。
  - **设置**：外观（深色/浅色/跟随系统 + 紫蓝粉红橙绿棕石墨，存 `ui-theme.ini`），启动方式（launchd 用户代理安装/卸载、终端里前台启动），网络代理与中转（`proxy.txt` / `relay.txt`，校验和提示文字与 Windows 相同，含 Cloudflare Worker 部署说明与复制代码），操作提示（`options.json` 的 indicator.enabled、mouse.smooth、feedback.chat），日志与文件（运行日志 `windaemon.log`、操作日志 `gui-actions.log`、状态目录、命令目录），高级（终端里打开 `muse-gadget-mac.sh` 数字菜单、退出）。
- `macos/app/dashboard_state.py`：不依赖 AppKit 的部分——读状态目录（`control-status.json`、`daemon-status.json`、`ai-chat.json`、`muse.json`、`notes.json`、`primary.txt`），状态文字、时长、代理标签、账号角色、对话会话和未读、各表单校验和中文提示、写文件。Linux 上由 `tests/test_mac_dashboard.py` 测试（窗口本身用假 AppKit 把每一页画一遍）。
- 状态每 2 秒在后台线程读一次，主线程重画；有待定操作或配对中时 0.7 秒一次。启动/停止/重启守护进程在后台线程执行，输出和随后 20 秒的 `windaemon.log` / `app-daemon.log` / `launchd.log` 新行显示在输出面板，同时记到操作日志。
- 打开方式：菜单栏「打开控制面板」；从 Finder / 程序坞打开 app 时自动打开（`launcher.py` 无参数；`--menubar` 只启动菜单栏）；app 已在运行时再点程序坞图标也会打开（给 rumps 的 delegate 加 `applicationShouldHandleReopen:hasVisibleWindows:`）。窗口打开时 app 出现在程序坞（`NSApplicationActivationPolicyRegular`），关掉窗口回到只在菜单栏（Accessory）。
- 和 Windows 不同、刻意没做的：计划任务/管理员自启 → launchd 用户代理；Zadig / WinUSB / 恢复蓝牙驱动 → 不需要（CoreBluetooth）；远程桌面切换、管理员前台启动 → 没有对应概念；HCI Reset 选项 → Mac 自带蓝牙没有。代理和中转在一个表单里上下排列（Windows 是两个标签页）。

## 构建与安装
- 菜单：`muse-gadget-mac.sh`（编号和 Linux 菜单一致；10 = launchd 用户代理 `~/Library/LaunchAgents/com.musegadget.daemon.plist`）。App 用自己的 `com.musegadget.hub.daemon`，装登录自启时会移除脚本版的；两者不要同时开。
- 环境变量：`MUSEGADGET_MAC_IME=switch|paste|off`（输入法开着时打字的方式），`MUSEGADGET_MAC_INDICATOR_HIDE=always|never`（截图时是否临时隐藏指示器；默认 macOS 15 起隐藏并改为静止边框）。
- 发版：mac 用 linux zip（`muse-gadget-mac.sh` 也打进 linux zip）。

## 测试
- `tests/test_macos.py` 用假 Quartz/AppKit 模块在任何系统上跑；`python -m pytest tests/test_macos.py -q`。
- `tests/test_mac_dashboard.py`：控制面板的数据、校验、菜单栏新菜单项，和用假 AppKit 画出的每一页。CI 的 macOS 任务在真 pyobjc 环境里导入这三个模块；窗口本身（`dashboard._classes()` 之后的 AppKit 调用）还没在真机上跑过。

## 和 Windows/Linux 的差别
- 命令都有了。screen.ocr / find_image 用同一套 OCR、模板匹配；browser.* 在 /Applications 和 ~/Applications 找 Chrome、Edge、Chromium、Brave。
- 没在真机上验证过（开发环境没有 Mac）：CoreBluetooth 配对、AX 动作、后台输入的实际兼容性要实机确认。

## 已知坑
- 必须给「终端」或运行守护进程的 python 勾选「辅助功能」和「录屏与系统录音」，否则键鼠事件被系统丢弃、截图只有壁纸、窗口标题为空。改完要重启守护进程。
- Mac 自带蓝牙控制器不能被 libusb 接管；配对用外接 USB 适配器，先 `sudo nvram bluetoothHostControllerSwitchBehavior=never` 再拔插。或在别的设备配对后导入。
- 锁屏时无法截屏和输入。
