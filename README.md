# muse-gadget-hub

把 Windows / Linux 电脑、安卓手机和 iPhone 变成 Muse 的小工具设备（社群设备）：蓝牙配对一次，之后 Muse 通过网络直接在这台设备上执行命令、读写文件、看屏幕、点按和打字，和官方 Linux 版 musegadget 一样。

官方 SDK 只有 ESP32 和 Linux 版，没有 Windows 版；Windows 蓝牙 API 又不允许自定义广播名。本项目绕过 Windows 蓝牙协议栈，用 Zadig 把蓝牙芯片切到 WinUSB，直接发 HCI 命令广播和配对，配对核心用官方 SDK 原版代码。Linux 上把蓝牙从 BlueZ 临时借来（HCI user channel），配完还回去，不用换驱动。安卓和 iPhone 各有自己的 App。

English summary: see [the end of this file](#english-summary).

## 架构

```
手机 Muse App --BLE配对--> winpair.py (HCI 直控蓝牙芯片：Windows 用 WinUSB，Linux 用 HCI user channel)
                              | 配对凭证存状态目录（Windows: %LOCALAPPDATA%\MuseGadgetWin，Linux: /var/lib/muse-gadget）
windaemon.py --Noise/WSS--> Muse 云端 <-- 你在 Muse 里对话发命令
     |                      （可选：经代理，或经你自己部署的中转域名）
     +-- system.run（PowerShell / bash）、file.*、code.run、ui.*（UI Automation / AT-SPI）、
         screen.*、input.*、trigger.*、routine.*、browser.*（CDP）、app.start、clipboard.*、
         message.*、device.*
```

- `winpair.py` 配对程序（只跑一次；加账号时再跑）
- `windaemon.py` 守护进程（日常运行，不用蓝牙）
- `token_wizard.py` 首次运行时隐藏输入 SDK token 并保存
- `Muse-Gadget.bat` / `Muse-Gadget.ps1` Windows 入口：控制中心、托盘、数字菜单；`install-autostart.ps1` / `uninstall-autostart.ps1` 登录自启
- `windows/` Windows 原生控制中心 `Muse-Gadget-Gui.exe` 的源码
- `muse-gadget.sh` Linux 菜单
- `hcibridge.py`（高级可选）蓝牙中继：没蓝牙的 VPS 借本地电脑的蓝牙配对，一般用不上
- `musegadget/` 官方 SDK 移植模块和所有命令（Apache-2.0，见 NOTICE）
- `android/` 安卓 App（内嵌同一个 Python 守护进程）
- `ios/` iPhone App（实验，Swift + Rust，详见 [ios/README.md](ios/README.md)）
- `relay-worker/` 自备中转用的 Cloudflare Worker
- `examples/` 拦截规则示例

## 支持平台一览

| | Windows 10/11 | Linux | 安卓 7.0+ | iPhone（实验，iOS 17.4+） |
|---|---|---|---|---|
| 配对方式 | Zadig 换 WinUSB 后 HCI 直连 | HCI user channel（免换驱动） | App 用手机蓝牙；或导入电脑的配对文件 | App 蓝牙配对；或导入配对文件 |
| 执行命令 `system.run` | PowerShell | bash（root） | sh（App 沙盒，免 root） | ✗ |
| 文件 `file.*`、`code.run` | ✓ | ✓ | ✓ | ✗ |
| 截图 / 坐标网格 | ✓ / ✓ | X11 ✓ / ✓ | 11+ ✓ / ✓ | ✓ / ✗ |
| OCR / 以图找图 | ✓（可选组件） | X11 ✓（可选组件） | ✗ | ✓（Apple Vision）/ ✓ |
| 界面树 `ui.*` | UI Automation | AT-SPI（可选） | 无障碍服务 | XCTest（App 内置） |
| 点按与手势 | 鼠标 | 鼠标（X11） | 触摸，含双指缩放、多指 | 触摸，含双指缩放、多指、桌面多选 |
| 键盘打字（含中文） | ✓ | ✓（X11） | ✓ | ✓（中文走 App 自己的 XCTest） |
| 媒体键 | ✓ | ✓ | ✓ | ✓ |
| 后台输入 `input.post` | ✓ | ✗ | ✗ | ✗ |
| 动作串 / 流程 / 触发器 | ✓ / ✓ / ✓ | ✓ / ✓ / ✓ | ✗ / ✗ / ✓ | ✓ / ✗ / ✓ |
| 浏览器 `browser.*` | ✓ | ✓ | ✗ | ✗ |
| App 启动 | `app.start` | `app.start` | `app.list`、`app.start` | `app.list/start/stop/install/uninstall` |
| 剪贴板 | ✓ | ✓（要 xclip / xsel / wl-clipboard） | ✓ | 仅 App 在前台时 |
| 自定义命令、拦截规则 | ✓ | ✓ | ✗ | ✗ |
| 多个 Muse 账号、账号间消息 | ✓ | ✓ | ✓ | ✓ |
| 代理 / 自备中转 | ✓ / ✓ | ✓ / ✓ | ✓ / ✓ | ✗ / ✓ |
| 自动更新 | ✓ | ✓ | App 内「更新」卡片 | 重新侧载 |

Linux 没有 X11 桌面（服务器、Wayland）时只有 `system.run`、`file.*`、`code.run`、`device.*`、`message.*` 和进程/文件触发器。

---

# 快速开始

## 要求（电脑）

- Windows 10/11 或 Linux，Python 3.10+（Windows 菜单找不到 Python 时会提示去 python.org 装，安装时勾选 Add python.exe to PATH）。
- 蓝牙适配器：主板内置蓝牙（多数是内部 USB，如 Intel 8087:0032）或 USB 蓝牙适配器（CSR8510 0a12:0001、TP-Link UB500、Realtek RTL8761B、苹果博通 BCM20702 05ac:828d 等，这几种已实机验证）。其他型号不用改代码：自动探测先试已验证的，再按 USB 蓝牙类别码（E0/01/01）找所有蓝牙芯片；控制中心配对时直接传检测到的 ID，也可以用 `--vid/--pid` 指定。要不要发 HCI Reset 按芯片厂商自动决定（读 Read Local Version：英特尔保留驱动加载的固件，不发；其他厂商发，用来清掉 Windows 驱动留下的广播状态），`--no-reset`/`--reset` 可以强制。博通/赛普拉斯芯片如果裸跑不稳定，把对应的 PatchRAM 固件（文件名里带 `VID-PID`，如 `BCM20702A1-05ac-828d.hcd`）放进程序目录或状态目录的 `firmware` 文件夹，配对前会自动加载，也可以用 `--hcd 文件` 指定。
- Muse App 开启开发者模式：设置 > 设备 > 开发者模式 > 允许社群设备。
- 实机验证（2026-12-13）：Intel 8087:0032 内置蓝牙 mini PC、CSR8510 0a12:0001 USB 透传到 Windows VPS，两台均配对成功并上线。

## 申请 SDK token

Muse App 设置 > 设备 > 开发者模式里获取 SDK token，或到 https://gadgets.muse.ai 申请。token 是 48 位、`mgst_` 开头。电脑上首次运行配对程序会隐藏输入提示粘贴，自动保存到状态目录（`sdk_token`）并限制权限；也可以 `--token-file 文件` 或环境变量 `MUSEGADGET_SDK_TOKEN`。控制中心、安卓 App、iPhone App 的配对表单里也能直接粘贴。token 等于设备身份，不要发给任何人、不要提交到 git。

## Windows：配对（只做一次）

下载 Release 里的 `muse-gadget-windows.zip` 并解压。

1. 换驱动：Zadig（压缩包里自带 zadig.exe，也可从 https://zadig.akeo.ie/ 下载）Options > List All Devices，选你的蓝牙适配器，目标驱动 WinUSB，Replace Driver。重启电脑。（接管期间蓝牙键盘耳机断开，配对后可恢复驱动。）用控制中心配对时这一步会自动提示：它先检测适配器驱动，还不是 WinUSB 就准备并打开 Zadig（程序目录没有 zadig.exe 时可一键下载官方 Zadig 2.9 并校验 SHA-256），告诉你要选哪个设备，换好后自动继续。
2. 配对，三选一：
   - **控制中心**（推荐）：双击 `Muse-Gadget.bat`，在「账号管理」点「配对主账号」，按表单填 SDK token。配对输出实时显示，手机要求确认时点「确认配对」。
   - **数字菜单**：`Muse-Gadget.bat menu` 选 1（或直接 `Muse-Gadget.bat 1`）：自动装依赖、自动探测适配器，首次运行隐藏输入 SDK token，手机要求确认时在窗口按回车。
   - **命令行**：
     ```powershell
     python -m pip install -r requirements.txt
     python .\winpair.py --random-addr
     ```
3. 手机 Muse App > 添加设备，点 `MuseGadget-XXXXXX`，确认（confirm_press），Wi-Fi 步骤填任意 SSID/密码（电脑本身有网）。
4. 看到 `pairing saved for gadget-xxxxxx` 即配对成功。

国内直连 Muse 被重置时，先设好代理或自备中转再配对（控制中心「设置 › 编辑代理和中转」，数字菜单 15，或 `--proxy`），见下文[网络：代理与自备中转](#网络代理与自备中转)。顺序别反：先配对再启动，没配对直接启动会报 `not paired`。

配对后不用蓝牙，驱动可恢复：控制中心「设置 › 恢复 Windows 蓝牙驱动」一键恢复；或设备管理器卸载蓝牙设备、勾选删除驱动、重启，Windows 自动装回原驱动。

## Windows：日常运行

**控制中心**：Windows 10/11 x64 双击 `Muse-Gadget.bat` 打开原生控制中心 `Muse-Gadget-Gui.exe`（图标与安卓 APK 相同），托盘保留图标（缺少这个 exe 时退回旧的 PowerShell 托盘）。四页（Ctrl+1/2/3/4 切换，F5 刷新）：

- **设备总览**：守护进程状态与启停、网络（代理 / 中转及延迟）、PID 和运行时长、最近心跳、各账号在线状态与最近命令、最近消息。
- **账号管理**：配对主账号、添加账号、设置主账号、改设备名称、账号备注、导入 / 导出配对、删除账号。
- **对话**：账号之间互发的消息，像群聊一样看（见[账号间消息与对话](#账号间消息与对话)）。
- **设置**：外观（与 APK 相同的 8 种强调色，深色 / 浅色 / 跟随系统，存 `ui-theme.ini`）、登录自启（普通或管理员）、编辑代理和中转、部署自己的中转（Cloudflare Worker 说明与代码）、日志与文件（运行日志、操作日志 `gui-actions.log`，可清除）、恢复 Windows 蓝牙驱动、高级（切换本机控制台、数字菜单、退出）。

启停、装卸自启会显示「进行中」并在状态确认后提示结果，30 秒没生效会提示看操作日志。最小化进任务栏，关闭窗口收进托盘，托盘左键打开、右键看状态 / 启停 / 退出；重复打开只会激活已有窗口。需要键盘输入的流程（数字菜单等）会先提示再打开临时交互窗口，其余操作在后台执行。启动或装自启前会先停掉已在运行的守护进程，避免两个抢同一身份。界面按显示器 DPI 渲染；所有按钮有稳定的 UI Automation 名称，界面上的数据也以 Text 元素出现在 UIA 树里。源码 `windows/Muse-Gadget-Gui.cpp`，用 x64 MinGW-w64 运行 `windows/build-gui.bat` 重建。

**数字菜单**：`Muse-Gadget.bat menu`，或 `Muse-Gadget.bat 编号` 直接执行一项：

| 编号 | 功能 |
|---|---|
| 1 | 配对设备（只做一次，需先用 Zadig 换驱动） |
| 2 / 3 | 在当前窗口启动 / 以管理员启动（可控制管理员窗口），Ctrl+C 停止 |
| 4 / 5 | 安装开机自启：普通权限 / 管理员（推荐：一次 UAC 确认，之后能操作管理员窗口） |
| 6 | 卸载开机自启 |
| 7 | 守护进程开关（在跑就停，没跑就后台启动；装了自启就按自启任务的权限） |
| 8 | 查看最近日志 |
| 9 | 断开远程桌面但保持桌面活动（把会话转给本机控制台，需要管理员） |
| 10 | 打开自定义命令文件夹 |
| 11 | 再配对一个 Muse 账号 |
| 12 | 设定主账号 |
| 13 | 改 Muse 里显示的设备名称（不改系统机器名） |
| 14 | 给账号写备注 |
| 15 | 网络：代理 / 中转域名 |

**命令行**：

```powershell
python .\windaemon.py            # 可加 --proxy、--name 设备名、--primary 账号、--state-dir、--token-file、-v
```

看到 `registered with the Muse` 设备上线。

**设备名和型号**：在状态目录放 `device.json`，如 `{"display_name": "书房电脑", "model_id": "my-pc", "model_name": "Study PC"}`，重启生效。`display_name` 最多 64 字（`--name` 优先，默认电脑名）；`model_id` 只能小写字母、数字和 `-`；`model_name` 只能英文字符。不写的用默认值（Windows PC / Linux PC / Android phone）。控制中心「账号管理」和 Windows 菜单 13 可以直接改，安卓在 App 里改。

## Linux

同一个包，程序启动时自己判断系统，不用选版本。

- 下载：Release 里的 `muse-gadget-linux.zip`（只含 Linux 需要的文件，没有 exe、PowerShell 脚本和 Zadig），解压。
- 要求：Python 3.10+、`python3-venv`（Ubuntu/Debian：`sudo apt install python3 python3-venv`）、有 BLE 的蓝牙（没有就用下面的蓝牙中继）。AT-SPI 是可选项（读界面树用）；Ubuntu/Debian：`sudo apt install python3-pyatspi at-spi2-core gir1.2-atspi-2.0`。若使用隔离 `.venv`，需让它能导入系统的 `python3-pyatspi`（创建 venv 时加 `--system-site-packages`）；不装也不影响 X11 截图与坐标输入。剪贴板要 xclip、xsel 或 wl-clipboard 之一。
- 和官方一样以 root 运行，菜单会自己用 sudo 提权：`bash muse-gadget.sh`。第一次运行会在程序目录建 `.venv` 并装依赖。

  | 编号 | 功能 |
  |---|---|
  | 1 | 配对设备（把蓝牙从系统手里借来，配完自动还回去，不用 Zadig） |
  | 2 | 前台启动（Ctrl+C 停止） |
  | 3 / 4 | 安装 / 卸载开机自启（systemd 系统服务，开机不用登录就运行） |
  | 5 | 守护进程开关 |
  | 6 | 查看最近日志 |
  | 7 | 自定义命令文件夹 |
  | 8 | 再配对一个 Muse 账号 |
  | 9 | 设定主账号 |
  | 10 | 给账号写备注 |
  | 11 | 对话（账号之间互发的消息，像群聊一样看；也可 `python -m musegadget.chatview`） |

- 状态目录 `/var/lib/muse-gadget`（只有 root 能读，`MUSEGADGET_STATE_DIR` 可改），日志 `windaemon.log` 在里面。代理写进程序目录的 `proxy.txt`，中转写 `relay.txt`（Linux 菜单里没有这一项）。
- 不用菜单：`sudo .venv/bin/python winpair.py --random-addr`（默认用第一块不忙的蓝牙，`--hci 1` 指定第二块），再 `sudo .venv/bin/python windaemon.py`。Linux 配对默认先做 HCI Reset，清掉 BlueZ 留下的广播/地址状态；`--no-reset` 可关掉。
- 桌面：程序自己找到正在用的 X11 桌面和它的授权文件，`system.run` 启动的程序也会出现在那个桌面上；要指定桌面，设 `MUSEGADGET_DISPLAY`（如 `:10`）和 `MUSEGADGET_XAUTHORITY`。以 root/systemd 运行时自动找到桌面用户的 D-Bus 会话（`MUSEGADGET_DBUS_ADDRESS` 可指定），并以桌面用户身份连接 AT-SPI（GTK3、Chromium、Firefox 只接受同一用户读取；猜错时用 `MUSEGADGET_DESKTOP_UID` 指定 uid），首次连接时打开会话的无障碍开关。Wayland 桌面不支持屏幕控制。

### Linux + iPhone 配对排查

iPhone 看不到或连上就断时，抓一份 HCI 日志对照：

```
sudo systemctl stop bluetooth; sudo rfkill unblock bluetooth
sudo btmgmt -i hci0 info; hciconfig -a
# 终端 A（btmon 能看到 user channel 的流量）
sudo btmon -i hci0 -w /tmp/pair.snoop
# 终端 B
sudo .venv/bin/python winpair.py --random-addr --force
btmon -r /tmp/pair.snoop | grep -nE "Status:|Disallowed|Connection Complete|Remote Connection Parameter|Disconnect|Reason|ATT:|SMP:"
```

对比实验：加 `--ext-adv`；`--hci 1` 换 USB 适配器；iPhone 上忘记这台设备并重开蓝牙。看 `winpair.log` 里的 LE CONNECTED、MTU exchange、`LE Remote Conn Param Reply`、DISCONNECTED reason，和 Windows 的成功日志比较。提示「hciN is busy」时先 `sudo systemctl stop bluetooth`。

## 安卓手机

把一台安卓手机（7.0 以上，免 root）变成 Muse 能控制的设备。

- 安装：从 Release 下载 `muse-gadget-android.apk`；32 位设备（CPU 是 armeabi-v7a 的老电视、显示器，装 64 位包会报 INSTALL_FAILED_NO_MATCHING_ABIS）下载 `muse-gadget-android-armv7.apk`，功能相同，App 内更新会自动取对应的包。以后在 App 的「更新」卡片一键更新（每天自动查两次，有新版会发通知），也可以覆盖安装：`adb install -r muse-gadget-android.apk`，连着多台设备（如蓝叠模拟器加真机）时加 `-s`，如 `adb -s 127.0.0.1:5555 install -r muse-gadget-android.apk`。每版 APK 用同一把发布密钥签名，覆盖安装保留令牌和配对；同版本号重新构建时「更新」卡片不会提示，用覆盖安装，`device.health` 的 `build` 显示装的是哪次提交。
- 打开 App 按顺序：1 权限（开启无障碍服务「Muse Gadget」，电池设为不受限制，可选所有文件访问、通知）；部分国产系统还要在厂商设置允许自启动和后台运行；2 填 SDK 令牌并保存（加第二个账号时先填账号名）；3 开始配对，用另一台手机的 Muse App 添加设备，点出现的 MuseGadget-xxxxxx；4 点「启动」。之后开机时会尝试自动上线。
- 配对需要手机有真蓝牙（模拟器、云手机配不了）。没蓝牙或想搬过来：在配对卡片点「导入配对文件」，选电脑状态目录里的 `pairing.json` 和 `sdk_token`，导入后自动上线；也可以「粘贴导入」直接粘贴文件内容（一次一个文件）。没有系统文件选择器的电视盒子/显示器：会自动退到其他文件应用，再不行就从文件夹导入（`adb push pairing.json sdk_token /sdcard/Android/data/com.musegadget.hub/files/import/`，也找共享存储的 Download 和 MuseGadget 文件夹，放好后点「再找一次」）；导出写到 `.../files/export/`，用 `adb pull` 取。配对凭据很敏感，请只保存到可信位置；同一份配对只能一台在线，切换设备前先停止旧设备。
- 首页区分在线、连接中、恢复中和恢复受限；无障碍区分已关闭和已启用但未连接（安卓不允许 App 静默重新开启无障碍服务，需手动开）。无障碍未连接时，可在「截图备用」授权一次系统屏幕录制，只用于截图和像素读取，不授予远程触摸权限；安全窗口仍可能黑屏。
- 「健康自检」：一键自检、导出日志（已脱敏）、导出诊断、报告此设备。日志同时写进 logcat（`adb logcat -s MuseGadget`）。

## iPhone（实验）

iPhone 用自己的开发者服务控制自己，不用电脑：需要 iOS 17.4+、开发者模式、Wi-Fi，以及一个回环 VPN（LocalDevVPN 等）。从 Release 的 `ios-v*` 预发布下载 `MuseGadget-unsigned.ipa`，用 Sideloadly 签名安装；在 App 里配对本机开发者服务、挂载 DDI，再蓝牙配对新设备（广播 MG-ios，用另一台手机的 Muse App 添加），或导入电脑 / 安卓导出的 `pairing.json`，然后点「上线」。完整安装、构建步骤和已知限制见 [ios/README.md](ios/README.md)。

## VPS / 没蓝牙的机器

推荐 USB 蓝牙适配器透传到 VPS（如云电脑软件的 USB 重定向），在 VPS 里 Zadig 换 WinUSB 后按上面直接配对。也可以在别的机器（电脑或安卓）配对后导出 `pairing.json` 和 `sdk_token`，在 VPS 的控制中心「导入配对」（或 `python -m musegadget.transfer --account main import pairing.json sdk_token`）。

### 高级可选：蓝牙中继（一般不用）

实在无法透传 USB 时才用：本地电脑命令行跑 `python .\hcibridge.py --listen 0.0.0.0:19355 --token <口令>`，VPS 上跑

```powershell
python .\winpair.py --bridge <本地电脑IP>:19355 --bridge-token <口令>
```

身份和凭证落在 VPS，配对后关中继。中继端口别裸露公网，优先 Tailscale/WireGuard 组网或 SSH 隧道；口令用长随机串，拿到口令等于控制这颗蓝牙芯片。

---

# 功能

设计原则：只提供通用能力，怎么用由 Muse 自己判断。启动程序、进程、文件管理等用 `system.run` 就能做，不另做专用命令。三条路的优先级：命令（`system.run` / `file.*`）> 无障碍（`ui.*`，网页用 `browser.*`）> 截图（OCR、像素、坐标）。重试、找回、校验、节奏这些健壮性做在代码里，结果直接体现在返回值上。Muse 随时可以调 `device.guide` 看这台设备的说明。每条命令的结果都带 `duration_ms`（在设备上的总用时）。

下文每节末尾的「平台」行说明各平台的支持和差异。

## 执行命令与文件

- `system.run {command, cwd?, timeout_ms?, encoding?}` 执行一条命令，返回 stdout、stderr 和退出码，每路输出超过 96 KiB 截断。Windows 是 PowerShell（`encoding`：auto 默认，中日韩 Windows 用系统代码页，否则 UTF-8；`utf8`；`oem`）；Linux 是 bash；安卓是 App 沙盒里的 sh（免 root）。代理不会传给它启动的程序。
- `file.read {path, offset?, limit?, image?, max_width?}` 每次最多读 64 KiB（base64），按 `next_offset` 接着读；`image=true` 把图片文件整张缩放成一个 JPEG 返回。
- `file.write {path, text? | data_b64?, offset?, final?, sha256?, create_parents?, overwrite?}` 写文件：`text` 存成 UTF-8，二进制用 `data_b64`；大文件可按 `offset` 分块写，最后一块带 `final`，可用 `sha256` 核对。
- `file.list {path}` 列目录，时间是带时区的本地时间。
- `code.run {code, timeout_ms?, reset?, keep?}` 在守护进程里跑一段 Python（不是沙箱）：`call(命令, 参数...)` 像 Muse 一样调用任意命令（同样过拦截规则），出错抛 `CommandFailed`；`sleep(秒)` 等待；变量在多次调用之间保留（`carried_over` 是这次开始时有的，`kept` 是下次能看到的；`keep=false` 这次的变量用完就丢，`reset=true` 清空）。返回 `stdout`、最后一行表达式的值 `value`、`completed`；超过 `timeout_ms`（默认 60 秒，最长 600 秒）在下一行 Python 处停下，失败时松开还按着的修饰键。超时后还卡在某个命令里时，新的 `code.run` 返回 `previous code.run still stuck in <命令>, N s`，等它结束后恢复。循环、判断、等待这类要多次来回的事一次做完。

平台：Windows ✓、Linux ✓、安卓 ✓（sh、App 自己的文件和授权的共享存储）、iPhone ✗。

## 剪贴板

`clipboard.get` 返回 `text`，电脑上还带 `files`、`image`；`clipboard.set {text}`。

平台：Windows ✓；Linux 桌面 ✓（要 xclip、xsel 或 wl-clipboard）；安卓 ✓；iPhone 只有 App 在前台时能读写（iOS 限制），在后台时直接报这个原因（iOS 可能弹「允许粘贴」）。

## 截图与坐标网格

`screen.capture {monitor?, window?, x?, y?, width?, height?, max_width?, quality?, save_path?, inline?, image_id?, keep?, grid…?, marks?, background?}`

- 默认 JPEG 只放在守护进程内存里、不落盘，返回 `image_id`、`bytes`、尺寸和 `scale/origin/source_width/source_height`；`screen.capture image_id=...` 取回 base64，取完即释放（`keep=true` 保留）。内存里最多留最新 8 张、每张最多 10 分钟，重启即清空。`inline=true` 直接返回图片；明确给 `save_path` 才写文件。
- 坐标网格：图上默认画坐标点（`grid="points"`），每个点旁标着它在**原始屏幕坐标**里的 x,y（已含截图区域 / 窗口 / 显示器的 origin，图缩小了也照样是屏幕坐标），直接拿标签上的数字点（`input.mouse` / `input.touch` 的 x,y，不用换算）；点之间每 1/4 间距有小刻度点。`grid="lines"` 是旧的 A1 格子，`grid="off"`/`false` 关掉；存文件时默认不画。`screen.ocr`、`screen.find_image` 永远读不带网格的原始像素。参数（都可选）：

  | 参数 | 默认 | 说明 |
  |---|---|---|
  | `grid` | `"points"`（`true` 同） | `"lines"` 旧 A1 格子，`"off"`/`false` 不画；有 `save_path` 时默认关 |
  | `grid_step` | 自动 | 点间距（屏幕像素）；自动取 50/100/200/500 中短边约 6 个点的值（1080x1920、2560x1440 为 200），标签重叠就加大 |
  | `grid_cols` / `grid_rows` | 按间距 | 横 / 纵点数（1–100），不和 `grid_step` 同用 |
  | `grid_color` | `#FF0080` | 点颜色（外有白边） |
  | `grid_dot_size` | 按图大小 4–10 | 点直径（图片像素，1–40） |
  | `grid_alpha` | 0.9 | 点不透明度（0.05–1） |
  | `grid_label_size` | 按图大小 12–24 | 标签字号（6–64） |
  | `grid_label_format` | `x,y` | `{x}`/`{y}` 占位，也认普通的 `x`/`y` 字母 |
  | `grid_label_bg_alpha` | 0.6 | 标签黑底不透明度 |
  | `grid_ticks` | true | 点之间每 1/4 步的半尺寸淡点 |

  标签在点的右下，靠右 / 下边缘时换到别的方向，不会盖住点或被裁掉。结果的 `grid` 给出 `mode`、`step_x`/`step_y`、`origin`、`cols`/`rows`、`label_format`、`ticks` 和 `hint`；自定义步长太密只标每第 n 个点时有 `labels_every`。例：`screen.capture grid_step=100`、`grid_cols=8`、`grid_color="#00E0FF" grid_label_format="({x}, {y})"`、`grid="lines"`。
- `marks=true` 把前台窗口（或 `window`）里能操作的控件框出来、标上编号（就是 `ui.act` 用的 `ref`），返回 `marks` 列出编号、名字和类型。
- `background=true`（要配 `window`，仅 Windows）让窗口自己画到图里（PrintWindow），被别的窗口挡住也能截，最小化的不行，GPU 绘制的窗口可能是黑的（返回 `note`）。`screen.ocr`、`screen.find_image` 也认 `background`。

平台：Windows 全部 ✓。Linux（X11）✓，没有 `background`，`marks` 用 AT-SPI。安卓 11+ ✓（只有整屏或区域，有网格，没有 `monitor`/`window`/`marks`/`background`；安全界面是黑的；无障碍未连时可用「截图备用」）。iPhone：整屏 JPEG（`max_width` 默认 720、`quality`、`inline`、`skip_same=true` 画面没变时不传图），没有网格，坐标是这张图的像素。

## 文字识别与以图找图

**`screen.ocr {window? | x,y,width,height? | region?, find?, fuzzy?, min_score?, words?, zoom?, rotate?, vertical?, cache?, max_lines?}`** 用 PaddleOCR（RapidOCR，PP-OCR 中英文模型）读屏幕文字，返回每行的编号 `ref`、文字、置信度 `score`（0–1）、矩形和中心点（屏幕坐标；`ui.act` 按编号点，或把中心点给 `input.mouse`）。

- `words=true` 每个字 / 词也带矩形和 `score`；`min_score` 去掉低于它的行（模型本身丢掉 0.3 以下的）。文字正好落在刚由 `ui.find`/`ui.tree` 报告过的控件上时，直接给那个控件的编号。
- `find` 只留含该文字的行并给出匹配处的位置，没有完全一样的就返回最接近的几行（`fuzzy`、`read_as`）。
- 转了方向的文字给 `rotate`（顺时针 90/180/270 度）；竖排（中日文一列列从上往下）给 `vertical=true`，结果一列一行、从右往左，每个字的位置对回原处。
- 识别前把图缩放到长边约 1280 像素（小区域最多放大 2 倍），坐标已换算回屏幕像素；大区域里的小字可缩小区域或给 `zoom`（0.5–4）。
- 只读需要的地方更快：`window` 读一个窗口，`region`（`"x,y,宽,高"`、`[x,y,宽,高]` 或对象）读一块，和 `window` 一起用时相对窗口左上角。同一画面重复识别用缓存（`cached=true`）；只有一部分变了时只重认变化的那块（`partial`、`lines_kept`）；`cache=false` 总是整块重认。结果带 `ocr_ms`、`capture_ms`。
- 可选组件（约 240 MB，含 OpenVINO 再多约 90 MB）：没装时报错并给出安装命令（守护进程自己的 Python `-m pip install rapidocr onnxruntime openvino`，装完不用重启）。Windows 上守护进程启动时会检查，缺哪个就在后台用 pip 自动装（失败 1 小时内不重试，`device.health` 的 `ocr.auto_install`）；`MUSEGADGET_OCR_AUTOINSTALL=0` 关闭，`=1` 在 Linux 上也开启。
- 引擎与内存：第一次识别才加载模型，之后常驻；加载超时这次报错，但加载在后台继续，之后的识别用它。加载时可用内存 1.5 GB 以上用 OpenVINO（实测整屏约快 3.7 倍，峰值约 640 MB），否则或 OpenVINO 不可用时用 onnxruntime（约 190 MB）；`MUSEGADGET_OCR_ENGINE=onnxruntime|openvino` 强制。闲置 5 分钟卸载模型（`MUSEGADGET_OCR_IDLE_S`，0 为不卸载）。OpenVINO 内存持续上涨 400 MB 以上会重建引擎，重建 3 次还涨就改用 onnxruntime 到下次重启。`device.health` 的 `ocr` 报告是否可用、已加载、引擎 `inference`、`why`、`settings`、`memory_mb`、卸载和重建次数。

**`screen.find_image {template | template_rect, save_as?, threshold?, max_matches?, scale?, list?, 区域?}`** 以图找图：在屏幕上按原始分辨率找一小块图片（先缩小粗找、再原尺寸精确定位，按亮度比较，换了颜色的同形状也能找到），返回每处的编号 `ref`、矩形、中心点和 `score`（默认 0.85 以上才算），最像的在前。模板可以是现在从屏幕截的一块（`template_rect`，加 `save_as` 存下来）、存过的名字，或图片文件路径；`list=true` 列出存过的模板。纯色模板会被拒绝（那种用像素触发）。原尺寸找不到时自动按 1.25/1.5/1.75/2 和 0.8/0.67/0.5 倍再找（对应 100% 与 125%–200% 显示缩放），每处带 `scale`；`scale` 可指定只按某倍数找。装了 opencv-python-headless 用 OpenCV（快几倍），否则 numpy；结果带 `match_ms`。

平台：Windows ✓；Linux 桌面 ✓（没有 `background`）；安卓 ✗；iPhone：`screen.ocr {text?, x,y,width,height?, fast?}` 用手机上的 Apple Vision（中英文），`screen.find_image {template | template_rect, save_as?, threshold?, max_matches?, list?, delete?}`。

## 界面树：ui.tree / ui.find / ui.act / ui.wait

读应用暴露的控件，用短编号 `ref` 操作，不靠坐标。

- **`ui.tree`** / **`ui.find`** 列控件，每个带 `ref`（同一控件多次查到编号不变）、支持的 `ui.act` 动作、开关状态和当前值；结果带 `snapshot` 编号。
  - Windows（UI Automation，依赖 `comtypes`）：一次跨进程调用批量取回属性。`ui.find` 不限深度（网页也能搜到；Chrome/Edge 和 Electron 要用 `--force-renderer-accessibility` 启动，Java 程序先 `jabswitch -enable`），条件有 `name`、`automation_id`、`control_type`、`class_name`、`inside_class` / `not_inside_class`（按自身或祖先的类名）、`action`（只找支持该动作的）、`focused`、`exact`、`limit`（截断时 `more: true`）、`include_offscreen`。`ui.tree` 可从某个控件开始（`ref` 或条件 + `index`），可给 `depth`、`limit`。同一程序已打开的菜单、下拉框、对话框一起查（`popup: true` / `popups`）。默认去掉滚动条、提示框、分隔线和空套壳容器（`pruned`）；自绘窗口（游戏引擎、GL 等）不读控件树并给 `note`；`raw=true` 原样读。
  - Linux（AT-SPI，可选）：参数同 Windows，另有 `role`；`automation_id` 是 AT-SPI accessible id 或 `id`/`html-id` 属性，`class_name` 是 `class` 属性；`window=` 也接受 X 窗口 id。Chromium/Brave/Chrome/Electron 要带 `--force-renderer-accessibility` 启动。读不到任何窗口时返回 `reason: no_tree`、已注册的程序 `apps` 和原因；没装 AT-SPI 时给安装提示。
  - 安卓（无障碍服务）：`ui.find {text, desc, id, class_name, package, window, clickable, max, include_offscreen}`，`ui.tree {window, max_nodes, all}`。看不见的节点带 `offscreen: true` 和外层列表的 `scroll: <ref>`；`ui.find` 默认跳过屏幕外节点。
  - iPhone：App 内置读取（XCTest），装了 WebDriverAgent 时作备用。`ui.tree {max_nodes, all, depth（默认 30）, timeout_ms（默认 10 秒，桌面 15 秒）}`，`ui.find {text, desc, id, class_name, clickable, max, include_offscreen}`。
- **`ui.act`** 对控件执行动作，给 `ref`，或给条件 / `find_text`：
  - Windows：click、invoke、type、get_text、set_value、toggle、select、expand、collapse、scroll_into_view、focus、hover。`type`/`set_value` 写完读回核对（`verified`；读不出文字的控件改 OCR 核对，`verified_by: ocr`；密码框不读）；没有文字接口的控件 `get_text` 用 OCR；滑块带 `range`，`set_value` 直接设数字；`set_value` 没生效自动改全选后键盘输入。`hover` 停 `hover_ms`（默认 800，最长 5000），返回期间新出现的控件（带编号，最多 40 个，`appeared_count`）。真正的 Win32 按钮（`Button`、WinForms、Delphi `TButton`、VB 等）用投递的 `BM_CLICK` 点（`invoke (posted)`），弹出的模态对话框不会卡住命令；UIA Invoke 10 秒没返回才报「很可能已经发生」。OCR 行的编号支持 click、get_text、type。
  - Linux：get_text、click（`double`、`button` 是真实鼠标点击）、invoke、focus、set_text/set_value、type、toggle（`state: on/off`）、select、expand/collapse、scroll_into_view、hover（返回 `appeared`）。
  - 安卓：click、long_click、set_text、clear、focus、scroll_forward、scroll_backward、check、expand、collapse、dismiss、select、copy、paste、cut、show_on_screen。
  - iPhone：click、long_click、set_text、clear、focus、scroll_forward、scroll_backward、check、select、show_on_screen。
- **过期 ref**：使用 ref 前会重新读取该元素；名称、角色、类名或文字变了，或位置、大小变化超过 8 像素，就拒绝执行，例如 `ref 12 is stale (snapshot 3): text "确定"->"取消", moved 40 px; run ui.find again`。加 `stale_ok: true` 照样执行。输入框的文字不比较；`get_text` 和 `ui.tree ref=` 只读，不拒绝。操作成功后 ref 记住元素的新状态，往输入框打字后再操作同一个 ref 不会被判过期；点击造成的变化（「播放」变「暂停」）下一次检查放过一次。安卓上位置变化只在要点节点所在位置时才算（`input.touch ref=` 或退回点按），`set_text`、滚动、无障碍点击等在键盘把输入框顶上去后照样能用；`find_text` 得到的 ref 加到已有 ref 里。`input.mouse` / `input.touch` 的 `ref=`/`to_ref=` 和 `input.sequence` 里的 ref 同样检查。
- **`find_text`**：不给 `ref`，给 `find_text`（可加 `window`、`role`/`control_type`）。对名称（Linux 还有文本、描述；安卓是文字或描述）包含该文字的**唯一可见**元素执行，不分大小写，完全相同的优先，`action` 默认 click。没有可见匹配时说明有几个在屏幕外并给出先滚动的 ref；多个匹配列出最多 5 个候选（ref、角色、名称、位置）。
- **`ui.wait`** 每次一个条件，等它出现（`gone: true` 等它消失），超时报错；返回 `{"ok": true, "waited_ms": n, "matched": {"kind": ...}}`：
  - Windows：元素（`name`/`automation_id`/`control_type`/`class_name`，可用 `window`、`inside_class`、`not_inside_class` 缩小），单独 `window`（顶层窗口：标题子串、hwnd、exe 或中文名），或 `ocr_text`（对全屏或 `x,y,width,height` 做 OCR，约每秒一次）。
  - Linux：同 Windows，另有 `role`、`exact`，`ocr_text` 可配 `scale`/`origin_x`/`origin_y`、`zoom`。
  - 安卓：元素（`text`/`desc`/`id`/`class_name`/`clickable`），只给 `package` 等这个应用到前台，只给 `window` 等这个窗口；没有 `ocr_text`。
  - iPhone：元素（`text`/`desc`/`id`/`class_name`），只给 `package` 等 App 到前台，或 `ocr_text`（OCR，不需要 WebDriverAgent）。
- **`ui.element_at {x, y}`**（Windows、Linux）查某一点下面是什么控件，也给编号。
- **`ui.alert`**（iPhone）读系统 / App 弹窗：标题、内容和按钮；`action=accept` 点最后一个（允许 / 好），`dismiss` 点第一个，`button=文字` 点指定的。

平台：Windows ✓；Linux 要装 AT-SPI；安卓要开无障碍；iPhone ✓（读树不需要开自动化）。

## 窗口与中文窗口名

- `ui.windows` 列出窗口（Windows：hwnd、标题、pid、exe、状态、可见矩形；安卓：窗口 id、应用；iPhone：前台 App 的 bundle id、名字、pid，iOS 一次只显示一个 App）。
- `ui.window {action, title | exe | hwnd}`：focus、minimize、maximize、restore、close（像点 X，弹出保存框时返回 `dialog`）、move（`x/y/width/height`）、topmost、untopmost。focus 返回 `foreground` 说明窗口是否真的到了前台。Linux 另认 `id`（X 窗口 id）。
- **中文窗口名**：Windows 和 Linux 上所有 `window=` / `title=` 参数都支持常用中文名：`window=记事本` 能找到 "Untitled - Notepad" 和 "无标题 - 记事本"，`window=Notepad` 也能找到两者。先按标题子串匹配，再按程序名（`window=msedge` 就是 msedge.exe；Linux 是 AT-SPI 应用名，如 `evince`），最后才查别名；别名也会匹配程序名（如 `计算器` = CalculatorApp.exe）。具体的名字只代表它自己的程序（`Edge` 只是 Edge，`Chrome` 只是 Chrome）；只有泛称（`浏览器`、`Browser`）代表所有浏览器。「对手」程序永远不匹配：`微信` 不会选到企业微信，`记事本`/`Notepad` 不会选到 Notepad++，`Edge` 不会选到标题为 "Edge cases" 的 Chrome 标签页。内置：记事本、计算器、画图、文件资源管理器/资源管理器、任务管理器、命令提示符、终端、设置、控制面板、浏览器、微信、QQ、企业微信、钉钉、记事本++、写字板、截图工具；Linux：文本编辑器、终端、文件。自定义别名写在状态目录的 `window-aliases.json`：`{"我的编辑器": ["Visual Studio Code", "Code.exe"]}`，每个值既作标题片段也作程序名；格式错误时忽略。

平台：Windows ✓、Linux 桌面 ✓、安卓只有 `ui.windows`、iPhone 只有 `ui.windows`。

## 点按与手势

**电脑：`input.mouse {action, x, y, ...}`** 原始鼠标：move、move_by（相对 `dx/dy`）、click（默认）、double、right、middle、down、up、drag（`end_x/end_y` 或 `to_ref`）、scroll。x/y 是屏幕像素，或带上截图的 `scale/origin_x/origin_y` 直接用图片坐标；也可以用 `ref`（执行时再找一次控件的位置）。`window` 让它只在该窗口在前台时执行。动作按人手的节奏发送：点击前光标先停一下，拖放到目标上会停留再松开；执行前发现 Shift/Ctrl/Alt/Win 被卡住会先松开（`released_modifiers`）；拖放失败也会松开鼠标键。结果带 `foreground`（动作后前台窗口的标题和 exe）。

**安卓：`input.touch {action, x, y, ...}`** tap（默认）、double、long、swipe、drag（`end_x/end_y`、`duration_ms`）、pinch、multi；x/y 是屏幕像素，或带 `scale/origin` 用截图坐标，或 `ref`。
- `pinch`（Android 8.0+）：两指以 x/y 为中心张开，`scale_factor` >1 放大、<1 缩小（安卓的 `scale` 是截图缩放，所以用 `scale_factor`），可选 `distance`（起始两指距离）、`duration_ms`（默认 500）。
- `multi`（Android 8.0+）：`fingers=[[{x,y,t_ms},...],...]`，每根手指一组带时间的点，从第一个点按下到最后一个点抬起，点之间直线移动，重复同一点就是按住；最多 10 指，手指中途不会抬起。

**iPhone：`input.touch`** tap、double（`gap_ms` 默认 80）、long、swipe（`end_x/end_y` 或 `direction` up/down/left/right）、drag、pinch（`scale` 或 `scale_factor`、`distance`）、drag_collect、multi（最多 5 指）。坐标是最近一张截图的像素，或 `unit=fraction` 用 0–1 比例。
- swipe：上下滑停 120 ms 再抬（列表按移动距离滚动），左右滑是 180 ms 快速甩动（翻页）；`fling` 可改。
- drag：先按住不动（`hold_ms` 默认 600，桌面非编辑模式拿起图标用 1200）再移动，到终点停 `end_hold_ms`（默认 1000，叠到别的图标上成文件夹）再抬。
- drag_collect：按住 x/y 的图标，另一指依次点 `taps` 里的图标叠上去，再一起拖到终点（桌面多选）。
- `via`：auto（WebDriverAgent 在跑就用它，否则 CoreDevice HID）或 hid。`input.hid_config` 读 / 调 HID 路径的参数（`idle_close_ms` 默认 15000 等，排查新 iOS 用）。

平台：Windows、Linux（X11）用鼠标，没有触摸；安卓、iPhone 用触摸。iOS 的 drag_collect 安卓没有。

## 键盘与打字

`input.keyboard {text?, keys?, window?, check_foreground?}`

- `text` 输入文字（任何语言，包括中文和 emoji），长文字分小段按人手节奏输入。
- `keys` 按键或组合键：电脑上用 `+` 连（`ctrl+s`、`alt+f4`、`win+r`，Linux 有 `super`），依次按几个用逗号（`"ctrl+a, delete"`）或列表（`["ctrl+a", "delete"]`；`["ctrl", "s"]` 就是 `ctrl+s`），格式不对时报错里带示例。
- **媒体键**（所有平台）：`volume_up`、`volume_down`、`mute`、`play_pause`、`next_track`、`prev_track`、`media_stop`（也认 volumeup、playpause 等写法）。作用于整个系统，不检查前台窗口，不改变正在操作的程序。Windows 用 SendInput 媒体键，Linux 用 XF86Audio* 键，安卓用 AudioManager（音量键返回 `volume`/`volume_max`），iOS 用 HID 消费者键。
- 前台检查：默认（`check_foreground` true）前台窗口不是上次聚焦或点进去的那个（被弹窗抢了焦点）就拒绝打字；`window=` 只在该窗口在前台时打。`win+...`、`alt+tab`、`super` 会把新到前台的窗口设为目标。结果带 `foreground`。

平台差异：
- Windows：SendInput。`device.guide` 的 `capabilities` 里有前台窗口的输入语言和输入法是否中文模式。
- Linux（X11）：能打中文。
- 安卓：键名 back、home、recents、notifications、quick_settings、enter、backspace、delete、lock、screenshot、power、split_screen 加媒体键。
- iPhone：键名 home、enter、backspace、delete、tab、space、esc、上下左右、paste、select_all、lock、音量键加媒体键。App 在前台时粘贴；在后台时英文 / 数字逐键输入（`method=keys` 强制），中文和 emoji 由 App 自己的 XCTest 打字（不用 WebDriverAgent）：首页「中文打字」点「开启」（iOS 18–26 先开「设置 › 开发者 › 启用 UI 自动化」），屏幕会显示「自动化正在运行」，同时按住两个音量键可停止。`input.xctest {action: status|start|stop, idle_close_s?}` 查看 / 开启 / 关闭；打之前先查有没有键盘或选中的输入框，没有就不发（`reason=no_focus`）。详见 ios/README.md。

## 后台输入（Windows）

- `input.post {action, window?, x?, y? | ref?, text?, keys?, notches?, verify?}` 给窗口投递窗口消息，不把它调到前台、不动真鼠标键盘，你同时用电脑也不冲突。鼠标动作（click/double/right/middle/move/down/up/scroll）发给坐标下最深的子窗口，文字和按键（text/keys）发给该窗口有焦点的控件；带 `ref` 不给 `window` 时用那个控件的窗口。默认前后各画一次窗口比较，返回 `window_changed`。读真实键盘鼠标状态的程序（多数游戏、部分自绘控件）不认；Ctrl/Shift 组合键多数程序不认（返回 `note`）；长文本分批发送。
- 截图、OCR、以图找图的 `background=true` 见上。

平台：仅 Windows。

## 动作串、流程与触发器

**`input.sequence {steps, observe?}`** 一次提交一串鼠标键盘动作（`steps` 是对象数组），在设备上按精确间隔连续执行（每步可带 `repeat`、`gap_ms`；电脑上有 `key_down/key_up` 可按住键）。执行前整体校验，结束或出错时自动松开还按着的键和鼠标；返回 `timeline`。中途停下不报错，返回 `completed: false`、`stopped_at`、`error` 和已执行步骤的 timeline。
- 鼠标步骤可以用 `ref` 代替 x/y、`to_ref` 代替终点（执行到这一步再找控件；控件没了、不在屏幕上或被禁用就停）。任何一步可带 `window`：那个窗口不在前台就停。
- `expect`（条件对象，同 `trigger.start`：带颜色的 pixel、element、window、text、image，可加 `gone`、`timeout_ms`）：执行这一步前检查，最多等 `timeout_ms`，不满足就停；鼠标步骤带 expect 不写 x/y 时点在匹配位置。
- `observe`：动作前拍一张，动作后等画面静止（默认 0.25 秒，最多 3 秒），只返回变化的区域 `rect`、图片，`text=true` 还有文字行（带 ref），`full=true` 返回整个区域；Linux 还能报告新出现的无障碍文字。
- 一次里所有 `type` 合计最多 20000 字符，打字预估时间算进 600 秒等待上限；`wait` 步骤超过剩余时间只等到上限并停下。

**`routine.save {name, steps, description?}`** 把一串步骤（同 `input.sequence`，建议带 `expect`）存在设备上，步骤文字里的 `{{名字}}` 是占位符。`routine.run {name, vars?, observe?}` 直接回放，不用问 Muse，某个 expect 不满足就停下（说明画面变了）。`routine.list {name?}` 列出（运行次数、上次是否完成），`routine.delete {name}` 删除。

**`trigger.start {when, ..., steps?}`** 在设备上盯着，条件一满足就在毫秒级执行动作，不用等云端往返。
- 条件（电脑）：`pixel`（某点变成某颜色，不给颜色就是变了）、`change`（区域画面变化，默认平均差超过 20；基准在画面静止后取，动作自己造成的变化不会再触发）、`element`（控件出现）、`window`（窗口出现）、`text`（OCR 读到文字，也认 `rotate`/`vertical`）、`image`（模板图片出现，参数同 `screen.find_image`）；`gone=true` 反过来。事件类条件不会漏，每件事都触发（受 `cooldown_ms` 限制）：`process`（按 `exe` 名有进程启动，`gone=true` 是结束）、`file`（`path` 有新增 / 删除 / 修改 / 改名，可加 `recursive`、`pattern`、`events`）、`clipboard`（剪贴板变了，`text` 只在包含它时触发）、`foreground`/`shown`（有窗口到前台 / 新出现，可按 `window`、`exe`、`class_name` 过滤）。
- 动作 `steps` 同 `input.sequence`，不写 x/y 的作用在匹配位置；不给 steps 就只记录。默认每次变成满足时触发一次（`fire=edge`），`fire=level` 满足期间持续触发。
- 运行到 `max_fires`、`duration_ms`（默认 60 秒，最长 1 小时）或 `trigger.stop {id? | all}`；`wait=true` 等结束再返回；最多同时 8 个。`keep=true` 不限时长，保存在设备上，守护进程启动时（含开机自启）自动接着盯；暂时启动不了（窗口没开、锁屏）每隔 30 秒到 10 分钟重试，`trigger.list` 的 `waiting` 里能看到。
- `trigger.list {id?}` 看检查次数、触发次数、每次检查耗时和最近几次触发。`pixel`/`change` 在 Windows 优先用 DXGI 桌面复制读屏，不可用时退回 GDI（`capture` / `capture_note`；`MUSE_GADGET_CAPTURE=gdi` 强制 GDI）。
- `notify`（一段文字）：每次触发以这台设备的名义在 Muse 里发一条消息（最多每 5 秒一条，没发出去的次数在下一条里注明），触发器出错停止时也会发。`notify_chat` 发到那个旁聊；`notify_account` 发到本机另一个账号（见[账号间消息与对话](#账号间消息与对话)），`notify_gap_ms` 改间隔（不低于 5 秒）。

平台：
- Windows、Linux 桌面：全部 ✓。Linux 没有桌面时只有 `process`、`file`。
- 安卓：没有 `input.sequence` 和 `routine.*`；`trigger.start` 条件为 `element`（`text`/`desc`/`id`/`class_name`/`clickable`/`package`）、`window`、`pixel`、`change`（读截图，Android 11+，每秒最多约 3 次）、`foreground`、`notification`（通知或 toast，`text` 过滤）、`file`；步骤是 tap/double/long/swipe/drag/key/type/wait。
- iPhone：`input.sequence` 步骤 `do` = tap/double/long/swipe/drag/key/type/wait，`expect` 支持 OCR `text`、`element`、`image`；`trigger.start` 条件为 `text`（OCR）、`element`、`image`、`foreground`，`trigger.stop {trigger_id?}`；没有 `routine.*`、`notify`、`keep`。

## App 启动、前台 App 与打开链接

- **Windows `app.start {name, args?, wait_ms?}`** 启动程序（notepad、chrome、完整路径）或用默认程序打开文件 / 网址，等它的窗口出来，返回现在在前台的窗口（标题、exe、hwnd、`new_window`），并设为打字目标；标题里看不到要打开的文件、或程序带着旧文档打开（Win11 记事本会恢复上次的标签页）时 `note` 提醒先核对再打字。
- **Linux `app.start`** 同上：按程序名、菜单名（如「文本编辑器」）或完整路径启动，或用 xdg-open 打开文件 / 网址；hwnd 是 X 窗口 id。
- **安卓** `app.list {query?}` 列出可打开的 App（包名、名字、版本）；`app.start {package? | name? | uri?}` 按包名或名字打开 App，或打开链接 / intent（https:、tel: 等）。前台应用用 `ui.windows` / `ui.wait package=`。
- **iPhone** `app.list {query?, system?, running?}`（包名、桌面上显示的中文名、版本）；`app.start {package? | name? | uri?, restart?}`（在后台也能经 XCTest 打开任何链接，包括 prefs:）；`app.stop`、`app.install {url | path}`（为本机签名的 ipa）、`app.uninstall`。另有 `location.set {latitude, longitude}` / `location.clear` 模拟定位、`device.log {seconds?, filter?, max_lines?}` 读系统日志、`device.info`（型号、iOS 版本、电量、存储、低电量模式、是否锁屏）。

## 浏览器（browser.*）

用调试协议（CDP）直接操作 Chrome/Edge（Linux 还有 Chromium、Brave），不走无障碍接口。只连本机 127.0.0.1，不走系统代理，不允许网页连调试端口。

- `browser.start {browser?, profile?, port?, url?, attach?}`：默认用单独的配置目录（状态目录里的 browser-profiles，可多个，登录状态会保留）带调试端口启动浏览器，端口上已有浏览器就直接用（Chrome 136 起默认配置目录不允许开调试端口）。起不来时报错开头写原因：`not_installed`、`port_in_use`、`profile_in_use`、`launch_failed`、`port_timeout`。Linux 以桌面用户身份启动并带 `--force-renderer-accessibility`。
- `attach=true` 接管你正在用的 Chrome/Edge（你自己的配置和登录状态）：先在浏览器里打开 chrome://inspect/#remote-debugging（Edge 是 edge://inspect/#remote-debugging）开启远程调试（Chrome 144 起），浏览器会弹「Allow remote debugging?」，要在 60 秒内点允许。没有 DevToolsActivePort 文件时（用固定 `--remote-debugging-port` 启动的）改用调试端口（运行中浏览器的命令行、上次的端口、9222–9229，`found_by` 说明）。attach 失败时保持原来连着的浏览器。守护进程只保持一条连接，所有 browser.* 共用，浏览器关闭后的下一条命令才重连（重连又要点一次允许）。
- `browser.tabs {action?, tab?, url?}` 列出（当前标签页排第一）/ 打开 / 关闭 / 切换标签页。
- `browser.eval {expression, tab?, timeout_ms?}` 在页面里执行 JavaScript（Promise 会等）。
- `browser.navigate {url? | history?, wait?}` 打开网址或后退 / 前进 / 刷新，等新页面加载完。
- `browser.input {action, selector? | x,y?, text?, keys?, dx?, dy?, force?}` 发可信的鼠标键盘事件（click/double/right/hover/type/keys/scroll），浏览器在后台、被挡住都能用。按选择器（CSS、`//` XPath、`text=` 按文字）找元素时会等它出现、滚到中间、位置稳定，被别的元素挡住就报出挡住的是谁（`force=true` 照点），输入后读回核对，点开了新页面或弹框会说明。
- `browser.screenshot {selector?, full_page?, max_width?, quality?, save_path?}` 截标签页（后台也行）。
- `browser.dialog {accept?, text?}` 回答页面弹出的 alert/confirm/prompt（有弹框时其他命令会报告）。

平台：Windows、Linux 桌面 ✓；安卓、iPhone ✗。

## 输入独占与排队

一次只有一个命令在动鼠标键盘：`input.*`、会点击或输入的 `ui.act`、`input.sequence`、`routine.run` 和触发器的步骤排队执行（Windows、Linux 桌面、安卓相同）；等 5 秒还被占着就返回 `input busy with <命令> for N s`（触发器这次记为 skipped）。超过 620 秒或触发器被停止时，打字在下一小段处停下。后台截图（PrintWindow）、OCR、UIA invoke 卡住时会在 5/60/10 秒后返回错误，不再占住命令。多账号时还有控制权锁，见[多个 Muse 账号](#多个-muse-账号)。

## 设备状态与诊断

- `device.health`：主机名、系统版本、内存、磁盘；Windows 还有是否管理员（`elevated`，为 true 才能操作管理员窗口）、会话（`session`：本机控制台 / 远程桌面，是否断开、锁屏，截图黑屏或输入无效时 `note` 说明原因）、DPI、UIA 顶层窗口数、`keep_awake`；守护进程自己的 `daemon`（pid、`rss_mb`、线程数）、`ocr`、`find_image.engine`、`proxies`、`relay`、`link`（每个账号的连接步骤）、`last_crash`、`last_update`/`last_rollback`、`auto_update`、多账号时的 `accounts`/`control`、`recent_messages`。安卓有电量、屏幕、权限、`build`；iPhone 有开发者服务、DDI、屏幕、`location_keepalive`/`location_permission`、`input.xctest` 状态等。
- `device.guide`：这台设备的说明，并现场附带 `capabilities`（本地时间、是否管理员、会话、各显示器位置和缩放、前台窗口、输入语言和输入法状态、OCR 是否可用、正在运行的触发器数）。
- `device.diagnose`：逐项检查并给出处理办法（ok / warn / problem）：每个账号的连接、代理、CA 证书列表、令牌续期、状态目录能否写、磁盘、最近的崩溃、卡住的调用；安卓还有无障碍、电池优化、通知、截图权限。同时只跑一次。

平台：`device.health`、`device.guide` 所有平台；`device.diagnose` 电脑和安卓；`device.info`、`device.log` 仅 iPhone。

## 更新

- `device.update {check_only?, version?, force?}`（Windows、Linux）从 GitHub 正式发布的版本更新自己：下载 zip（核对大小和 sha256），先在另一个 Python 里加载一遍，备份后替换文件（中途断电 / 崩溃下次启动自动恢复；被锁住的 exe 改名为 `.old`），然后重启（自启任务在就用任务拉起），断线约半分钟；依赖有变时在旧进程退出后、新版启动前安装。同一时间只跑一个更新（第二个返回 `in_progress`）。新版进程退出，或 10 分钟内没连上 Muse（网络不通时再多等最多 10 分钟），就恢复备份并启动旧版。不论成败，重连后在 Muse 聊天里发一条消息说明；`device.health` 的 `last_update`（含 `relaunch`）和 `last_rollback`（`kind`：exited / timeout / not_started / dependencies / interrupted，带 `exit_code`、`log_tail`）。proxy.txt、relay.txt、自定义命令、令牌、模板和流程不动。`version` 写不写 v 都行；`check_only=true` 只看有没有新版和更新说明。
- `device.auto_update {enabled?}` 自动更新（Windows 和 Linux，默认开）：启动约 10 分钟后查一次，之后每 6 小时（带随机偏移），失败按 1、2、4…最多 24 小时退避。只装比当前新的正式版，不装预发布、不降级。只在空闲时装（没有命令在跑、5 分钟内没有命令、没在输入；触发器不挡），忙就每 10 分钟再看，最多等 24 小时。安装前先问拦截规则（`device.update` 带 `{"auto": true}`），被拒就不装。回滚过的版本不再自动装，直到出了更新的，或 24/48/96… 小时后再试；手动退回旧版后自动更新暂停，直到出了比退回前更新的版本。关闭：`device.auto_update {enabled: false}`（存 `auto_update.json`）或 `MUSEGADGET_AUTO_UPDATE=0`。
- 安卓在 App 的「更新」卡片更新（安装时系统会让你确认）；iPhone 重新侧载新 ipa。
- 发布页有 `SHA256SUMS`，可核对下载的文件：`sha256sum -c SHA256SUMS --ignore-missing`。

## 自定义命令

不改代码也能给 Muse 加命令（做法和官方 Linux SDK 一样）。Windows 菜单 10 / Linux 菜单 7 打开自定义命令文件夹（Windows 默认 `%LOCALAPPDATA%\MuseGadgetWin\commands`，Linux 在状态目录下；环境变量 `MUSEGADGET_COMMANDS_DIR` 可改），每个命令放一个 JSON 文件，文件名就是命令名，比如 `backup.photos.json`：

```json
{
  "description": "把今天的照片复制到 NAS。",
  "exec": ["C:\\Tools\\backup.ps1"],
  "optional": {"dry_run": {"type": "boolean", "description": "只列出不复制。"}},
  "timeout_ms": 120000
}
```

- 命令名：小写字母、数字、下划线，用点分成至少两段；不能以 `system.`、`file.`、`device.`、`link.`、`ui.`、`screen.`、`input.`、`trigger.`、`browser.` 开头。
- `description`、`required`、`optional` 原样发给 Muse；参数类型可用 `string`、`integer`、`number`、`boolean`、`object`、`array`。
- `exec`：程序的绝对路径加参数，不经过 shell、不弹窗口，以守护进程的用户身份运行（管理员自启就是管理员）。`.ps1` 用 PowerShell 跑，`.bat`/`.cmd` 用 cmd 跑，`.py` 用守护进程自己的 Python 跑。
- 参数以一个 JSON 对象从标准输入传给程序；程序在标准输出打印一个 JSON 对象就作为结果返回，打印别的就放在 `output` 里。退出码不为 0 或超过 `timeout_ms`（默认 30 秒，最长 600 秒）算失败，失败原因取标准错误的最后一行。
- 守护进程启动时读一次，改完要重启守护进程。写错的文件跳过，原因记在日志里；注册消息超过 256 KB 时多出来的会被跳过。
- 这个文件夹里的东西等于让 Muse 直接执行的程序：只放你自己写的、信得过的。

平台：Windows、Linux ✓；安卓、iPhone ✗。

## 拦截规则

想让某些命令先过你自己的检查，就在状态目录放一个 `guard.json`，重启守护进程生效：

```json
{
  "exec": ["%LOCALAPPDATA%\\MuseGadgetWin\\guard.ps1"],
  "commands": ["system.run", "file.write", "code.run"],
  "timeout_ms": 5000
}
```

- 列在 `commands` 里的命令（默认 `system.run`、`file.write` 和 `code.run`，`["*"]` 表示全部）执行前，先运行 `exec`，把 `{"command": 命令名, "params": 参数}` 从标准输入传给它。退出码 0 放行；不为 0 就拒绝，它打印的最后一行作为原因返回给 Muse。
- `exec` 写法同自定义命令，可以用 `%LOCALAPPDATA%` 这类环境变量。
- 检查程序起不来、超过 `timeout_ms`（默认 5 秒，最长 60 秒），或 `guard.json` 写错，都按拒绝处理（写错时拒绝 `system.run`、`file.write` 和 `code.run`，原因记在日志里）。
- 没有 `guard.json` 就不检查。每次检查要多启动一次程序（PowerShell 约几百毫秒），只列真正要管的命令。`code.run` 里的 `call()` 和自动更新（`device.update` 带 `{"auto": true}`）也会过它。
- `examples` 文件夹里有一份示例（`guard.json` + `guard.ps1`）：拒绝格式化 / 清空磁盘、删除盘符根目录和系统目录、结束系统关键进程、往系统目录写文件。它防的是误操作，不防故意绕过：同一件事 PowerShell 有很多写法。复制到状态目录即可启用。

平台：Windows、Linux ✓；安卓、iPhone ✗。

## 多个 Muse 账号

几个 Muse 账号可以同时控制同一台设备。

- **配对**：先正常配对主账号（`main`）。再加一个：控制中心「账号管理 › 添加账号」、Windows 菜单 11、Linux 菜单 8，或 `python .\winpair.py --random-addr --account work`（名字只能用字母、数字、`-`、`_`），用那个账号的手机和 SDK token。每个账号的配对存在状态目录的 `accounts\名字`，身份各自随机生成。安卓 / iPhone 在 App 里先填账号名再配对或导入。
- **一个守护进程**：启动时把所有配好的账号一起连上，共用命令、拦截规则、自定义命令、浏览器连接和更新。控制中心添加 / 导入后会在后台重启守护进程让新账号上线；命令行加的要重启守护进程。
- **控制权**：哪个账号发了动鼠标键盘的命令（电脑上 `input.*`、`ui.act`、`ui.window`、`routine.run`、`browser.input/navigate/dialog`，以及它的触发器动作；iPhone 还有 `app.*`、`clipboard.set`、`location.*`），就由它控制，最后一次动作 60 秒后放开；这期间别的账号的这类命令被拒绝（返回谁在控制、还剩几秒），触发器这次不执行动作（`last_fires` 里 `skipped`）。截图、读界面、`system.run` 不受限。
- **主账号**随时能直接拿到控制权：控制中心「设置主账号」、Windows 菜单 12、Linux 菜单 9（写进 `primary.txt`，几秒内生效，不用重启），或启动时加 `--primary 名字`（优先于文件）；都没设就是 main。只能在这台设备上改，Muse 那边改不了。删除主账号时自动交给下一个账号（main 在前、其余按名字排），运行中删除几秒内生效。
- **名字和备注**：各平台统一显示账号：名字 = 该账号的 Muse 名字（上线后从 Muse 读到，存在账号目录的 `muse.json`），读不到时显示账号 ID；重名时按顺序加 1、2、3。备注是自己写的说明（最多 32 字，存 `notes.json`），显示在名字旁边（`小弟1 · 书房那台`）：控制中心「账号备注」、Windows 菜单 14、Linux 菜单 10、安卓 / iPhone 账号卡片，或 `python -m musegadget.transfer --account main note --text 书房那台`（留空删除）。账号 ID 不变，`primary.txt`、导入导出和 `--account` 仍用 ID。
- **导入 / 导出 / 删除**：`pairing.json` 和 `sdk_token` 在电脑、安卓、iPhone 之间文件互通，换设备不用重新配对：控制中心「导入配对」「导出配对」（导出时可勾选在本机停用该账号），或命令行 `python -m musegadget.transfer --account 名字 <子命令>`：`import pairing.json sdk_token`（`--force` 用旧文件覆盖）、`export --kind pairing|token --out 目录`、`forget`（删配对，留令牌）、`delete`（删账号）。导入的 `pairing.json` 比本机同一份配对的令牌旧时会先询问（旧令牌可能已作废）。同一份配对不能两台设备同时在线。删除账号后记得在 Muse App 里移除设备。
- **连接日志**（Windows、Linux、安卓）：每个账号连 Muse 的每一步都写日志：`link[账号] attempt N: 步骤 (详情)`，失败写 `link[账号] attempt N failed at 步骤: 原因 (连续 M 次)`。步骤依次是 token、api（带地址和走直连还是哪个代理）、vm、connect、handshake、register、online，失败后 wait。`device.health` 的 `link` 按账号给出 `step`、`detail`、`attempt`、`failures`、`last_error` 和一行中文 `text`。link.register 45 秒没回应就断开重连。不记录任何令牌。

平台：Windows、Linux、安卓、iPhone ✓（iPhone 每个账号的配对另存钥匙串，删 App 重装后自动恢复）。

## 账号间消息与对话

- `message.send {to_account, text, chat?}` 直接给本机另一个已配对账号的 Muse 发一条聊天消息（`to_account` 填 ID 或显示名），带上来源账号和设备；同一对账号之间至少隔 5 秒、每小时最多 60 条（`MUSEGADGET_NOTIFY_HOURLY`，和触发器共用），对方不在线、拒收或太频繁时报错说明。`MUSEGADGET_NOTIFY_BLOCK=账号,…`（或 `*`）让这些账号不收别的账号的消息。
- **默认旁聊**：`message.send` 不带 `chat` 时，发到目标账号设置的收件会话，没设就发到主会话；触发器 `notify_account` 不带 `notify_chat` 时同样。每个账号用 `message.inbox` 为自己设一次（设备级设置；可以查看任何账号的，只能设置或清除自己的，因为会话 id 属于该账号的 Muse）：
  - `message.inbox chat=<会话 id>` 设置自己的（用 `account=` 指定别的账号会被拒绝）
  - `message.inbox clear=true` 恢复为主会话
  - `message.inbox account=<id>` 查看一个；不带参数列出所有账号

  明确给出的 `chat` 总是优先。结果包含 `chat`（会话 id 或 `"main"`）和 `chat_from`（`given` / `inbox` / `main`）；`device.health` 中每个账号显示 `inbox`。
- **触发器通知到别的账号**：`trigger.start notify_account=<账号>`，消息带来源账号、设备、触发器 id 和第几次触发，默认最多每 30 秒一条；账号不存在、不在线或拒收时当场报错并列出可选账号，触发时对方掉线记进 `last_error` 并告诉创建者一次，对方账号已删除时触发器结束（`reason=account_gone`）。
- **对话记录**：每次跨账号投递（成功或当场失败）连同正文记在状态目录的 `ai-chat.json`，最多 200 条，旧的自动删除，重启还在。`device.health` 的 `recent_messages` 给出最近 10 条（谁→谁、时间、`ok`、`via`、失败原因），**不含正文**。
- **对话页**：Windows 控制中心「对话」、安卓 App「对话」、iPhone App「对话」标签、Linux 菜单 11（`python -m musegadget.chatview`，`--all` 打印一次就退出）：像群聊一样看，会话列表（「全部」和每一对账号，未读数），点进去是聊天记录（头像用账号名第一个字和固定颜色，各平台同一账号同一颜色；名字旁标主账号 / 辅助账号；「→ 接收方 · 时间 · ✓/✗」），「全部」里可按账号筛选，可清空。控制中心和安卓的账号卡片下有一行「最近消息」。

平台：Windows、Linux、安卓、iPhone ✓；iPhone 的触发器没有 notify，所以没有 `notify_account`。

## 网络：代理与自备中转

**代理**：直连 Muse 受限的网络把代理地址写进程序目录的 `proxy.txt`（控制中心「编辑代理和中转」、Windows 菜单 15），或加 `--proxy http://PROXY_HOST:PORT`。也支持 SOCKS5：`socks5://地址:端口`，有账号写 `socks5://用户名:密码@地址:端口`（密码里的特殊字符用 % 编码，比如 @ 写成 %40；不写端口默认 1080）。可以写多行（`--proxy` 用逗号隔开）组成代理池，`direct` 表示直连：启动时同时测每个代理连 Muse 的速度，用最快的；连接失败或超时就重测其余的，换到最快的那个，失败的 5 分钟内不再选；连接正常时不会为了更快而断开，每次重连前超过 10 分钟会重新测速。配对、和 Muse 的连接、`device.update` 都走代理，SOCKS5 由代理解析域名；代理不会传给 `system.run` 启动的程序。`device.health` 的 `proxies` 显示每个代理的延迟、错误和是否在用（有多个代理时）。安卓在账号卡片里填代理，没填时用系统设置里的代理（Wi-Fi 或全局代理）。

**自备中转域名（可选）**：国内网络直连官方服务器会被重置时，可以填一个**你自己部署**的中转域名（不是公共代理）。默认空，空就和以前完全一样直连官方。现成的 Cloudflare Worker 代码和部署步骤见 [`relay-worker/`](relay-worker/README.md)（控制中心和安卓 App 里也有「部署自己的中转（Cloudflare Worker）」说明，可复制代码）。

- 在哪填：电脑写进程序目录的 `relay.txt`（第一行一个域名，可带 `:端口`），或设环境变量 `MUSEGADGET_RELAY`（设了就以它为准，设成空表示不用中转）；控制中心「设置 › 编辑代理和中转」；Windows 菜单 15；安卓「中转域名（可选，自备）」；iPhone「Muse › 中转」。`relay.txt` 和 `proxy.txt` 一样，更新时保留。
- 写法：只写域名（可带 `host:port`），小写字母、数字、`-` 和点，至少一个点，或一个 IPv4 地址；不要 `https://`、路径、用户名；官方域名会被拒绝。默认端口 443。
- 配对不变：Muse App 发来的地址（`api_url`、`api_url_v2`、`noise_host`）照旧只认官方域名并照原样保存。只在连接时把 `api.muse.ai`、`hatch-api.meta.ai` 和 `hatch.metaaivm.com` 换成中转域名；设了中转后连接只能去官方域名或这个中转。TLS 校验（证书要对中转域名有效）、Noise 密钥和握手都不变。设了代理时照样经代理连中转，测速也测中转。空闲 30 秒发一条加密的空控制消息保活。`device.health` 和界面状态显示 `relay`（只显示域名）。
- 中转要转发的内容（`<relay>` 为配置的域名，非 443 时带 `:port`；TLS SNI 和 `Host` 都是 `<relay>`）：

  | 客户端发出 | 中转转发到 |
  |---|---|
  | `https://<relay>/api/<path>?<query>`（GET `/api/fetch_vms`、POST `/api/device_token/refresh`） | `https://api.muse.ai/<path>?<query>`：方法、正文和头（`Authorization`、`X-API-Version`、`Content-Type`、`User-Agent`）不变，`Host: api.muse.ai`；响应原样返回 |
  | `https://<relay>/hatch-api/<path>?<query>`（同样两个路径，配对里写的是旧的 `hatch-api.meta.ai` 时） | `https://hatch-api.meta.ai/<path>?<query>`，同上 |
  | WebSocket 升级 `wss://<relay>/v1/noise?vm_id=<id>`，带 `Authorization: Bearer <vm token>` | `wss://hatch.metaaivm.com/v1/noise?vm_id=<id>`，带同样的 `Authorization` 和 `User-Agent`；之后每个二进制帧双向原样转发；上游升级返回 401/403 时也返回 401/403 |

- 注意：只转发这几条路由，其余一律 404，免得成了公开代理。客户端只跟随中转自己域名内的重定向，指向 `api.muse.ai` 的 `Location` 不跟随。握手后的 Noise 帧在设备和 Muse VM 之间端到端加密，中转看不到也改不了；**但中转会终止 TLS**，能看到 HTTPS API 的请求和回复（设备访问令牌和刷新令牌、`fetch_vms` 里的 VM 令牌）以及升级请求的 bearer 头。所以中转必须是你自己的。

平台：代理 Windows / Linux / 安卓；中转 Windows / Linux / 安卓 / iPhone。

## 稳定性、故障报告与日志

- 断线重连：稳定连了 30 秒以上的连接断开，约 1 秒后重连；一直连不上的按 2、4、8…最多 60 秒退避（iPhone 最多 30 秒）。
- 同一条命令不会执行两次：结果在路上丢了时 Muse 会用同一个编号再发一次。守护进程（和 iPhone App）记得最近 64 条命令（10 分钟内）的结果，重发时直接回上次的结果（`input.*`、`app.start`、`system.run` 都不会重复）；第一次还在执行时，重发的等它做完。
- 设备令牌续期中途断网或进程被杀，不会丢配对：续期前先在状态目录记一笔（`.rotation.json`，只有令牌的哈希），新令牌一到就原子写入 `pairing.json`，停止时最多等 8 秒让它写完。没收到回答的续期，5 分钟内（重启后也一样）不会再用同一个令牌续，因为服务器只认落后一次的旧令牌；连续两次续期都中断才可能需要重新配对。
- 崩溃报告：守护进程或某个账号的连接循环因异常退出时，记下异常类型和出错位置（文件名:行号 函数名，不含报错文字、路径、令牌）；下次连上 Muse 后按官方协议发一次 `link.error_report`。`device.health` 的 `last_crash` 显示最近一次（`sent` 表示 Muse 是否已收到）。正常停止、重启电脑、更新都不算崩溃。安卓 App 的崩溃也会记下，下次启动守护时报告。`MUSEGADGET_ERROR_REPORT=0` 关闭。
- 被泄露的根证书：CA 列表里还有 `emSign ECC Root CA - G3` 或 `Comodo AAA Services root`（CVE-2026-144304）时，连接 Muse 和 API 不信任它们，`device.diagnose` 会提示。安卓版用 Chaquopy 17.2.0（自带的 CA 列表已去掉这个根），iPhone 桥接库的 webpki-roots 在 CI 里检查；CI 发现打包了这些根就失败（`tools/check_ca_roots.py`）。
- 报告此设备：安卓「健康自检 › 报告此设备」，电脑上 `python windaemon.py --report`，生成一段不含令牌、设备 ID、IP、账号、主机名的报告，先给你看全文，再打开填好的 GitHub [设备报告](https://github.com/caichengle666/muse-gadget-hub/issues/new?template=device_report.yml)。
- 日志：电脑在状态目录的 `windaemon.log`（控制中心「设置 › 日志与文件」、Windows 菜单 8、Linux 菜单 6）；控制中心自己的操作在 `gui-actions.log`；配对在 `winpair.log`。安卓「健康自检 › 导出日志」（已脱敏）和 logcat；iPhone「工具 › 运行记录」。

## 后台保活与远程桌面

- **Windows**：守护进程运行期间让显示器保持常亮（不按任何键；`MUSE_GADGET_KEEP_AWAKE=0` 关闭）。屏幕须解锁；管理员窗口需要守护进程以管理员运行（菜单 3 / 5）。用系统远程桌面连的电脑，关掉远程窗口桌面就停了：要断开又让 Muse 继续用，选菜单 9 或控制中心「切换本机控制台」（把会话转给本机控制台，需要管理员）。
- **Linux**：systemd 系统服务开机就运行，不用登录；屏幕控制要有活动的 X11 桌面。
- **安卓**：电池设为不受限制，部分国产系统还要允许自启动和后台运行；看门狗会周期性尝试拉起服务（实际时机受系统限制），回到 App 时服务停了会立即恢复，网络恢复时立即重连。
- **iPhone**：只用粗略定位保活（3 公里，不用 GPS，不存不传），上线或配对时开、下线就停；定位权限要选「始终允许」，锁屏才不掉。「设置 › 后台 › 离线也常驻」默认关。没有静音播放，不占声音会话和麦克风，通话不受影响。下线时同时关掉自动化（「自动化正在运行」提示消失），再上线后第一次打中文自动重建 XCTest 会话。划掉 App 或重启手机后要打开一次 App。`device.health` 看 `location_keepalive`、`location_permission`。

---

# 故障排查

- App 列表没有设备：确认允许社群设备已开；广播必须是双 UUID 轮播（默认 gadget 形态）；setup-only 广播 App 不列。
- 点连接报「需要更新固件」：老版本 UUID 字节序问题（128 位 UUID 空中须全小端），已修复，用最新版本。
- `SDK token: none`：没配 token，按上面申请，首次运行会提示输入。
- CSR 老芯片 LE Set Event Mask 报错 0x12：已自动回退保守掩码。
- 找不到适配器：Zadig 没换 WinUSB，或型号不在自动探测列表，用 `--vid/--pid` 指定。
- 配对成功但 App 报网络错误：守护进程没上线，启动守护进程后设备变在线，红色提示是旧报错可忽略。
- 一直「正在连接」：看 `device.health` 的 `link` 或日志里的 `link[账号] attempt N failed at 步骤`；国内直连被重置就设代理或自备中转；再跑 `device.diagnose`。
- 截图黑屏或输入无效（Windows）：看 `device.health` 的 `session.note`（锁屏、远程桌面已断开等）。
- 操作不了管理员窗口：用管理员启动（菜单 3）或装管理员自启（菜单 5），`device.health` 的 `elevated` 应为 true。
- Linux `ui.tree` 读不到窗口：看返回的 `reason: no_tree` 和 `apps`；装 AT-SPI，浏览器 / Electron 带 `--force-renderer-accessibility` 启动，程序要和守护进程用同一个会话 D-Bus。
- 安卓：无障碍「已启用但未连接」时到系统设置关掉再打开；启动被系统拦截时检查电池和厂商后台设置；32 位设备装 armv7 包。
- Linux + iPhone 配对问题：见上面[Linux + iPhone 配对排查](#linux--iphone-配对排查)。iPhone App 本身的问题见 [ios/README.md](ios/README.md) 的已知限制。

# 发布须知（维护者）

- 发布全部在 GitHub Actions 完成，不用本地编译：把 `musegadget/__init__.py` 的 `__version__` 改成新版本并合入 main，然后推送同名标签（如 `git tag v0.2.15 && git push origin v0.2.15`）。`Release` 工作流会跑测试，编译 APK（64 位和 32 位 armv7）和控制中心 `Muse-Gadget-Gui.exe`，打包两个 zip，生成 `SHA256SUMS`，再发布 Release。标签和版本号对不上会直接失败。手动运行（Actions › Release › Run workflow）是演练，只产出构建文件，不发布。
- `muse-gadget-windows.zip`：Python 包、PowerShell 菜单和脚本、`Muse-Gadget-Gui.exe`、`zadig.exe`（2.9，固定 sha256）。`muse-gadget-linux.zip`：同一个包，去掉所有 Windows 专用文件。打包规则见 `tools/make_release.py`。
- APK 用仓库 Secrets 里的发布密钥签名：`MUSE_KEYSTORE_BASE64`（keystore 文件的 base64）、`MUSE_KEYSTORE_PASSWORD`、`MUSE_KEY_ALIAS`。必须是以前发布 APK 用的同一把钥匙，否则手机上无法覆盖安装。没有密钥时打标签会失败。
- **`muse-gadget-windows.zip` 必须一直上传**：0.2.3 及更早的客户端只认这个名字（0.2.3 还认 `muse-gadget-hub.zip`），少了它们的 `device.update` 会报找不到资产。0.2.5 起 Windows 只更新 Windows 包，Linux 优先 Linux 包。
- iPhone：`.github/workflows/ios.yml` 构建 `MuseGadget-unsigned.ipa`（和 `WebDriverAgent-unsigned.ipa`）；推送 `ios-vX.Y.Z` 标签时作为预发布资产上传。

# 安全警告

配对后你的 Muse 能在这台电脑上以登录用户身份执行任意 PowerShell / bash 命令（Linux 上是 root），等于完全控制；安卓和 iPhone 上能读屏、点按和打字。只配对你自己的 Muse 账号，SDK token、导出的 `pairing.json` 和状态目录（Windows `%LOCALAPPDATA%\MuseGadgetWin`，Linux `/var/lib/muse-gadget`）不要外泄；蓝牙中继口令同理。自备中转能看到 API 令牌，必须是你自己的。自定义命令文件夹和拦截规则里只放你信得过的程序。社群设备未经 Meta 验证，自行承担风险。

# 许可与致谢

Apache-2.0。`musegadget/` 移植自 facebookincubator/muse-gadget-sdk，见 LICENSE 和 NOTICE。iPhone App 的输入时序、虚拟键盘打字等参考了 [Pinky](https://github.com/DIYgod/pinky)（Apache-2.0）的实测结论，控件树读取、打开链接、锁屏状态等参照 [WebDriverAgent](https://github.com/appium/WebDriverAgent)（BSD-3-Clause）的做法，均为重新实现；iOS 部分另见 `ios/NOTICE` 和 `ios/LICENSE-MuseDive.txt`。

---

# English summary

muse-gadget-hub turns a Windows or Linux PC, an Android phone (7.0+, no root) or an iPhone (experimental, iOS 17.4+) into a Muse community gadget: pair once over Bluetooth, then Muse runs commands, reads and writes files, sees the screen, taps and types on it over the network, like the official Linux musegadget. On Windows the Bluetooth stack is bypassed: Zadig switches the adapter to WinUSB and the chip is driven over HCI with the official SDK pairing code (vendored, Apache-2.0); on Linux the adapter is borrowed from BlueZ through the HCI user channel.

**Setup.** Python 3.10+, a Bluetooth adapter (Intel 8087:0032, CSR8510 0a12:0001, TP-Link UB500, Realtek RTL8761B, Broadcom 05ac:828d verified; others auto-detected or `--vid/--pid`), Muse app › Settings › Devices › Developer mode › Allow community devices, and an SDK token (48 chars, `mgst_`) from the same page or https://gadgets.muse.ai.

- Windows: unzip `muse-gadget-windows.zip`, switch the adapter to WinUSB with Zadig, then double-click `Muse-Gadget.bat` (native control center: Overview, Accounts, 对话, Settings) and pair, or `Muse-Gadget.bat menu` item 1, or `python -m pip install -r requirements.txt` + `python .\winpair.py --random-addr`. Tap `MuseGadget-XXXXXX` in the Muse app and confirm. Run with the control center, menu items 2–7 (autostart: 5), or `python .\windaemon.py`.
- Linux: `muse-gadget-linux.zip`, `bash muse-gadget.sh` (1 pair, 2 run, 3 systemd autostart, 8 another account, 11 对话); state in `/var/lib/muse-gadget`. Optional AT-SPI for `ui.*`. X11 only.
- Android: install `muse-gadget-android.apk` (32-bit: `-armv7.apk`), enable the accessibility service, save the token, pair or import `pairing.json` + `sdk_token`, tap Start.
- iPhone: see [ios/README.md](ios/README.md).
- No Bluetooth on a VPS: USB passthrough, import a pairing exported elsewhere, or the `hcibridge.py` relay.

**Features** (sections above, Chinese): `system.run`/`file.*`/`code.run`; clipboard; `screen.capture` with a labelled screen-coordinate dot grid; `screen.ocr` (PaddleOCR, optional; Apple Vision on iPhone) and `screen.find_image`; accessibility trees `ui.tree/find/act/wait/element_at` with refs, stale-ref checks and `find_text`; windows and Chinese window names (`window-aliases.json`); mouse / touch gestures (Android and iPhone pinch and multi-finger; iPhone drag_collect); keyboard incl. Chinese typing and media keys on every platform; `input.post` background input (Windows); `input.sequence`, `routine.*`, `trigger.*`; `app.*`; `browser.*` over CDP; device health / guide / diagnose; `device.update` and `device.auto_update`; drop-in commands; `guard.json`; several Muse accounts with a control lock, primary account, notes and import/export; `message.send` / `message.inbox` and the 对话 pages; proxy pool and a self-hosted relay domain (`relay.txt`, [relay-worker/](relay-worker/README.md)); reconnects, no repeated commands, safe token renewal, crash reports, `--report`; background keep-alive (iPhone: coarse location only).

**Security.** Pairing gives your Muse full command execution as the signed-in user (root on Linux). Pair only your own account and keep the SDK token, exported pairings and the state folder private. A relay terminates TLS and sees API tokens, so it must be your own. Community device, not verified by Meta; use at your own risk.

**License.** Apache-2.0; `musegadget/` is ported from facebookincubator/muse-gadget-sdk (see LICENSE and NOTICE).
