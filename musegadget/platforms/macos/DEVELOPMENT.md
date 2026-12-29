# macOS 平台开发文档

## 模块
- `macsession.py`：按需加载 pyobjc（Quartz / AppKit / ApplicationServices）、权限检测（辅助功能、录屏）、显示器列表（全局坐标，单位是点）、`osascript` 封装、`MacError`。
- `mwindows.py`：ui.windows / ui.window。列表来自 `CGWindowListCopyWindowInfo`（前到后、只取 layer 0）；动作走 System Events（AXRaise、AXMinimized、关闭按钮、位置大小）。最小化窗口不在列表里，`restore` 会按标题在所有程序里找。`TARGET` 和打字/点击前台检查与 Windows、Linux 一致。
- `mscreen.py`：screen.capture，mss 截取指定区域；Retina 图先缩到「点」，所以 scale/origin 直接喂给 input.mouse。
- `minput.py`：input.mouse / input.keyboard，CGEvent 发到 HID tap；文字用 `CGEventKeyboardSetUnicodeString`（任何语言、不受键盘布局影响）；媒体键用 NSEvent systemDefined。组合键名：cmd（command/super/win/meta）、option（alt/opt）、ctrl、shift、fn。
- `mapps.py`：app.start，`open -a` / `open` / 直接运行命令行程序，等前台窗口变化。
- `mhuman.py`：人类输入感知，轮询 `CGEventSourceSecondsSinceLastEventType`，Muse 自己发送的输入窗口内忽略。

## 和其它平台的接线
- `host.MACOS`、`host.name() == "macos"`；`link_client` 默认型号 `muse-gadget-macos` / `Mac`。
- `executor.MACOS_SPECS` / `MACOS_DESKTOP_SPECS`，`command_specs(..., macos=)`、`handlers(..., macos=)`；`Executor(macos=)`，有图形会话且装了 pyobjc 时 `desktop=True`。
- `config.default_state_dir()`：`~/Library/Application Support/MuseGadget`（以登录用户运行，不是 root）。
- `events.PollWatch`：mac 没有 inotify，文件触发器用轮询对比。
- `clipboard`：pbcopy / pbpaste。
- `device_guide.MAC_GUIDE`；`device.health` 里 `mac_desktop` 给出权限状态，`_mac_facts` 读 sysctl。
- `winpair.py`：mac 走 libusb（和 Windows 一样的 pyusb 路径），需要 USB 蓝牙适配器和 sudo。

## 构建与安装
- 菜单：`muse-gadget-mac.sh`（编号和 Linux 菜单一致；10 = launchd 用户代理 `~/Library/LaunchAgents/com.musegadget.daemon.plist`）。
- 发版：mac 用 linux zip（`muse-gadget-mac.sh` 也打进 linux zip）。

## 测试
- `tests/test_macos.py` 用假 Quartz/AppKit 模块在任何系统上跑；`python -m pytest tests/test_macos.py -q`。

## 还没做（和 Windows/Linux 的差距）
- ui.tree / ui.find / ui.act 与 ref（要接 AXUIElement 控件树）。
- input.sequence / routine.*、input.post。
- screen.ocr、screen.find_image、像素/窗口/画面类触发器。
- browser.*（需要找 mac 上的 Chrome/Edge 路径）。
- device.indicator 屏幕浮层（现在是空实现）。

## 已知坑
- 必须给「终端」或运行守护进程的 python 勾选「辅助功能」和「录屏与系统录音」，否则键鼠事件被系统丢弃、截图只有壁纸、窗口标题为空。改完要重启守护进程。
- Mac 自带蓝牙控制器不能被 libusb 接管；配对用外接 USB 适配器，先 `sudo nvram bluetoothHostControllerSwitchBehavior=never` 再拔插。或在别的设备配对后导入。
- 锁屏时无法截屏和输入。
