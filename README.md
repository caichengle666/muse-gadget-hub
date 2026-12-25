# muse-gadget-hub

把 Windows 电脑变成 Muse 的小工具设备：蓝牙配对一次，之后 Muse 通过网络直接在这台电脑上执行 PowerShell 命令、读写文件，和官方 Linux 版 musegadget 一样。

官方 SDK 只有 ESP32 和 Linux 版，没有 Windows 版；Windows 蓝牙 API 又不允许自定义广播名。本项目绕过 Windows 蓝牙协议栈，用 Zadig 把蓝牙芯片切到 WinUSB，直接发 HCI 命令广播和配对，配对核心用官方 SDK 原版代码。

## 架构

```
手机 Muse App --BLE配对--> winpair.py (HCI直控蓝牙芯片, WinUSB)
                              | 配对凭证存 %LOCALAPPDATA%\MuseGadgetWin
windaemon.py --Noise/WSS--> Muse 云端 <-- 你对话发命令
     |
     +-- system.run = PowerShell, file.*, ui.* (UI Automation),
     screen.*, input.*, trigger.*, browser.* (CDP), device.health
```

- `winpair.py` 配对程序（只跑一次）
- `windaemon.py` 守护进程（日常运行，不用蓝牙）
- `hcibridge.py`（高级可选）蓝牙中继：没蓝牙的 VPS 借本地电脑的蓝牙配对，一般用不上
- `musegadget/` 官方 SDK 移植模块（Apache-2.0，见 NOTICE）

## 要求

- Windows 10/11 或 Linux，Python 3.10+
- 蓝牙适配器：主板内置蓝牙（多数是内部 USB，如 Intel 8087:0032）或 USB 蓝牙适配器（CSR8510 0a12:0001、TP-Link UB500、Realtek RTL8761B、苹果博通 BCM20702 05ac:828d 等，这几种已实机验证）。其他型号不用改代码：自动探测先试已验证的，再按 USB 蓝牙类别码（E0/01/01）找所有蓝牙芯片；控制中心配对时直接传检测到的 ID，也可以用 `--vid/--pid` 指定。要不要发 HCI Reset 按芯片厂商自动决定（读 Read Local Version：英特尔保留驱动加载的固件，不发；其他厂商发，用来清掉 Windows 驱动留下的广播状态），`--no-reset`/`--reset` 可以强制。博通/赛普拉斯芯片如果裸跑不稳定，把对应的 PatchRAM 固件（文件名里带 `VID-PID`，如 `BCM20702A1-05ac-828d.hcd`）放进程序目录或状态目录的 `firmware` 文件夹，配对前会自动加载，也可以用 `--hcd 文件` 指定。
- Muse App 开启开发者模式：设置 > 设备 > 开发者模式 > 允许社群设备。
- 实机验证（2026-12-13）：Intel 8087:0032 内置蓝牙 mini PC、CSR8510 0a12:0001 USB 透传到 Windows VPS，两台均配对成功并上线。

## 申请 SDK token

Muse App 设置 > 设备 > 开发者模式里获取 SDK token，或到 https://gadgets.muse.ai 申请。token 是 48 位、`mgst_` 开头。首次运行配对程序会隐藏输入提示粘贴，自动保存到状态目录并限制权限；也可以 `--token-file 文件` 或环境变量 `MUSEGADGET_SDK_TOKEN`。token 等于设备身份，不要发给任何人、不要提交到 git。

## 配对（只做一次）

1. Zadig（Release 压缩包里自带 zadig.exe，也可从 https://zadig.akeo.ie/ 下载）Options > List All Devices，选你的蓝牙适配器，目标驱动 WinUSB，Replace Driver。重启电脑。（接管期间蓝牙键盘耳机断开，配对后可恢复驱动。）
2. 执行 `Muse-Gadget.bat menu` 打开数字菜单，选 1 配对（自动装依赖、自动探测适配器、Intel 自动 `--no-reset`，首次运行隐藏输入 SDK token）；也可直接运行 `Muse-Gadget.bat 1`。命令行等价：
   ```powershell
   python -m pip install pyusb libusb-package cryptography websockets
   python .\winpair.py --random-addr
   ```
   直连 Muse 受限的网络把代理地址写进同目录 `proxy.txt`，或加 `--proxy http://PROXY_HOST:PORT`。也支持 SOCKS5：`socks5://地址:端口`，有账号写 `socks5://用户名:密码@地址:端口`（密码里的特殊字符用 % 编码，比如 @ 写成 %40；不写端口默认 1080）。可以写多行（`--proxy` 用逗号隔开）组成代理池，`direct` 表示直连：启动时同时测每个代理连 Muse 的速度，用最快的；连接失败或超时就重测其余的，换到最快的那个，失败的 5 分钟内不再选；连接正常时不会为了更快而断开，每次重连前超过 10 分钟会重新测速。配对、和 Muse 的连接、`device.update` 都走代理，SOCKS5 由代理解析域名；代理不会传给 `system.run` 启动的程序。`device.health` 的 `proxies` 显示每个代理的延迟、错误和是否在用（只有多个代理时才有）。顺序别反：先配对再启动，没配对直接启动会报 `not paired`。
   **自备中转（可选）**：国内网络直连官方服务器会被重置时，可以填一个**你自己部署**的中转域名（不是公共代理）。默认空，空就和以前完全一样直连官方。填了以后只在连接时把 `api.muse.ai` 和 `hatch.metaaivm.com` 换成你的中转域名，详见下面“自备中转域名”。PC/Linux 写进同目录 `relay.txt`（第一行一个域名，可带 `:端口`；或设环境变量 `MUSEGADGET_RELAY`，设了就以它为准，设成空表示不用中转）；Windows 控制中心在设置页“编辑代理和中转”里填；安卓 App 在账号卡片代理下面的“中转域名（可选，自备）”里填，和代理一起保存。
3. 手机 Muse App > 添加设备，点 `MuseGadget-XXXXXX`，电脑控制台按回车确认（confirm_press），Wi-Fi 步骤填任意 SSID/密码（电脑本身有网）。
4. 看到 `pairing saved for gadget-xxxxxx` 即配对成功。

## 日常运行

```powershell
python .\windaemon.py            # 需要代理时加 --proxy http://PROXY_HOST:PORT 或 socks5://HOST:PORT
```
Windows 10/11 x64 双击 `Muse-Gadget.bat` 会打开原生 C++/Win32 控制中心（`Muse-Gadget-Gui.exe`，图标与 Android APK 相同），并在托盘保留图标。界面分三页：设备总览（守护进程状态与启停、代理与延迟、PID/运行时长、最近心跳、各账号在线状态与最近命令）、账号管理（配对主账号或添加账号、设置主账号、修改设备名称，按当前状态只显示可用操作）、设置（外观、登录自启与前台诊断启动、日志与文件、高级：切换本机控制台、数字管理菜单、退出）。外观提供与 APK 相同的 8 种强调色和深色/浅色/跟随系统，保存在 `%LOCALAPPDATA%\MuseGadgetWin\ui-theme.ini`。界面按显示器 DPI 清晰渲染（Per-Monitor V2），圆角与图形抗锯齿，文字使用 ClearType；状态在后台线程读取，界面不会因查询计划任务而卡顿。启停、安装/卸载自启会显示“进行中”并在状态确认后提示结果，30 秒未生效会提示查看操作日志。最小化进任务栏，关闭窗口收进托盘（首次会提示），托盘左键打开、右键查看状态/启停/退出；重复打开只会激活已有窗口。首次配对时控制中心会先检测蓝牙适配器的驱动：还不是 WinUSB 就自动准备并打开 Zadig（程序目录没有 zadig.exe 时可一键下载官方 Zadig 2.9 到 Muse-Gadget-Gui.exe 同目录并校验 SHA-256；该目录不可写时存到状态目录），提示要选的设备，切换完成后自动继续配对；设置页“蓝牙适配器”可随时一键恢复 Windows 蓝牙驱动。配对主账号、添加账号、设置主账号、修改设备名称和编辑代理（proxy.txt）都在界面里的表单完成，不再弹命令行窗口：配对时实时显示 winpair 输出，手机要求确认时点“确认配对”即可；保存后可直接在后台启动或重启守护进程让配置生效。设置页可清除运行日志和操作日志。账号管理页有“导入配对”和“导出配对”：导出 pairing.json 和 sdk_token，可在另一台电脑或安卓 App 里导入（文件互通），换设备不用重新配对；导出时可勾选在本机停用该账号。导入的 pairing.json 比本机同一份配对的令牌旧时会先询问，确认后才用旧令牌覆盖（旧令牌已作废的话需要重新配对）。“删除账号”从本机移除一个账号（主账号只清配对和 token），之后记得在 Muse App 里移除设备。快捷键：Ctrl+1/2/3 切页，F5 刷新，PageUp/PageDown 滚动，Tab 会自动滚动到屏幕外的按钮。所有按钮都有稳定的 UI Automation 名称；总览、账号和设置页上画出来的数据（状态、代理与延迟、PID 与运行时长、心跳、账号与最近命令、文件路径与大小）也以 Text 元素出现在 UIA 树里，滚出可视区的按钮会隐藏，不会报告窗口外的坐标。操作按钮继续调用现有 PowerShell 菜单项，不替换业务后端；数字菜单仍可用 `Muse-Gadget.bat menu` 打开，或用 `Muse-Gadget.bat 5` 直接执行某项；缺少 GUI EXE 时会回退到原 PowerShell 托盘。源码为 `windows/Muse-Gadget-Gui.cpp`（资源：`Muse-Gadget-Gui.rc`、`.manifest`、`muse-gadget.ico`），用 x64 MinGW-w64 运行 `windows/build-gui.bat` 重建。启动或装自启前会先停掉已在运行的守护，避免两个抢同一身份。看到 `registered with the Muse` 设备上线。配对后不用蓝牙，驱动可恢复：设备管理器卸载蓝牙设备、勾选删除驱动、重启，Windows 自动装回原驱动。

原生界面触发的非交互 PowerShell 操作会隐藏在后台执行，结果记录到状态目录的 `gui-actions.log`；配对、主账号选择、改名和数字菜单等确实需要键盘输入的流程，会先提示再打开临时交互窗口，避免隐藏后卡在输入提示。

Muse 里显示的设备名和型号：在状态目录放 `device.json`，如 `{"display_name": "书房电脑", "model_id": "my-pc", "model_name": "Study PC"}`，重启生效。`display_name` 最多 64 字（`--name` 优先，默认电脑名）；`model_id` 只能小写字母、数字和 `-`；`model_name` 只能英文字符。不写的用默认值（Windows PC / Linux PC / Android phone）。Windows 菜单 13 可以直接改（不改系统机器名），安卓在 App 里改。

账号名字和备注：各平台（Windows 控制中心与托盘、数字菜单、Linux 菜单、安卓 App）统一规则显示账号。名字 = 该账号对应的 Muse 名字（守护进程上线后从 Muse 读到，存在账号目录的 `muse.json`），读不到时显示账号 ID（`main` 或添加时起的名字）；多个账号 Muse 名字相同就按顺序加 1、2、3，如 `小弟1`、`小弟2`。备注是自己写的说明，显示在名字旁边（`小弟1 · 书房那台`），存在状态目录的 `notes.json`，最多 32 字：控制中心“账号管理 > 账号备注”、Windows 菜单 14、Linux 菜单 10、安卓“账号与令牌”卡片，或命令行 `python -m musegadget.transfer --account main note --text 书房那台`（留空删除）。账号 ID 本身不变，`primary.txt`、导入导出和 `--account` 仍然用 ID。界面上不显示 ID，只在下拉框和菜单的选择列表里带上（如 `小弟1（main）`）。

删除主账号：主账号自动交给列表里的下一个账号（顺序是 main 在前、其余按名字排；删的是最后一个就回到第一个），写入 `primary.txt`。守护进程运行中删除也不用重启，几秒内该账号下线并从状态里消失，新主账号生效。控制中心、`python -m musegadget.transfer --account X delete` 和安卓“忘记这个账号的配对”都按这个规则。

## 命令

设计原则：只提供通用能力，怎么用由 Muse 自己判断。启动程序、进程、文件管理等用 `system.run` 的 PowerShell 就能做，不另做专用命令；剪贴板为了和安卓一致提供 `clipboard.get` / `clipboard.set`（Windows、Linux 桌面、安卓三端同参数，get 返回 `text`，电脑上还带 `files`、`image`；Linux 需要 xclip、xsel 或 wl-clipboard）。说明里只告诉 Muse 三条路的优先级：命令（`system.run`/`file.*`）> 无障碍（`ui.*`）> 截图（`screen.ocr`、像素、坐标），怎么选由它自己判断。`device.guide` 和各命令说明只写有什么、优先级和限制，不写内部机制和用法建议；重试、找回、校验、节奏这些健壮性做在代码里，结果直接体现在返回值上。Muse 随时可以调用 `device.guide` 查看下面这些。

- `system.run {command, cwd?, timeout_ms?}` 执行 PowerShell
- `file.read` / `file.write` / `file.list` 读写文件、列目录：`file.write` 可以直接传 `text`（存成 UTF-8），二进制用 `data_b64`；时间是带时区的本地时间
- `screen.capture {monitor?, window?, x?, y?, width?, height?, max_width?, quality?, save_path?, grid?}` 截图，默认只放在守护进程内存里、不落盘，返回 `image_id`、`bytes`、尺寸和 `scale/origin/source_width/source_height`；要看图用 `screen.capture image_id=...` 取回 base64，取完即释放（`keep=true` 保留）；内存里最多留最新 8 张、每张最多 10 分钟，重启即清空；`inline=true` 直接返回 base64 JPEG（三个平台一样）；明确传 `save_path` 才写文件；图上默认画坐标点（`grid="points"`）：每个点旁标着它在**原始屏幕坐标**里的 x,y（已含截图区域/窗口/显示器的 origin，图缩小了也照样是屏幕坐标），直接拿标签上的数字点击即可；点之间每 1/4 间距有小刻度点；`grid="lines"` 是旧的 A1 格子，`grid="off"`/`false` 关掉，存文件时默认不画；参数见下方“截图坐标网格”；三个平台一样；`marks=true` 把前台窗口（或 `window`）里能操作的控件框出来、标上编号（就是 `ui.act` 用的 `ref`），返回 `marks` 列出编号、名字和类型；`background=true`（要配 `window`）让窗口自己画到图里（PrintWindow），被别的窗口挡住也能截，最小化的不行，GPU 绘制的窗口可能是黑的（返回 `note` 说明）。`screen.ocr`、`screen.find_image` 也认 `background`
- `screen.ocr {window?|x,y,width,height?|region?, find?, min_score?, words?}` 用 PaddleOCR（RapidOCR + onnxruntime，PP-OCR 中英文模型）读屏幕文字，返回每行的编号 `ref`、文字、置信度 `score`（0–1）、矩形和中心点（屏幕坐标；`ui.act` 按编号点，或把中心点给 `input.mouse`），`words=true` 时每个字/词也带矩形和 `score`；`min_score` 去掉低于它的行（模型本身丢掉 0.3 以下的）。文字正好落在刚由 `ui.find`/`ui.tree` 报告过的控件上时，直接给那个控件的编号；`find` 只留含该文字的行并给出匹配处的位置，没有完全一样的就返回最接近的几行（`fuzzy`、`read_as`）。转了方向的文字给 `rotate`（文字顺时针转了 90/180/270 度），竖排（一列列从上往下、字是正的，中日文那种）给 `vertical=true`，按墨迹找出列和字，每列排成一行再识别，结果一列一行、从右往左，每个字的位置对回原处；识别前默认把图缩放到长边约 1280 像素（整屏缩小，小区域最多放大 2 倍），返回的坐标已按比例换算回屏幕像素；大区域里的小字可缩小区域或给 `zoom`（0.5–4，如 1 表示原尺寸）。识别的是原始屏幕像素，不带 `screen.capture` 的编号格子。游戏、自绘界面、图片、远程桌面这些无障碍接口看不到的地方用它。Windows 和 Linux 桌面都有。Windows 上守护进程每次启动都会检查 OCR 依赖（rapidocr、onnxruntime、openvino，只查是否已安装，几毫秒），缺哪个就在后台用 pip 自动装，不影响启动；装失败 1 小时内不重试，`device.health` 的 `ocr.auto_install` 显示状态；`MUSEGADGET_OCR_AUTOINSTALL=0` 关闭，`=1` 在 Linux 上也开启。PaddleOCR 是可选组件（装好约 240 MB，含 OpenVINO 再多约 90 MB 下载，默认不装）：没装时 `screen.ocr` 直接报错并给出安装命令（用守护进程自己的 Python 跑 `-m pip install rapidocr onnxruntime openvino`，两个推理引擎一次装好，装完不用重启）；第一次识别才加载模型（约 0.5–2 秒），之后常驻内存；加载超过这次识别的时间预算时这次识别报错，但加载在后台继续，之后的识别等它、用它，不会再并行开一个加载，也不算作卡住的识别。每次加载模型时（第一次识别、闲置卸载后再用）看当时的可用内存：剩余 1.5 GB 以上用 OpenVINO（天翼云 x86 实测整屏 0.94 秒，onnxruntime 3.5 秒，约快 3.7 倍；内存峰值约 640 MB），不到 1.5 GB 用 onnxruntime（约 190 MB）；OpenVINO 没装或加载失败（比如 CPU 不支持）也用 onnxruntime，不报错；环境变量 `MUSEGADGET_OCR_ENGINE=onnxruntime` 可强制用 onnxruntime。内存优化（默认）：检测模型输入长边封顶 1280（原来按短边放大到 736，1000×300 的区域会被放大成 2453×736），关掉方向分类（截图都是正的），识别批量 3，OpenVINO 用 LATENCY 单流、线程数 min(物理核, 4)；`MUSEGADGET_OCR_ENGINE=openvino` 可无视剩余内存强制用 OpenVINO；闲置 5 分钟（`MUSEGADGET_OCR_IDLE_S` 改，0 为不卸载）卸载模型、内存还给系统，下次调用自动重新加载。`device.health` 的 `ocr` 里有 `why`（为什么用这个引擎）、`settings`（实际生效的 performance_hint/num_streams/inference_num_threads 等，第一次识别后才有）、`idle_unload_s`、`unloads`、`last_unload`。OpenVINO 前几次识别会一次性多占一块内存（实测 1280 像素宽的屏约 0.8 GB，之后持平），所以以前 3 次识别后的内存为基准，之后再涨 400 MB 以上就重建引擎，重建 3 次还涨就改用 onnxruntime 到下次重启。`device.health` 的 `ocr` 报告是否可用、是否已加载、当前推理引擎 `inference`（openvino/onnxruntime）、版本、模型、`memory_mb` 和重建次数；`daemon` 是守护进程自己的 pid、内存 `rss_mb` 和线程数（psutil，现在是必装依赖，查端口占用、进程也用它，不受系统语言影响）。只认需要的地方更快：`window` 读一个窗口，`region`（`"x,y,宽,高"`、`[x,y,宽,高]` 或对象）读屏幕的一块，和 `window` 一起用时是相对窗口左上角的一块；返回坐标都是整屏坐标，可直接点。同一画面重复识别直接用缓存（`cached=true`）；同一区域只有一部分变了时，只重认变化的那块（连同压到的行），其余行沿用上次结果，返回 `partial`（重认的矩形）和 `lines_kept`；`cache=false` 总是整块重认。结果另带 `ocr_ms`
- `screen.find_image {template | template_rect, save_as?, threshold?, max_matches?, scale?, 区域?}` 以图找图：在屏幕上按原始分辨率找一小块图片（先缩小粗找、再原尺寸精确定位，按亮度比较，换了颜色的同形状也能找到），返回每处的编号 `ref`、矩形、中心点和相似度 `score`（0–1，默认 0.85 以上才算），最像的在前。模板可以是现在从屏幕上截的一块（`template_rect`，加 `save_as` 存下来以后用名字调）、存过的名字，或电脑上的图片文件路径；`list=true` 列出存过的模板（存在状态目录的 templates 里）。纯色模板会被拒绝（那种用像素触发）。原尺寸找不到时自动把模板放大/缩小再找（1.25、1.5、1.75、2 倍和 0.8、0.67、0.5 倍，对应 100% 和 125%/150%/175%/200% 显示缩放之间互找），每处结果带 `scale`；`scale` 可指定只按某个倍数找。装了 opencv-python-headless 就用 OpenCV 计算（快几倍，装了 PaddleOCR 时通常已经有），没装用 numpy；`device.health` 的 `find_image.engine` 显示用的是哪个，结果另带 `match_ms`
- `input.post {action, window?, x?, y? | ref?, text?, keys?, notches?}` 后台输入：给窗口投递窗口消息，不把它调到前台、不动真鼠标键盘，你同时用电脑也不冲突。鼠标动作（click/double/right/middle/move/down/up/scroll）发给坐标下最深的子窗口（先移过去再按），文字和按键发给该窗口当前有焦点的控件；带 `ref` 不给 `window` 时用找到那个控件的窗口。默认前后各画一次窗口比较，返回 `window_changed` 说明窗口有没有变化。读真实键盘鼠标状态的程序（多数游戏、部分自绘控件）不认；Ctrl/Shift 组合键多数程序不认（返回 `note`）
- `input.mouse {action, x, y, ...}` 原始鼠标（click/double/right/middle/down/up/drag/scroll，带上截图的 `scale/origin_x/origin_y` 就能直接点图片坐标）；`input.keyboard {text?, keys?}` 输入文字或按组合键（`ctrl+s`、`win+r`），依次按几个用逗号（`"ctrl+a, delete"`）或列表（`["ctrl+a", "delete"]`；`["ctrl", "s"]` 就是 `ctrl+s`），格式不对时报错里带示例；键盘、鼠标的结果都带 `foreground`（动作后前台窗口的标题和 exe）。`app.start {name, args?, wait_ms?}` 启动程序（notepad、chrome、完整路径）或用默认程序打开文件/网址，等它的窗口出来，返回现在在前台的窗口（标题、exe、hwnd、是否新窗口），并把它设为打字目标；标题里看不到要打开的文件、或程序带着旧文档打开（Win11 记事本会恢复上次的标签页）时 `note` 提醒先核对再打字。动作按人手的节奏发送：点击前光标先停一下、按键按住片刻，拖放到目标上会停留再松开，长文字分小段输入；执行前如果发现 Shift/Ctrl/Alt/Win 被卡住会先松开（返回 `released_modifiers`）。`ui.act` 点经典 Win32 按钮时改为投递点击消息，打开模态对话框（另存为、提示框）也不会卡住；`ui.window` focus 返回 `foreground` 说明窗口是否真的到了前台
- 无障碍接口（UI Automation，依赖 `comtypes`）：
  - `ui.windows` 列出窗口（hwnd、标题、pid、exe、状态、可见矩形）
  - `ui.window {action, title|hwnd}` 聚焦、最小化、最大化、还原、关闭（弹出保存框时返回 `dialog`）、移动、置顶
  - `ui.tree` / `ui.find` 查看控件（一次跨进程调用批量取回所有属性，比逐个读快得多；遇到循环引用的控件树会跳过），每个控件带一个短编号 `ref`（同一个控件多次查到编号不变，编号不会被别的东西复用），并列出它支持哪些 `ui.act` 动作，以及开关状态、当前值；`ui.find` 不限深度（交给 UI Automation 自己搜，网页也能搜到；Chrome/Edge 和 Electron 程序要用 `--force-renderer-accessibility` 启动，Java 程序要先 `jabswitch -enable` 打开 Java Access Bridge），可用 `action`（如 `toggle`）只找支持该动作的控件、用 `class_name` 按类名筛（网页上就是 HTML class）、`inside_class` 按自身或祖先的类名筛（一次拿到整张卡片里的元素，自身没 class 的链接也算），`not_inside_class` 反过来排除，`focused=true` 只取当前有键盘焦点的控件（结果里有焦点的控件带 `focused: true`），结果被 `limit` 截断时带 `more: true`，每个结果带父元素的类型和类名，窗口不在前台时会提示结果可能不全，不给条件就按顺序列出全部；`ui.tree` 可以从某个控件开始看（如 `automation_id=RootWebArea`）。同一程序已打开的菜单、下拉框、对话框（单独的弹出窗口，不含悬停提示）一起查：`ui.find` 先搜它们（结果带 `popup: true`），`ui.tree` 放在 `popups` 里。默认去掉滚动条、提示框、分隔线和没有名字、没有动作的套壳容器（`ui.tree` 返回 `pruned` 说明去掉了多少；`ui.find` 带条件时不去）；自己绘制界面的窗口（Unreal、Unity、Blender、SDL、GLFW，以及同一程序同类窗口在前台时 `ui.tree` 连续两次读不到控件的）不再读控件树，返回 `note` 说明，弹窗照查；学来的跳过 5 分钟后会再读一次，读到控件就恢复；`raw=true` 关掉这些，照原样读
  - `ui.act {action, ref | name|automation_id|control_type, ...}` 对控件执行：click、invoke、type、get_text、set_value、toggle、select、expand、collapse、scroll_into_view、focus、hover。`hover` 把鼠标移到控件上停 `hover_ms`（默认 800，最长 5000）并留在那里，返回这期间新出现的控件（同一窗口里新增的，加上新弹出的窗口里的全部，带编号，最多 40 个，`appeared_count` 是总数），悬停菜单、提示框这类不点不出的东西直接拿到编号。用 `ref` 时会在原窗口里按运行时 ID 重新找到它（程序重建了控件，比如网页刷新后，按同名同类型找回；有几个同名的就按原来的 ID 或位置区分，页面还在加载时会稍等再找，找回后编号不变，并在返回里说明）；同时给 `name` 会核对名字，不符照样执行但返回 `warning`；编号失效时报错并列出最新的编号。OCR 文字的编号支持 click、get_text、type。`type` 和 `set_value` 写完会读回核对（`verified` 为 true/false；控件本身读不出文字的，比如画布、自绘控件，改为 OCR 控件区域核对，返回 `verified_by: ocr`，200 字以内才核对，密码框不读；两种都不行时为 null）；没有任何文字接口的控件 `get_text` 改为 OCR 读它的区域（`source: ocr`）；滑块、数值框（RangeValue）在 ui.find 里带 `range`（value/min/max），`set_value` 直接设数字并读回；`set_value` 没生效时自动改为全选后键盘输入，被程序改了格式的照实返回、不重输
  - `ui.wait` 等控件或窗口出现或消失；`ui.element_at {x, y}` 查某一点下面是什么控件（也给编号）
- `input.sequence {steps}` 一次提交一串鼠标键盘动作（`steps` 是对象数组），在电脑上按精确间隔连续执行（每步可带 `repeat`、`gap_ms`；有 `key_down/key_up` 可按住键）。鼠标步骤可以用 `ref` 代替 x/y，拖放可以用 `to_ref` 代替终点坐标（`input.mouse` 也支持 `ref`/`to_ref`）：执行到这一步时再找一次控件，用它当时的位置；控件没了、不在屏幕上或被禁用就停下。任何一步都可以带 `window`：那个窗口不在前台就停下。执行前先整体校验，结束或出错时自动松开还按着的键和鼠标；返回 `timeline`，列出每步开始、结束时间（有 repeat 时还有每次的时间）；中途停下时不报错，返回 `completed: false`、停在第几步 `stopped_at`、原因 `error`，以及已执行步骤的 timeline。任何一步都可以带 `expect`（条件对象，同 `trigger.start`：带颜色的 pixel、element、window、text、image，可加 `gone`、`timeout_ms`）：执行这一步前先检查，最多等 `timeout_ms`，不满足就停下；鼠标步骤带 expect 又不写 x/y 时，点在匹配到的位置。带 `observe` 时，动作前先拍一张，动作后等画面静止（默认 0.25 秒，最多等 3 秒），只返回变化的区域 `rect`、它的图片，`text=true` 时还有它的文字行（带 ref）；`full=true` 返回整个区域
- `device.update {check_only?, version?, force?}` 从 GitHub 正式发布的版本更新自己：下载 zip（核对大小和 sha256），先在另一个 Python 里加载一遍，备份后替换文件（替换中途断电/崩溃，下次启动自动恢复；正在运行而被锁住的 exe 先改名为 `.old`，实在换不了的非程序文件跳过并在结果里列出），然后重启（自启任务在就用任务拉起，不在就直接启动），断线约半分钟；依赖有变时在旧进程退出后、新版启动前安装。同一时间只跑一个更新，第二个会返回 `in_progress`。新版进程退出就立刻恢复备份并启动旧版；它活着时有 10 分钟连上 Muse（网络不通时再多等最多 10 分钟），超时才退回。不论成败，重连后都会在 Muse 聊天里发一条消息说明；`device.health` 的 `last_update` 也显示，`last_rollback` 是最近一次回滚的原因（`kind`：exited 新版进程退出 / timeout 没按时连上 / not_started 没启动 / dependencies 装依赖失败 / interrupted 替换中断；有的话还带 `exit_code` 和当时日志的最后 20 行 `log_tail`），之后再更新成功也保留，没回滚过时为空。注意：盯着重启、决定回滚的是更新前那个版本的程序，所以回滚原因要从 0.2.8 往后的更新才记得全。proxy.txt、自定义命令、令牌、模板和流程不动。`version` 写 `0.2.9rc5` 或 `v0.2.9rc5` 都行，结果里的版本号统一不带 v；成功后 `last_update.relaunch` 说明新版是怎么拉起来的（任务还是直接启动、/Run 次数、清掉的残留进程、新 pid）。`check_only=true` 只看有没有新版和更新说明
- `device.auto_update {enabled?}` 自动更新（Windows 和 Linux，默认开）：守护进程启动约 10 分钟后查一次 GitHub 最新正式版，之后每 6 小时一次（带随机偏移），失败后按 1、2、4…最多 24 小时退避。只装比当前版本新的正式版，不装预发布版、不降级（0.2.10rc2 会更新到 0.2.10）。只在空闲时安装：没有命令在跑、5 分钟内没有命令（查 device.health 不算）、没在输入；正在运行的触发器不挡（keep 的重启后恢复）。忙就每 10 分钟再看，最多等 24 小时。安装走和 `device.update` 完全一样的流程（备份、回滚、重连后聊天里发「自动更新：已更新到…」）；下载完后要等到没有命令在跑、没在输入（最多等 10 分钟）才替换文件并重启，Windows 上只结束旧守护进程的 Python 进程（它打开的浏览器等程序不关）。安装前先按 `device.update`（参数 `{"auto": true}`）问主人的 guard（`guard.json`），被拒就不装（`off_by: "guard"`）。回滚过的版本不再自动安装（状态里的 `skipped`），直到出了更新的版本，或 24 小时后再试一次（之后 48、96 小时…）；手动用 `device.update` 退回旧版本后，自动更新暂停（`paused`），直到出了比退回前更新的版本。关闭：`device.auto_update {enabled: false}`（存在状态目录的 auto_update.json），或环境变量 `MUSEGADGET_AUTO_UPDATE=0`；不带参数显示当前设置。`device.health` 的 `auto_update` 显示开关、上次/下次检查和结果。
- 一次只有一个命令在动鼠标键盘：`input.*`、会点击或输入的 `ui.act`、`input.sequence`、`routine.run` 和触发器的步骤排队执行（Windows、Linux 桌面、安卓相同）；等 5 秒还被占着就返回错误 `input busy with <命令> for N s`（触发器这次触发记为 skipped）。`input.sequence`（及触发器步骤）里所有 `type` 合计最多 20000 个字符（repeat 计入），打字的预估时间也算进 600 秒的等待上限；超过 620 秒或触发器被停止时，打字在下一小段处停下。拖放失败也会松开鼠标键。`code.run` 超时后若还卡在某个命令里，新的 `code.run` 会返回 `previous code.run still stuck in <命令>, N s`，等它结束后恢复。后台截图（PrintWindow）、OCR 识别、UIA invoke 卡住时会在 5/60/10 秒后返回错误，不再占住命令；`input.post` 长文本分批发送
- `routine.save {name, steps, description?}` 把一串步骤（同 `input.sequence`，建议带 `expect`）存在电脑上；步骤文字里的 `{{名字}}` 是占位符。`routine.run {name, vars?, observe?}` 在电脑上直接回放，不用问 Muse，返回同 `input.sequence`，外加运行次数；某个 expect 不满足就停下，说明画面变了。`routine.list` 列出已存的（运行次数、上次是否完成），`routine.delete` 删除
- `code.run {code, timeout_ms?, reset?}` 在守护进程里跑一段 Python（不是沙箱）：`call(命令, 参数...)` 像 Muse 一样调用任意命令（同样过拦截规则），出错抛 `CommandFailed`；`sleep(秒)` 等待；变量在多次调用之间保留，`reset=true` 清空。返回 `print` 的输出 `stdout`、最后一行表达式的值 `value`、`completed`；超过 `timeout_ms`（默认 60 秒，最长 600 秒）在下一行 Python 处停下，失败时松开还按着的修饰键。循环、判断、等待这类要多次来回的事一次做完
- `trigger.start {when, ..., steps?}` 在电脑上盯着屏幕，条件一满足就在毫秒级执行动作，不用等云端往返：`pixel`（某点变成某颜色，不给颜色就是变了）、`change`（区域画面变化，默认平均差超过 20 才算；开始时和每次触发的动作做完后，等画面静止 0.25 秒再取基准（一直在动最多等 1 秒），动作自己造成、还在渲染的变化不会再触发）、`element`（控件出现）、`window`（窗口出现）、`text`（OCR 读到文字，也认 `rotate`/`vertical`）、`image`（模板图片出现，参数同 `screen.find_image`，默认每 100 毫秒查一次，读屏走 DXGI）；`gone=true` 反过来触发。事件类条件报告两次检查之间发生的所有事，不会漏，每件事都触发（受 `cooldown_ms` 限制）：`process`（按 `exe` 名称，子串或通配符，有进程启动；`gone=true` 是结束）、`file`（`path` 文件夹或单个文件有新增/删除/修改/改名，可加 `recursive`、`pattern`、`events`；系统通知，一次变化太多时报 `overflow`）、`clipboard`（剪贴板变了，带上文字、文件列表或是否图片；`text` 只在包含它时触发）、`foreground`/`shown`（有窗口到前台/新出现，系统事件钩子，可按 `window`、`exe`、`class_name` 过滤，动作作用在窗口中心）。带 `notify`（一段文字）时，每次触发都会以这台设备的名义在 Muse 主聊天里发一条消息（`notify_chat` 给对话 id 就发到那个侧边聊天，`trigger.list` 的 `notify_to` 显示发往哪里；`notify_account` 填本机另一个已配对账号的 id 或显示名，就改发到那个账号的聊天，消息里带上来源账号、设备、触发器 id 和第几次触发，默认最多每 30 秒一条、同一对账号每小时最多 60 条（`MUSEGADGET_NOTIFY_HOURLY`），`notify_gap_ms` 可改间隔，不低于 5 秒；账号不存在、不在线或拒收时当场报错并列出可选账号，触发时对方掉线会记进 `last_error` 并告诉创建者一次，对方账号已被删除时触发器直接结束（`reason=account_gone`，keep 的也不再保存）；设环境变量 `MUSEGADGET_NOTIFY_BLOCK=账号,…`（或 `*`）让这些账号不收别的账号的消息），附上触发详情（最多每 5 秒一条，中间没发出去的次数会在下一条里注明），触发器出错停止时也会发；没连上 Muse 时发不出去，`last_error` 会说明。默认每次变成满足时触发一次（`fire=edge`），`fire=level` 满足期间持续触发；不写 x/y 的动作作用在匹配位置。后台运行到 `max_fires`、`duration_ms`（默认 60 秒，最长 1 小时）或 `trigger.stop`；`wait=true` 等结束再返回。`trigger.list` 看检查次数、触发次数、每次检查耗时和最近几次触发（`text` 触发会带上区域里所有识别到的行）；`pixel`/`change` 优先用 DXGI 桌面复制读屏（画面没变时几乎零开销），不可用时自动退回 GDI，`capture` / `capture_note` 字段说明用的哪种及原因；设环境变量 `MUSE_GADGET_CAPTURE=gdi` 可强制 GDI。`keep=true` 不限时长，保存在电脑上，守护进程启动时（包括开机自启后）自动接着盯，直到 `trigger.stop` 或到 `max_fires`；暂时启动不了（窗口还没开、锁屏）就每隔 30 秒到 10 分钟重试一次，这期间 `trigger.list` 的 `waiting` 里能看到它；最多同时 8 个
- `browser.*` 用调试协议（CDP）直接操作 Chrome/Edge 网页，不走无障碍接口。`browser.start` 两种接法：默认用单独的配置目录（状态目录里的 browser-profiles，可多个，登录状态会保留）带调试端口启动浏览器，端口上已有浏览器就直接用（Chrome 136 起默认配置目录不允许开调试端口，所以用单独目录）；起不来时报错开头写原因：`not_installed`（列出找过的路径）、`port_in_use`（端口被哪个程序占了，换 `port`）、`profile_in_use`（这个配置目录已经开着一个没带调试端口的浏览器，先关掉它或换 `profile`）、`launch_failed`（浏览器一启动就退出，带退出码）、`port_timeout`；托盘和 GUI 的「最近命令」失败时也显示原因；`attach=true` 接管你正在用的 Chrome/Edge（你自己的配置和登录状态）：先在浏览器里打开 chrome://inspect/#remote-debugging（Edge 是 edge://inspect/#remote-debugging）开启远程调试（Chrome 144 起），守护进程读浏览器用户数据目录里的 DevToolsActivePort 连上去，浏览器会弹「Allow remote debugging?」，要在 60 秒内点允许，连接期间顶部显示「受自动化软件控制」；没有 DevToolsActivePort 时（浏览器用固定的 `--remote-debugging-port` 启动就不写这个文件），改用调试端口：先看正在运行的浏览器命令行里的端口，再看上次 browser.start 用的端口，最后试 9222-9229，返回里的 `found_by` 说明是怎么找到的；attach 失败时保持原来连着的浏览器不变。守护进程只保持一条连接，所有 browser.* 命令共用，只在浏览器关闭或撤销后的下一条命令才重连（重连又要点一次允许）；之后的命令都用 browser.start 接上的那个浏览器。`browser.tabs` 列出（当前看的标签页排第一）/打开/关闭/切换标签页；`browser.eval` 在页面里执行 JavaScript 并返回结果（Promise 会等）；`browser.navigate` 打开网址或后退/前进/刷新，等到新页面加载完；`browser.input` 发可信的鼠标键盘事件（click/double/right/hover/type/keys/scroll），浏览器在后台、被挡住都能用，按选择器（CSS、`//` XPath、`text=` 按文字）找元素时会等它出现、滚到中间、位置稳定，被别的元素挡住就报出挡住的是谁（`force=true` 照点），输入后读回核对，点击打开了新页面或弹框会在返回里说明；`browser.screenshot` 截标签页（后台也行）；页面弹出 alert/confirm/prompt 时其他命令会报告，用 `browser.dialog` 回答。只连本机 127.0.0.1，不走系统代理，不允许网页连调试端口
- `device.health` 查看主机名、系统版本、内存、磁盘，守护进程是否以管理员身份运行（`elevated`，为 true 才能操作管理员窗口），会话（`session`：本机控制台 console / 系统远程桌面 rdp / 其他，是否断开、是否锁屏，截图黑屏或输入无效时 `note` 说明原因），DPI 缩放（`dpi`），无障碍接口看到的顶层窗口数（`uia`），以及是否在防止息屏（`keep_awake`）
- `device.guide` 除了说明文字，还现场附带 `capabilities`：本地时间、是否管理员、会话状态、各显示器的位置和缩放、前台窗口、前台窗口的输入语言和输入法是否打开/是否中文模式、OCR 是否可用、正在运行的触发器数。每次调用现读，读不到的项不写
- 每条命令的结果都带 `duration_ms`（这条命令在电脑上的总用时，毫秒）；`screen.ocr`、`screen.find_image` 另带 `capture_ms`（其中截屏的用时）

## 自定义命令

不改代码也能给 Muse 加命令（做法和官方 Linux SDK 一样）。菜单选 10 打开自定义命令文件夹（默认 `%LOCALAPPDATA%\MuseGadgetWin\commands`，环境变量 `MUSEGADGET_COMMANDS_DIR` 可改），每个命令放一个 JSON 文件，文件名就是命令名，比如 `backup.photos.json`：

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
- 守护进程启动时读一次，改完要重启守护进程。写错的文件跳过，原因记在日志里，不影响启动；命令太多、注册消息超过 256 KB 时多出来的会被跳过。
- 这个文件夹里的东西等于让 Muse 直接执行的程序：只放你自己写的、信得过的。

窗口参数都可以填标题子串或 hwnd。限制：屏幕须解锁；管理员窗口需要守护进程以管理员运行。守护进程运行期间会让显示器保持常亮（不按任何键，设环境变量 `MUSE_GADGET_KEEP_AWAKE=0` 可关闭）。用系统远程桌面连的电脑，关掉远程窗口桌面就停了：要断开又让 Muse 继续用，选菜单 9（把会话转给本机控制台，需要管理员）。没装 comtypes、mss 或 PaddleOCR（rapidocr、onnxruntime）时，只有对应的命令报错。

## 拦截规则（可选）

想让某些命令先过你自己的检查，就在状态目录（`%LOCALAPPDATA%\MuseGadgetWin`）放一个 `guard.json`，重启守护进程生效：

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
- 没有 `guard.json` 就不检查。每次检查要多启动一次程序（PowerShell 约几百毫秒），只列真正要管的命令。
- `examples` 文件夹里有一份示例（`guard.json` + `guard.ps1`）：拒绝格式化/清空磁盘、删除盘符根目录和系统目录（Windows、Program Files、ProgramData）、结束系统关键进程，拒绝往系统目录写文件。它防的是误操作，不防故意绕过：同一件事 PowerShell 有很多写法。复制到状态目录即可启用。

## 多个 Muse 账号控制一台电脑

- 先按上面正常配对（主账号）。再配对一个账号：菜单选 11，或 `python .\winpair.py --random-addr --account work`（名字只能用字母、数字、`-`、`_`），用那个账号的手机和 SDK token。每个账号的配对信息存在状态目录的 `accounts\名字` 里，身份各自随机生成。
- 守护进程只有一个：启动时把所有配好的账号一起连上，共用命令、拦截规则、自定义命令、浏览器连接和更新。重启守护进程后新账号才上线。
- 控制权：哪个账号发了动鼠标键盘的命令（`input.*`、`ui.act`、`ui.window`、`routine.run`、`browser.input/navigate/dialog`，以及它的触发器动作），就由它控制，最后一次动作 60 秒后自动放开；这期间别的账号的这类命令会被拒绝，返回谁在控制、还剩几秒，触发器这次不执行动作（`last_fires` 里有 `skipped`）。截图、读界面、`system.run` 等不受限制。主账号随时能直接拿到控制权：菜单选 12 设定（写进状态目录的 `primary.txt`），或启动时加 `--primary 名字`（优先于文件）；都没设就是 main。改 `primary.txt` 几秒内生效，不用重启（用了 `--primary` 时以它为准，不看文件）。只能在这台电脑上改，Muse 那边改不了。
- `message.send {to_account, text, chat?}` 直接给本机另一个已配对账号的 Muse 发一条聊天消息（填 id 或显示名），带上来源账号和设备；同一对账号之间至少隔 5 秒、每小时最多 60 条（和触发器共用），对方不在线、拒收或太频繁时报错说明。
- 触发器的 notify 发回创建它的账号（给了 `notify_account` 就发给那个账号）；更新结果发给主账号。`device.health` 的 `accounts` 列出各账号是否在线，`control` 显示谁在控制（只有多个账号时才有）。
- 最近消息：`message.send` 和触发器 `notify_account` 每次跨账号投递（成功，或当场失败：被限流、对方离线、拒收、找不到账号、Muse 拒绝等）都记一条，只存在守护进程内存里（最多 50 条，重启清零，不写文件、不写日志），**不记消息正文**。`device.health` 的 `recent_messages` 给出最近 10 条（新的在前），每条有 `from_account`/`from_label`、`to_account`/`to_label`、`time`（本地时间带时区，如 `2026-12-21T17:30:05+08:00`）、`ok`、`via`（`message.send` 或 `notify_account`），失败时另有 `error`。Windows 控制中心「账号」页和安卓 App 的每张账号卡片在「最近命令」下显示「最近消息」：该账号最近一次发出或收到的消息，谁→谁 · 时间 · 成功/失败（Windows 控制中心从本机状态快照 control-status.json 读这一行，只含这几项，不含正文和错误原因）。
- 连接日志（Windows、Linux、安卓都有）：每个账号连 Muse 的每一步都写日志，格式 `link[账号] attempt N: 步骤 (详情)`，失败写 `link[账号] attempt N failed at 步骤: 原因 (连续 M 次)`。步骤依次是 token（刷新设备令牌）、api（查 Muse 服务器，带地址和走直连还是哪个代理）、vm（找到的 Muse）、connect（连的地址和代理）、handshake（加密握手）、register（注册设备）、online，失败后 wait（多少秒后重连）。`device.health` 的 `link` 按账号给出当前步骤 `step`、`detail`、第几次 `attempt`、连续失败 `failures`、上次失败 `last_error`（步骤和原因）和一行中文 `text`。安卓的日志同时写进 logcat（`adb logcat -s MuseGadget`），连不上时状态卡片在「正在连接 Muse」下面显示这一行。发出 link.register 后 45 秒没有回应就断开重连（以前会一直卡在连接中）。不记录任何令牌。

## v0.2.10: refs, waits, default chat / 新功能

### Default chat and Chinese window names / 默认旁聊与窗口中文名

`message.send` without `chat` lands in the target account's **inbox chat** when one is set, else in its main chat. A trigger's `notify_account` without `notify_chat` lands there too. Each account sets its own once with `message.inbox` (a device setting; an account may show any account's inbox but set or clear only its own, since a chat id belongs to that account's Muse):

- `message.inbox chat=<chat id>` – your own inbox (`account=` naming another account is refused)
- `message.inbox clear=true` – back to the main chat
- `message.inbox account=<id>` – show one; `message.inbox` with no params – list every account's

An explicit `chat` always wins. The result of `message.send` says `chat` (the id, or `"main"`) and `chat_from` (`given` / `inbox` / `main`); `device.health` shows each account's `inbox`.

`message.send` 不带 `chat` 时，消息发到目标账号设置的**收件会话**；没设置则发到主会话。触发器的 `notify_account` 不带 `notify_chat` 时同样如此。每个账号用 `message.inbox` 为自己设一次（设备级设置；可以查看任何账号的收件会话，但只能设置或清除自己的，因为会话 id 属于该账号的 Muse）：

- `message.inbox chat=<会话 id>` – 设置自己的（用 `account=` 指定别的账号会被拒绝）
- `message.inbox clear=true` – 恢复为主会话
- `message.inbox account=<id>` 查看一个；不带参数列出所有账号

明确给出的 `chat` 总是优先。`message.send` 的结果包含 `chat`（会话 id 或 `"main"`）和 `chat_from`（`given` / `inbox` / `main`）；`device.health` 中每个账号显示 `inbox`。

##### Window names in Chinese / 中文窗口名

Every `window=` / `title=` on Windows and Linux also takes common Chinese names: `window=记事本` finds "Untitled - Notepad" and "无标题 - 记事本"; `window=Notepad` finds both too. A plain title substring is tried first, then the program's exe name (`window=msedge` = msedge.exe), and only then aliases, which also match the program (e.g. `计算器` = CalculatorApp.exe). A specific name stands only for its own program (`Edge`/`msedge` = Edge, `Chrome` = Chrome, never the other browser); only generic words (`浏览器`, `Browser`) mean every browser (msedge/chrome/firefox/chromium). A window of a rival program (one whose own name contains the query, or another browser for a browser name) never matches, not even by a title substring: `微信` never picks 企业微信 (WXWork.exe), `记事本`/`Notepad` never Notepad++, `Edge` never a Chrome tab titled "Edge cases". For an alias, a window whose program the table knows is matched by that program (`微信` = WeChat.exe/Weixin.exe, `记事本` = notepad.exe), otherwise by a name in its title. Built in: 记事本, 计算器, 画图, 文件资源管理器/资源管理器, 任务管理器, 命令提示符, 终端, 设置, 控制面板, 浏览器, 微信, QQ, 企业微信, 钉钉, 记事本++, 写字板, 截图工具; Linux: 文本编辑器, 终端, 文件.

Add your own in `window-aliases.json` in the state folder (`%LOCALAPPDATA%\MuseGadgetWin` on Windows): `{"我的编辑器": ["Visual Studio Code", "Code.exe"]}` – each value is tried as a title part and as a program name. A bad file is ignored.

Windows 和 Linux 上所有 `window=` / `title=` 参数都支持常用中文名：`window=记事本` 能找到 "Untitled - Notepad" 和 "无标题 - 记事本"，`window=Notepad` 也能找到两者。先按标题子串匹配，再按程序 exe 名（`window=msedge` 就是 msedge.exe），最后才查别名；别名也会匹配程序名（如 `计算器` = CalculatorApp.exe）。具体的名字只代表它自己的程序（`Edge`/`msedge` 只是 Edge，`Chrome` 只是 Chrome，不会选到另一个浏览器）；只有泛称（`浏览器`、`Browser`）才代表所有浏览器（msedge/chrome/firefox/chromium）。「对手」程序的窗口（程序自己的名字包含查询词，或查询的是某个浏览器而它是另一个浏览器）永远不匹配，标题子串也不算：`微信` 不会选到企业微信（WXWork.exe），`记事本`/`Notepad` 不会选到 Notepad++，`Edge` 不会选到标题为 "Edge cases" 的 Chrome 标签页。按别名匹配时，窗口所属程序是别名表认识的程序就按程序判断（`微信` = WeChat.exe/Weixin.exe，`记事本` = notepad.exe），否则看标题里有没有别名。可在状态目录的 `window-aliases.json` 中添加自定义别名：`{"我的编辑器": ["Visual Studio Code", "Code.exe"]}`，每个值既作为标题片段也作为程序名匹配；文件格式错误时会被忽略。

### Windows: stale refs, ui.wait, find_text

- **Media keys (every platform).** `input.keyboard keys=volume_up`, also `volume_down`, `mute`, `play_pause`, `next_track`, `prev_track`, `media_stop` (volumeup, playpause and similar spellings work too). They act on the whole system: no foreground check, and the app being worked on stays the same. Windows sends the SendInput media keys, Linux the XF86Audio* keys, Android uses AudioManager (volume keys return volume/volume_max), iOS HID consumer keys.
- **Pinch / several fingers (Android 8.0+).** `input.touch action=pinch x y scale_factor=2`: two fingers around x/y spread apart (>1 zooms in, <1 zooms out); optional `distance` (start distance between the fingers) and `duration_ms` (default 500). On Android `scale` is screen.capture's scale, so the zoom amount is `scale_factor` (iOS takes either). `action=multi fingers=[[{x,y,t_ms},...],...]`: one timed list per finger, down from its first point to its last, moving straight between points, a repeated point holds; up to 10 fingers. The timeline is cut at every point and joined with continueStroke, so no finger lifts midway. Not on Windows/Linux (no touch screen); iOS's drag_collect (several home-screen icons at once) has no Android launcher equivalent, so it is not ported.
- **Snapshots / stale refs.** `ui.tree`, `ui.find` and `ui.element_at` return a `snapshot` number. Before `ui.act` or `input.mouse ref=`/`to_ref=` (and `input.sequence` / background clicks by ref) uses a ref, the element is read again; if its name, role or class changed, or it moved or resized by more than 8 px, the command is refused: `ref 12 is stale (snapshot 3): text "确定"->"取消", moved 40 px; run ui.find again`. Add `stale_ok: true` (ui.act, input.mouse) to act anyway. A ref whose element is gone keeps the existing "no longer resolves" error. `get_text` and `ui.tree ref=` only read and never refuse. After an action the ref remembers the element as it now is, so typing into a field does not make the next act on it stale; after click/invoke/hover (and `input.mouse ref=`) the element is read again briefly, and when that is not possible (a dialog it opened, the app busy) the next check ignores the text and box change the action itself caused (a 播放 button that became 暂停), once. `ui.act` results include the ref's `snapshot`.
- **ui.wait** takes one condition: `name`/`automation_id`/`control_type`/`class_name` (an element; `window`, `inside_class` and `not_inside_class` narrow it), `window` alone (a top-level window by title substring, hwnd, exe, or a Chinese alias such as `记事本` once winalias is present), or `ocr_text` (OCR of the screen or of `x,y,width,height`, case- and space-insensitive, read about once a second; the first OCR use may load the models, which counts against the wait, and the command's own limit leaves room for one whole OCR read after the wait ends). `gone: true` waits for it to go away. Returns `{"ok": true, "waited_ms": n, "matched": {...}}` (plus the old `element`/`window`/`gone`/`was_present` keys); a timeout is an error.
- **ui.act find_text**: instead of `ref`, give `find_text` (optionally `window`, `role`/`control_type`). The one visible element whose name contains it (case-insensitive; a single exact match wins) is acted on; `action` defaults to click. No visible match: `no visible element with text '下一页'; 1 match is offscreen; scroll first (ui.act scroll_into_view on ref 7)`. Several: up to 5 candidates with ref, role, name and box, so you can pick a ref. The window (or popup) searched is never a candidate, though its name is its title; a match inside a same-named control (a button's own Text) is dropped, but not one inside a same-named window, pane, group, document or title bar.
- **invoke.** A real Win32 push button (class `Button`, also by its real class, WinForms `WindowsForms10.BUTTON.*`, Delphi `TButton`, VB `ThunderCommandButton`...) is clicked with a posted `BM_CLICK` (`invoke (posted)`), so a modal dialog it opens cannot hang the command; other classes that merely contain "button" (the taskbar's show-desktop button) use UI Automation. UIA Invoke runs on a helper that finds the element again by its runtime id (under its center, else FindFirst) within 3 s; if that lookup times out the click was not sent and the error says so; only an Invoke that does not return within 10 s is reported as "most likely happened".

##### Windows（UI Automation）：过期 ref、ui.wait、find_text

- **快照 / 过期 ref。** `ui.tree`、`ui.find`、`ui.element_at` 的结果带 `snapshot` 编号。`ui.act`、`input.mouse` 的 `ref=`/`to_ref=`（以及 `input.sequence`、后台点击中的 ref）在使用 ref 前会重新读取该元素；若名称、角色或类名变了，或位置、大小变化超过 8 像素，就拒绝执行，例如：`ref 12 is stale (snapshot 3): text "确定"->"取消", moved 40 px; run ui.find again`。`ui.act`、`input.mouse` 加 `stale_ok: true` 可强制执行。元素已不存在时仍返回原来的 "no longer resolves" 错误。`get_text` 和 `ui.tree ref=` 只读取，不会拒绝。操作成功后 ref 会记住元素的新状态，所以往输入框打字后再操作同一个 ref 不会被判为过期；click/invoke/hover（以及 `input.mouse ref=`）之后会在短时间内重新读取元素，读不到时（比如点出了模态对话框、程序正忙），下一次检查会放过这次操作本身造成的文字和位置变化（如「播放」变成「暂停」），只放过一次。`ui.act` 的结果带该 ref 的 `snapshot`。
- **ui.wait** 每次只给一个条件：`name`/`automation_id`/`control_type`/`class_name`（某个元素，可用 `window`、`inside_class`、`not_inside_class` 缩小范围）、单独的 `window`（顶层窗口：标题子串、hwnd、exe 名，或有 winalias 后的中文别名如 `记事本`）、或 `ocr_text`（对全屏或 `x,y,width,height` 区域做 OCR，忽略大小写和空格，约每秒识别一次；第一次用 OCR 时可能要加载模型，这段时间算在等待里，命令本身的超时会给等待结束后的最后一次完整识别留出时间）。`gone: true` 表示等它消失。返回 `{"ok": true, "waited_ms": n, "matched": {...}}`（原有的 `element`/`window`/`gone`/`was_present` 字段保留），超时则报错。
- **ui.act find_text**：不给 `ref`，改给 `find_text`（可加 `window`、`role`/`control_type`）。对名称包含该文字的唯一可见元素执行操作（不区分大小写；恰有一个完全相同的匹配时优先用它），`action` 默认 click。没有可见匹配时提示有几个在屏幕外并给出 ref（先 `scroll_into_view`）；多个匹配时列出最多 5 个候选（ref、角色、名称、位置大小）供选择。被搜索的窗口（或弹出窗口）本身不算候选，尽管它的名字就是标题；同名控件里面的匹配（按钮自带的 Text）会去掉，但同名的窗口、面板、分组、文档或标题栏里面的控件保留。
- **invoke。** 真正的 Win32 按钮（类名 `Button`，也按真实类名判断；WinForms `WindowsForms10.BUTTON.*`、Delphi `TButton`、VB `ThunderCommandButton` 等）用投递的 `BM_CLICK` 点击（返回 `invoke (posted)`），它弹出的模态对话框不会卡住命令；类名只是含有 "button" 的其他窗口（如任务栏的显示桌面按钮）走 UI Automation。UIA Invoke 在辅助线程上按运行时 ID 重新找到元素（先看它中心点下的元素，再 FindFirst），查找最多 3 秒；查找超时说明没有点击，错误里会写明；只有 Invoke 本身 10 秒没返回才报告「点击很可能已经发生」。

### Linux: stale refs, ui.wait, find_text

- **Windows.** `window=` on `ui.tree`/`ui.find`/`ui.act`/`ui.wait`/`ui.element_at` picks a window as on Windows: a window whose title contains it wins; only when none does are aliases tried (so `window=Chrome` never picks Firefox while a Chrome window is open); then the program name (the AT-SPI application, e.g. `window=evince`, `window=nautilus`). `ui.window`/`screen.capture` `title=` also fall back to the program name.
- **Snapshots / stale refs.** `ui.tree`, `ui.find` and `ui.element_at` return a `snapshot` number. Before `ui.act` (click/focus/set_text/type), `input.mouse ref=`/`to_ref=` or an `input.sequence` step with `ref=` uses a ref, the element is read again; if its name or role changed, its text changed (only on elements nobody types into: text fields, entries, password fields, terminals, documents and anything editable are not compared, like a field's value on Windows), or it moved or resized by more than 8 px, the command is refused: `ref 12 is stale (snapshot 3): name "确定"->"取消", resized 36 px; run ui.find again`. Add `stale_ok: true` to `ui.act` or `input.mouse` to act anyway. A ref whose element is gone gives the "gone" error. `get_text` and `ui.tree ref=` only read, so they never refuse.
- **ui.wait** takes exactly one condition: `name`/`role`/`control_type` (an element, optionally inside `window`), `window` alone (a top-level window: title substring, window id, program name, or a Chinese alias such as `记事本`), or `ocr_text` (OCR of the screen or of `x,y,width,height`, with `scale`/`origin_x`/`origin_y` for screenshot pixels and `zoom`; case- and space-insensitive, read at most once a second). `x,y,width,height` without `ocr_text` are ignored. `gone: true` waits for it to go away. Same result as on Windows: `{"ok": true, "waited_ms": n, "gone": false, "<kind>": hit, "matched": {"kind": "<kind>", ...hit}}` with kind `element`, `window` or `text` (OCR: `text` and `center`); with `gone: true`, `was_present` and `matched` = the kind and the conditions given. A timeout is an error.
- **ui.act find_text**: instead of `ref`, give `find_text` (and optionally `window`, `role`/`control_type`; an empty `find_text` counts as not given). The one visible element whose name, text or description contains it is acted on (default action click; an exact match wins, and of several exact matches the one that is not a plain label). No match says how many are offscreen; several matches list up to 5 refs: `2 visible elements match 'ok': ref 4 push button 'OK' at 0,0 40x20; ...; act on one by ref, or narrow with window/role`. Every `ui.act` result has the top-level `ref` it acted on (given, or found by find_text/name).
- **input.mouse** takes `ref`/`to_ref`/`stale_ok` like on Windows (click where the element is now; drag onto `to_ref`).
- **input.sequence**: a `wait` step longer than what is left of the run's time limit waits only until the limit and stops the run, as on Windows.
- **Same actions and params as Windows.** `ui.act` also does `invoke` (the element's own default action), `toggle` (`state: on/off`), `select` (the parent's AT-SPI Selection, else the item's own action), `expand`/`collapse`, `scroll_into_view` (Component.scrollTo), `hover` (`hover_ms`; returns `appeared`: new windows, menus and tooltips, with refs) and `set_value` (`value`; a slider's Value, else the text; `verified`); `click` takes `double` and `button` (a real mouse click). `ui.find`/`ui.tree`/`ui.wait`/`ui.act` take `automation_id` (the AT-SPI accessible id, else the `id`/`html-id` attribute), `class_name` (the `class` attribute that Chromium/Qt/HTML expose, else the role), `inside_class`/`not_inside_class`, `ui.find action=`, and Windows control types (`control_type: Button/Edit/CheckBox`…); every element lists its `actions` and `toggle` state. `raw: true` is accepted and reads the whole tree with offscreen elements (there is nothing to prune on Linux). `ui.tree` starts at `name`/`automation_id`/`control_type`/`class_name` (+`index`); `window=` also takes an X window id. `ui.window` takes `exe` and `hwnd` (the X window id). `screen.capture marks: true` boxes and numbers the visible controls (buttons, check boxes, links, fields, tabs, items…) by ref.

##### Linux（X11 + AT-SPI）：过期 ref、ui.wait、find_text

- **窗口。** `ui.tree`/`ui.find`/`ui.act`/`ui.wait`/`ui.element_at` 的 `window=` 和 Windows 一样选窗口：先找标题包含它的窗口；一个都没有才用别名（所以开着 Chrome 窗口时 `window=Chrome` 不会选到 Firefox）；再按程序名（AT-SPI 应用名，如 `window=evince`、`window=nautilus`）。`ui.window`/`screen.capture` 的 `title=` 也会按程序名找。
- **快照 / 过期 ref。** `ui.tree`、`ui.find`、`ui.element_at` 的结果带 `snapshot` 编号。`ui.act`（click/focus/set_text/type）、`input.mouse ref=`/`to_ref=` 或 `input.sequence` 中带 `ref=` 的步骤在使用 ref 前会重新读取该元素；若名称或角色变了、文本变了（只比较没人输入的元素：文本框、输入框、密码框、终端、文档以及可编辑的元素不比较文本，和 Windows 不比较输入框的值一样），或位置、大小变化超过 8 像素，就拒绝执行，例如：`ref 12 is stale (snapshot 3): name "确定"->"取消", resized 36 px; run ui.find again`。`ui.act`、`input.mouse` 加 `stale_ok: true` 可强制执行。元素已不存在时返回 "gone" 错误。`get_text` 和 `ui.tree ref=` 只读取，不会拒绝。
- **ui.wait** 每次只能给一个条件：`name`/`role`/`control_type`（某个元素，可用 `window` 限定窗口）、单独的 `window`（顶层窗口：标题子串、窗口 id、程序名，或 `记事本` 等中文别名）、或 `ocr_text`（对全屏或 `x,y,width,height` 区域做 OCR，截图坐标可加 `scale`/`origin_x`/`origin_y`，可给 `zoom`；忽略大小写和空格，最多每秒识别一次）。没有 `ocr_text` 时给的 `x,y,width,height` 会被忽略。`gone: true` 表示等它消失。结果和 Windows 一样：`{"ok": true, "waited_ms": n, "gone": false, "<kind>": 命中, "matched": {"kind": "<kind>", ...命中}}`，kind 为 `element`、`window` 或 `text`（OCR：`text` 和 `center`）；`gone: true` 时带 `was_present`，`matched` 为 kind 和给的条件。超时则报错。
- **ui.act find_text**：不给 `ref`，改给 `find_text`（可加 `window`、`role`/`control_type`；空的 `find_text` 当作没给）。对名称、文本或描述包含该文字的唯一可见元素执行操作（默认 click；完全相同的匹配优先，多个完全相同时取不是普通标签的那个）。没有匹配时会说明有几个在屏幕外；多个匹配时列出最多 5 个 ref：`2 visible elements match 'ok': ref 4 push button 'OK' at 0,0 40x20; ...; act on one by ref, or narrow with window/role`。`ui.act` 的结果都带顶层 `ref`（给的，或 find_text/name 找到的）。
- **input.mouse** 和 Windows 一样支持 `ref`/`to_ref`/`stale_ok`（点元素现在的位置；拖到 `to_ref`）。
- **input.sequence**：`wait` 步骤超过这次运行剩余的时间上限时，只等到上限并停止运行，和 Windows 一样。
- **动作和参数与 Windows 一致。** `ui.act` 还支持 `invoke`（元素自己的默认动作）、`toggle`（`state: on/off`）、`select`（父元素的 AT-SPI Selection，否则用条目自己的动作）、`expand`/`collapse`、`scroll_into_view`（Component.scrollTo）、`hover`（`hover_ms`；返回 `appeared`：新出现的窗口、菜单、提示框及其 ref）和 `set_value`（`value`；滑块用 Value，否则改文字；带 `verified`）；`click` 支持 `double` 和 `button`（真实鼠标点击）。`ui.find`/`ui.tree`/`ui.wait`/`ui.act` 支持 `automation_id`（AT-SPI accessible id，否则用 `id`/`html-id` 属性）、`class_name`（Chromium/Qt/网页给出的 `class` 属性，否则为角色）、`inside_class`/`not_inside_class`、`ui.find action=`，以及 Windows 控件类型（`control_type: Button/Edit/CheckBox`…）；每个元素列出 `actions` 和 `toggle` 状态。`raw: true` 可用，会读整棵树并包含屏幕外元素（Linux 上本来就不裁剪）。`ui.tree` 可从 `name`/`automation_id`/`control_type`/`class_name`（+`index`）找到的元素开始；`window=` 也接受 X 窗口 id。`ui.window` 支持 `exe` 和 `hwnd`（X 窗口 id）。`screen.capture marks: true` 按 ref 给可见控件（按钮、复选框、链接、输入框、标签页、条目等）画框编号。

### Android: stale refs, ui.wait, offscreen, find_text

- **Snapshots / stale refs.** `ui.tree` and `ui.find` return `snapshot`. Each ref remembers its text, desc, class and bounds. `ui.act` and `input.touch ref=` re-read the node first and refuse it if it changed: `ref 3 is stale (snapshot 2): text "确定"->"取消", moved 40 px; run ui.find again`. Position (moved or resized by more than 8 px) counts only when the action touches the node's place on screen (`input.touch ref=`, or the tap a click falls back to); actions done through the node (`set_text`, `clear`, `focus`, scroll, an accessibility click) still reach it after the layout moved it, e.g. when the keyboard pushes a chat box up. The text of an editable field (EditText) is never compared. Pass `stale_ok: true` to act anyway. After a successful action the ref is updated, and `set_text`/`clear` ignore their own text change. `ui.act find_text` adds its ref to the ones you hold instead of replacing them. `ui.act` returns `action`, `element`, `ref` and `snapshot`.
- **ui.wait.** Give `package` alone to wait for that app to come to the front, or `window` alone (a ui.windows id, or an app by package/title) to wait for that window. With `gone: true` it waits for it to leave. Used with `text`/`desc`/`id`/`class_name`, `package` and `window` still only narrow the node search. `ocr_text` isn't available on Android, so use `text`. As on Windows it returns `{"ok": true, "waited_ms": n, "gone": …, "matched": {"kind": "element"|"window", …}}` plus `element`/`window` (the hit; an element hit gets a ref, added to the ones you hold) or `was_present`; a timeout is an error (`timed out after N ms waiting for … to appear`). Polling never touches your refs.
- **Offscreen.** Nodes get `offscreen: true` when they aren't visible on screen. They also get `scroll: <ref>` for the nearest list around them, so you can run `ui.act scroll_forward` on that ref. By default `ui.find` skips offscreen nodes. Use `include_offscreen: true` to list them too.
- **ui.act find_text.** Use it instead of `ref`. It's a case-insensitive text/desc substring, and an exact match wins. You can narrow it with `role` (class) and `window` (a window id or app). It acts only when exactly one visible node matches. With no match it says so, and adds a scroll hint when matches are offscreen. With several matches it lists up to 5 (ref, class, text, bounds). `action` defaults to `click`.

---

##### 安卓：过期引用、ui.wait package、屏幕外节点、按文字操作

- **媒体键（所有平台）。** `input.keyboard keys=volume_up`，还有 `volume_down`、`mute`、`play_pause`、`next_track`、`prev_track`、`media_stop`（也认 volumeup、playpause 等写法）。媒体键作用于整个系统，不检查前台窗口，也不改变正在操作的程序。Windows 用 SendInput 媒体键，Linux 用 XF86Audio* 键，安卓用 AudioManager（音量键返回当前音量 volume/volume_max），iOS 用 HID 消费者键。
- **双指缩放 / 多指（Android 8.0+）。** `input.touch action=pinch x y scale_factor=2`：两指以 x/y 为中心张开（>1 放大，<1 缩小），可选 `distance`（起始两指距离）、`duration_ms`（默认 500）。安卓的 `scale` 是 screen.capture 的缩放，所以缩放倍数用 `scale_factor`（iOS 两个都认）。`action=multi fingers=[[{x,y,t_ms},...],...]`：每根手指一组带时间的点，从第一个点按下到最后一个点抬起，点之间直线移动，重复同一点就是按住；最多 10 指。时间线按每个点切段，用 continueStroke 接上，手指中途不会抬起。电脑端（Windows/Linux）没有触摸，不适用；iOS 的 drag_collect 是 iOS 主屏特有的多图标拖动，安卓桌面没有这个，不移植。
- **快照 / 过期引用。** `ui.tree` 和 `ui.find` 返回 `snapshot`。每个 ref 都会记住节点的文字、描述、类名和位置。`ui.act` 和 `input.touch ref=` 会先重新读取节点，节点有变化就拒绝执行：`ref 3 is stale (snapshot 2): text "确定"->"取消", moved 40 px; run ui.find again`。位置或大小变化超过 8 像素，只在操作要点节点所在位置时才算过期（`input.touch ref=`，或 click 退回到的点按）；通过节点本身完成的操作（`set_text`、`clear`、`focus`、滚动、无障碍点击）在布局移动后照样能执行，比如键盘把聊天输入框顶上去之后。可编辑的输入框（EditText）不比较文字。加上 `stale_ok: true` 可以照样执行。操作成功后会更新 ref 记住的状态，`set_text`/`clear` 不会因为自己改了文字而判为过期。`ui.act find_text` 给出的 ref 会加到已有的 ref 里，不会让之前的 ref 失效。`ui.act` 返回 `action`、`element`、`ref` 和 `snapshot`。
- **ui.wait。** 只给 `package` 时，会等这个应用到前台；只给 `window`（ui.windows 的 id，或按包名/标题指定应用）时，会等这个窗口出现；加 `gone: true` 则等它离开。和 `text`/`desc`/`id`/`class_name` 一起用时，`package` 和 `window` 仍然只是缩小节点搜索范围。安卓不支持 `ocr_text`，请改用 `text`。返回格式与 Windows 一致：`{"ok": true, "waited_ms": n, "gone": …, "matched": {"kind": "element"|"window", …}}`，另有 `element`/`window`（等到的对象；元素会带 ref，加到已有的 ref 里）或 `was_present`；超时则报错（`timed out after N ms waiting for … to appear`）。轮询过程不会影响已有的 ref。
- **屏幕外节点。** 当前看不见的节点会带 `offscreen: true`，并带 `scroll: <ref>` 指向外层最近的可滚动列表，可以对这个 ref 执行 `ui.act scroll_forward`。`ui.find` 默认不返回屏幕外节点，加 `include_offscreen: true` 可以一起列出。
- **ui.act find_text。** 用来代替 `ref`。它按文字或描述做子串匹配，不分大小写，完全相同的匹配优先。可以用 `role`（类名）和 `window`（窗口 id 或应用）缩小范围。只有恰好一个可见节点匹配时才会执行。没有匹配时会报错；如果匹配的节点在屏幕外，会提示先滚动。有多个匹配时，最多列出 5 个候选（ref、类名、文字、位置）。`action` 默认是 `click`。

## Linux

同一个包，程序启动时自己判断系统，不用选版本。Linux 上 `system.run` 是 bash，另有 `file.*`、`code.run`、`device.health`、`device.update`、多账号、代理、拦截规则和自定义命令；有 X11 桌面时还会提供 `ui.windows`、`ui.window`、`screen.capture`、`screen.ocr`（需装可选的 PaddleOCR，同 Windows）、`screen.find_image`（以图找图，参数和结果同 Windows，没有 `background`）、`input.mouse`、`input.keyboard`（能打中文）、`browser.*`（通过 DevTools 控制 Chrome/Chromium/Edge/Brave，`browser.start` 以桌面用户身份启动并带 `--force-renderer-accessibility`）、`routine.*`（保存和重放步骤）、`app.start`（按 .desktop 名称/程序名启动或打开文件/网址，返回并锁定新窗口）。`trigger.start` 和 `input.sequence` 的 `expect` 也支持 `element`（AT-SPI 控件，参数同 `ui.find`）和 `text`（OCR 文字，需装 PaddleOCR）；`screen.capture marks=true` 用 AT-SPI 标出可操作控件。安装 AT-SPI 后还可用 `ui.tree`、`ui.find`、`ui.wait`、`ui.element_at` 读取应用暴露的控件和文字，`ui.act` 能读文字（get_text）、点击（click）、聚焦（focus）、改写（set_text/set_value）、输入（type），以及 invoke、toggle、select、expand/collapse、scroll_into_view、hover，这些 ref 也能在 `input.sequence`/触发器步骤里直接点；以 root/systemd 运行时会自动找到桌面用户的 D-Bus 会话（也可用 `MUSEGADGET_DBUS_ADDRESS` 指定），并以桌面用户身份连接 AT-SPI（GTK3、Chromium、Firefox 只接受同一用户读取；猜错时用 `MUSEGADGET_DESKTOP_UID` 指定 uid），首次连接时打开会话的无障碍开关（org.a11y.Status IsEnabled）。Chromium/Brave/Chrome/Electron 需带 `--force-renderer-accessibility` 启动才会暴露网页和工具栏控件；桌面里的程序要和守护进程用同一个会话 D-Bus 启动。`ui.tree` 读不到任何窗口时会返回 `reason: no_tree`、已注册的程序列表 `apps` 和原因提示，`input.sequence.observe` 可返回画面变化与新出现的无障碍文字。程序自己找到正在用的桌面和它的授权文件，`system.run` 启动的程序也会出现在那个桌面上；要指定桌面，设环境变量 `MUSEGADGET_DISPLAY`（如 `:10`）和 `MUSEGADGET_XAUTHORITY`。Wayland 桌面仍不支持屏幕控制；没有 AT-SPI 时读取文字的命令会给出安装提示。

- 下载：Release 里的 `muse-gadget-linux.zip`（只含 Linux 需要的文件，没有 exe、PowerShell 脚本和 Zadig），解压后运行。
- 要求：Python 3.10+、`python3-venv`（Ubuntu/Debian：`sudo apt install python3 python3-venv`）、有 BLE 的蓝牙（没有就用下面的蓝牙中继）。AT-SPI 是可选项；Ubuntu/Debian 安装：`sudo apt install python3-pyatspi at-spi2-core gir1.2-atspi-2.0`。若使用隔离 `.venv`，需让它能导入系统的 `python3-pyatspi`（例如创建 venv 时加 `--system-site-packages`）；不装也不影响 X11 截图与坐标输入。
- 和官方一样以 root 运行，菜单会自己用 sudo 提权：`bash muse-gadget.sh`。1 配对（配对时把蓝牙从系统手里借来，配完自动还回去，不用 Zadig）、2 前台启动、3 安装开机自启（systemd 系统服务，开机不用登录就运行）、4 卸载、5 开关守护进程、6 日志、7 自定义命令文件夹、8 再配对一个账号、9 设定主账号。第一次运行会在程序目录建 `.venv` 并装依赖。
- 状态目录 `/var/lib/muse-gadget`（只有 root 能读，`MUSEGADGET_STATE_DIR` 可改），日志 `windaemon.log` 在里面。
- 不用菜单：`sudo .venv/bin/python winpair.py --random-addr`（默认用第一块不忙的蓝牙，`--hci 1` 指定第二块），再 `sudo .venv/bin/python windaemon.py`。Linux 配对默认先做 HCI Reset，清掉 BlueZ 留下的广播/地址状态；`--no-reset` 可关掉。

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

对比实验：加 `--ext-adv`；`--hci 1` 换 USB 适配器；iPhone 上忘记这台设备并重开蓝牙。看 `winpair.log` 里的 LE CONNECTED、MTU exchange、`LE Remote Conn Param Reply`、DISCONNECTED reason，和 Windows 的成功日志比较。提示“hciN is busy”时先 `sudo systemctl stop bluetooth`。

## 安卓手机

把一台安卓手机（7.0 以上，免 root）变成 Muse 能控制的设备：读屏幕控件、点击、滑动、输入、截图（11 以上）、打开 App、剪贴板、`file.*`、`code.run`、触发器（控件、窗口、像素、区域变化、切到前台、来通知、文件），多账号和代理同电脑版。

- 安装：从 Release 下载 `muse-gadget-android.apk` 装上；32 位设备（CPU 是 armeabi-v7a 的老电视、显示器，装 64 位包会报 INSTALL_FAILED_NO_MATCHING_ABIS）下载 `muse-gadget-android-armv7.apk`，功能相同，App 内更新会自动取对应的包。没有系统文件选择器的电视盒子/显示器：点「导入电脑上的配对文件」会自动退到其他文件应用，再不行就从文件夹导入（`adb push pairing.json sdk_token /sdcard/Android/data/com.musegadget.hub/files/import/`，也找共享存储的 Download 和 MuseGadget）；导出同理写到 `.../files/export/` 用 `adb pull` 取；也可以点「粘贴内容导入」直接粘贴文件内容，一次一个文件。以后在 App 的「更新」卡片一键更新（每天自动查两次，有新版会发通知），也可以手动覆盖安装：`adb install -r muse-gadget-android.apk`，连着多台设备（如蓝叠模拟器加真机）时加 `-s`，如 `adb -s 127.0.0.1:5555 install -r muse-gadget-android.apk`。每版 APK 用同一把发布密钥签名，覆盖安装保留令牌和配对；同版本号重新构建时「更新」卡片不会提示，用覆盖安装，`device.health` 的 `build` 显示装的是哪次提交。
- 打开 App 按顺序：1 权限（开启无障碍服务「Muse Gadget」，电池设为不受限制，可选所有文件访问、通知）；部分国产系统还要在厂商设置允许自启动和后台运行；2 填 SDK 令牌并保存（加第二个账号时先填账号名）；3 开始配对，用另一台手机的 Muse App 添加设备，点出现的 MuseGadget-xxxxxx；4 点「启动」。之后开机时会尝试自动上线。
- 配对需要手机有真蓝牙（模拟器、云手机配不了）。没蓝牙或想搬过来：在配对卡片点「导入电脑上的配对文件」，选电脑状态目录里的 `pairing.json` 和 `sdk_token`，导入后自动上线；也可分别导出当前账号的配对文件和 SDK 令牌，再到另一台设备导入。配对凭据很敏感，请只保存到可信位置；同一份配对只能一台在线，切换设备前先停止旧设备。
- App 账号列表显示每个账号在线状态、主账号/当前控制者和最近一条命令；命令历史不含参数或返回内容。
- 首页会区分在线、连接中、恢复中和恢复受限；设为上线后回到 App，如果守护服务已停止会立即尝试恢复，启动被系统拦截时会提示检查电池和厂商后台设置。看门狗也会周期性尝试拉起服务，实际时机受系统限制。
- 无障碍状态会区分已关闭和已启用但未连接；通知会指向系统设置。Android 不允许 App 静默重新开启无障碍服务，需手动开启。网络恢复时会立即尝试重连。
- 无障碍未连接时，可在“截图备用”授权一次系统屏幕录制，用于截图和像素读取；这不授予远程触摸权限，点击、滑动、控件树和键盘仍需手动开启无障碍。安全窗口仍可能显示黑屏。

## VPS / 没蓝牙的机器

推荐 USB 蓝牙适配器透传到 VPS（如云电脑软件的 USB 重定向），在 VPS 里 Zadig 换 WinUSB 后按上面直接配对。

### 高级可选：蓝牙中继（一般不用）

实在无法透传 USB 时才用：本地电脑命令行跑 `python .\hcibridge.py --listen 0.0.0.0:19355 --token <口令>` 设口令，VPS 上跑
```powershell
python .\winpair.py --bridge <本地电脑IP>:19355 --bridge-token <口令>
```
身份和凭证落在 VPS，配对后关中继。中继端口别裸露公网，优先 Tailscale/WireGuard 组网或 SSH 隧道；口令用长随机串，拿到口令等于控制这颗蓝牙芯片。

## 稳定性和故障报告

- 断线重连：已经稳定连了 30 秒以上的连接断开，约 1 秒后就重连；一直连不上的才按 2、4、8…最多 60 秒退避。
- 同一条命令不会执行两次：结果在路上丢了时，Muse 会用同一个编号再发一次。守护进程记得最近 64 条命令（10 分钟内）的结果，重发时直接回上次的结果，不再执行（`input.*`、`app.start`、`system.run` 都不会重复）；第一次还在执行时，重发的等它做完。
- 设备令牌续期中途断网或进程被杀，不会丢配对：续期前先在状态目录记一笔（`.rotation.json`，只有令牌的哈希），新令牌一到就在后台线程里原子写入 `pairing.json`（先写临时文件、fsync，再替换，Linux 上还 fsync 目录），停止时最多等 8 秒让它写完。没收到回答的续期，5 分钟内（重启后也一样）不会再用同一个令牌续，因为服务器只认落后一次的旧令牌；连续两次续期都中断才可能需要重新配对。
- 崩溃报告：守护进程或某个账号的连接循环因异常退出时，记下异常类型和出错位置（文件名:行号 函数名，不含报错文字、路径、令牌）；下次连上 Muse 后按官方协议发一次 `link.error_report`，没发成功就留到下一次。`device.health` 的 `last_crash` 显示最近一次（`sent` 表示 Muse 是否已收到）。正常停止、重启电脑、更新都不算崩溃。安卓应用的 Kotlin 崩溃也会记下，下次启动守护时报告。`MUSEGADGET_ERROR_REPORT=0` 关闭。
- `device.diagnose`：逐项检查并给出处理办法（ok / warn / problem）：每个账号的连接、代理、CA 证书列表、令牌续期、状态目录能否写、磁盘、最近的崩溃、卡住的调用；安卓还有无障碍、电池优化、通知、截图权限。同时只跑一次，第二个请求等第一个的结果。
- 被泄露的根证书：CA 列表里还有 `emSign ECC Root CA - G3` 或 `Comodo AAA Services root`（CVE-2026-144304）时，连接 Muse 和 API 不信任它们，`device.diagnose` 会提示。安卓版的 Chaquopy 升到 17.2.0（它自带的 CA 列表已去掉这个根）；CI 发现打包了这些根就失败（`tools/check_ca_roots.py`）。
- 安卓：App 里没填代理时，用系统设置里的代理（Wi-Fi 或全局代理）；「一键自检」连点不会排队跑多次。
- 报告此设备：安卓「健康自检 → 报告此设备」，电脑上 `python windaemon.py --report`，生成一段不含令牌、设备 ID、IP、账号、主机名的报告，先给你看全文，再打开填好的 GitHub [设备报告](https://github.com/caichengle666/muse-gadget-hub/issues/new?template=device_report.yml)。
- 发布页多一个 `SHA256SUMS`，可以核对下载的文件：`sha256sum -c SHA256SUMS --ignore-missing`。

## 故障排查

- App 列表没有设备：确认允许社群设备已开；广播必须是双 UUID 轮播（默认 gadget 形态）；setup-only 广播 App 不列。
- 点连接报“需要更新固件”：老版本 UUID 字节序问题（128 位 UUID 空中须全小端），本仓库已修复，用最新代码。
- `SDK token: none`：没配 token，按上面申请，首次运行会提示输入。
- CSR 老芯片 LE Set Event Mask 报错 0x12：已自动回退保守掩码。
- 找不到适配器：Zadig 没换 WinUSB，或型号不在自动探测列表，用 `--vid/--pid` 指定。
- 配对成功但 App 报网络错误：守护进程没上线，跑 windaemon 后设备变在线，红色提示是旧报错可忽略。

## 发布须知（维护者）

- 发布全部在 GitHub Actions 完成，不用本地编译：把 `musegadget/__init__.py` 的 `__version__` 改成新版本并合入 main，然后推送同名标签（如 `git tag v0.2.5 && git push origin v0.2.5`）。`Release` 工作流会跑测试，编译 APK 和控制中心 `Muse-Gadget-Gui.exe`，打包两个 zip，再发布 Release。标签和版本号对不上会直接失败。手动运行（Actions › Release › Run workflow）是演练，只产出构建文件，不发布。
- `muse-gadget-windows.zip`：Python 包、PowerShell 菜单和脚本、`Muse-Gadget-Gui.exe`、`zadig.exe`（2.9，固定 sha256）。`muse-gadget-linux.zip`：同一个包，去掉所有 Windows 专用文件。打包规则见 `tools/make_release.py`。
- APK 用仓库 Secrets 里的发布密钥签名：`MUSE_KEYSTORE_BASE64`（keystore 文件的 base64）、`MUSE_KEYSTORE_PASSWORD`、`MUSE_KEY_ALIAS`。必须是以前发布 APK 用的同一把钥匙，否则手机上无法覆盖安装。没有密钥时打标签会失败。
- **`muse-gadget-windows.zip` 必须一直上传**：0.2.3 及更早的客户端只认这个名字（0.2.3 还认 `muse-gadget-hub.zip`），少了它们的 `device.update` 会报找不到资产。0.2.5 起 Windows 只更新 Windows 包，Linux 优先 Linux 包。

## 安全警告

配对后你的 Muse 能在这台电脑上以登录用户身份执行任意 PowerShell 命令，等于完全控制。只配对你自己的 Muse 账号，SDK token 和状态目录（`%LOCALAPPDATA%\MuseGadgetWin`）不要外泄；中继口令同理。社群设备未经 Meta 验证，自行承担风险。

## 许可

Apache-2.0。`musegadget/` 移植自 facebookincubator/muse-gadget-sdk，见 LICENSE 和 NOTICE。

---

# muse-gadget-hub (English)

Turn a Windows PC into a Muse gadget: pair once over Bluetooth, then
Muse runs PowerShell commands and file operations on it over the
network, like the official Linux musegadget.

The official SDK ships ESP32 and Linux only, and Windows Bluetooth APIs
cannot set a custom advertisement name. This project bypasses the
Windows Bluetooth stack: Zadig switches the adapter to WinUSB and we
drive the chip directly over HCI, running the official SDK pairing
state machine (vendored, Apache-2.0).

## Requirements

Windows 10/11 or Linux, Python 3.10+, a Bluetooth adapter (built-in Intel
8087:0032, CSR8510 0a12:0001, TP-Link UB500, Realtek RTL8761B
auto-detected; others via `--vid/--pid`), Muse app with Developer
mode > Allow community devices enabled. Verified 2026-12-13 on an Intel 8087:0032 mini PC and a CSR8510 0a12:0001 dongle USB-redirected into a Windows VPS; both paired and came online.

## SDK token

Get one in the Muse app (Settings > Devices > Developer mode) or at
https://gadgets.muse.ai. 48 chars, `mgst_` prefix. First run prompts
with masked input and saves it with restricted permissions; or use
`--token-file` / `$MUSEGADGET_SDK_TOKEN`. Never share it.

## Pair once

Zadig (zadig.exe ships in the release zip): replace the Bluetooth adapter driver with WinUSB, reboot,
then double-click `Muse-Gadget.bat` and pick 1 (installs dependencies,
auto-detects the adapter, Intel defaults to `--no-reset`, prompts
for the SDK token on first run). Command-line equivalent:

```powershell
python -m pip install pyusb libusb-package cryptography websockets
python .\winpair.py --random-addr
```

Pair first, then start; starting unpaired
reports `not paired`.
Tap `MuseGadget-XXXXXX` in the Muse app, press Enter on the PC to
confirm, enter any SSID at the Wi-Fi step. `pairing saved` = done.
Add `--proxy http://PROXY_HOST:PORT` (or `socks5://[user:pass@]HOST:PORT`,
default port 1080) only where direct Muse access is blocked; `proxy.txt`
next to the scripts takes the same. A SOCKS5 proxy carries pairing, the
Muse link and `device.update`, resolves host names itself. Several lines
(comma separated with `--proxy`; `direct` = no proxy) make a pool: each is
timed against the Muse server at start and the fastest used; when a
connection fails or times out the rest are timed and the fastest taken,
and a failed one sits out 5 minutes. A working link is never dropped for
a faster proxy; before a reconnect they are timed again after 10 minutes.
Proxies are not passed on to programs `system.run` starts;
`device.health` lists them under `proxies` when there are several.

### Own relay domain (optional, self-hosted)

现成的 Cloudflare Worker 代码和部署步骤见 [`relay-worker/`](relay-worker/README.md)（只转发下面这些路由，其余 404）。

自备中转域名。Where the official servers are reset from inside China, the
owner may name **their own** relay (never a public one): `relay.txt` next to
`proxy.txt` (first non-comment line), the Android app's 「中转域名（可选，自备）」
field, or the Windows control center's 「编辑代理和中转」 form.
`MUSEGADGET_RELAY` in the environment wins over all of them when set (set
but empty: no relay). Empty, the default, changes nothing.

The value is a bare domain, optionally `host:port`: lowercase letters,
digits, `-` and dots, at least one dot, or a whole IPv4 address. No
`https://`, path, query, user name or brackets; the official host names
are refused. Port 443 is the default.

Pairing is unchanged: the addresses the Muse app sends (`api_url`,
`api_url_v2`, `noise_host`) are checked against the official hosts exactly
as before and saved as such; the relay is never accepted there. Only when
connecting are the two official hosts swapped for the relay, and with a
relay set a connection may go only to an official host or to that exact
relay (host and port). Everything else, including TLS verification (the
relay's certificate must be valid for the relay's name) and the Noise
keys and handshake, is unchanged. A proxy, if set, carries the connection
to the relay as usual; proxies are timed against the relay.
`device.health` and the app/GUI status show `relay` (the domain only)
when one is in use.

What the client sends, and what the relay (e.g. your Cloudflare Worker)
must forward — `<relay>` is the domain as configured, with `:port` when not
443; TLS SNI and the `Host` header are `<relay>`:

| Client sends | Relay forwards to |
|---|---|
| `https://<relay>/api/<path>?<query>` (GET `/api/fetch_vms`, POST `/api/device_token/refresh`) | `https://api.muse.ai/<path>?<query>`: same method, body and headers (`Authorization`, `X-API-Version`, `Content-Type`, `User-Agent`), `Host: api.muse.ai`; response status, headers and body back unchanged |
| `https://<relay>/hatch-api/<path>?<query>` (the same two paths, when a pairing names the older `hatch-api.meta.ai`) | `https://hatch-api.meta.ai/<path>?<query>`, the same way |
| WebSocket upgrade `wss://<relay>/v1/noise?vm_id=<id>` with `Authorization: Bearer <vm token>` | WebSocket `wss://hatch.metaaivm.com/v1/noise?vm_id=<id>` with the same `Authorization` and `User-Agent`; then every binary frame passed through unchanged both ways. An upstream 401/403 on the upgrade should come back as 401/403 |

Notes for the relay:

- Forward only these two routes (strip the `/api` prefix for the first);
  answer anything else with 404, so the relay is not an open proxy.
- The client follows a redirect only within the relay's own origin; a
  `Location` pointing at `api.muse.ai` is not followed (rewrite it to
  `https://<relay>/api/...` or don't pass 3xx on).
- The Noise frames after the handshake are encrypted end to end between
  the device and the Muse VM: the relay passes ciphertext it can neither
  read nor change. **It does terminate TLS, though**: it sees the
  HTTPS API requests and replies in the clear (device access and refresh
  tokens, VM auth tokens in `fetch_vms`) and the upgrade's bearer header.
  That is why the relay must be your own.

## Run

```powershell
python .\windaemon.py
```
On Windows 10/11 x64, double-click `Muse-Gadget.bat` to open the native C++/Win32 control center (`Muse-Gadget-Gui.exe`, same icon as the Android APK); a tray icon stays available. It has three pages: Overview (daemon state and start/stop, proxy and latency, PID/uptime, last heartbeat, per-account status and latest command), Accounts (pair the main account or add one, set the primary account, rename the device; only actions that apply are shown) and Settings (appearance, logon autostart and foreground diagnostic start, logs and files, and Advanced: switch to console session, numbered menu, exit). Appearance offers the APK's eight accent colors plus dark, light and follow-system modes, saved in `%LOCALAPPDATA%\MuseGadgetWin\ui-theme.ini`. Rendering is per-monitor DPI aware (V2), shapes are anti-aliased and text uses ClearType; status is read on a background thread so the UI never stalls on the scheduled-task query. Start/stop and autostart changes show a pending state and confirm the result once the status agrees; after 30 seconds without effect the window points to the action log. Minimize goes to the taskbar, closing hides to the tray (with a one-time hint), and launching again just activates the existing window. Before the first pairing the control center checks the Bluetooth adapter's driver; if it is not WinUSB yet it prepares and opens Zadig (or downloads the official Zadig 2.9 next to Muse-Gadget-Gui.exe, with a SHA-256 check, when zadig.exe is missing; a read-only program folder falls back to the state folder), names the device to pick, and continues once the switch is detected. Settings › Bluetooth adapter restores the Windows Bluetooth driver in one click. Pairing the main account, adding an account, choosing the primary account, renaming the device and editing the proxy list (proxy.txt) happen in in-window forms instead of console windows: pairing streams winpair output live and offers a "confirm pairing" button when the phone asks for the physical press, and saving can start or restart the daemon in the background so the change applies at once. Settings can clear the daemon log and the action log. The accounts page has Import pairing and Export pairing: pairing.json and sdk_token move between PCs and the Android app (same files both ways), so a new device needs no new pairing; export can also retire the account on this PC. Importing a pairing.json older than the tokens this PC already holds for the same pairing asks first, and only then overwrites with the older tokens (if those were revoked, pair again). Delete account removes one from this PC (for main: only its pairing and token); remove the device in the Muse app afterwards. Shortcuts: Ctrl+1/2/3 switch pages, F5 refreshes, PageUp/PageDown scroll, and Tab scrolls to buttons that are out of view. Every button has a stable UI Automation name; the painted values (status, proxy and latency, PID and uptime, heartbeat, accounts and latest commands, file paths and sizes) are exposed as Text elements, and buttons scrolled out of view are hidden rather than reported outside the window. Actions still call the existing PowerShell backend. If the GUI executable is absent, the legacy PowerShell tray is used as a fallback. The numbered menu remains available with `Muse-Gadget.bat menu`; `Muse-Gadget.bat 5` runs an item directly. The menu actions include: 2 start, 3 start as admin, 4/5
plain/elevated logon autostart (5 recommended: one UAC prompt, then
it can drive admin windows), 6 remove autostart, 7 toggle the daemon (stop if running, else start
in the background, at the autostart task's privilege if installed), 8 recent log,
9 disconnect Remote Desktop but keep the desktop running (tscon to console).
The dashboard source is `windows/Muse-Gadget-Gui.cpp` (resources: `Muse-Gadget-Gui.rc`, `.manifest`, `muse-gadget.ico`); rebuild it with x64 MinGW-w64 and `windows/build-gui.bat`. Bluetooth is not needed after pairing; restore the original driver via Device Manager (uninstall device,
delete driver, reboot).

Names Muse shows: `device.json` in the state folder, e.g.
`{"display_name": "Study PC", "model_id": "my-pc", "model_name": "Study PC"}`, read at start.
`display_name` up to 64 characters (`--name` wins; default the computer name); `model_id`
lowercase letters, digits and `-`; `model_name` printable ASCII. Missing keys keep the
defaults (Windows PC / Linux PC / Android phone). On Windows, menu item 13 edits them (the computer's own name is untouched); on Android, the app.

## Commands

General capabilities only; Muse decides how to use them (launching
programs, processes and file management go through
PowerShell; `clipboard.get` / `clipboard.set` exist on Windows, the Linux
desktop (needs xclip, xsel or wl-clipboard) and Android with the same
params: get returns `text`, plus `files` and `image` on computers). `device.guide` describes them to Muse.

- `system.run` PowerShell
- `file.read` / `file.write` (`text` or `data_b64`) / `file.list`
- `screen.capture` (desktop, monitor, window or area; by default the
  JPEG stays in the daemon's memory, never on disk, and `image_id`,
  `bytes` and the size come back; `screen.capture image_id=...` returns
  it as base64 and frees it (`keep=true` holds it); the newest 8 are held
  for 10 minutes at most and a restart drops them; `inline=true` returns
  the picture at once, the same on all three platforms; only `save_path`
  writes a file; unless `grid="off"`/`false` or saving, dots are drawn
  each labelled with its own x,y in screen coordinates (capture origin
  included, picture scaling undone): click a label's numbers directly;
  see "Screenshot grid" below; `grid="lines"` keeps the older A1 cell grid;
  `marks` boxes and numbers
  the controls you can act on by their ref; `background` draws a covered window with
  PrintWindow, also for `screen.ocr` and `screen.find_image`), `screen.ocr` (PaddleOCR via RapidOCR on
  onnxruntime, Chinese + English, Windows and Linux desktops: lines with
  refs, a 0-1 `score`, screen rects and centers; `min_score` drops weak
  lines; `find` locates text, near misses when nothing matches exactly;
  `rotate` for turned text, `vertical` for upright characters in columns;
  resized to a long side of about 1280 px first (a small area at most
  2x, `zoom` overrides), rects scaled back to screen pixels; OpenVINO
  inference when `openvino` is installed (else onnxruntime; rebuilt when the
  daemon grows 400 MB past its size after the first 3 reads, onnxruntime
  after 3 rebuilds; each result says its `inference`), `device.health`
  `ocr.inference` says which; `window` or
  `region` (x,y,width,height, relative to the window when both are given) reads
  only that part, much faster; when only part of an area changed since its last
  read, only that part is recognized again (`partial`, `lines_kept`);
  reads the bare pixels, never the capture grid. Optional, about 240 MB:
  without it the error gives the install command, `<daemon's python> -m
  pip install rapidocr onnxruntime`, no restart needed; models load on
  the first read and stay in memory (a load that outlasts one read's budget
  keeps going in the background and the next read uses it: no second load,
  not counted as a stuck read); `device.health` `ocr` reports
  availability, versions and models),
  `screen.find_image` (template matching at full resolution: a template
  cut from the screen now, saved by name, or an image file; matches with
  refs, rects and scores; OpenCV when installed, else numpy; when the
  template's own size finds nothing it is tried at 1.25/1.5/1.75/2 and
  0.8/0.67/0.5, each match with its `scale`), `input.mouse`,
  `input.keyboard` (`text` and/or `keys`; several presses as `"ctrl+a, delete"` or a
  list, `["ctrl", "s"]` is ctrl+s; mouse and keyboard results carry `foreground`),
  `app.start` (start a program or open a file/URL; returns the window now in front, its
  title, exe, hwnd and whether it is new, with a `note` when the title does not show the
  file asked for or the program reopened an old document)
- `input.sequence`: many mouse/keyboard steps (an array of step
  objects) with exact gaps in one call, validated first, held keys released at the end; pointer steps
  may target a `ref` (looked up again right before the step) and any
  step may require a `window` to be in front; a stopped run returns
  `completed: false`, `stopped_at`, `error` and the timeline so far;
  any step may carry an `expect` (a `trigger.start` condition: pixel
  with a color, element, window, text, image; `gone`, `timeout_ms`)
  checked before it, and a pointer step without x/y acts where it
  matched; `observe` waits for the screen to settle after the steps and
  returns only what changed (`rect`, image, OCR lines with `text=true`)
- One command drives the mouse and keyboard at a time: `input.*`, `ui.act` that clicks or types,
  `input.sequence`, `routine.run` and trigger steps queue (Windows, Linux desktop and Android alike);
  still taken after 5 s, a command fails with `input busy with <command> for N s` (a trigger fire is
  recorded as skipped). The `type` steps of one `input.sequence` (or trigger) add up to at most 20000
  characters, repeats counted, and their estimated typing time counts against the 600 s waits budget;
  past 620 s, or when its trigger is stopped, typing stops at its next chunk. A failed drag releases
  the button. A timed-out `code.run` still inside a command makes the next one fail with
  `previous code.run still stuck in <command>, N s` until it returns. Background capture (PrintWindow),
  OCR recognition and UIA invoke give up after 5/60/10 s with an error instead of holding the command;
  `input.post` sends long text in batches
- `device.update`: update from the newest GitHub release (`version`
  for a given version, written with or without the v; versions in
  results never carry the v; `last_update.relaunch` tells how the new
  version was started; `check_only` to just look): download and verify the
  zip, load it once in a separate Python, back up and replace the files
  (an update cut off half way is undone at the next start; a locked
  running exe is renamed to `.old`, a non-program file that still cannot
  be replaced is skipped and listed), restart (through the autostart
  task when present; changed requirements are installed after the old
  process exits). One update at a time: a second one answers
  `in_progress`. If the new version exits, or does not reach Muse within
  10 minutes while it runs (up to 10 more while the network is down),
  the backup is restored and the old one started; the
  outcome is posted to the Muse chat and shown in `device.health`
  (`last_update`; `last_rollback` keeps the newest rollback's `kind`,
  `reason`, `exit_code` and the log's last 20 lines `log_tail`, even after
  a later update works; empty when none)
- `device.auto_update {enabled?}`: automatic updates (Windows and Linux, on by
  default). About 10 minutes after start, then every 6 hours (with jitter), the
  daemon checks GitHub's latest release; failed checks back off 1 h, 2 h, 4 h ...
  24 h. Only a final release newer than the running one is installed: never a
  pre-release, never a downgrade (0.2.10rc2 does move to 0.2.10). It installs
  only when idle: no command running and none in the last 5 minutes (status
  reads like device.health do not count), no input held; running triggers do
  not block (kept ones resume). While busy it looks again every 10 minutes for
  up to 24 hours. Installing is exactly `device.update` (backup, rollback, the
  chat message, marked `auto`); after the download it waits (up to 10 minutes)
  for no command in flight and the input free before replacing files and
  restarting, and on Windows it ends only the old daemon's Python processes (a
  browser it started stays open). The owner's guard (`guard.json`) is asked
  about `device.update` with `{"auto": true}` first; a refusal skips the
  install (`off_by: "guard"`). A release that was rolled back is not installed
  again (`skipped` in the status) until a newer one appears, or retried after
  24 h, then 48 h, 96 h ...; a manual `device.update` to an older version
  pauses auto-update (`paused`) until a release newer than the one left
  appears. Turn it off with `device.auto_update
  {enabled: false}` (kept in auto_update.json in the state dir) or the
  environment variable `MUSEGADGET_AUTO_UPDATE=0`; without a parameter it shows
  the setting. `device.health` `auto_update` shows on/off, last and next check
  and the last result or error.
- `routine.save` / `routine.run` / `routine.list` / `routine.delete`:
  steps saved on the PC (with `{{name}}` placeholders filled from
  `vars`) and replayed without Muse; each keeps its run count and
  whether the last run finished
- `code.run`: Python inside the daemon (not sandboxed); `call(command,
  **params)` runs any command through the guard, `sleep(s)` waits;
  names persist (`reset` clears them); returns `stdout`, the last
  expression as `value`, `completed`; stopped after `timeout_ms`
- `input.post`: input to a window without bringing it to the front or
  touching the real mouse/keyboard (posted window messages: clicks to
  the child under the point, text/keys to the focused control);
  `window_changed` says whether the window changed; programs that read
  the real input state ignore it
- `browser.*`: Chrome/Edge over the DevTools protocol (`browser.start`
  failures begin with their reason: `not_installed`, `port_in_use`,
  `profile_in_use`, `launch_failed`, `port_timeout`; 127.0.0.1 only,
  no proxy): `start` (own profile, or reuse a browser on the port; or
  `attach=true`: the user's running Chrome/Edge once remote debugging is
  on at chrome://inspect/#remote-debugging, Chrome 144+, read from
  DevToolsActivePort; the user clicks Allow within 60 s, and again only
  after a reconnect: one connection is kept and shared by every command;
  without that file, e.g. a browser started with a fixed
  `--remote-debugging-port`, it uses that port, found from running
  browsers' command lines, the last `browser.start` port, or 9222-9229,
  result `found_by`; a failed attach keeps the browser connected before),
  `tabs` (active tab first), `eval`, `navigate` (waits for the new page), `input` (trusted
  events that work in the background; selectors wait, scroll, check
  what covers the target, typed text read back), `screenshot`, `dialog`
- `trigger.start` / `trigger.list` / `trigger.stop`: watch a pixel,
  an area, an element, a window, OCR text or a template image, or wait
  for events (process start/exit, file changes, clipboard changes,
  window shown/foreground; none lost between checks) on the PC and run steps
  within milliseconds when it holds (edge or level, `max_fires`,
  `duration_ms`, `wait`); up to 8 at once; `notify` sends Muse a chat
  message from this device on each fire (at most every 5 s) and if it fails,
  to the main chat or to the side chat `notify_chat` names; `keep=true` has
  no time limit, is saved on the PC and starts again with the daemon (and after
  a reboot) until `trigger.stop` or `max_fires`; while it cannot start it is
  retried every 30 s up to 10 min and `trigger.list` shows it under `waiting`
- UI Automation: `ui.windows`, `ui.window` (focus, minimize,
  maximize, restore, close, move, topmost), `ui.tree` / `ui.find`
  (fetched in one cached UIA call; each element has a short `ref` and
  lists the `ui.act` actions it supports plus its toggle state or value; `ui.find` searches every depth, web pages included,
  and filters by `action`, `inside_class`, `not_inside_class` or `focused`;
  `more` when the limit cut it; `ui.tree` can start at an element;
  the window's open menus, dropdowns and dialogs come along, searched
  first; scroll bars, tooltips, separators and empty wrappers are
  pruned and self-drawn windows (game engines, GL) are not walked,
  unless `raw`),
  `ui.act` (by `ref` or criteria; type and set_value are read back,
  by OCR when the control has no readable text, and get_text on such a
  control is OCR: click, invoke, type, get_text, set_value, toggle,
  select, expand, collapse, scroll_into_view, focus, hover - rests the
  pointer on it and returns the elements that appeared, with refs),
  `ui.wait`, `ui.element_at`
- `device.health` (also session kind/lock state, DPI, UIA window count;
  the daemon keeps the display awake, `MUSE_GADGET_KEEP_AWAKE=0` to
  allow sleep; menu item 9 hands an RDP session to the console)
- `device.guide` also returns live `capabilities`: local time,
  elevation, session, monitors and scale, the foreground window, its
  input language and IME state, whether OCR is available, running triggers
- every result carries `duration_ms` (time on the PC); `screen.ocr` and
  `screen.find_image` also `capture_ms`

### Screenshot grid / 截图坐标网格

`screen.capture` draws dots, each labelled with its own `x,y` in original
screen coordinates, so a label is clicked as it reads (`input.mouse` /
`input.touch` x,y, no `scale`/`origin` math). Python plans every dot,
tick and label; Windows/Linux draw it with Pillow, Android's
`ShotGrid.kt` draws the same plan. `screen.ocr` / `screen.find_image`
always read bare pixels. Parameters (all optional):

| param | default | |
|---|---|---|
| `grid` | `"points"` (`true` too) | `"lines"` = old A1 grid, `"off"`/`false` = none; off when `save_path` unless given |
| `grid_step` | auto | spacing in screen px; auto = a round 50/100/200/500 for ~6 points on the short side (200 on 1080x1920 and 2560x1440), raised until labels don't overlap |
| `grid_cols` / `grid_rows` | from step | point count across / down (1-100); not with `grid_step` |
| `grid_color` | `#FF0080` | dot colour (white halo around it) |
| `grid_dot_size` | 4-10 by picture size | dot diameter, picture px (1-40) |
| `grid_alpha` | 0.9 | dot opacity (0.05-1) |
| `grid_label_size` | 12-24 by picture size | label text px (6-64) |
| `grid_label_format` | `x,y` | `{x}`/`{y}` placeholders; plain `x`/`y` letters work too |
| `grid_label_bg_alpha` | 0.6 | black label background opacity |
| `grid_ticks` | true | half-size fainter dots every 1/4 step between points |

Labels sit to the lower-right of their dot and move to another side near
the right/bottom edge, so they never cover a dot or get cut off. The
result's `grid` gives `mode`, `step_x`/`step_y`, `origin`, `cols`/`rows`,
`label_format`, `ticks` (tick spacing, screen px) and a `hint`;
`labels_every` appears when a tight custom step labels only every n-th dot.
Example: `screen.capture grid_step=100`, `grid_cols=8`,
`grid_color="#00E0FF" grid_label_format="({x}, {y})"`, `grid="lines"`.

Owner commands: one JSON file per command in the commands folder
(menu item 10; `%LOCALAPPDATA%\MuseGadgetWin\commands`, or
`MUSEGADGET_COMMANDS_DIR`), named after the command (`backup.photos.json`)
with `description`, `exec` (absolute path; `.ps1`, `.bat`/`.cmd` and `.py`
run through their interpreter), `required`/`optional` and `timeout_ms`,
as in the official Linux SDK. Parameters arrive as JSON on stdin; a JSON
object on stdout is the result. Read at daemon start; bad files are
logged and skipped.

Guard (optional): `guard.json` in the state folder (`exec`, `commands`,
default `["system.run", "file.write", "code.run"]` or `["*"]`, `timeout_ms`, default
5000) runs your program before each listed command with
`{"command", "params"}` on stdin; exit 0 allows, anything else refuses
with its last output line as the reason. A guard that fails, times out
or is misconfigured refuses. `examples/` has one that blocks wiping
disks, deleting drive roots and system folders, killing critical system
processes and writing into system folders (against mistakes, not
deliberate evasion).

## Several Muse accounts on one PC

- Pair the main account as above, then each extra one with menu item 11 or `python .\winpair.py --random-addr --account work` (letters, digits, `-`, `_`), using that account's phone and SDK token. Its pairing lives in `accounts\NAME` in the state dir, with its own random identity.
- One daemon connects every paired account at start and they share commands, the guard, drop-in commands, the browser connection and updates. Restart the daemon to bring a new account online.
- Control: the account that runs a mouse/keyboard command (`input.*`, `ui.act`, `ui.window`, `routine.run`, `browser.input/navigate/dialog`, or its triggers' steps) holds control until 60 s after its last one; meanwhile other accounts' such commands are refused with the holder and seconds left, and their triggers skip their steps (`skipped` in `last_fires`). Captures, reading the UI and `system.run` are never held. The primary account takes control at once: set it with menu item 12 (saved as `primary.txt` in the state dir) or `--primary NAME` (wins over the file); otherwise main. A change to `primary.txt` applies within seconds without a restart (ignored while `--primary` is given). It changes only on this PC, never from Muse.
- A trigger's notify goes to the account that started it, or to the account `notify_account` names; update reports go to the primary. With several accounts `device.health` lists `accounts` (connected or not) and `control` (who holds it).
- Recent messages: every cross-account delivery by `message.send` or a trigger's `notify_account` (delivered, or failed on the spot: rate limited, target offline, refused, unknown account, Muse rejected it...) is noted in the daemon's memory only (at most 50, gone on restart, never written to a file or log), **never the message text**. `device.health` `recent_messages` lists the newest 10 (newest first): `from_account`/`from_label`, `to_account`/`to_label`, `time` (local, with offset, e.g. `2026-12-21T17:30:05+08:00`), `ok`, `via` (`message.send` or `notify_account`), and `error` when it failed. Each account card on the Windows Control Center's Accounts page and in the Android app shows a "最近消息" line under "最近命令": that account's latest sent or received message, who → whom · time · ok/failed (the Control Center reads it from the local status snapshot control-status.json, which holds only those fields, no text or error).
- Connection log (Windows, Linux, Android): every step of each account's connection is logged as `link[account] attempt N: step (detail)`, failures as `link[account] attempt N failed at step: reason (M in a row)`. Steps: token (device token refresh), api (Muse server lookup, with the address and direct or which proxy), vm, connect (address and proxy), handshake, register, online, then wait (seconds until the retry). `device.health` `link` gives each account's `step`, `detail`, `attempt`, `failures`, `last_error` (step and reason) and a one-line `text`. On Android the log also goes to logcat (`adb logcat -s MuseGadget`) and the status card shows that line under "connecting". A link.register left unanswered for 45 s now ends the session and reconnects (it used to stay connecting for ever). No token is ever logged.

## Linux

The same package; the program tells the system apart by itself. On Linux `system.run` is bash, plus `file.*`, `code.run`, `device.health`, `device.update`, several accounts, the proxy pool, the guard and drop-in commands; with an X11 desktop it also offers `ui.windows`, `ui.window`, `screen.capture`, `screen.ocr` (optional PaddleOCR, as on Windows), `screen.find_image` (template matching, same params and result as on Windows, no `background`), `input.mouse` and `input.keyboard` (any language), `browser.*` (Chrome/Chromium/Edge/Brave over DevTools; `browser.start` launches as the desktop user with `--force-renderer-accessibility`), `routine.*` (save and replay steps) and `app.start` (start a program by .desktop name or binary, or open a file/URL; returns and targets its window). `trigger.start` and `input.sequence` `expect` also take `element` (an AT-SPI element, same params as `ui.find`) and `text` (OCR, needs PaddleOCR); `screen.capture marks=true` boxes actionable controls from AT-SPI. Install the optional AT-SPI bindings to use `ui.tree`, `ui.find`, `ui.wait` and `ui.element_at` for controls/text exposed by apps, and `ui.act` to read (get_text), click, focus, replace (set_text/set_value), type into, invoke, toggle, select, expand/collapse, scroll_into_view or hover them; their refs also work in `input.sequence`/trigger steps. Run as root/systemd, the daemon finds the desktop user's D-Bus session by itself (`MUSEGADGET_DBUS_ADDRESS` overrides) and connects to AT-SPI as the desktop user (GTK3, Chromium and Firefox serve only their own user; `MUSEGADGET_DESKTOP_UID` sets the uid if it guesses wrong), switching the session's accessibility on (org.a11y.Status IsEnabled) on first use. Chromium/Brave/Chrome/Electron expose their pages and toolbars only when started with `--force-renderer-accessibility`; desktop programs must run on the same session bus as the daemon. When `ui.tree` finds no window at all it returns `reason: no_tree`, the registered programs as `apps`, and why; `input.sequence.observe` can report screen changes and newly exposed accessible text. The program finds the desktop in use and its cookie by itself, and programs `system.run` starts open on it; set `MUSEGADGET_DISPLAY` (e.g. `:10`) and `MUSEGADGET_XAUTHORITY` to pick one. Wayland screen control is still unsupported; without AT-SPI, text-reading commands return an install hint.

- Download `muse-gadget-linux.zip` from the Release (Linux files only: no .exe, PowerShell scripts or Zadig) and unpack it.
- Needs Python 3.10+, `python3-venv`, and Bluetooth LE (or the relay below). Optional AT-SPI on Ubuntu/Debian: `sudo apt install python3-pyatspi at-spi2-core gir1.2-atspi-2.0`. If the daemon uses an isolated `.venv`, create it with `--system-site-packages` so it can import the system binding; X11 screenshots and coordinate input work without AT-SPI.
- Runs as root like the official gadget; the menu raises itself with sudo: `bash muse-gadget.sh` — 1 pair (the adapter is borrowed from BlueZ through the kernel's HCI user channel and handed back after, no driver swap), 2 run in the foreground, 3 autostart (systemd system service, runs at boot without a login), 4 remove it, 5 toggle the daemon, 6 log, 7 drop-in folder, 8 pair another account, 9 primary account. The first run makes `.venv` in the program folder.
- State dir `/var/lib/muse-gadget` (root only; `MUSEGADGET_STATE_DIR` moves it), log `windaemon.log` there.
- Without the menu: `sudo .venv/bin/python winpair.py --random-addr` (the first adapter that is not busy; `--hci 1` picks the second), then `sudo .venv/bin/python windaemon.py`. Linux pairing sends HCI Reset first, clearing advertising/address state BlueZ left behind; `--no-reset` skips it.

### Linux + iPhone troubleshooting

When the iPhone does not list the device or drops right after connecting, capture an HCI log:

```
sudo systemctl stop bluetooth; sudo rfkill unblock bluetooth
sudo btmgmt -i hci0 info; hciconfig -a
# terminal A (btmon sees user-channel traffic)
sudo btmon -i hci0 -w /tmp/pair.snoop
# terminal B
sudo .venv/bin/python winpair.py --random-addr --force
btmon -r /tmp/pair.snoop | grep -nE "Status:|Disallowed|Connection Complete|Remote Connection Parameter|Disconnect|Reason|ATT:|SMP:"
```

Experiments: add `--ext-adv`; `--hci 1` for a USB adapter; forget the device on the iPhone and toggle Bluetooth. In `winpair.log` compare LE CONNECTED, MTU exchange, `LE Remote Conn Param Reply` and the DISCONNECTED reason with a working Windows log. "hciN is busy" means: `sudo systemctl stop bluetooth` first.

## Android phone

Turns an Android phone (7.0+, no root) into a device Muse controls: read the UI, tap, swipe, type, screenshots (11+), open apps, clipboard, `file.*`, `code.run`, triggers (element, window, pixel, change, foreground, notification, file); several accounts and the proxy pool as on the PC.

- Install `muse-gadget-android.apk` from the Release (32-bit armeabi-v7a devices: `muse-gadget-android-armv7.apk`, same features, Python 3.11; the Update card fetches the matching one); later, update from the app's Update card (checked twice a day, with a notification), or install over it: `adb install -r muse-gadget-android.apk`, adding `-s` when several devices are attached (an emulator such as BlueStacks plus a phone), e.g. `adb -s 127.0.0.1:5555 install -r muse-gadget-android.apk`. Every APK is signed with the same release key, so installing over keeps tokens and pairings; a rebuild under the same version number does not show on the Update card, so install over it, and `device.health`'s `build` names the commit installed.
- In the app, in order: 1 permissions (turn on the "Muse Gadget" accessibility service, battery unrestricted, optional all-files access and notifications); some manufacturers also require allowing auto-start and background activity in their own settings; 2 save the SDK token (fill an account name first for an extra account); 3 start pairing and add the device from the Muse app on another phone; 4 tap Start. It will attempt to come back online after a reboot.
- Pairing needs real Bluetooth (emulators and cloud phones cannot pair). To move a pairing over instead, tap "import pairing files" and pick `pairing.json` and `sdk_token` from the PC's state folder; it goes online after import. The app can also export the current account's pairing file and SDK token separately. These are sensitive credentials; save them only in a trusted location, and stop the old device before moving a pairing because one pairing can be online on only one device at a time.
- The account list shows each account's online state, primary/controller role and latest command; command history excludes arguments and results.
- The app distinguishes online, connecting, recovering, and blocked states. If the daemon stopped while auto-run is enabled, returning to the app triggers an immediate recovery attempt; a blocked start points to battery and manufacturer background settings. A watchdog also retries periodically, subject to system limits.
- Accessibility status distinguishes disabled from enabled-but-disconnected; its notification opens system settings. Android does not let the app silently re-enable accessibility, so turn it on manually. Network recovery triggers a reconnect attempt.
- If accessibility is disconnected, the app can request a user-approved screen-recording session for screenshots and pixel reads. This does not grant remote touch injection: taps, swipes, UI trees and keyboard still require accessibility. Secure windows may remain black.

## VPS / no Bluetooth

USB-passthrough a dongle into the VPS and pair directly (recommended).

### Advanced optional: Bluetooth relay (usually unnecessary)

Only if USB passthrough is impossible: run
`python .\hcibridge.py --listen 0.0.0.0:19355 --token <secret>`
on a local PC, then on the VPS
`python .\winpair.py --bridge <local-IP>:19355 --bridge-token <secret>`.
Keep the relay port off the public internet (Tailscale/WireGuard/SSH
tunnel); the token grants control of the radio.

## Stability and reports

- Reconnect: a link that had been up for 30 s or more reconnects about 1 s after it drops; one that never came up backs off 2, 4, 8… up to 60 s.
- A command never runs twice: when its result is lost, Muse sends the same invoke id again. The daemon keeps the results of the last 64 invokes (10 minutes) and answers a repeat with the earlier result instead of running it again (`input.*`, `app.start`, `system.run`); a repeat while the first still runs waits for that run.
- An interrupted device token renewal (network drop, process killed) does not lose the pairing: the renewal is journalled first (`.rotation.json`, token hash only), the rotated tokens are written atomically (temp file, fsync, replace, and on Linux a directory fsync) from the renewal's own thread the moment they arrive, and a stop waits up to 8 s for that. A renewal that got no answer is not sent again with the same token for 5 minutes, across restarts too, because the server accepts a token one renewal behind but not two; only two interrupted renewals in a row can require pairing again.
- Crash reports: when the daemon or one account's connection loop ends in an exception, its type and where it was raised (file:line in function; never its message, a path or a token) are recorded and sent once as the official `link.error_report` after the next successful registration, kept until a send succeeds. `device.health` shows it as `last_crash` (`sent`: whether Muse has it). A stop, a reboot or an update is not a crash. The Android app's Kotlin crashes are noted too and reported when the daemon next starts. `MUSEGADGET_ERROR_REPORT=0` turns this off.
- `device.diagnose`: a checklist (ok / warn / problem, each with a one-line fix) of every account's link, the proxy, the CA list, token renewal, the state folder, disk, recent crashes and stuck calls; on Android also accessibility, battery optimisation, notifications and screenshots. One run at a time; a second request gets the first one's answer.
- Compromised roots: when the CA list still holds `emSign ECC Root CA - G3` or `Comodo AAA Services root` (CVE-2026-144304), connections to Muse and its API leave them out and `device.diagnose` says so. The Android build moves to Chaquopy 17.2.0, whose CA list no longer has that root, and CI fails when a build packages one (`tools/check_ca_roots.py`).
- Android: with no proxy set in the app, the proxy set in Android (Wi-Fi or global) is used; tapping the self check twice no longer queues two runs.
- Report this device: on Android "健康自检 → 报告此设备", on a computer `python windaemon.py --report`. It shows the whole report first (no token, device id, IP address, account or host name), then opens the [device report](https://github.com/caichengle666/muse-gadget-hub/issues/new?template=device_report.yml) form filled in.
- Releases carry `SHA256SUMS`: `sha256sum -c SHA256SUMS --ignore-missing`.

## Troubleshooting

- Not listed: enable Allow community devices; dual-UUID rotating
  advertisement (default gadget profile) is required.
- "Firmware update needed": fixed UUID byte-order bug in old builds;
  use current code.
- `SDK token: none`: configure a token as above.
- CSR 0x12 event-mask error: automatic fallback included.

## Releasing (maintainers)

- Releases are built entirely by GitHub Actions: set `__version__` in `musegadget/__init__.py`, merge to main, then push the matching tag (`git tag v0.2.5 && git push origin v0.2.5`). The `Release` workflow runs the tests, builds the APK and the control center `Muse-Gadget-Gui.exe`, packs both zips and publishes the release; a tag that does not match the version fails. Running it by hand (Actions › Release › Run workflow) is a dry run that only uploads artifacts.
- `muse-gadget-windows.zip`: the Python package, PowerShell menu and scripts, `Muse-Gadget-Gui.exe` and `zadig.exe` (2.9, pinned sha256). `muse-gadget-linux.zip`: the same package without any Windows-only file. Rules: `tools/make_release.py`.
- The APK is signed with the release key from repository secrets `MUSE_KEYSTORE_BASE64` (base64 of the keystore), `MUSE_KEYSTORE_PASSWORD`, `MUSE_KEY_ALIAS`; it must be the key earlier APKs used, or phones cannot install the update over the old app. A tag without the key fails.
- **Always keep uploading `muse-gadget-windows.zip`**: clients up to 0.2.3 look only for that name (0.2.3 also takes `muse-gadget-hub.zip`). From 0.2.5 Windows updates only from the Windows zip and Linux prefers the Linux zip.

## Security

Your Muse gets full PowerShell execution as the logged-on user. Pair
only your own account, guard the SDK token and state dir
(`%LOCALAPPDATA%\MuseGadgetWin`). Community device, not verified by
Meta; use at your own risk.

## License

Apache-2.0; `musegadget/` vendored from
facebookincubator/muse-gadget-sdk. See LICENSE and NOTICE.
