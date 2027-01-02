# muse-gadget-hub

把 Windows / Linux 电脑、安卓手机和 iPhone 变成 Muse 的小工具设备（社群设备）。蓝牙配对一次，之后 Muse 就能通过网络在这台设备上执行命令、读写文件、看屏幕、点按和打字，用法和官方 Linux 版 musegadget 一样。

English summary: see [the end of this file](#english-summary).

## 支持平台一览

| | Windows 10/11 | Linux | 安卓 7.0+ | iPhone（实验，iOS 17.4+） |
|---|---|---|---|---|
| 配对方式 | 电脑蓝牙（先用 Zadig 换驱动） | 电脑蓝牙（免换驱动） | App 用手机蓝牙；或导入电脑的配对文件 | App 蓝牙配对；或导入配对文件 |
| 执行命令 `system.run` | PowerShell | bash（root） | sh（免 root） | ✗ |
| 文件 `file.*`、`code.run` | ✓ | ✓ | ✓ | ✗ |
| 截图 / 坐标网格 | ✓ / ✓ | ✓ / ✓ | 11+ ✓ / ✓ | ✓ / ✓ |
| 文字识别 / 以图找图 | ✓（可选组件） | ✓（可选组件） | 11+ ✓ / ✓（内置，离线） | ✓ / ✓ |
| 界面树 `ui.*` | ✓ | ✓（需装 AT-SPI） | ✓（需开无障碍） | ✓ |
| 点按与手势 | 鼠标 | 鼠标 | 触摸，含双指缩放、多指 | 触摸，含双指缩放、多指、桌面多选 |
| 键盘打字（含中文） | ✓ | ✓ | ✓ | ✓（中文需开启「中文打字」） |
| 媒体键 | ✓ | ✓ | ✓ | ✓ |
| 后台输入 `input.post` | ✓ | X11 ✓ | ✗ | ✗ |
| 动作串 / 流程 / 触发器 | ✓ / ✓ / ✓ | ✓ / ✓ / ✓ | ✓ / ✓ / ✓ | ✓ / ✗ / ✓ |
| 浏览器 `browser.*` | ✓ | ✓ | ✗ | ✗ |
| App 启动 | `app.start` | `app.start` | `app.list`、`app.start` | `app.list/start/stop/install/uninstall` |
| 剪贴板 | ✓ | ✓（要 xclip / xsel / wl-clipboard） | ✓ | 仅 App 在前台时 |
| 自定义命令、拦截规则 | ✓ | ✓ | ✓ / ✓（App 里管理） | ✗ / ✓（App 内规则） |
| 动作结果 `outcome` | ✓ | ✓ | ✓ | ✓ |
| 有人在用时暂停 `human_input` | ✓ | X11 ✓ / Wayland ✓（root） | ✓（近似：点击、输入、切换 App） | ✓（近似：本 App 内触摸、App 被激活、解锁） |
| 多个 Muse 账号、账号间消息 | ✓ | ✓ | ✓ | ✓ |
| 代理 / 自备中转 | ✓ / ✓ | ✓ / ✓ | ✓ / ✓ | ✓ / ✓ |
| 自动更新 | ✓ | ✓ | App 内「更新」卡片 | 重新侧载 |

Linux 桌面支持 X11 和 Wayland（Ubuntu/Fedora 的 GNOME、KDE Plasma、sway、Hyprland 等）。Wayland 上：列出和切换窗口在 sway、Hyprland、KDE 直接可用，GNOME 要装 Window Calls 扩展；后台输入和截图 / 窗口 / 剪贴板触发器只在 X11 上有。没有桌面（服务器）时只有 `system.run`、`file.*`、`code.run`、`device.*`、`message.*` 和进程 / 文件触发器。

---

# 快速开始

## 一键安装

**Windows**（PowerShell 里运行，不需要管理员）：

```powershell
irm https://raw.githubusercontent.com/caichengle666/muse-gadget-hub/main/install.ps1 | iex
```

**Linux**：

```bash
curl -fsSL https://raw.githubusercontent.com/caichengle666/muse-gadget-hub/main/install.sh | bash
```

- 已经装过的电脑：不管当初装在哪个目录（包括手动解压的旧目录，如 `D:\winpair`），都会自动找到并原地更新，不再提问；配对、账号和自定义命令都保留。要装到别的目录，用 `MUSEGADGET_DIR`（Windows）或 `--dir`（Linux）指定。
- 新电脑会问装在哪里，直接回车用默认目录：Windows `%LOCALAPPDATA%\Programs\MuseGadget`，Linux `/opt/muse-gadget`；也可以输入别的目录或别的盘（如 `D:\MuseGadget`）。自动下载最新版。
- 缺 Python 时会提示安装（Windows 可用 winget 一键装，Linux 的 apt 系统可直接装 `python3 python3-venv`）。
- 装完 Windows 会在开始菜单（可选桌面）添加 Muse Gadget 并打开控制中心；Linux 直接打开菜单，以后输入 `muse-gadget` 再打开。
- Linux 不想回答问题：`curl -fsSL …/install.sh | bash -s -- -y`，目录用 `--dir 目录` 指定。
- 手机不走这个：安卓仍下载 APK 安装，以后在 App 里更新；iPhone 的 IPA 需要用自己的签名工具安装（见下面 iPhone 一节）。

接下来按下面对应平台的步骤配对。

## 要求（电脑）

- Windows 10/11 或 Linux，Python 3.10+（Windows 菜单找不到 Python 时会提示去 python.org 安装，安装时勾选 Add python.exe to PATH）。
- 蓝牙适配器：主板内置蓝牙或 USB 蓝牙适配器。已实机验证：Intel 8087:0032（内置）、CSR8510 0a12:0001、TP-Link UB500、Realtek RTL8761B、苹果博通 BCM20702 05ac:828d。其他型号一般会被自动识别；识别不到时用 `--vid/--pid` 指定。博通 / 赛普拉斯芯片配对不稳定时，把对应的固件文件（文件名带 `VID-PID`，如 `BCM20702A1-05ac-828d.hcd`）放进程序目录或状态目录的 `firmware` 文件夹，或用 `--hcd 文件` 指定。
- Muse App 开启开发者模式：设置 > 设备 > 开发者模式 > 允许社群设备。

## 申请 SDK token

在 Muse App 设置 > 设备 > 开发者模式里获取，或到 https://gadgets.muse.ai 申请。token 是 48 位、`mgst_` 开头。电脑上首次运行配对时会提示粘贴（输入不显示）并自动保存；也可以用 `--token-file 文件` 或环境变量 `MUSEGADGET_SDK_TOKEN`。控制中心、安卓 App、iPhone App 的配对表单里也能直接粘贴。token 等于设备身份，不要发给任何人、不要提交到 git。

## Windows：配对（只做一次）

用上面的一键安装，或下载 Release 里的 `muse-gadget-windows.zip` 并解压。

1. **换驱动**：用 Zadig（压缩包里自带 zadig.exe，也可从 https://zadig.akeo.ie/ 下载）：Options > List All Devices，选你的蓝牙适配器，目标驱动选 WinUSB，点 Replace Driver，然后重启电脑。换驱动期间蓝牙键盘、耳机会断开，配对完可以恢复。用控制中心配对时会自动检查并提示这一步：需要时帮你打开（或一键下载）Zadig，告诉你选哪个设备，换好后自动继续。
2. **配对**，三选一：
   - **控制中心**（推荐）：双击 `Muse-Gadget.bat`，在「账号管理」点「配对主账号」，按表单填 SDK token。手机要求确认时点「确认配对」。
   - **数字菜单**：`Muse-Gadget.bat menu` 选 1（或直接 `Muse-Gadget.bat 1`）：自动装依赖、自动找适配器，首次提示输入 SDK token，手机要求确认时在窗口按回车。
   - **命令行**：
     ```powershell
     python -m pip install -r requirements.txt
     python .\winpair.py --random-addr
     ```
3. 手机 Muse App > 添加设备，点 `MuseGadget-XXXXXX` 并确认；Wi-Fi 步骤填任意 SSID / 密码即可（电脑本身有网）。
4. 看到 `pairing saved for gadget-xxxxxx` 即配对成功。

国内网络直连 Muse 被重置时，先设好代理或自备中转再配对（控制中心「设置 › 编辑代理和中转」、数字菜单 14（Windows 和 Linux 相同），或 `--proxy`），见[网络：代理与自备中转](#网络代理与自备中转)。顺序是先配对再启动，没配对直接启动会提示 `not paired`。

配对后日常运行不再需要蓝牙，可以恢复原驱动：控制中心「设置 › 恢复 Windows 蓝牙驱动」一键恢复；或在设备管理器卸载蓝牙设备、勾选删除驱动、重启。

## Windows：日常运行

**控制中心**：双击 `Muse-Gadget.bat` 打开控制中心，关闭窗口后收进托盘。四页（Ctrl+1/2/3/4 切换，F5 刷新）：

- **设备总览**：守护进程状态与启停、网络（代理 / 中转及延迟）、运行时长、各账号在线状态与最近命令、最近消息。
- **账号管理**：添加账号（先选来源：粘贴或读取剪贴板、选择文件、蓝牙配对；导入总是新建账号，导入后自动上线，剪贴板里的凭据会清掉）、替换配对（已有账号换另一台设备导出的配对，先确认）、导出配对、设置主账号、改设备名称、账号备注、删除账号。
- **对话**：账号之间互发的消息，像群聊一样看（见[账号间消息与对话](#账号间消息与对话)）。
- **设置**：外观（8 种强调色，深色 / 浅色 / 跟随系统）、登录自启（普通或管理员）、编辑代理和中转、部署自己的中转、日志与文件、恢复 Windows 蓝牙驱动、高级（切换本机控制台、数字菜单、退出）。

托盘图标左键打开窗口，右键查看状态、启停、退出。

**数字菜单**：`Muse-Gadget.bat menu`，或 `Muse-Gadget.bat 编号` 直接执行一项。Windows 和 Linux 菜单编号相同（1–15 两边一样，16、17 只有 Windows）：

| 编号 | 功能 |
|---|---|
| **账号** | |
| 1 | 配对设备（只做一次，需先用 Zadig 换驱动） |
| 2 | 再配对一个 Muse 账号 |
| 3 | 导入配对：粘贴 `pairing.json` 内容和 SDK token（可一起粘贴）、读取剪贴板，或输入文件路径；导入后可直接让账号上线 |
| 4 | 导出配对：存到状态目录的 `export\账号名\`，拿到别的设备导入 |
| 5 | 设定主账号 |
| 6 | 给账号写备注 |
| 7 | 改设备名称（Muse 里显示的名字，不改系统机器名） |
| **运行** | |
| 8 | 启动（当前窗口，Ctrl+C 停止） |
| 9 | 守护进程开关（在跑就停，没跑就后台启动） |
| 10 | 安装开机自启：选普通权限或管理员（默认管理员，推荐：一次 UAC 确认，之后能操作管理员窗口） |
| 11 | 卸载开机自启 |
| 12 | 查看最近日志 |
| 13 | 对话（账号之间互发的消息） |
| **设置** | |
| 14 | 网络：代理 / 中转域名 |
| 15 | 自定义命令文件夹 |
| **Windows 专用** | |
| 16 | 以管理员启动（可控制管理员窗口），Ctrl+C 停止 |
| 17 | 断开远程桌面但保持桌面活动（需要管理员） |

**命令行**：

```powershell
python .\windaemon.py            # 可加 --proxy、--name 设备名、--primary 账号、--state-dir、--token-file、-v
```

看到 `registered with the Muse` 即设备上线。

**设备名和型号**：在状态目录（Windows `%LOCALAPPDATA%\MuseGadgetWin`，Linux `/var/lib/muse-gadget`）放 `device.json`，如 `{"display_name": "书房电脑", "model_id": "my-pc", "model_name": "Study PC"}`，重启生效。`display_name` 最多 64 字（`--name` 优先，默认电脑名）；`model_id` 只能小写字母、数字和 `-`；`model_name` 只能英文字符。控制中心「账号管理」和菜单 7（Windows / Linux）可以直接改，安卓在 App 里改。

## Linux

和 Windows 是同一个程序，启动时自动判断系统。

- 下载：用上面的一键安装，或下载 Release 里的 `muse-gadget-linux.zip` 解压。
- 要求：Python 3.10+、`python3-venv`（Ubuntu/Debian：`sudo apt install python3 python3-venv`）、支持 BLE 的蓝牙。读界面树需要 AT-SPI（可选）：`sudo apt install python3-pyatspi at-spi2-core gir1.2-atspi-2.0`。剪贴板要 xclip、xsel 或 wl-clipboard 之一。
- 运行菜单：`bash muse-gadget.sh`（会自动用 sudo 以 root 运行；第一次运行会自动装依赖）。

  编号和 Windows 菜单相同（`bash muse-gadget.sh 编号` 直接执行一项）：

  | 编号 | 功能 |
  |---|---|
  | **账号** | |
  | 1 | 配对设备（临时借用系统蓝牙，配完自动还回去，不用 Zadig） |
  | 2 | 再配对一个 Muse 账号 |
  | 3 | 导入配对：别的电脑、安卓或 iPhone 导出的 `pairing.json` 和 `sdk_token`，可以输入文件路径，也可以直接粘贴内容 |
  | 4 | 导出配对：存到状态目录的 `export/账号名/`，拿到别的设备导入 |
  | 5 | 设定主账号 |
  | 6 | 给账号写备注 |
  | 7 | 改设备名称（Muse 里显示的名字，写进状态目录的 `device.json`，不改系统主机名） |
  | **运行** | |
  | 8 | 启动（当前终端，Ctrl+C 停止） |
  | 9 | 守护进程开关 |
  | 10 / 11 | 安装 / 卸载开机自启（systemd 服务，开机不用登录就运行） |
  | 12 | 查看最近日志 |
  | 13 | 对话（账号之间互发的消息；也可 `python -m musegadget.chatview`） |
  | **设置** | |
  | 14 | 网络：代理 / 中转域名（写程序目录的 `proxy.txt` / `relay.txt`） |
  | 15 | 自定义命令文件夹 |

- 状态目录 `/var/lib/muse-gadget`（`MUSEGADGET_STATE_DIR` 可改），日志 `windaemon.log` 在里面。代理写进程序目录的 `proxy.txt`，中转写 `relay.txt`。
- 不用菜单：`sudo .venv/bin/python winpair.py --random-addr`（有多块蓝牙时 `--hci 1` 指定第二块），再 `sudo .venv/bin/python windaemon.py`。
- 桌面：自动找到正在使用的 X11 或 Wayland 桌面；要指定时设 `MUSEGADGET_DISPLAY`（如 `:10`）和 `MUSEGADGET_XAUTHORITY`，或 `MUSEGADGET_SESSION=x11` / `wayland`。
- Wayland 按桌面安装：GNOME `sudo apt install python3-gi wl-clipboard`（列出窗口再装 GNOME 扩展 Window Calls）；KDE Plasma `sudo apt install kde-spectacle wl-clipboard python3-gi`；sway、Hyprland 等 `sudo apt install grim wl-clipboard wtype`。菜单启动时会提示缺什么。

### Linux 图形界面

除了数字菜单，Linux 还有一个 GTK 控制窗口（代码都在 `linux/` 文件夹，和 Windows / Mac 的界面分开）：

- 打开：`bash linux/muse-gadget-gui.sh`（以桌面用户运行，**不要** sudo；第一次会像菜单一样建 `.venv`、装依赖）。一键安装在有桌面的电脑上会在应用菜单加「Muse Gadget」；手动解压的可以运行 `bash linux/muse-gadget-gui.sh --install-desktop` 只为自己加上。
- 需要 PyGObject：Ubuntu/Debian `sudo apt install python3-gi gir1.2-gtk-3.0`，Fedora `sudo dnf install python3-gobject gtk3`（GNOME、KDE 桌面一般已经有）。
- 状态目录 `/var/lib/muse-gadget` 只有 root 能读写，所以窗口打开时弹出一次管理员授权（pkexec / polkit），之后这个窗口里的读取和操作都经它完成，关掉窗口就结束。
- 分区：**状态**（守护进程、在线账号、主账号、版本、网络）；**账号**（添加账号：粘贴或选择 `pairing.json` / SDK token 导入，或填 SDK token 蓝牙配对，配对输出实时显示，手机要求确认时点「确认配对」；设为主账号、备注、更换 SDK 令牌、替换配对、导出、忘记配对、删除、设备名称；只存了令牌的账号显示「只有 SDK token，还没配对」，配对失败或取消时删掉这次新建的账号文件夹）；**运行**（启动 / 停止 / 重启守护进程、开机自启开关 = 菜单 10 / 11、运行日志查看和清除）；**权限**（摄像头、麦克风各一行，开关「允许 Muse 使用」，显示有没有 `/dev/video*` 和录音设备；蓝牙适配器）；**设置**（操作提示浮层、平滑鼠标、操作反馈、代理 / 中转域名、自定义命令文件夹）；**日志与文件**。
- 和菜单用同一份状态目录和同样的规则，两边可以混用。没有图形桌面的服务器继续用数字菜单。

### Linux + iPhone 配对排查

iPhone 看不到设备或连上就断时，依次试：

1. `sudo systemctl stop bluetooth; sudo rfkill unblock bluetooth`，再重新配对（加 `--force`）。提示「hciN is busy」时也是先停掉 bluetooth 服务。
2. 加 `--ext-adv` 重试；有 USB 适配器时用 `--hci 1` 换一块。
3. 在 iPhone 上忘记这台设备，关开一次蓝牙再试。
4. 还不行就抓一份日志附在 issue 里：终端 A 运行 `sudo btmon -i hci0 -w /tmp/pair.snoop`，终端 B 重新配对，连同 `winpair.log` 一起提交。

## macOS（实验）

macOS 13+（替换或删除 App 前先用菜单栏「完全退出（停止服务）」：普通「退出」不停守护进程），Intel 或 Apple 芯片都行。以**当前登录用户**运行（不是 root）：macOS 只让登录用户的会话截屏和模拟键鼠。有两种装法，选一种即可（不要两种同时开自启）：

**A. App（推荐）**：dmg 由 GitHub Actions 的 **macOS** 工作流构建，在该次运行页面的 Artifacts 里下载 `Muse-Gadget-macos-<arm64|x86_64>`（解压得到 `.dmg`）。2027-01-03 起发版（Release 工作流）也会附带 `Muse-Gadget-macos-x86_64.dmg` 和 `Muse-Gadget-macos-arm64.dmg`：Apple 芯片版先用原生 macos-15 构建，GitHub 没给 arm64 机器（约 15 分钟被取消）或失败时改在 Intel 机器上交叉构建；哪个 dmg 没做出来只是警告，不影响其他文件发布。把 Muse Gadget 拖进「应用程序」，**从「应用程序」里打开**（直接在 dmg 或下载文件夹里运行时，macOS 会把它放进临时隔离位置，登录自启会失效）。菜单栏出现 ◎，控制面板里配对、启停守护进程、开登录自启。

**Gatekeeper**：App 没有 Apple 公证。macOS 15 / 26 上右键「打开」不再能放行：先双击打开一次（会被拦下），再到「系统设置 → 隐私与安全性」底部点「仍要打开」；或在终端执行 `xattr -dr com.apple.quarantine "/Applications/Muse Gadget.app"` 后再打开。

**B. 终端脚本**：

```bash
git clone https://github.com/caichengle666/muse-gadget-hub && cd muse-gadget-hub
./macos/muse-gadget-mac.sh    # 菜单，编号和 Linux 一样；第一次会建 .venv 装依赖（含 pyobjc）
```

1. **配对**：用 Mac 自带蓝牙（CoreBluetooth），**不需要 USB 适配器，也不需要 sudo**：App 里点「配对」，或脚本菜单 1，然后在 Muse App 里添加设备、点 MG-XXXX 并确认（Mac 自带蓝牙的广播包放不下长名字，和 iPhone 版的 MG-ios 一样用短名；用 USB 适配器时仍是 MuseGadget-XXXXXX）。仍可用 USB 蓝牙适配器（`python3 macos/macpair.py --usb`），或在别的电脑 / 手机上配对后导入。
2. **权限**：系统设置 → 隐私与安全性，给 Muse Gadget（脚本版是「终端」或运行守护进程的 python）勾选 **辅助功能**（键鼠、窗口、界面树）、**录屏与系统录音**（截图、窗口标题、OCR），第一次整理窗口时允许控制 **System Events**（自动化）；勾完重启守护进程。`device.health` 的 `mac_desktop` 会显示各项权限是否已开。
3. **运行**：App 在控制面板里启停、开登录自启；脚本菜单 8 前台运行，9 后台开关，10 安装开机自启（launchd 用户代理，登录后自动运行）。
4. **给 iPad/iPhone 配对**（只在 App 里）：iOS / iPadOS 17–26 上的 Muse Gadget 要一份电脑生成的配对文件。控制面板左侧「iPad/iPhone 配对」（或菜单栏「给 iPad/iPhone 配对…」）：用数据线连好设备并解锁，列表显示名字、型号、系统版本、UDID、是否已信任、开发者模式（没开会提示去「设置 › 隐私与安全性 › 开发者模式」打开）；点「生成配对文件（Remote pairing，推荐）」，设备弹出「要信任此电脑吗？」时点「信任」并输入密码（锁着会提示先解锁，最多等 3 分钟；点了「不信任」会说怎么恢复）。生成的文件和 idevice_pair 的「Remote pairing」相同（iPadOS 26.7.3 上这一种能连接），「生成 lockdown 文件（备用）」是后备。然后「拷贝到剪贴板」（设备上「导入 › 从剪贴板粘贴」，同一 Apple ID 的通用剪贴板）、「隔空投送…」（设备上「导入 › 选择文件」）、「在访达中显示」或「另存为…」，再在设备上「连接」→「挂载」。文件存在状态目录的 `ios-pairing/`（只有你能读），等于这台设备的钥匙，导入后可以删掉。由 App 自带的小工具 `mg-ipair`（`tools/ipair`，和 iOS App 同一份 idevice 库）通过 macOS 自带的 usbmuxd 完成；iOS / iPadOS 27 及以上直接在设备上配对，不需要文件。Windows 和 Linux 控制面板暂时没有这一页（见下方说明），可以用 idevice_pair。

状态目录：`~/Library/Application Support/MuseGadget`。已支持：`system.run`（bash）、`file.*`、`code.run`、`device.*`、`screen.capture`、`screen.ocr`（Apple Vision，离线；中文需 macOS 13+）与 `screen.find_image`、`ui.tree` / `ui.find` / `ui.act` / `ui.wait` / `ui.element_at`（辅助功能树）、`input.mouse` / `input.keyboard`（快捷键用 cmd，如 cmd+s；中文输入法开着也能打字）、`input.sequence` / `routine.*`、`input.post`（后台窗口）、`ui.windows` / `ui.window`、`app.start`、`clipboard.*`、`browser.*`、触发器（进程 / 文件 / 画面）、屏幕浮层 `device.indicator`、有人在用检测。坐标单位是「点」（Retina 像素的一半）。开发说明见 `musegadget/platforms/macos/DEVELOPMENT.md`。

## 安卓手机

把一台安卓手机（7.0 以上，免 root）变成 Muse 能控制的设备。

- **安装**：从 Release 下载 `muse-gadget-android.apk`；32 位设备（老电视、显示器，安装时报 INSTALL_FAILED_NO_MATCHING_ABIS）下载 `muse-gadget-android-armv7.apk`，功能相同。以后在 App 的「更新」卡片一键更新（有新版会发通知），或覆盖安装：`adb install -r muse-gadget-android.apk`（连着多台设备时加 `-s 设备`）。覆盖安装保留令牌和配对。
- **打开 App 按顺序**：
  1. 权限：开启无障碍服务「Muse Gadget」，电池设为不受限制，可选所有文件访问、通知；部分国产系统还要在厂商设置里允许自启动和后台运行。
  2. 填 SDK 令牌并保存（加第二个账号时先填账号名）。
  3. 开始配对：用另一台手机的 Muse App 添加设备，点出现的 MuseGadget-xxxxxx。
  4. 点「启动」。之后开机时会自动尝试上线。
- **没有蓝牙或想从电脑搬过来**：配对需要真蓝牙（模拟器、云手机配不了）。可以在配对卡片「添加账号：导入」点「选择文件」，先起新账号的名字（第一个账号就是主账号），再选电脑状态目录里的 `pairing.json` 和 `sdk_token`，导入后自动上线；也可以「粘贴」。已有账号换令牌或配对：点顶部的账号，选「更换 SDK 令牌」或「替换配对」。没有文件选择器的电视盒子：`adb push pairing.json sdk_token /sdcard/Android/data/com.musegadget.hub/files/import/` 后点「再找一次」；导出的文件在 `.../files/export/`，用 `adb pull` 取。同一份配对只能一台设备在线，切换前先停止旧设备。
- **截图备用**：无障碍未连接时，可在「截图备用」授权一次系统屏幕录制，只用于截图，不授予远程点按。
- **拦截规则与自定义命令**：在「常用操作」点「拦截规则与自定义命令」：
  - 禁止操作的 App：从已安装的 App 里勾选，Muse 不能打开它们，它们在前台时也不能点按、打字（返回、主页键仍可用）。
  - 拦截规则（JSON）：按命令、前台 App、路径、关键字拦截，可「导入」文件、「填入示例」或「清空规则」，保存后下一条命令起生效。
  - 自定义命令：新建、导入（可多选 JSON 文件）、点一条编辑、删除；改完点「重启守护使命令生效」。
- **健康自检**：一键自检、导出日志（已脱敏）、导出诊断、报告此设备。
- **弹窗、App 管理、模拟定位**：`ui.alert` 读出当前对话框（权限框、安装/卸载确认、App 内弹窗），`action=accept` / `dismiss` / `button=文字` 直接按；`app.stop`、`app.install {path}`、`app.uninstall`（安装和卸载由系统弹确认框，再用 `ui.alert action=accept` 确认）；`location.set {latitude, longitude}` / `location.clear` 模拟定位，需在开发者选项把 Muse Gadget 选为模拟位置应用。

## iPhone（实验）

iPhone 不用电脑也能被 Muse 控制：需要 iOS 17.4+、开发者模式、Wi-Fi，以及一个回环 VPN（如 LocalDevVPN）。从 Release 的 `ios-v*` 预发布下载安装包（iOS / iPadOS 27 及以上用 `MuseGadget-ios27.ipa`，26 及以下用 `MuseGadget-unsigned.ipa`），用 Sideloadly 以开发证书（个人 Apple ID）签名安装（企业 / 分发证书没有 get-task-allow，UI 测试会被拒：XCTDaemonErrorDomain 41），然后在 App 首页按步骤：本机配对（iOS / iPadOS 26 及以下改为导入电脑生成的配对文件：Mac 上用 Muse Gadget App 控制面板的「iPad/iPhone 配对」一键生成，或用 idevice_pair 的「Remote pairing」文件，iloader / jitterbugpair 的 Lockdown 文件作备用；App 自动识别类型）→ 连接开发者服务 → 挂载 DDI（要联网；17.0–26.3 和 27 及以上用 Personalized 挂载，26.4–26.x 用 Cryptex 安装，镜像都是 Xcode 27 的 ddi-27C47，App 按系统版本自动选；下载有进度条，「自动」先测速挑最快的镜像，也可在「工具 › 开发者镜像」指定 GitHub / jsDelivr / 自定义地址，或在电脑上下载后隔空投送、点「导入镜像文件…」）→ 添加账号（蓝牙配对新设备，或导入电脑 / 安卓导出的 `pairing.json`）→ Muse 上线。完整步骤和已知限制见 [ios/README.md](ios/README.md)。

## VPS / 没蓝牙的机器

- 推荐把 USB 蓝牙适配器透传到 VPS（如云电脑软件的 USB 重定向），在 VPS 里用 Zadig 换 WinUSB 后按上面直接配对。
- 或者在别的电脑 / 安卓上配对，导出 `pairing.json` 和 `sdk_token`，在 VPS 的控制中心「添加账号」选粘贴或文件、菜单 2「添加账号」（Windows / Linux）粘贴导入（或 `python -m musegadget.transfer --account main import pairing.json sdk_token`）。
- **蓝牙中继（高级，一般不用）**：实在无法透传 USB 时，本地电脑运行 `python .\hcibridge.py --listen 0.0.0.0:19355 --token <口令>`，VPS 上运行 `python .\winpair.py --bridge <本地电脑IP>:19355 --bridge-token <口令>`，配对完成后关掉中继。中继端口不要暴露在公网（优先用 Tailscale/WireGuard 或 SSH 隧道），口令用长随机串。

---

# 功能

Muse 可以直接在设备上执行命令和操作文件，也可以读界面、看屏幕、点按和打字。Muse 随时可以调 `device.guide` 查看这台设备支持什么。

每节末尾的「平台」行说明各平台的支持情况。

## 执行命令与文件

- `system.run {command, cwd?, timeout_ms?, encoding?}` 执行一条命令，返回输出和退出码。Windows 是 PowerShell，Linux 是 bash，安卓是 App 里的 sh（免 root）。
- `file.read {path, offset?, limit?, image?, max_width?}` 读文件，大文件分段读；`image=true` 把图片缩放后返回。
- `file.write {path, text? | data_b64?, offset?, final?, sha256?, create_parents?, overwrite?}` 写文本或二进制文件，大文件可分块写并用 `sha256` 核对。
- `file.list {path}` 列目录。
- `file.download {url | urls, dest, sha256?, size?, overwrite?, create_parents?, max_bytes?, wait_ms?}` 让设备自己从公开的 https 链接下载大文件（见下方「大文件下载」）。
- `code.run {code, timeout_ms?, reset?, keep?}` 在设备上运行一段 Python，可以在里面用 `call(命令, 参数...)` 调用任意命令、`sleep(秒)` 等待，把循环、判断、等待一次做完；变量在多次调用之间保留（`reset=true` 清空）。

平台：Windows ✓、Linux ✓、安卓 ✓（App 自己的文件和授权的共享存储）、iPhone ✗。

### 大文件下载（file.download）

几百 MB、几 GB 的文件不必经 Muse 分块 `file.write`，让设备直接去下载：

- `file.download {url, dest}`：`url` 必须是 https（重定向也只跟随到 https，最多 5 次）；`urls` 给一组分卷，按顺序下载并拼成一个文件。`dest` 是绝对路径，目录要已存在（或 `create_parents=true`）。
- 可选：`sha256`（整个文件的十六进制 SHA-256，下完核对）、`size`（总字节数，核对并用于下载前的磁盘空间检查）、`overwrite`（默认 false，不覆盖已有文件）、`max_bytes`（默认 50 GB，边下边检查）、`wait_ms`（最多等这么久，下完就直接返回结果，最长 300000）。
- 立即返回 `{job_id, state: "running", ...}`，在后台线程里下载。`file.download_status {job_id}` 查进度：`state`（running / done / failed / cancelled）、`bytes`、`total`（已知时）、`seconds`、`speed_bps`（平均速度）、`via`（relay / proxy / direct）、`volume`（当前分卷序号，从 0 起）、`error`；不带 `job_id` 列出最近的任务。`file.download_cancel {job_id}` 停止并删掉半成品。
- 路线：如果设了[自备中转](#网络代理与自备中转)，且链接是 Muse 官方的公开文件链接（`https://muse.ai/files/...`，`api.muse.ai/files/` 也认），先走中转 `https://<中转>/files/...`（和守护进程连中转的方式相同，设了代理时经代理）；连不上、超时或中转没有 `/files` 路由（旧版 Worker）就换代理池里正在用的代理，再不行直连。别的链接不改写。超时：连接 15 秒，读取 60 秒没有数据。
- 断点续传：先写到 `dest.part`，旁边的 `dest.part.json` 记录链接、每个分卷已下的字节和 ETag / Last-Modified。网络中断会在任务里重试几次；仍失败就保留半成品，**用同样的链接再调一次**即从断点继续（带 `Range`，只接受起点对得上的 206；服务器回 200 就从该分卷开头重下；文件在服务器上变了就整个重下）。
- 校验失败（sha256 或大小不符）、取消、换了链接、超过 `max_bytes` 时立即删掉 `.part` 和 `.part.json`。`dest` 只在下载完整并核对通过后才出现（先 fsync 再原子改名）；`dest` 已存在且 `sha256` 一致时直接返回 `done` 和 `already: true`，不再下载。
- 已知大小时先查磁盘：要有剩余大小再多 10%，并且下完还要留至少 1 GB。
- 守护进程启动时清理 24 小时没动过的半成品，只清 `file.download` 自己登记过的（状态目录的 `downloads.json`），不扫描磁盘。程序退出或更新时任务停下、半成品保留，下次再续。
- 拦截：`guard.json` 里列了 `file.write` 的，也会检查 `file.download`（参数里文件路径叫 `dest`）；安卓拦截规则的 `path`、`deletes_in` 同样按 `dest` 判断。
- 它不是「动作」命令，结果里没有 `outcome` 三态。下载来的文件不会被执行。

平台：Windows ✓、Linux ✓、安卓 ✓、iPhone 暂不支持（后续用 Swift 实现）。

## 剪贴板

`clipboard.get` 读取文字（电脑上还有文件、图片）；`clipboard.set {text}` 写入文字。

平台：Windows ✓；Linux 桌面 ✓（要 xclip、xsel 或 wl-clipboard）；安卓 ✓；iPhone 只有 App 在前台时能读写（iOS 限制，可能弹「允许粘贴」）。

## 截图与坐标网格

`screen.capture {monitor?, window?, x?, y?, width?, height?, max_width?, quality?, save_path?, inline?, image_id?, keep?, grid…?, marks?, background?}`

- 截整屏、某个显示器、某个窗口或一块区域。默认不存文件，返回一个 `image_id` 供取回；`inline=true` 直接返回图片，给 `save_path` 才保存到文件。`save_path` 必须是绝对路径（守护进程的工作目录不固定，相对路径没有基准），出错时给出本平台的例子：Windows `C:\shots\a.jpg`、macOS `/Users/<用户名>/Desktop/a.jpg`、Linux `/home/<用户名>/a.jpg`、安卓 `/sdcard/Pictures/a.jpg`、iPhone App 的 Documents 目录（摄像头命令的 `save_path` 同样）。
- **坐标网格**：图上默认画坐标点，每个点旁标着它的屏幕坐标，直接拿标签上的数字给点按命令用，不用换算。可调参数：`grid`（`"points"` 默认 / `"lines"` 格子 / `"off"`）、`grid_step`（点间距）、`grid_cols` / `grid_rows`、`grid_color`、`grid_dot_size`、`grid_alpha`、`grid_label_size`、`grid_label_format`（如 `"({x}, {y})"`）、`grid_label_bg_alpha`、`grid_ticks`。例：`screen.capture grid_step=100`。
- `marks=true` 把窗口里能操作的控件框出来并编号，编号可直接给 `ui.act` 用。
- `background=true`（配 `window`，仅 Windows）截被别的窗口挡住的窗口（最小化的不行）。

平台：Windows 全部 ✓。Linux（X11、Wayland）✓，没有 `background`。安卓 11+ ✓（整屏或区域，有网格，没有 `monitor`/`window`/`marks`/`background`）。iPhone：整屏截图（`max_width`、`quality`、`inline`、`skip_same=true` 画面没变时不传图），有网格（标签是截图上的像素，直接给 `input.touch` 用）。

## 摄像头与麦克风

默认关闭，只有设备的主人能打开。各平台都放在图形界面的「权限」卡片里：摄像头、麦克风各一行，显示系统权限状态（已允许 / 未允许 / 未询问），旁边是「请求」（弹出系统授权）、「打开设置」（系统的隐私设置），以及开关「允许 Muse 使用」。位置：Windows 控制中心「设置 › 权限」（Windows 不会给桌面程序弹窗，没有「请求」，状态读自 设置 › 隐私和安全性 › 摄像头 / 麦克风，还要打开「允许桌面应用访问」）、Mac 控制窗口「设备总览 › 权限」、安卓 App 首页「权限」、iPhone App「设置 › 权限」；Linux 控制窗口（`linux/muse-gadget-gui.sh`）「权限」（Linux 没有系统授权弹窗，显示有没有摄像头和录音设备），或数字菜单「操作提示」里的「允许 Muse 使用摄像头 / 麦克风」。系统还没询问过时，打开开关会同时弹出系统授权。Muse 没有命令能替你打开；关着时命令返回以 `disabled:` 开头的错误。使用时提示浮层显示「正在拍照 / 正在录像 / 正在录音」，一次只录一个。

- `camera.list`：摄像头和麦克风（编号、名字、前置/后置/外接），`camera_available` / `microphone_available`（找没找到设备），以及两个开关现在的状态（`camera_enabled` / `microphone_enabled` 只是主人的开关，不代表有没有设备）。一个都没找到时 `note` 说明原因：没接设备，或系统没授权（并给出本系统的权限位置）。
- `camera.capture {camera?, max_width?, quality?, inline?, image_id?, keep?, save_path?}`：拍一张照片，返回方式和 `screen.capture` 一样（默认 `image_id`，`inline=true` 直接给图，`save_path` 存文件）。`camera` 填编号或名字的一部分。
- `camera.record {seconds?, camera?, audio?, microphone?, frames?, frame_width?, save_path?, upload?}`：录一段视频（MP4，1–120 秒，默认 10），麦克风开着时带声音。返回文件路径、大小、时长、分辨率，另附几张截帧（`image_id`，`camera.capture image_id=...` 取回），默认把文件上传到 Muse 的文件 `gadget-data/camera/<文件名>`（50 MB 以内，`upload=false` 不传）。
- `audio.record {seconds?, microphone?, save_path?, upload?}`：录音（M4A/AAC，1–300 秒），同样保存并上传。
- 文件默认放在状态目录的 `media` 里，只留最新 20 个。

平台：Windows（DirectShow）、Linux（V4L2 + PulseAudio/ALSA）、macOS（AVFoundation，第一次使用时系统会问摄像头 / 麦克风权限）都通过 ffmpeg（随 `imageio-ffmpeg` 安装；Linux 优先用系统的 ffmpeg）✓；安卓 ✓（Camera2 / MediaRecorder，后台也能用：授权后守护服务会带上摄像头 / 麦克风类型）；iPhone ✓，但 iOS 只把摄像头给前台 App，录像、拍照时要把 Muse Gadget 开在前台，iPhone 没有提示浮层（系统自己显示绿点 / 橙点）。

## 文字识别与以图找图

**`screen.ocr {window? | x,y,width,height? | region?, find?, fuzzy?, min_score?, words?, zoom?, rotate?, vertical?, cache?, max_lines?}`** 识别屏幕上的中英文文字，返回每行的编号、文字、可信度和位置（编号可给 `ui.act` 点，位置可给鼠标点）。

- `find` 只找含某段文字的行，找不到完全一样的就给最接近的；`words=true` 给出每个字 / 词的位置；`min_score` 去掉不太确定的行。
- 转了方向的文字用 `rotate`（90/180/270），竖排文字用 `vertical=true`；小字可用 `zoom` 放大或缩小识别区域。
- 只识别需要的地方更快：`window` 读一个窗口，`region` 读一块。
- 这是可选组件（约 240–330 MB）：没装时会提示安装命令；Windows 上会在后台自动安装。
- **可信度只是粗略参考**：结果里的 `score_source` 说明分数来源，各平台同名。Windows / Linux 是 `rapidocr`（PaddleOCR 识别模型自己的置信度，较细，低于 0.3 的行直接丢掉）；macOS 和 iPhone 是 `vision`（原样转交 Apple Vision 的置信度，精确模式下只有 0.3 / 0.5 / 1.0 这样的粗档）；安卓是 `mlkit`（ML Kit 的行置信度，没有时为空）。分数高不代表文字一定对，筛选行为没有变化。

**`screen.find_image {template | template_rect, save_as?, threshold?, max_matches?, scale?, list?, 区域?}`** 以图找图：在屏幕上找一小块图片，返回每处的编号、位置和相似度，支持 125%–200% 显示缩放。模板可以现在从屏幕截一块（`template_rect`，加 `save_as` 存下来）、用存过的名字，或图片文件；`list=true` 列出存过的模板。

平台：Windows ✓；Linux 桌面 ✓；安卓 11+ ✓（没开无障碍或低于 11 时先在 App 授权截图备用）：`screen.ocr {x,y,width,height? | region?, find?, fuzzy?, min_score?, words?, zoom?, fast?, max_lines?}` 在手机上离线识别中英文和数字，不用下载、不需要 Google 服务，适合游戏、自绘界面这类读不到界面树的 App；`screen.find_image {template | template_rect, save_as?, threshold?, max_matches?, scale?, list?, delete?, 区域?}`。iPhone：`screen.ocr {text?, x,y,width,height?, fast?}`（中英文）、`screen.find_image {template | template_rect, save_as?, threshold?, max_matches?, list?, delete?}`。

## 界面树：ui.tree / ui.find / ui.act / ui.wait

读取应用界面上的控件，用短编号 `ref` 直接操作，不靠坐标。

- **`ui.tree`** / **`ui.find`** 列出控件，每个带编号、可用动作、开关状态和当前值。
  - Windows：`ui.find` 条件有 `name`、`automation_id`、`control_type`、`class_name`、`inside_class` / `not_inside_class`、`action`、`focused`、`exact`、`limit`、`include_offscreen`；`ui.tree` 可从某个控件开始，可给 `depth`、`limit`，`raw=true` 原样读。Chrome/Edge 和 Electron 程序要用 `--force-renderer-accessibility` 启动才能读到网页内容，Java 程序先运行 `jabswitch -enable`。
  - Linux：参数同 Windows，另有 `role`。需要装 AT-SPI；浏览器 / Electron 同样要带 `--force-renderer-accessibility` 启动。
  - 安卓：`ui.find {text, desc, id, class_name, package, window, clickable, max, include_offscreen}`，`ui.tree {window, max_nodes, all}`。
  - iPhone：`ui.tree {max_nodes, all, depth, timeout_ms}`，`ui.find {text, desc, id, class_name, clickable, max, include_offscreen}`。
- **`ui.act`** 对控件执行动作，给 `ref`，或给条件 / `find_text`：
  - Windows：click、invoke、type、get_text、set_value、toggle、select、expand、collapse、scroll_into_view、focus、hover。输入后会读回核对；滑块可直接 `set_value` 数字；`hover` 返回悬停后新出现的控件。
  - Linux：get_text、click、invoke、focus、set_text/set_value、type、toggle、select、expand/collapse、scroll_into_view、hover。
  - 安卓：click、long_click、set_text、clear、focus、scroll_forward、scroll_backward、check、expand、collapse、dismiss、select、copy、paste、cut、show_on_screen。
  - iPhone：click、long_click、set_text、clear、focus、scroll_forward、scroll_backward、check、select、show_on_screen。
- **防误点**：界面变了（控件文字变了、移动了）时，旧编号会被拒绝并提示重新查找；确定要照样执行加 `stale_ok: true`。
- **省 token：`ui.tree format=lines` / `interactive=true`，`ui.act diff=true` / `settle=true`**（Windows、Linux 桌面、macOS、安卓、iPhone/iPad，参数、结果键和写法相同；都是可选，不传时和以前完全一样，2027-01-03）：
  - `ui.tree format=lines`：返回 `{format: "lines", lines, count, interactive}`，`lines` 是紧凑文本：首行 `screen 1080x2400 · app com.android.settings · portrait · keyboard hidden · focus [14]`（屏幕尺寸、前台应用/窗口、方向、键盘、焦点，知道的才写），之后每个控件一行 `[ref] 角色 "标签" ="值" @x,y 状态`，例如 `[11] switch "飞行模式" @589,936 unchecked`。`ref` 就是 ui.act/input 用的编号，`@x,y` 是控件中心，坐标与 ui.act/input.touch 同一套；角色是统一的短词（button、text、field、switch、checkbox、list、cell、image……）；text 和 desc 一样时只写一次；状态词有 checked/unchecked/mixed、selected、expanded/collapsed、focused、editable、disabled、scrollable、password 等。中文原样 UTF-8（不转 \uXXXX），引号/反斜杠/换行写成 \" \\ \n，标签最长 160 字。没有文字也不能操作的布局壳、应用/窗口根节点（已在首行）、iPhone 键盘按键（首行写 keyboard shown）不列。`measure` 照常有（bytes 是这段文本结果的大小，nodes=行数）。渲染在一个平台无关模块 `musegadget/treelines.py`，iPhone 用逐行对照的 `TreeLines.swift`，两边用同一批金样（tests/fixtures/lines/）测试，输出逐字相同。
  - `interactive=true`（JSON 和 lines 都能用）：只留能操作的控件（点、输入、开关、选择、滚动），外加「没有自己标签的可点行」里面用来认出它的文字（例如安卓设置的每一行）；纯展示文字（标题、计算器显示屏）会去掉——要读数值就别加它。JSON 模式保留各平台原来的形状（Windows/Linux 嵌套树保留根节点，把留下的控件提上来）。
  - `ui.act diff=true`：动作做完后等画面稳定（连续两次读树一样，最长 `settle_ms`，默认 1500、最大 5000），再和上一次 `ui.tree`（或上一次 diff）比较，回 `changes`：`+` 新出现、`-` 消失、`~` 变了（值、状态或移动超过 8 px）的行（格式同 lines），`new_refs`（旧 ref → 新 ref），`header`（新的首行），以及 `settle_ms_used`、`settled`、`settle_reads`。diff 里的 ref 就是下一次 ui.act 要用的（等同重新读了一次树）。以下情况改回整棵 `tree_lines` 并写 `diff_fallback`：`no_baseline`（之前没读过树）、`settle_timeout`（没稳定下来）、`app_changed`（前台应用/窗口换了）、`large_change`（超过 60% 变了）、`read_failed`。changes 总是按全部控件比较（interactive 只让 tree_lines 变短）。
  - `ui.act settle=true`（或只给 `settle_ms`）：只等画面稳定再返回，报告 `settle_ms_used`、`settled`；这时读树不发新 ref，Muse 手上的 ref 和它们的防误点检查都不变（桌面 refs.quiet，安卓 keep=false，iPhone 不动 lastNodes）。
  - 防误点（stale ref 拒绝）和 iOS 27 以下的 hit_mismatch/hit_note 规则不变；iPhone 读树仍走原来的无障碍快照路径（不给 testmanagerd 发别的消息，不碰 27+ 的 XCTPathModern 和截图），总时长受 20 s 查找上限约束。`input.touch` 没有 diff。device.guide 各平台都加了一句。
- **读树开销 `measure`**（所有平台，2027-01-03）：`ui.tree` 成功的结果都带 `measure: {bytes, elapsed_ms, nodes}`——`bytes` 是结果按紧凑 JSON（UTF-8，不含 measure 本身）的大小，`elapsed_ms` 是设备上这条命令用的时间，`nodes` 是结果里的控件数（Windows 的 `tree`+`popups`、Linux 的 `element`、macOS 的 `elements`、安卓/iPhone 的 `nodes` 都一样算，嵌套的也算）。用来比较各平台、统计一次任务花了多少。树的内容和格式不变。
- **查找时限**（所有平台）：`ui.find`、`ui.act` 按条件查找和 `ui.tree` 最多找约 20 秒（低于命令的 30 秒超时），到时停下并返回已找到的结果，带 `truncated: true` 和 `note`；一个都没找到则 `count: 0`、`reason: "time_budget"`（不是 not_found）。结果里都有 `scanned`（看过多少个控件）。iPhone 一次读整棵树（10–15 秒内读完），读不完时同样返回 `reason: "time_budget"`。
- **弹出菜单**：macOS 先找程序已打开的菜单（AXMenu：右键菜单、弹出按钮的列表），再找窗口，所以 `ui.find role=AXMenuItem name=桌面` 能找到已打开弹出菜单里的项。弹出按钮（AXPopUpButton）点一次（AXPress）打开菜单，再点一次关上：点一次，然后找 AXMenuItem。存储面板：⌘⇧D 到桌面，⌘⇧G 输入路径前往。Windows 先找目标程序的弹出菜单和下拉窗口（含伸出窗口外的 `#32768` 菜单）；Linux 先找程序单独的菜单 / 弹出窗口；安卓本来就搜所有窗口；iPhone 的弹窗和菜单本来就在 App 的树里。
- **`find_text`**：不给编号，直接按文字找唯一可见的控件并操作（默认点击）；有多个匹配时列出候选。
- **`ui.wait`** 等某个条件出现（`gone: true` 等它消失），超时报错：
  - Windows / Linux：控件、窗口，或 `ocr_text`（屏幕上出现某段文字）。
  - 安卓：控件、某个 App 到前台（`package`）、某个窗口。
  - iPhone：控件、某个 App 到前台（`package`），或 `ocr_text`。
- **`ui.element_at {x, y}`**（Windows、Linux）查某一点下面是什么控件。
- **`ui.alert`**（iPhone）读系统 / App 弹窗；`action=accept` 点允许 / 好，`dismiss` 点取消，`button=文字` 点指定按钮。

平台：Windows ✓；Linux 要装 AT-SPI；安卓要开无障碍；iPhone ✓。

## 窗口与中文窗口名

- `ui.windows` 列出窗口（iPhone 是前台 App，带 `front_state`：app / home_screen / lock_screen（锁屏优先于仍在活动的 App，视图服务进程不算前台 App）/ app_switcher（多任务界面在前台，带 `switcher_cards`，点卡片或上滑回到 App；SpringBoard 在前台时现读控件树，和 `ui.tree` 一致）/ springboard（控制中心、通知中心，带 `note`））。iPhone / iPad 横屏和倒置的点按坐标见 [ios/README.md](ios/README.md)（2027-01-02 深夜）。
- 安卓（2027-01-02 起和 iPhone 一致）：`ui.windows` 和 `ui.tree` 也带 `front_state` / `front_state_by` / `switcher_cards` / `note`，取值和说明文字同 iPhone：`lock_screen`（KeyguardManager 锁屏，`lock_state`）、`springboard`（通知栏/快捷设置等系统界面盖在 App 上，`active_window`）、`app_switcher`（最近任务界面：前台窗口控件树里有 AOSP 最近任务的控件 id，如 Launcher3 的 `overview_panel` / `clear_all`、SystemUI 的 `recents_view` / `task_view_bar`（`tree`），或系统报的最前 Activity 是 *Recents*（`active_window`）；`switcher_cards` 是卡片上的应用名对应的包名）、`home_screen`（默认桌面，按 HOME intent 解析，`launcher`）、`app`（`active_window`，本 App 自己在前台是 `self`）。通用判断，不按机型写死。
- `ui.app_switcher`（安卓和 iPhone，参数和结果键相同）：一条命令打开并读取多任务界面。安卓用系统「最近任务」动作（无障碍 `GLOBAL_ACTION_RECENTS`，和 `recents` 键同一条路）；iPhone 用实机验证过的慢速底边上滑。已经打开就只读（`attempts` 0）；安卓只有按了之后画面完全没变才再按一次（在最近任务里再按会切回上一个 App）。结果：`front_state`、`front_state_by`、`switcher_cards`、`note`、`package`、`attempts`、`elapsed_ms`、`via`（安卓 `global_action_recents`）；`open=<包名/bundle id>` 再点那张卡片（安卓先用卡片的点击动作，不行再点卡片中间），报 `opened`、`package`、`front_state`、`tapped`，失败有 `open_error`。没打开：ok=false，`reason` 为 `not_opened` 或 `locked`（锁屏时什么都不发）。和 `input.*` 一样算动作命令：要控制权、有人在用时拒绝（`force=true` 才照做）。Windows / Linux / macOS 桌面没有这个概念（多个窗口同时可见，`ui.windows` 已列出全部窗口，没有"主屏幕/多任务界面"这种单一前台状态），所以不做。
- `ui.window {action, title | exe | hwnd}`：focus、minimize、maximize、restore、close、move（`x/y/width/height`）、topmost、untopmost。
- **中文窗口名**：Windows 和 Linux 上所有 `window=` / `title=` 参数都认常用中文名，比如 `window=记事本` 能找到英文版 "Notepad" 和中文版「记事本」，也可以用程序名（`window=msedge`）。不会选错相近的程序（`微信` 不会选到企业微信，`记事本` 不会选到 Notepad++）。内置：记事本、计算器、画图、文件资源管理器、任务管理器、命令提示符、终端、设置、控制面板、浏览器、微信、QQ、企业微信、钉钉、记事本++、写字板、截图工具；Linux：文本编辑器、终端、文件。自定义别名写在状态目录的 `window-aliases.json`：`{"我的编辑器": ["Visual Studio Code", "Code.exe"]}`。

平台：Windows ✓、Linux 桌面 ✓（Wayland 上 GNOME 要装 Window Calls 扩展）、安卓和 iPhone 只有 `ui.windows`。

## 点按与手势

**电脑：`input.mouse {action, x, y, ...}`**：move、move_by（`dx/dy`）、click（默认）、double、right、middle、down、up、drag（`end_x/end_y` 或 `to_ref`）、scroll。x/y 用屏幕坐标（截图网格上的数字），也可以用控件编号 `ref`；`window` 让它只在该窗口在前台时执行。动作按人手的节奏进行，卡住的 Shift/Ctrl/Alt 会先自动松开。

**安卓：`input.touch {action, x, y, ...}`**：tap（默认）、double、long、swipe、drag（`end_x/end_y`、`duration_ms`）、pinch、multi；x/y 是屏幕坐标或控件编号 `ref`。
- `pinch`（Android 8.0+）：双指缩放，`scale_factor` >1 放大、<1 缩小，可选 `distance`、`duration_ms`。
- `multi`（Android 8.0+）：自定义多指手势，`fingers=[[{x,y,t_ms},...],...]`，最多 10 指。

**iPhone：`input.touch`**：tap、double、long、swipe（`end_x/end_y` 或 `direction` up/down/left/right）、drag、pinch（`scale_factor`、`distance`）、drag_collect、multi（最多 5 指）。坐标是最近一张截图上的位置，或 `unit=fraction` 用 0–1 比例。
- swipe：上下滑用来滚动列表，左右滑用来翻页（`fling` 可改）。
- drag：先按住再移动，拖到别的图标上停一下可以合成文件夹（`hold_ms`、`end_hold_ms` 可调）。
- drag_collect：按住一个图标，再依次点 `taps` 里的图标把它们叠上来，一起拖到终点（桌面多选）。

平台：Windows、Linux（X11、Wayland）用鼠标；安卓、iPhone 用触摸。drag_collect 仅 iPhone。

## 键盘与打字

`input.keyboard {text?, keys?, window?, check_foreground?}`

- `text` 输入任何语言的文字，包括中文和 emoji。
- `keys` 按键或组合键：用 `+` 连（`ctrl+s`、`alt+f4`、`win+r`，Linux 用 `super`），依次按几个用逗号（`"ctrl+a, delete"`）或列表。
- **媒体键**（所有平台）：`volume_up`、`volume_down`、`mute`、`play_pause`、`next_track`、`prev_track`、`media_stop`，作用于整个系统。
- 前台检查：默认前台窗口被别的弹窗抢走时不打字，避免打错地方；`window=` 只在该窗口在前台时打。

平台差异：
- 安卓键名：back、home、recents、notifications、quick_settings、enter、backspace、delete、lock、screenshot、power、split_screen 和媒体键。
- 安卓打字 `method`：默认 `auto` 依次试「直接填入 → 粘贴 → 无障碍输入法（Android 13+）」，每次读回核对（结果 `method`、`verified`、`chars` 字数）；也可指定 `set_text` / `paste` / `ime`。刚点完输入框可以直接打字（会稍等焦点）。粘贴用过的剪贴板会恢复原内容，读不到原内容时清空；已有内容的密码框不会被整段覆盖。`enter` 优先用输入框自己的「发送 / 搜索 / 下一项」。
- iPhone 键名：home、enter、backspace、delete、tab、space、esc、上下左右、paste、select_all、lock、音量键和媒体键。中文和 emoji 要先在 App 首页「中文打字」点「开启」（iOS 18–26 先打开「设置 › 开发者 › 启用 UI 自动化」），开启后屏幕会显示「自动化正在运行」，同时按住两个音量键或点「停止」可停止；空闲 90 秒自动停止（横幅消失，`automation_state: idle_stopped`），下一条点按、打字或 `ui.*` 命令会先自动重新开启再执行（结果带 `automation_reopened: true`、`reopen_ms`；开启失败返回 `ok:false` + `xctest_unavailable`，要锁屏密码时返回 `automation_needs_user`）。`input.xctest {action: status|start|stop, idle_close_s?}` 可查看 / 开启 / 关闭（默认 `idle_close_s=90`）。没有选中输入框时不会打字（返回 `reason=no_focus`）。详见 [ios/README.md](ios/README.md)。

## 后台输入（Windows、Linux X11）

`input.post {action, window?, x?, y? | ref?, text?, keys?, notches?, verify?}` 在不把窗口调到前台、不动真实鼠标键盘的情况下点按和输入，你同时用电脑也不冲突。支持 click/double/right/middle/move/down/up/scroll 和 text/keys。多数游戏和部分自绘界面不支持这种方式，组合键很多程序不认。

截图、文字识别、以图找图的 `background=true` 见上。

平台：Windows ✓；Linux 仅 X11（不少 GTK、Qt 程序和浏览器不接受这种输入，结果里 `window_changed` 会说明窗口有没有变化）；Wayland、安卓、iPhone ✗。

## 动作串、流程与触发器

**`input.sequence {steps, observe?}`** 一次提交一串鼠标键盘动作，在设备上按精确间隔连续执行（每步可带 `repeat`、`gap_ms`；电脑上有 `key_down/key_up` 按住键）。结束或出错时自动松开所有按键。
- 步骤可以用控件编号 `ref` / `to_ref` 代替坐标；带 `window` 的步骤在该窗口不在前台时停下。
- 所有平台（2027-01-03 起）还有两种步骤，参数同安卓：`launch`（打开 App 或链接，同 `app.start`：手机 `package` / `name` / `uri`，电脑 `name` / `uri`，可加 `args`、`wait_ms`）、`act`（按文字或编号点控件、填文字，同 `ui.act`：`find_text` 或 `ref`，`action` 默认 click，`text`，`role`）。整串先检查再执行；哪一步失败就停在哪一步，`stopped_at` 是它的序号，`error` 以「step N (launch/act…):」开头说明原因。电脑上 `launch` / `act` 也经过主人的守卫（guard 按 `app.start` / `ui.act` 检查）；Windows 的 `set_text` 即 `set_value`，Mac 的 `find_text` 按控件名找。
- `expect`：执行这一步前先确认画面上出现了某个条件（像素颜色、控件、窗口、文字、图片），不满足就停下。
- `observe`：返回动作前后画面变化的区域（`text=true` 连同文字）。

**`routine.save {name, steps, description?}`** 把一串步骤存在设备上（步骤文字里可用 `{{名字}}` 占位）；`routine.run {name, vars?, observe?}` 直接回放；`routine.list {name?}` 列出；`routine.delete {name}` 删除。

**`trigger.start {when, ..., steps?}`** 让设备自己盯着，条件一满足就立刻执行动作，不用等云端来回。
- 条件（电脑）：`pixel`（某点变色）、`change`（区域画面变化）、`element`（控件出现）、`window`（窗口出现）、`text`（出现某段文字）、`image`（出现某个图片）；`gone=true` 反过来。事件类：`process`（某程序启动 / 结束）、`file`（文件新增 / 删除 / 修改 / 改名，可加 `recursive`、`pattern`、`events`）、`clipboard`（剪贴板变了）、`foreground`/`shown`（窗口到前台 / 新出现）。
- `steps` 同 `input.sequence`；不给就只记录。`fire=edge`（默认，每次变成满足时触发一次）或 `fire=level`（满足期间持续触发），可设 `cooldown_ms`、`max_fires`、`duration_ms`（默认 60 秒，最长 1 小时）。
- `keep=true` 长期保存，守护进程重启（含开机自启）后自动接着盯。
- `notify`：每次触发在 Muse 里发一条消息；`notify_chat` 发到指定旁聊，`notify_account` 发给本机另一个账号。
- `trigger.list {id?}` 查看运行情况，`trigger.stop {id? | all}` 停止；最多同时 8 个。

平台：
- Windows、Linux 桌面：全部 ✓（Linux Wayland 上没有截图、窗口、剪贴板触发器）。Linux 没有桌面时只有 `process`、`file` 触发器。
- 安卓：`input.sequence` 步骤有 tap/double/long/swipe/drag（坐标或 `ref`）、key、type、wait、`launch`（打开 App 或链接）、`act`（按文字或编号点控件、填文字）；每步可带 `repeat`、`gap_ms`、`window`、`expect`（控件、窗口、文字、图片、像素），没给坐标的点按会点在 `expect` 找到的地方，例如 `{"do": "tap", "expect": {"when": "text", "text": "登录"}}`；没有 `observe`。`routine.*` ✓，存在手机上。触发条件有 `element`、`window`、`pixel`、`change`、`text`（出现某段文字）、`image`（出现某个图片）（后四个需 Android 11+ 或截图备用）、`foreground`、`notification`（通知或 toast）、`file`；步骤同 `input.sequence`。`ui.wait` 也能等 `ocr_text`。
- iPhone：`input.sequence` 步骤是 tap/double/long/swipe/drag/key/type/wait，以及和安卓一样的 `launch`（`package` / `name` / `uri`，打开后最多等 2 秒到前台，结果带 `target`）和 `act`（`find_text` 或 `ref`、`action`、`text`、`role`，同 `ui.act`：旧编号 `stale` 拒绝、iOS 26 及以下点之前做命中检查 `hit_mismatch`）；没给坐标的点按点在 `expect` 找到的地方。`expect` 支持文字、控件、图片、前台 App，也接受安卓的写法 `{"when": "text"|"element"|"image"|"window", ...}`。iOS 26 及以下 `act` 的 `set_text` / `clear` 用 XCTest 删除键清空输入框（26 上 HID 按键不可用），结果带 `cleared_via`；27 起仍用 HID 全选删除。`trigger.start` 条件为 `text`、`element`、`image`、`foreground`，`trigger.stop {trigger_id?}`；没有 `routine.*`、`notify`、`keep`。

## App 启动、前台 App 与打开链接

- **Windows / Linux `app.start {name, args?, wait_ms?}`**：按程序名、菜单名（如「文本编辑器」）或完整路径启动程序，或用默认程序打开文件 / 网址，返回打开后在前台的窗口。
- **安卓**：`app.list {query?}` 列出 App；`app.start {package? | name? | uri?}` 按包名或名字打开 App，或打开链接（https:、tel: 等）。
- **iPhone**：`app.list {query?, system?, running?}`；`app.start {package? | name? | uri?, restart?}`（可打开任何链接，包括 prefs: 设置页）；`app.stop`；`app.install {url | path}`（为本机签名的 ipa）；`app.uninstall`。另有 `location.set {latitude, longitude}` / `location.clear` 模拟定位、`device.log {seconds?, filter?, max_lines?}` 读系统日志、`device.info`（型号、iOS 版本、电量、存储、是否锁屏）。

## 浏览器（browser.*）

直接操作 Chrome / Edge（Linux 还有 Chromium、Brave），浏览器在后台或被挡住也能用。

- `browser.start {browser?, profile?, port?, url?, attach?}`：用单独的浏览器配置启动（可多个，登录状态会保留）。
- `attach=true` 接管你正在用的 Chrome / Edge（用你自己的登录状态）：先在浏览器打开 chrome://inspect/#remote-debugging（Edge 是 edge://inspect/#remote-debugging）开启远程调试，浏览器弹出「Allow remote debugging?」时在 60 秒内点允许。浏览器关掉重开后需要再点一次。
- `browser.tabs {action?, tab?, url?}` 列出 / 打开 / 关闭 / 切换标签页。
- `browser.eval {expression, tab?, timeout_ms?}` 在页面里执行 JavaScript。
- `browser.navigate {url? | history?, wait?}` 打开网址或后退 / 前进 / 刷新。
- `browser.input {action, selector? | x,y?, text?, keys?, dx?, dy?, force?}` 点击、悬停、输入、按键、滚动（click/double/right/hover/type/keys/scroll）。按选择器（CSS、`//` XPath、`text=` 按文字）找元素，被挡住时说明被谁挡住（`force=true` 照点）。
- `browser.screenshot {selector?, full_page?, max_width?, quality?, save_path?}` 截标签页或整页。
- `browser.dialog {accept?, text?}` 回答网页弹出的提示框。

平台：Windows、Linux 桌面 ✓；安卓、iPhone ✗。

## 动作结果与有人在用

每个会改变设备的动作（`ui.act`、`ui.window`、`input.*`、`input.sequence`、`routine.run`、`app.start`、`clipboard.set`、`browser.*` 的动作）都在结果里带上：

- `outcome`：`done`（已发出）、`not_sent`（确定没发出：参数错、`ref` 过期、焦点守卫或拦截规则拒绝、有人在用设备；改正后可以重试）、`unknown`（可能已发出但没法确认：发出一部分后出错、`observe` 没看到变化、打字回读对不上；先看屏幕，不要直接重试）。
- `outcome_reason`：短码，如 `sent`（已发出、没有额外确认）、`confirmed`（打字回读或窗口出现确认了）、`observed`（`observe` 看到了变化）、`ref_stale`、`focus_changed`、`human_interference`、`no_change`、`error_after_send`；`outcome_detail` 一句话说明。
- 不会为了确认而多等、多截图或多读界面：没要 `observe` 的动作发出即 `done` + `sent`。失败时这几个字段和 `ok`、`error` 并列，`error` 末尾也带 `[outcome …]`。
- `input.sequence` 每步一个结果（`step_outcomes`），整批取最差的一步；停在半路时 `outcome_stopped_at` 说停在第几步，后面的步骤没有执行。
- 连接在动作发出后断开：同一请求重发时只回原来的结果，结果已过期则回 `unknown`（`replay_refused`），从不再执行一遍。

有人正在用鼠标键盘（手机上是点按、输入、切换 App）时，守护进程会让开：

- `device.health` 的 `human_input`：`active`（最近 3 秒有人的输入）、`last_input_age_ms`、`source`（信号来源）。Muse 自己发出的输入不算。
- 有人在用时，动作直接返回 `not_sent` + `human_interference`（附 `last_input_age_ms`），什么都不发；人停手 3 秒后恢复。`input.sequence` 执行中有人动了，立刻停在下一步之前。
- 动作参数 `force=true` 照样执行（只在用户明确要求时用）。`input.post`（后台窗口消息）不受影响。
- Muse 正在操作这台设备时，有人开始操作会给正在操作的 Muse 账号发一条 `human_input_started` 消息并记入设备日志，持续操作时最多每 10 秒一条。
- 信号来源：Windows 低级键鼠钩子（`windows_ll_hooks`）；Linux X11 用 XInput2（`x11_xinput2`），Wayland 读 `/dev/input`（`wayland_evdev`，需 root）；安卓用无障碍事件近似（`accessibility_events`：点击、输入、切换 App，看不到纯滑动）。设环境变量 `MUSEGADGET_HUMAN_INPUT=0` 可关闭。

## 操作提示浮层（Windows）

Muse 在这台电脑上做动作时，前台窗口所在显示器（避开任务栏）四周会亮起一圈七彩流动的发光边框，底部居中同时出现一行深色胶囊：橙红圆点加「Muse 正在操作 · 当前动作」，如「点击『确定』」「打开应用『notepad』」；Muse 调 `device.wait_auth` 等你处理弹窗/登录时显示「Muse 在等你 · 原因」。

- 动作开始发出时出现，连续动作期间一直显示、只换文字；最后一个动作结束 2 秒后淡出。截图、读界面树等只读命令不会让它出现。
- 打字只显示「输入文本（N 字）」，从不显示输入的内容；网址只显示域名。
- 浮层不抢焦点、鼠标点击直接穿透、不出现在 Alt-Tab 里，也不会出现在 `screen.capture` 的截图里（Windows 10 2004 以前的系统改为截图时临时隐藏）。
- 开关：控制中心「设置 › 操作提示」，或让 Muse 调 `device.indicator {"enabled": false}`（不带参数时返回当前状态）。设置保存在状态目录的 `options.json`（`"indicator.enabled"`，默认开），关掉后不会创建浮层窗口。
- `device.health` 的 `indicator`：`on`、`off` 或 `degraded`（截图时临时隐藏，或浮层进程反复退出后已停用；`note` 说明原因）。浮层出问题不影响任何命令。

Linux、安卓、iPhone 暂时没有浮层。

## 平滑移动鼠标（Windows）

默认关闭。打开后，Muse 点击前鼠标会在约 0.2 秒内从当前位置平滑滑到目标再点击，而不是瞬间跳过去，方便旁边的人看清它要点哪里；不会额外等待或确认。

- 开关：控制中心「设置 › 操作提示 › 平滑移动鼠标」，或状态目录 `options.json` 里的 `"mouse.smooth": true`，立即生效。
- 作用于 `ui.act` 的点击和 `input.mouse`（点击、移动、拖动起点、滚动定位）；`input.sequence` 仍是即时移动。
- 滑动是 Muse 自己的输入，不会被当成有人在用（不会触发 `human_interference`）。

## 设备状态与诊断

- `device.health`：设备和守护进程的整体状态（系统、内存、磁盘、各账号连接、网络、是否以管理员运行等），排查问题时用。所有平台都有：
  - `control_ready`（现在能不能操作输入和界面）和 `control_reason`（不能时的原因）：macOS 看有没有辅助功能权限，Windows 看会话是否锁屏 / 断开，Linux 看有没有图形桌面，安卓看无障碍服务是否已连接，iPhone 看开发者服务是否已连接且 DDI 已挂载。
  - `low_power_mode`（2027-01-03，所有平台同一个键）：iPhone / iPad 低电量模式（`ProcessInfo.isLowPowerModeEnabled`）、安卓省电模式（`PowerManager.isPowerSaveMode`）、Windows 节电模式（`GetSystemPowerStatus`）为 true / false；Linux / macOS 桌面不读，为 null，`low_power_note` 写明不适用。开着时 `low_power_note` 说明影响：iOS 低电量模式会限制后台定位，Gadget 在后台可能被挂起（iPhone 的 `background_events` 会记下低电量模式的开关）；安卓省电模式可能限制后台。
  - `version_info`：`current`（当前版本）、`prerelease`（是否预发布版）、`latest_release`（自动更新上次检查看到的最新正式版，没查过为 null；health 不联网）、`channel`（release / prerelease）、`auto_update_enabled`、`auto_update_off_by`。安卓和 iPhone 由 App 自己更新，没有守护进程的自动更新。
- `device.guide`：这台设备的说明和当前能力（本地时间、显示器、前台窗口、输入法、可用功能）。
- `device.diagnose`：逐项检查并给出处理办法（账号连接、代理、令牌、磁盘等；安卓还有无障碍、电池优化、截图权限）。`ca_roots` 警告（系统证书列表里有已泄露的根证书）可以放心忽略：连接 Muse 时已经排除它；想让所有程序都不信任它，可手动处理：macOS「钥匙串访问 › 系统根证书 › 该证书 › 信任 › 始终不信任」，Windows `certmgr.msc` › 受信任的根证书颁发机构 › 停用或删除，Linux 从 ca-certificates 里去掉后运行 `update-ca-certificates`。
- 操作指示器（安卓）：Muse 操作手机时整个屏幕四周亮起一圈七彩流动的发光边框，底部显示「Muse 正在操作 · 当前动作」，点按时有光标飞到点击位置；最后一个动作结束 2 秒后消失，截图里不会有它，打字只显示「输入文本（N 字）」不显示内容。`device.indicator {enabled: false}` 关闭、`{enabled: true}` 打开（保存，默认开），`device.health` 的 `indicator` 是 on / off / degraded。

平台：`device.health`、`device.guide` 所有平台；`device.diagnose` 电脑和安卓；`device.info`、`device.log` 仅 iPhone。

## 更新

- `device.update {check_only?, version?, force?}`（Windows、Linux）更新到 GitHub 上的正式版本，会断线约半分钟后自动重连；新版启动不了会自动退回旧版。完成后在 Muse 聊天里发一条消息说明结果。`check_only=true` 只查看有没有新版和更新说明。代理、中转、自定义命令、令牌、模板和流程都会保留。
- `device.auto_update {enabled?}` 自动更新（Windows、Linux，默认开）：只装正式版，只在设备空闲时安装。关闭：`device.auto_update {enabled: false}` 或环境变量 `MUSEGADGET_AUTO_UPDATE=0`。
- 安卓在 App 的「更新」卡片更新；iPhone 重新侧载新的 ipa。
- 发布页有 `SHA256SUMS`，可核对下载的文件：`sha256sum -c SHA256SUMS --ignore-missing`。

## 自定义命令

不改代码也能给 Muse 加命令。菜单 15（Windows / Linux）打开自定义命令文件夹（Windows 默认 `%LOCALAPPDATA%\MuseGadgetWin\commands`；`MUSEGADGET_COMMANDS_DIR` 可改），每个命令一个 JSON 文件，文件名就是命令名，比如 `backup.photos.json`：

```json
{
  "description": "把今天的照片复制到 NAS。",
  "exec": ["C:\\Tools\\backup.ps1"],
  "optional": {"dry_run": {"type": "boolean", "description": "只列出不复制。"}},
  "timeout_ms": 120000
}
```

- 命令名：小写字母、数字、下划线，用点分成至少两段；不能以 `system.`、`file.`、`device.`、`link.`、`ui.`、`screen.`、`input.`、`trigger.`、`browser.` 开头。
- `description`、`required`、`optional` 会告诉 Muse 这个命令做什么、要什么参数；参数类型可用 `string`、`integer`、`number`、`boolean`、`object`、`array`。
- `exec`：程序的绝对路径加参数。`.ps1`、`.bat`/`.cmd`、`.py` 会自动用对应的程序运行。
- 参数以 JSON 从标准输入传给程序；程序在标准输出打印一个 JSON 对象就作为结果返回。退出码不为 0 或超时（默认 30 秒，最长 600 秒）算失败。
- 改完要重启守护进程。写错的文件会跳过，原因记在日志里。
- 这个文件夹里的程序等于让 Muse 直接执行：只放你自己写的、信得过的。

安卓：在 App 的「拦截规则与自定义命令」里新建、导入、编辑、删除，改完点「重启守护使命令生效」。格式相同，另有两种写法：
- `exec`：手机上的脚本，如 `["/system/bin/sh", "/sdcard/MuseGadget/backup.sh"]`（免 root，权限同 App）。
- `steps`：一串手机动作（同安卓的 `input.sequence`），步骤里用 `{{参数名}}` 填入调用时给的参数。例 `wechat.send.json`：

```json
{
  "description": "打开微信给联系人发一条消息。",
  "required": {"to": {"type": "string", "description": "联系人名字"},
               "text": {"type": "string", "description": "消息内容"}},
  "steps": [
    {"do": "launch", "package": "com.tencent.mm"},
    {"do": "act", "find_text": "{{to}}", "expect": {"when": "element", "text": "{{to}}", "timeout_ms": 8000}},
    {"do": "type", "text": "{{text}}"},
    {"do": "act", "find_text": "发送"}
  ]
}
```

平台：Windows、Linux、安卓 ✓；iPhone ✗。

## 拦截规则

想让某些命令先过你自己的检查，就在状态目录放一个 `guard.json`，重启守护进程生效：

```json
{
  "exec": ["%LOCALAPPDATA%\\MuseGadgetWin\\guard.ps1"],
  "commands": ["system.run", "file.write", "code.run"],
  "timeout_ms": 5000
}
```

- `commands` 里的命令（默认 `system.run`、`file.write`、`code.run`，`["*"]` 表示全部；列了 `file.write` 也就检查 `file.download`）执行前先运行 `exec`，把命令名和参数传给它。退出码 0 放行；不为 0 就拒绝，它打印的最后一行作为原因告诉 Muse。
- 检查程序起不来、超时或 `guard.json` 写错，都按拒绝处理。没有 `guard.json` 就不检查。自动更新也会先问它。
- `examples` 文件夹里有一份示例（`guard.json` + `guard.ps1`），拒绝格式化磁盘、删除系统目录、结束系统关键进程等危险操作，复制到状态目录即可启用。它防的是误操作，不防故意绕过。
- iPhone 在 App「设置 › 拦截规则」里设：禁止的 App（不能打开、安装、卸载，在前台时不能点按和打字，适合支付、银行 App）、禁止的链接、禁止的命令，存成同样格式的 `guard.json`（多了 `block_apps`、`block_urls`、`strict`）。iPhone 不能运行检查程序，`commands` 里列出的命令直接拒绝。详见 [ios/README.md](ios/README.md)。

安卓：不用写程序，在 App 的「拦截规则与自定义命令」里设置，保存后下一条命令起生效，不用重启：
- 禁止操作的 App：勾选后 Muse 不能打开它们；它们在前台（或点按位置在它们上面）时，点按、打字、点控件都会被拒绝，返回、主页、最近任务和媒体键仍可用。安卓上屏幕里只要有它的窗口（不在前台也算），Muse 就不截图、不识别文字、不读界面树。这类拒绝带 `policy`，告诉 Muse 不要重试。
- 暂停（安卓）：拦截规则页点「暂停 Muse」，之后 Muse 的命令（包括正在跑的动作串、触发器的下一步）都被拒绝，状态查询除外；点「恢复」继续。也可在 JSON 里写 `"paused": true`。
- 支付 App 提醒（安卓）：Muse 操作时屏幕上出现支付 App 会发通知提醒你（不拦截）。默认有支付宝、云闪付、京东金融、PayPal、PayPay、Google / 三星 / 华为钱包；JSON 里 `"payment_apps": [...]` 改列表，`[]` 关闭。微信支付页和微信其他页面分不开，默认不提醒，需要可加 `com.tencent.mm`。
- 规则 JSON：每条规则写上条件，全部符合就拒绝，`reason` 是告诉 Muse 的理由：

```json
{
  "blocked_apps": ["com.eg.android.AlipayGphone"],
  "rules": [
    {"commands": ["system.run", "code.run"], "contains": ["reboot", "pm uninstall"], "reason": "不允许重启和卸载 App"},
    {"deletes_in": ["/sdcard/DCIM", "/sdcard/Pictures"], "reason": "不允许删除照片"},
    {"commands": ["screen.*"], "when_app": ["com.android.settings"], "reason": "不截设置页"}
  ]
}
```

- 条件：`commands`（命令名，可用 `*`）、`when_app`（前台 App）、`package`（打开这个 App）、`path`（读写这个文件夹或命令里提到它）、`deletes_in`（删除或覆盖这个文件夹里的文件）、`contains` / `regex`（参数里有这段文字）。
- 动作串、流程、触发器和自定义命令里的点按、打字同样受规则限制。规则文件写错时，除了 `device.health` 等状态命令，Muse 的命令全部拒绝，直到改好或清空。

平台：Windows、Linux、安卓 ✓；iPhone ✓（App 内规则）。

## 多个 Muse 账号

几个 Muse 账号可以同时控制同一台设备。

- **添加账号**：先正常配对主账号（`main`），再用控制中心「账号管理 › 添加账号」、菜单 2（Windows / Linux），或 `python .\winpair.py --random-addr --account work`（名字只能用字母、数字、`-`、`_`），用那个账号的手机和 SDK token 配对。安卓 / iPhone 在 App 里先填账号名再配对或导入。所有账号同时在线。
- **控制权**：同一时间只有一个账号能动鼠标键盘；用过的账号保持控制 60 秒，期间别的账号会被告知谁在控制、还要等几秒。截图、读界面、执行命令不受限。
- **主账号**随时能直接拿到控制权：控制中心「设置主账号」、菜单 5（Windows / Linux），或启动时加 `--primary 名字`。只能在这台设备上设置。
- **名字和备注**：账号显示为它在 Muse 里的名字；可以给每个账号写最多 32 字的备注（如「书房那台」）：控制中心「账号备注」、菜单 6（Windows / Linux）、安卓 / iPhone 账号卡片，或 `python -m musegadget.transfer --account main note --text 书房那台`。
- **导入 / 导出 / 删除**：`pairing.json` 和 `sdk_token` 在电脑、安卓、iPhone 之间通用，换设备不用重新配对：导入只在「添加账号」里（控制中心「添加账号」、菜单 2、安卓 / iPhone「添加账号」：剪贴板、粘贴、文件或蓝牙配对），总是新建账号，不会覆盖已有账号；已有账号在控制中心「替换配对」或菜单 3「管理账号」里换令牌、替换配对（只收配对文件，先确认）、导出、忘记、删除。命令行 `python -m musegadget.transfer --account 名字 <子命令>`：`add --file 文件|--clipboard|--stdin`（新账号）、`suggest-name`、`import --expect token|pairing [--replace] 文件`（维护已有账号，`--force` 用旧令牌覆盖）、`export --kind pairing|token --out 目录`、`forget`（删配对，留令牌）、`delete`（删账号）。同一份配对不能两台设备同时在线。删除账号后记得在 Muse App 里移除设备。守护进程在运行时删除账号，控制中心 / 菜单会自动处理，不用手动重启：macOS、Linux 和两个终端菜单先停止守护进程再删除，Windows 删除后立刻重启；其他账号随后重新上线，没有账号了就保持停止（登录自启 / systemd 不会再每分钟重试、一直报“未配对”；Windows 登录自启任务的「失败后重启」按 Microsoft 规范只在任务启动失败时重试，进程退出码不会触发，2027-01-03 起任务还带 `--autostart`，没有账号时退出码为 0）。安卓和守护进程本身：被删除的账号安静等待重新配对，不再每 30 秒记一条“未配对”，也不会把删掉的文件夹重新建出来。

平台：Windows、Linux、安卓、iPhone ✓（iPhone 删掉 App 重装后账号自动恢复）。

## 账号间消息与对话

- `message.send {to_account, text, chat?}` 给本机另一个账号的 Muse 发一条聊天消息（`to_account` 填账号 ID 或显示名），同一对账号之间至少隔 5 秒、每小时最多 60 条；对方要在线。
- `message.inbox`：每个账号设置自己默认收消息的会话。`message.inbox chat=<会话 id>` 设置，`clear=true` 恢复为主会话，不带参数列出所有账号的设置。
- **对话页**：Windows 控制中心「对话」、安卓 App「对话」、iPhone App「对话」标签、菜单 13（Windows / Linux）：像群聊一样查看账号之间的消息，可按账号筛选、可清空，保留最近 200 条。

平台：Windows、Linux、安卓、iPhone ✓；iPhone 的触发器没有 `notify_account`。

## 网络：代理与自备中转

**代理**：直连 Muse 受限时，把代理地址写进程序目录的 `proxy.txt`（控制中心「编辑代理和中转」、菜单 14），或加 `--proxy http://PROXY_HOST:PORT`。支持 HTTP 和 SOCKS5（`socks5://用户名:密码@地址:端口`，密码里的特殊字符用 % 编码，比如 @ 写成 %40）。可以写多行组成代理池，`direct` 表示直连，程序会自动选最快、能用的那个。代理只用于连接 Muse 和更新，不影响 `system.run` 启动的程序。安卓在账号卡片里填代理，没填时用系统代理。iPhone 在「Muse › 网络代理」填，写法相同（用第一个）。

**自备中转域名（可选）**：国内网络直连官方服务器会被重置时，可以填一个**你自己部署**的中转域名。默认为空，即直连官方。现成的 Cloudflare Worker 代码和部署步骤见 [`relay-worker/`](relay-worker/README.md)（控制中心和安卓 App 里也有部署说明，可直接复制代码）。

- 在哪填：电脑写进程序目录的 `relay.txt`（第一行一个域名），或环境变量 `MUSEGADGET_RELAY`；控制中心「设置 › 编辑代理和中转」；菜单 14（Windows / Linux）；安卓「中转域名（可选，自备）」；iPhone「Muse › 中转」。更新时会保留。
- 写法：只写域名（可带 `:端口`，默认 443），不要 `https://` 和路径。
- 配对不受影响，照常进行。设了代理时会经代理连中转。
- `file.download` 下载 Muse 的公开文件链接（`https://muse.ai/files/...`，`api.muse.ai/files/` 也认）时也走中转的 `/files/` 路由，需要用本仓库新版 `worker.js` 重新部署一次（见 [`relay-worker/`](relay-worker/README.md)）；旧版 Worker 没有这条路由，hub 会自动改走代理或直连。
- 注意：中转能看到设备的 API 令牌，所以必须是你自己部署的，不要用别人的。

平台：代理 Windows / Linux / 安卓 / iPhone；中转 Windows / Linux / 安卓 / iPhone。

## 稳定性、故障报告与日志

- 断线自动重连；网络恢复后自动上线。
- 同一条命令不会执行两次，即使网络抖动导致 Muse 重发。
- 设备令牌续期过程中断网或程序被关掉，也不会丢失配对。
- 崩溃报告：程序异常退出时，下次连上会向 Muse 发送一份不含隐私的错误报告；`MUSEGADGET_ERROR_REPORT=0` 关闭。
- 报告此设备：安卓「健康自检 › 报告此设备」，电脑上 `python windaemon.py --report`。生成的报告不含令牌、设备 ID、IP、账号、主机名，先给你看全文，再打开 GitHub [设备报告](https://github.com/caichengle666/muse-gadget-hub/issues/new?template=device_report.yml)。
- 日志：电脑在状态目录的 `windaemon.log`（控制中心「设置 › 日志与文件」、菜单 12），配对日志 `winpair.log`；安卓「健康自检 › 导出日志」；iPhone「工具 › 运行记录」。

## 后台保活与远程桌面

- **Windows**：运行期间显示器保持常亮。屏幕须解锁；要操作管理员窗口需以管理员运行（菜单 16，或菜单 10 选管理员自启）。用远程桌面连的电脑，关掉远程窗口后桌面会停：要断开又让 Muse 继续用，选菜单 17 或控制中心「切换本机控制台」（需要管理员）。
- **Linux**：开机自启后不用登录就运行；屏幕控制需要有人登录的桌面（X11 或 Wayland），屏幕须解锁。
- **安卓**：电池设为不受限制，部分国产系统还要允许自启动和后台运行；回到 App 时服务停了会自动恢复。
- **iPhone**：上线时用粗略定位保持后台运行（不用 GPS，不存不传），下线就停；定位权限要选「始终允许」，锁屏才不会掉线。不占用声音和麦克风，通话不受影响。上划关掉 App 或重启手机后要重新打开一次 App。

---

# 故障排查

- Muse App 里看不到设备：确认 Muse App 已开启「允许社群设备」；重新运行配对，手机上关开一次蓝牙。
- 账号状态只看账号文件夹里有没有 `pairing.json`（所有平台一样）：有就是已配对；只有 sdk_token / identity.json 是「还没配对完」；都没有就是没有。添加账号用到「还没配对完」的名字时直接接着配对或导入，不会被拦；已配对的不会被添加覆盖，失效了用「替换配对」粘贴（剪贴板）或选文件换掉。这次配对新建的账号文件夹，配对失败、超时或取消都会自动删掉，同名可以直接重试；还没配对完的账号也出现在删除、导出、替换配对的列表里。
- 点连接提示「需要更新固件」：更新到最新版本。
- 提示 `SDK token: none`：还没填 token，按上面申请后重新运行，会提示输入。
- 找不到适配器：确认已用 Zadig 换成 WinUSB 并重启；还不行用 `--vid/--pid` 指定适配器。
- 配对成功但 App 报网络错误：启动守护进程后设备会变成在线，之前的红色提示可以忽略。
- 一直「正在连接」：运行 `device.diagnose` 或查看日志；国内网络被重置就设代理或自备中转。
- 截图黑屏或输入无效（Windows）：检查屏幕是否锁定、远程桌面是否已断开（用菜单 17 切换本机控制台）。
- 操作不了管理员窗口：用管理员启动（菜单 16）或装管理员自启（菜单 10 选管理员）。
- Linux Wayland 截图失败、列不出窗口或中文打不进去：运行 `device.health` 看 `desktop.features` 里缺什么，按上面「Wayland 按桌面安装」补装；打字和点按要以 root 运行（开机自启就是）。
- Linux `ui.tree` 读不到窗口：安装 AT-SPI，浏览器 / Electron 带 `--force-renderer-accessibility` 启动。
- 安卓：无障碍显示「已启用但未连接」时，到系统设置里关掉再打开；启动被系统拦截时检查电池和厂商后台设置；32 位设备装 armv7 包。
- Linux + iPhone 配对问题：见上面[Linux + iPhone 配对排查](#linux--iphone-配对排查)。iPhone App 的问题见 [ios/README.md](ios/README.md)。

# 安全警告

配对后你的 Muse 能在这台电脑上以登录用户身份执行任意 PowerShell / bash 命令（Linux 上是 root），等于完全控制；安卓和 iPhone 上能读屏、点按和打字。只配对你自己的 Muse 账号，SDK token、导出的 `pairing.json` 和状态目录（Windows `%LOCALAPPDATA%\MuseGadgetWin`，Linux `/var/lib/muse-gadget`）不要外泄；蓝牙中继口令同理。自备中转能看到 API 令牌，必须是你自己的。自定义命令文件夹和拦截规则里只放你信得过的程序。社群设备未经 Meta 验证，自行承担风险。

# 许可

Apache-2.0，见 LICENSE。第三方许可见 NOTICE / ios/NOTICE。

---

# English summary

muse-gadget-hub turns a Windows or Linux PC, an Android phone (7.0+, no root) or an iPhone (experimental, iOS 17.4+) into a Muse community gadget: pair once over Bluetooth, then Muse runs commands, reads and writes files, sees the screen, taps and types on it over the network, like the official Linux musegadget.

**One-line install.** Windows (PowerShell, no admin): `irm https://raw.githubusercontent.com/caichengle666/muse-gadget-hub/main/install.ps1 | iex`; Linux: `curl -fsSL https://raw.githubusercontent.com/caichengle666/muse-gadget-hub/main/install.sh | bash`. It updates an existing install in place wherever it lives (found from the running daemon, the autostart task / systemd unit, or the shortcuts / `muse-gadget` command); only a fresh machine is asked for the folder (Enter = `%LOCALAPPDATA%\Programs\MuseGadget` / `/opt/muse-gadget`). `MUSEGADGET_DIR` / `--dir` picks another folder. Then it opens the control center / menu. Phones: Android APK as before; iPhone IPA with your own signing tool.

**Setup.** Python 3.10+, a Bluetooth adapter (verified: Intel 8087:0032, CSR8510 0a12:0001, TP-Link UB500, Realtek RTL8761B, Broadcom 05ac:828d; others usually auto-detected, or `--vid/--pid`), Muse app › Settings › Devices › Developer mode › Allow community devices, and an SDK token (48 chars, `mgst_`) from the same page or https://gadgets.muse.ai.

- Windows: unzip `muse-gadget-windows.zip`, switch the adapter to WinUSB with Zadig and reboot, then double-click `Muse-Gadget.bat` (control center) and pair, or `Muse-Gadget.bat menu` item 1, or `python .\winpair.py --random-addr`. Tap `MuseGadget-XXXXXX` in the Muse app and confirm. Run from the control center, menu items 8–11 (8 start, 9 background on/off, 10 autostart, 11 remove autostart; 16 start as admin), or `python .\windaemon.py`. The Windows and Linux number menus share the same numbering (1–15; 16–17 Windows only).
- Linux: `muse-gadget-linux.zip`, `bash muse-gadget.sh` (same numbers as Windows: 1 pair, 2 another account, 3/4 import/export, 7 device name, 8 run, 9 background on/off, 10 autostart, 13 chats, 14 proxy/relay). Optional AT-SPI for `ui.*`. Screen control on X11 or Wayland (GNOME, KDE Plasma, sway, Hyprland...); on Wayland install `python3-gi wl-clipboard` (GNOME, plus the Window Calls extension for window lists), `kde-spectacle wl-clipboard python3-gi` (KDE) or `grim wl-clipboard wtype` (wlroots). Background input and screen/window/clipboard triggers are X11 only.
- Linux control window (GTK 3, all code in `linux/`): `bash linux/muse-gadget-gui.sh` as the desktop user (not sudo); needs PyGObject (`sudo apt install python3-gi gir1.2-gtk-3.0` / `sudo dnf install python3-gobject gtk3`). One admin prompt (pkexec) per window, since `/var/lib/muse-gadget` is root's. Sections 状态 (status), 账号 (add by paste / file / Bluetooth pairing with live output and a 确认配对 button, primary, note, token, replace, export, forget, delete, device name), 运行 (start / stop, autostart = menu 10 / 11, log), 权限 (camera / microphone switches, Bluetooth adapter), 设置 (overlay, smooth mouse, feedback, proxy / relay) and 日志与文件. The one-line installer adds it to the applications menu on desktops; otherwise `bash linux/muse-gadget-gui.sh --install-desktop`.
- Android: install `muse-gadget-android.apk` (32-bit: `-armv7.apk`), enable the accessibility service, save the token, pair or import `pairing.json` + `sdk_token`, tap Start. The phone also has offline Chinese/English `screen.ocr`, `screen.find_image`, `input.sequence`, `routine.*`, text/image triggers, and blocked apps, rules and custom commands managed in the app.
- iPhone / iPad: see [ios/README.md](ios/README.md). On iOS / iPadOS 26 and older there is no on-device pairing: import a pairing file made on a computer, preferably a "Remote pairing" file (lockdown files from iloader / jitterbugpair are the fallback; some devices refuse them over the network). The Mac app makes it: control window › iPad/iPhone 配对 (or the menu bar's 给 iPad/iPhone 配对…) lists USB devices through macOS's usbmuxd (name, model, system version, UDID, trusted or not, Developer Mode with a warning when off), waits for 信任 on the device (asks to unlock first when locked, up to 3 minutes, explains a 不信任), and writes the same file as idevice_pair's "Remote pairing" (verified on iPadOS 26.7.3; a lockdown file is the fallback button) to `ios-pairing/` in the state folder (mode 0600), then 拷贝到剪贴板 (for 导入 › 从剪贴板粘贴 via Universal Clipboard), 隔空投送…, 在访达中显示, 另存为… and the next steps (导入 → 连接 → 挂载). The work is done by the bundled helper `mg-ipair` (`tools/ipair`, Rust, the iOS bridge's vendored idevice crate; contents are never logged). Windows and Linux control windows do not have this page yet: use idevice_pair there. Install `MuseGadget-ios27.ipa` on iOS / iPadOS 27+ and `MuseGadget-unsigned.ipa` on 26 and older, signed with a development certificate (enterprise / distribution signing has no get-task-allow and UI testing fails with XCTDaemonErrorDomain 41; `device.health` reports `signing` and `build`). The Developer Disk Image (needs internet) goes on by system version: 17.0–26.3 and 27+ Personalized mount, 26.4–26.x cryptex install through cryptexd, both the Xcode 27 image (doronz88 tag ddi-27C47). The download shows a progress bar; Auto speed-tests GitHub and the jsDelivr mirrors and starts with the fastest, or pick one source / a custom URL in 工具 › 开发者镜像, or download the files on a computer, AirDrop them and tap 导入镜像文件….
- iPhone XCTest automation (Chinese typing, taps on 18–26) stops after 90 s idle (banner gone, `input.xctest` `automation_state: idle_stopped`); the next touch, typing or `ui.*` command reopens it first and answers `automation_reopened: true` + `reopen_ms`, or `ok:false` `xctest_unavailable` / `automation_needs_user` when it cannot.
- VPS without Bluetooth: USB passthrough, or import a pairing exported elsewhere.

**macOS (experimental, macOS 13+; before replacing or deleting the app use the menu bar's 完全退出 (stop service): plain 退出 leaves the daemon running).** Install the app from the dmg built by the **macOS** GitHub Actions workflow (download the `Muse-Gadget-macos-<arm64|x86_64>` artifact from its run; since 2027-01-03 releases also carry `Muse-Gadget-macos-x86_64.dmg` and `Muse-Gadget-macos-arm64.dmg` - Apple silicon built natively on macos-15 first, cross-built on an Intel runner when GitHub gives no arm64 runner (cancelled after ~15 min) or that build fails; a missing dmg is a warning, never a failed release; drag it to Applications and open it from there). Gatekeeper: the app is not notarized, and on macOS 15/26 right-click → Open no longer lets it through: open it once, then System Settings → Privacy & Security → Open Anyway (or run `xattr -dr com.apple.quarantine "/Applications/Muse Gadget.app"`). Alternatively run `./macos/muse-gadget-mac.sh` (same menu numbers as Linux; runs as the signed-in user, launchd autostart) — use one, not both. Pairing uses the Mac's own Bluetooth (no USB dongle, no sudo): tap `MG-XXXX` in the Muse app (a short name like the iPhone app's MG-ios; the long name does not fit CoreBluetooth's advertising packet); a dongle (`macos/macpair.py --usb`) or an imported pairing also work. Allow Accessibility, Screen Recording and System Events automation for Muse Gadget (or the Terminal/python). Supported: system.run, file.*, code.run, device.*, screen.capture, screen.ocr (Apple Vision; Chinese needs macOS 13+), screen.find_image, ui.tree/find/act/wait/element_at, input.mouse/keyboard (works with Chinese input methods on), input.sequence, routine.*, input.post, ui.windows/window, app.start, clipboard, browser.*, process/file/screen triggers, the on-screen indicator.

**Features** (details above, in Chinese): shell commands, files and Python snippets; clipboard; screenshots with a labelled coordinate grid; text recognition and image search; UI trees with short refs (`ui.tree/find/act/wait`); windows with Chinese names; mouse and touch gestures; keyboard incl. Chinese and media keys; background input (Windows, Linux X11); action sequences, saved routines and on-device triggers; app launch; browser control; health, guide and diagnose; self-update; custom commands; a guard hook; several Muse accounts with a control lock; messages between accounts; proxy pool and a self-hosted relay ([relay-worker/](relay-worker/README.md)).

**Fewer tokens (all platforms, 2027-01-03; opt-in, defaults unchanged).** `ui.tree format=lines` returns `{format: "lines", lines, count, interactive}`: a header line (`screen 1080x2400 · app com.android.settings · portrait · keyboard hidden · focus [14]`, each fact only when known) and one line per element, `[ref] role "label" ="value" @x,y states` (e.g. `[11] switch "Airplane Mode" @589,936 unchecked`). The ref is the one ui.act/input take, `@x,y` the centre in the same coordinates as ui.act/input.touch, roles are short common words (button, text, field, switch, checkbox, list, cell, image...), text equal to desc is written once, states are checked/unchecked/mixed, selected, expanded/collapsed, focused, editable, disabled, scrollable, password... Text is raw UTF-8 (no \u escapes); quotes, backslashes and line breaks are written \" \\ \n; labels stop at 160 characters. Layout wrappers with nothing to read or do, the app/window root (it is the header) and the iPhone keyboard's keys are left out; `measure` is still there. One platform-neutral renderer (`musegadget/treelines.py`) and a line-for-line Swift copy (`TreeLines.swift`) are held to the same golden files (tests/fixtures/lines/). `interactive=true` (JSON or lines) keeps only what can be acted on (tap, edit, toggle, pick, scroll) plus the text inside an unlabelled actionable row that names it; plain text (headings, a calculator's display) is dropped, so leave it off to read values; JSON keeps each platform's shape. `ui.act diff=true` waits for the screen to settle (two equal tree reads in a row, at most `settle_ms`, default 1500, max 5000), then compares with the last `ui.tree` (or diff): `changes` (`+` added, `-` removed, `~` changed value/state or moved >8 px, in the lines format), `new_refs` (old -> new ref), `header`, `settle_ms_used`, `settled`, `settle_reads`; its refs are the ones for the next ui.act. It returns the whole `tree_lines` with `diff_fallback` instead on `no_baseline`, `settle_timeout`, `app_changed`, `large_change` (>60%) or `read_failed`; changes always cover every element (interactive only shortens tree_lines). `ui.act settle=true` (or `settle_ms` alone) just waits and reports `settle_ms_used` / `settled`, reading without handing out refs, so the refs Muse holds and their stale checks stay. Stale-ref refusal and the iOS <27 hit_mismatch/hit_note rules are unchanged; iPhone reads stay on the existing accessibility snapshot path (no other testmanagerd message, 27+ XCTPathModern and capture untouched) and the 20 s search cap holds. No diff on `input.touch`.

**This round (all platforms).** Every successful `ui.tree` result carries `measure: {bytes, elapsed_ms, nodes}` (2027-01-03; same keys on Windows, Linux, macOS, Android and iPhone): `bytes` = the result's size as compact UTF-8 JSON (measure left out), `elapsed_ms` = time the command took on the device, `nodes` = elements in the result, nested ones included; the tree itself is unchanged. `ui.find`, `ui.act`'s find and the `ui.tree` walk stop at a shared 20 s time budget (below the 30 s command timeout) and return what they found with `truncated: true` and a `note`; nothing found by then gives `count: 0`, `reason: "time_budget"`; every result has `scanned` (elements looked at). The program's open menus are searched first (macOS AXMenu, Windows popup/`#32768` menu windows, Linux menu windows; Android and iOS already search them), so `ui.find role=AXMenuItem name=...` finds an open pop-up's items; a pop-up button opens on one AXPress and closes on the next (macOS save panel: ⌘⇧D Desktop, ⌘⇧G go to path). `device.health` has `low_power_mode` on every platform (2027-01-03): iOS Low Power Mode (`ProcessInfo.isLowPowerModeEnabled`; iOS throttles background location then, so Gadget may be suspended in the background, and `background_events` logs each change), Android battery saver (`PowerManager.isPowerSaveMode`), Windows battery saver (`GetSystemPowerStatus`), null on a Linux / macOS desktop with `low_power_note` saying it does not apply; when on, `low_power_note` says what it affects. `device.health` has `control_ready` / `control_reason` (macOS Accessibility, Windows locked/disconnected session, Linux no desktop, Android accessibility service, iOS developer services + DDI) and `version_info` {current, prerelease, latest_release (from the last update check, else null; no network call), channel, auto_update_enabled, auto_update_off_by}. `camera.list` adds `camera_available` / `microphone_available` and a `note` when none is found (not attached, or the OS permission). `screen.ocr` results carry `score_source`: `rapidocr` (Windows/Linux, the PaddleOCR recognizer's own confidence), `vision` (macOS and iOS: Apple Vision's confidence passed through, coarse steps like 0.3/0.5/1.0 in accurate mode), `mlkit` (Android) - a rough signal only. A relative `save_path` is refused with an example path for the platform. The diagnose `ca_roots` warning is safe to ignore (connections to Muse exclude the root); its hint gives the optional per-OS step to distrust it everywhere.

**iPhone / iPad (2027-01-02 late night):** `front_state` `lock_screen` now wins over any app still listed as active, view-service processes are never the app in front, and Control Center / Notification Center read as `springboard` with a `note`; landscape and upside-down touch coordinates: see [ios/README.md](ios/README.md).

**input.sequence launch / act on every platform (2027-01-03).** Android's two extra step kinds now run on the iPhone/iPad and on the Windows, Linux and macOS desktops with the same names: `launch` opens an app or link as `app.start` does (phone: `package` / `name` / `uri`; desktop: `name` / `uri`, plus `args`, `wait_ms`), `act` acts on an element as `ui.act` does (`find_text` or `ref`, `action` default click, `text`, `role`). The whole list is checked first with Android's wording (e.g. `step 2: launch needs package, name or uri (text)`); a failing step stops the run with `completed=false`, `stopped_at` = its index and `error` = `step N (act): <reason>`. A pointer step without coordinates taps where its `expect` matched. iPhone: launch waits up to 2 s for the app to be in front (`target`, as Android's app.start); act keeps ui.act's stale-ref refusal and, below iOS 27, its hit_mismatch / hit_note checks; below 27 `set_text` / `clear` empty the field with XCTest delete keys (`cleared_via: xctest_delete`; CoreDevice HID keys need iOS 27), 27+ unchanged (HID select-all + delete); `expect` also takes Android's `{"when": "text"|"element"|"image"|"window", ...}`. Desktop: launch / act pass the owner's guard as `app.start` / `ui.act`; Windows maps `set_text` to `set_value`, the Mac finds `find_text` by element name.

**Android front state and Recents (2027-01-02, parity with the iPhone).** `ui.windows` and `ui.tree` carry `front_state` / `front_state_by` / `switcher_cards` / `note` with the iPhone's values and wording: `lock_screen` (KeyguardManager, by `lock_state`), `springboard` (the notification shade, quick settings or other system UI over an app, by `active_window`), `app_switcher` (Recents: the AOSP Recents view ids in the front window's tree, e.g. Launcher3 `overview_panel` / `clear_all`, SystemUI `recents_view` / `task_view_bar`, by `tree`; or the last activity the system reported is a *Recents* activity, by `active_window`; `switcher_cards` = package names matched from the card labels), `home_screen` (the default launcher from the HOME intent, by `launcher`), `app` (by `active_window`, `self` for Muse Gadget itself). Generic, no per-device lists. New `ui.app_switcher` (Android and iPhone, same params and keys): opens Recents with the system's Recents action (`GLOBAL_ACTION_RECENTS`, the `recents` key's path; a second press only when nothing changed, since pressing it in Recents switches back) and reads it: `front_state`, `front_state_by`, `switcher_cards`, `note`, `package`, `attempts` (0 when already open), `elapsed_ms`, `via`; `open=<package>` then clicks that card (its click action, else a tap on it): `opened`, `package`, `front_state`, `tapped`, `open_error`. Not opened: ok=false with `reason` `not_opened` or `locked` (nothing sent when locked). An action command like `input.*` (control, person-using-it refusal, `force`). Windows, Linux and macOS desktops have no such single front state (many windows at once, all listed by `ui.windows`), so they don't get it.

**Camera and microphone** (off by default; only the owner turns them on, on the device, in each GUI's 权限 (permissions) card: one row each for 摄像头 and 麦克风 with the OS permission state (已允许 / 未允许 / 未询问), 请求 (the OS prompt), 打开设置 (the OS privacy page) and the switch 「允许 Muse 使用」. Windows control center 设置 › 权限 (no prompt for desktop programs, so no 请求; the state comes from Settings › Privacy & security › Camera / Microphone, which also needs "let desktop apps access"), the Mac window's overview 权限 card, the Android app's home-screen 权限 card, the iPhone app's 设置 › 权限; the Linux control window's 权限 (no OS prompt on Linux; shows whether a camera and a capture device exist) or 允许 Muse 使用摄像头 / 麦克风 in the number menu's 操作提示. Turning the switch on also asks the OS if it never has; Muse has no command to turn them on): `camera.list`, `camera.capture` (a photo, returned like `screen.capture`), `camera.record` (MP4 up to 120 s, with sound when the microphone is on, plus still frames as `image_id`) and `audio.record` (M4A up to 300 s). Recordings stay in the state folder's `media` (newest 20) and are uploaded to Muse's files as `gadget-data/camera/<name>` unless `upload=false`. Windows, Linux and macOS record with ffmpeg (from `imageio-ffmpeg`), Android with Camera2/MediaRecorder (also in the background), iPhone with AVFoundation (camera only while the app is in front). The indicator shows 正在拍照 / 正在录像 / 正在录音 while they are in use.

**Account state** (every platform) is decided by `pairing.json` alone: there = paired; only sdk_token / identity.json = unfinished; nothing = none. Adding an account under an unfinished name continues it (pairing or import); a paired one is never overwritten by adding (use replace pairing, paste/clipboard or file). A folder made for a pairing that fails, times out or is cancelled is removed, so the same name can be retried; unfinished accounts are listed by delete, export and replace pairing. Deleting an account while the daemon runs needs no manual restart: the macOS and Linux control windows and both terminal menus stop the daemon, delete, then start it again for the accounts left (Windows restarts right after deleting); with no account left it stays stopped, and the macOS login item / systemd unit no longer retry a start that only fails with "not paired" (the Windows logon task's restart-on-failure retries only a task that fails to start, never an exit code, per Microsoft's MS-TSCH spec; since 2027-01-03 the task also passes `--autostart`, so nothing paired exits 0 there). Inside the daemon (and on Android) a deleted account waits quietly to be paired again and never makes its folder again.

**Security.** Pairing gives your Muse full command execution as the signed-in user (root on Linux). Pair only your own account and keep the SDK token, exported pairings and the state folder private. A relay sees API tokens, so it must be your own. Community device, not verified by Meta; use at your own risk.

**License.** Apache-2.0 (see LICENSE); third-party notices in NOTICE / ios/NOTICE.
