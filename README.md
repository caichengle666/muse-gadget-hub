# muse-gadget-windows

把 Windows 电脑变成 Muse 的小工具设备：蓝牙配对一次，之后 Muse 通过网络直接在这台电脑上执行 PowerShell 命令、读写文件，和官方 Linux 版 musegadget 一样。

官方 SDK 只有 ESP32 和 Linux 版，没有 Windows 版；Windows 蓝牙 API 又不允许自定义广播名。本项目绕过 Windows 蓝牙协议栈，用 Zadig 把蓝牙芯片切到 WinUSB，直接发 HCI 命令广播和配对，配对核心用官方 SDK 原版代码。

## 架构

```
手机 Muse App --BLE配对--> winpair.py (HCI直控蓝牙芯片, WinUSB)
                              | 配对凭证存 %LOCALAPPDATA%\MuseGadgetWin
windaemon.py --Noise/WSS--> Muse 云端 <-- 你对话发命令
     |
     +-- system.run = PowerShell, file.read/write/list, device.health,
     ui.* (UI Automation), screen.capture, input.* (raw mouse/keyboard)
```

- `winpair.py` 配对程序（只跑一次）
- `windaemon.py` 守护进程（日常运行，不用蓝牙）
- `hcibridge.py`（高级可选）蓝牙中继：没蓝牙的 VPS 借本地电脑的蓝牙配对，一般用不上
- `musegadget/` 官方 SDK 移植模块（Apache-2.0，见 NOTICE）

## 要求

- Windows 10/11，Python 3.11+
- 蓝牙适配器：主板内置蓝牙（多数是内部 USB，如 Intel 8087:0032）或 USB 蓝牙适配器（CSR8510 0a12:0001、TP-Link UB500、Realtek RTL8761B 等）。自动探测这几种，其他型号用 `--vid/--pid` 指定（设备管理器 > 蓝牙 > 属性 > 详细信息 > 硬件 Id）。
- Muse App 开启开发者模式：设置 > 设备 > 开发者模式 > 允许社群设备。
- 实机验证（2026-12-13）：Intel 8087:0032 内置蓝牙 mini PC、CSR8510 0a12:0001 USB 透传到 Windows VPS，两台均配对成功并上线。

## 申请 SDK token

Muse App 设置 > 设备 > 开发者模式里获取 SDK token，或到 https://gadgets.muse.ai 申请。token 是 48 位、`mgst_` 开头。首次运行配对程序会隐藏输入提示粘贴，自动保存到状态目录并限制权限；也可以 `--token-file 文件` 或环境变量 `MUSEGADGET_SDK_TOKEN`。token 等于设备身份，不要发给任何人、不要提交到 git。

## 配对（只做一次）

1. Zadig（https://zadig.akeo.ie/）Options > List All Devices，选你的蓝牙适配器，目标驱动 WinUSB，Replace Driver。重启电脑。（接管期间蓝牙键盘耳机断开，配对后可恢复驱动。）
2. 双击 `Pair-Muse-Device.bat`（自动装依赖、自动探测适配器、Intel 自动 `--no-reset`，首次运行隐藏输入 SDK token）。命令行等价：
   ```powershell
   python -m pip install pyusb libusb-package cryptography websockets
   python .\winpair.py --random-addr
   ```
   直连 Muse 受限的网络把代理地址写进同目录 `proxy.txt`，或加 `--proxy http://PROXY_HOST:PORT`。顺序别反：先配对，再双击 `Start-Muse-Control.bat`，没配对直接启动会报 `not paired`。
3. 手机 Muse App > 添加设备，点 `MuseGadget-XXXXXX`，电脑控制台按回车确认（confirm_press），Wi-Fi 步骤填任意 SSID/密码（电脑本身有网）。
4. 看到 `pairing saved for gadget-xxxxxx` 即配对成功。

## 日常运行

```powershell
python .\windaemon.py            # 需要代理时加 --proxy http://PROXY_HOST:PORT
```
或双击 `Start-Muse-Control.bat`。看到 `registered with the Muse` 设备上线。双击 `Install-Autostart-Admin.bat` 装管理员登录自启（弹一次 UAC，之后守护以最高权限运行，可控制管理员窗口；`Start-Muse-Control-Admin.bat` 为手动管理员启动），或 `Install-Autostart.bat` 装普通权限自启（计划任务，用户会话运行），`uninstall-autostart.ps1` 卸载。配对后不用蓝牙，驱动可恢复：设备管理器卸载蓝牙设备、勾选删除驱动、重启，Windows 自动装回原驱动。

## 无障碍接口（UI Automation）

守护进程还提供 `ui.*` 命令，通过 Windows 无障碍树（UIAutomationClient，依赖 `comtypes`，批处理会自动装）看和操作 GUI 程序，不用截图猜坐标：

- `ui.windows` 列顶层窗口；`ui.focus_window {title}` 按标题子串切到前台
- `ui.tree {window?, depth?, limit?}` 前台窗口的无障碍树（名字/控件类型/automation_id/矩形/中心点）
- `ui.find {name?, automation_id?, control_type?}` 按名字子串、id、类型（如 `Button`、`Edit`）找控件
- `ui.click {name...}` 点击：优先 Invoke 模式，不行就鼠标点中心（`method: mouse`、`double`、`button: right`）
- `ui.type {text, name?...}` 聚焦控件后输入 Unicode 文本；`via: value` 直接设 Value
- `ui.key {keys}` 按键组合，如 `enter`、`ctrl+c`、`alt+f4`、`win+r`
- `ui.text {name...}` 读控件文本（Value/Text 模式）

例子：先 `ui.tree` 看记事本窗口，再 `ui.type {text: "你好", control_type: "Edit"}` 输入，最后 `ui.key {keys: "ctrl+s"}` 保存。

限制：在登录用户会话里运行，屏幕须解锁；管理员/UAC 窗口控制不了（除非守护进程本身以管理员运行）。没装 comtypes 时 `ui.*` 返回明确报错，守护进程其他功能不受影响。

## 截图 + 原始鼠标键盘

- `screen.capture {monitor?, max_width?, quality?}` 截图返回 base64 JPEG（`mss`+Pillow，批处理会自动装；没 mss 时 GDI 兜底整屏）。`monitor: 0` 整块虚拟桌面（默认），`1..n` 单个显示器。图片自动压缩到一条控制消息装得下（约 180KB），返回 `width/height/scale/origin/screen_width/screen_height`。
- `input.mouse {action, x, y, ...}` 原始鼠标（SendInput，虚拟桌面坐标，多显示器/负坐标都行）：`move/click/double/right/middle/down/up/drag/scroll`，`drag` 用 `end_x/end_y` 或 `dx/dy` 偏移，`scroll` 用 `dy`（正=向上滚）/`dx` 齿数。点截图里的位置时，把图片坐标作 `x/y`，再带上截图返回的 `scale`、`origin_x`、`origin_y`，自动换算回屏幕坐标。
- `input.keyboard {text}` 输入 Unicode 文本；`input.key {keys}` 按键组合（同 `ui.key`）；`input.cursor` 查光标位置和虚拟桌面范围。

例子：`screen.capture {}` 看屏幕 → `input.mouse {action: "click", x: 640, y: 360, scale: <scale>, origin_x: <origin.x>, origin_y: <origin.y>}` 点图片中心附近 → `input.keyboard {text: "你好"}`。

限制同 `ui.*`：屏幕须解锁；管理员窗口需要守护以管理员运行。没装 mss/Pillow 时只有 `screen.capture` 报错，其余命令不受影响。

## VPS / 没蓝牙的机器

推荐 USB 蓝牙适配器透传到 VPS（如云电脑软件的 USB 重定向），在 VPS 里 Zadig 换 WinUSB 后按上面直接配对。

### 高级可选：蓝牙中继（一般不用）

实在无法透传 USB 时才用：本地电脑命令行跑 `python .\hcibridge.py --listen 0.0.0.0:19355 --token <口令>` 设口令，VPS 上跑
```powershell
python .\winpair.py --bridge <本地电脑IP>:19355 --bridge-token <口令>
```
身份和凭证落在 VPS，配对后关中继。中继端口别裸露公网，优先 Tailscale/WireGuard 组网或 SSH 隧道；口令用长随机串，拿到口令等于控制这颗蓝牙芯片。

## 故障排查

- App 列表没有设备：确认允许社群设备已开；广播必须是双 UUID 轮播（默认 gadget 形态）；setup-only 广播 App 不列。
- 点连接报“需要更新固件”：老版本 UUID 字节序问题（128 位 UUID 空中须全小端），本仓库已修复，用最新代码。
- `SDK token: none`：没配 token，按上面申请，首次运行会提示输入。
- CSR 老芯片 LE Set Event Mask 报错 0x12：已自动回退保守掩码。
- 找不到适配器：Zadig 没换 WinUSB，或型号不在自动探测列表，用 `--vid/--pid` 指定。
- 配对成功但 App 报网络错误：守护进程没上线，跑 windaemon 后设备变在线，红色提示是旧报错可忽略。

## 安全警告

配对后你的 Muse 能在这台电脑上以登录用户身份执行任意 PowerShell 命令，等于完全控制。只配对你自己的 Muse 账号，SDK token 和状态目录（`%LOCALAPPDATA%\MuseGadgetWin`）不要外泄；中继口令同理。社群设备未经 Meta 验证，自行承担风险。

## 许可

Apache-2.0。`musegadget/` 移植自 facebookincubator/muse-gadget-sdk，见 LICENSE 和 NOTICE。

---

# muse-gadget-windows (English)

Turn a Windows PC into a Muse gadget: pair once over Bluetooth, then
Muse runs PowerShell commands and file operations on it over the
network, like the official Linux musegadget.

The official SDK ships ESP32 and Linux only, and Windows Bluetooth APIs
cannot set a custom advertisement name. This project bypasses the
Windows Bluetooth stack: Zadig switches the adapter to WinUSB and we
drive the chip directly over HCI, running the official SDK pairing
state machine (vendored, Apache-2.0).

## Requirements

Windows 10/11, Python 3.11+, a Bluetooth adapter (built-in Intel
8087:0032, CSR8510 0a12:0001, TP-Link UB500, Realtek RTL8761B
auto-detected; others via `--vid/--pid`), Muse app with Developer
mode > Allow community devices enabled. Verified 2026-12-13 on an Intel 8087:0032 mini PC and a CSR8510 0a12:0001 dongle USB-redirected into a Windows VPS; both paired and came online.

## SDK token

Get one in the Muse app (Settings > Devices > Developer mode) or at
https://gadgets.muse.ai. 48 chars, `mgst_` prefix. First run prompts
with masked input and saves it with restricted permissions; or use
`--token-file` / `$MUSEGADGET_SDK_TOKEN`. Never share it.

## Pair once

Zadig: replace the Bluetooth adapter driver with WinUSB, reboot,
then double-click `Pair-Muse-Device.bat` (installs dependencies,
auto-detects the adapter, Intel defaults to `--no-reset`, prompts
for the SDK token on first run). Command-line equivalent:

```powershell
python -m pip install pyusb libusb-package cryptography websockets
python .\winpair.py --random-addr
```

Pair first, then `Start-Muse-Control.bat`; starting unpaired
reports `not paired`.
Tap `MuseGadget-XXXXXX` in the Muse app, press Enter on the PC to
confirm, enter any SSID at the Wi-Fi step. `pairing saved` = done.
Add `--proxy http://PROXY_HOST:PORT` only where direct Muse access is
blocked.

## Run

```powershell
python .\windaemon.py
```
or double-click `Start-Muse-Control.bat`; `Install-Autostart-Admin.bat`
installs elevated logon autostart (one UAC prompt; the daemon then
runs with full admin rights and can drive admin windows), or
`Install-Autostart.bat` for a plain-user autostart. Bluetooth is not needed after pairing;
restore the original driver via Device Manager (uninstall device,
delete driver, reboot).

## Screenshot + raw mouse/keyboard

- `screen.capture {monitor?, max_width?, quality?}` returns a base64
  JPEG (mss + Pillow, installed by the .bat files; GDI full-desktop
  fallback without mss). `monitor: 0` = whole virtual desktop
  (default), `1..n` = one monitor. The image is capped to fit one
  control message (~180 KB) and reports `width/height/scale/origin`.
- `input.mouse {action, x, y, ...}` raw SendInput mouse in
  virtual-desktop pixels: move/click/double/right/middle/down/up/
  drag/scroll (`end_x/end_y` or `dx/dy` for drag, `dy`/`dx` wheel
  notches for scroll). To click a point seen in a capture, pass image
  x/y plus that capture's `scale`, `origin_x`, `origin_y`.
- `input.keyboard {text}` Unicode typing, `input.key {keys}` combos,
  `input.cursor` position + virtual-screen rect.

Same limits as `ui.*`: unlocked screen; admin windows need the
elevated daemon. Without mss/Pillow only `screen.capture` errors.

## VPS / no Bluetooth

USB-passthrough a dongle into the VPS and pair directly (recommended).

### Advanced optional: Bluetooth relay (usually unnecessary)

Only if USB passthrough is impossible: run
`python .\hcibridge.py --listen 0.0.0.0:19355 --token <secret>`
on a local PC, then on the VPS
`python .\winpair.py --bridge <local-IP>:19355 --bridge-token <secret>`.
Keep the relay port off the public internet (Tailscale/WireGuard/SSH
tunnel); the token grants control of the radio.

## Troubleshooting

- Not listed: enable Allow community devices; dual-UUID rotating
  advertisement (default gadget profile) is required.
- "Firmware update needed": fixed UUID byte-order bug in old builds;
  use current code.
- `SDK token: none`: configure a token as above.
- CSR 0x12 event-mask error: automatic fallback included.

## Security

Your Muse gets full PowerShell execution as the logged-on user. Pair
only your own account, guard the SDK token and state dir
(`%LOCALAPPDATA%\MuseGadgetWin`). Community device, not verified by
Meta; use at your own risk.

## License

Apache-2.0; `musegadget/` vendored from
facebookincubator/muse-gadget-sdk. See LICENSE and NOTICE.
