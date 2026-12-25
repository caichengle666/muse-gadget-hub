# Muse Gadget for iOS（实验）

让 iPhone 自己变成 Muse 能控制的设备，不需要电脑或开发板。

English summary at the end.

## 需要

- iOS 17.4 或更新，已开启开发者模式（设置 › 隐私与安全性 › 开发者模式）。
- Wi-Fi。
- 一个回环 VPN，让 10.7.0.1 指回本机：LocalDevVPN，或 Shadowrocket（「Include Route 10.7.0.1/32」）、Loon 3.5.3+（IP Rewrite 插件）等。
- Sideloadly（用你的 Apple ID 签名安装）。
- Muse App 的 SDK 令牌（Muse App 设置 › 设备 › 开发者模式），或电脑 / 安卓版导出的 `pairing.json`。

## 安装

1. 从 Release 的 `ios-v*` 预发布下载 `MuseGadget-unsigned.ipa`。
2. 用 Sideloadly 签名并安装到手机。报 Fake2 / Anisette 错误时，用 Recover 重新下载 Anisette 数据，并先彻底关掉 Muse Gadget App 再安装。
3. 打开回环 VPN。

## 设置（App 首页按步骤）

1. **本机配对**：点「配对」，然后去「设置 › 隐私与安全性 › 开发者模式」，往下拉点「与 Muse Gadget 配对」，按 App 里显示的配对码完成配对。
2. **连接开发者服务**：点「连接」。
3. **挂载 DDI**：点挂载。卸载后截图、点按、打字都会停，要用时再挂载。
4. **添加账号**：点「添加账号」，填账号名（英文字母、数字、`-`、`_`），然后二选一：
   - 有电脑或安卓导出的 `pairing.json`：选「导入配对文件」（也可以从剪贴板导入）。
   - 没有：保存 SDK 令牌，点「蓝牙配对」，用另一台手机的 Muse App 添加设备，点出现的 MG-ios。
5. **Muse 上线**：打开「上线」，所有已配对的账号一起连上 Muse。
6. **中文打字（可选）**：要输入中文和 emoji 时点「开启」。iOS 18–26 要先打开「设置 › 开发者 › 启用 UI 自动化」；重启手机后第一次开启需要输入锁屏密码。开启后屏幕顶部显示「自动化正在运行」，同时按住两个音量键可以停止。

后台保活：上线后，定位权限选「始终允许」，锁屏才不会掉线。

## Muse 能做什么

- 截图（`screen.capture`，`skip_same=true` 画面没变时不传图）、文字识别（`screen.ocr`）、以图找图（`screen.find_image`）。
- 读界面控件并操作：`ui.tree` / `ui.find` / `ui.act` / `ui.wait` / `ui.windows`，以及读写系统弹窗的 `ui.alert`。
- 点按和手势（`input.touch`）：点按、双击、长按、滑动、拖动、双指缩放、多指手势，以及桌面多选（`drag_collect`）。
- 打字和按键（`input.keyboard`）：英文 / 数字随时可用；中文和 emoji 需要开启「中文打字」。`input.xctest` 可查看 / 开启 / 关闭中文打字，`idle_close_s` 设闲置自动关闭。
- 动作串和触发器：`input.sequence`、`trigger.start` / `trigger.stop` / `trigger.list`。
- App：`app.list` / `app.start`（也能打开链接和设置页）/ `app.stop` / `app.install` / `app.uninstall`。
- 模拟定位：`location.set` / `location.clear`。
- 设备信息：`device.health`、`device.info`、`device.log`。
- 剪贴板：`clipboard.get` / `clipboard.set`（只在 App 在前台时可用）。
- 多账号与账号间消息：`message.send`、`message.inbox`。

## 多个 Muse 账号

- 一台 iPhone 可以放多个 Muse 账号，每个账号有自己的配对和 SDK 令牌，上线后同时在线。删掉 App 重装后账号会自动恢复。
- 首页「账号」列出每个账号及其状态（主账号 / 辅助账号、是否在控制中、已配对 / 未配对、在线 / 离线）。
- **主账号**：点账号即设为主账号。删除主账号时下一个账号自动接任。
- **控制权**：同一时间只有一个账号能点按、打字、开关 App；用过的账号保持控制 60 秒，主账号可以直接接过来。截图、读界面不受限。
- **账号菜单（⋯）**：设为主账号、写备注（最多 32 字）、保存 / 更换 SDK 令牌、蓝牙配对 / 重新配对、导入配对或令牌文件、从剪贴板导入、导出配对 / 令牌文件、忘记配对（令牌保留）、删除账号（Muse 云端的设备记录要在 Muse App 里删）。
- **导入 / 导出**：文件和电脑版、安卓版通用。导出的文件在「文件 App › 我的 iPhone › Muse Gadget › 账号名」。配对导入到别的设备后，这里要「忘记配对」，两边不能同时用。导出的文件是登录凭据，用完删掉。
- **对话**：「对话」标签像群聊一样查看账号之间的消息，可按账号筛选、可清空。
- 运行记录在「工具 › 运行记录」。

## 中转

国内网络直连 Muse 不通时，在「Muse › 中转」填你自己部署的中转域名（只写域名，可带 `:端口`，留空直连官方）。部署方法见 [relay-worker](../relay-worker/README.md)。中转能看到 API 令牌，必须是你自己的。

## 已知限制

- **要解锁**：手机锁屏时只能操作锁屏界面，要操作 App 得先解锁。
- **系统密码要自己输**：锁屏密码、Apple ID 密码这类系统密码框，Muse 不代输。
- **剪贴板 / 粘贴**：iOS 只让前台 App 用剪贴板。Muse Gadget 在后台时 `clipboard.*` 会直接报错说明原因；英文 / 数字改为逐键输入（如果当前是中文输入法，会变成拼音候选，先切到英文键盘），中文请开启「中文打字」。
- **没有选中输入框时不打字**：会返回 `reason=no_focus`，先点一下输入框。打完字后屏幕键盘可能有十几秒不弹出，属正常现象。
- **自动化提示**：开启中文打字后屏幕会一直显示「自动化正在运行」（系统强制，截图里看不到）。下线时会自动关闭；再上线后第一次打中文会自动重新开启。
- **后台保活**：只用粗略定位（不用 GPS，不存不传），上线或配对时开，下线就停；「设置 › 后台 › 离线也常驻」默认关。不占用声音和麦克风，通话不受影响。上划关掉 App 或重启手机后要重新打开一次 App。
- **配对入口消失是正常的**：配对后，「开发者模式」里不再出现「与 Muse Gadget 配对」，手机的配对设备列表里也可能看不到 Muse Gadget，不影响使用。本机配对丢了，到「工具 › 配对 › 重新配对（本机）」重新配。
- **没有** `system.run`、文件操作、`routine.*`、触发器通知、自定义命令和拦截规则；不支持代理（可用中转）。
- **更新**：重新用 Sideloadly 侧载新版 ipa。

## 许可

第三方许可见 [NOTICE](NOTICE)。

---

## English summary

Turns the iPhone into a Muse gadget that controls itself, no computer needed.

- **Needs:** iOS 17.4+, Developer Mode, Wi-Fi, a loopback VPN for 10.7.0.1 (LocalDevVPN, Shadowrocket "Include Route 10.7.0.1/32", Loon 3.5.3+ IP Rewrite), Sideloadly, and an SDK token or a `pairing.json` exported by the PC or Android hub.
- **Install:** download `MuseGadget-unsigned.ipa` from an `ios-v*` pre-release and sign it with Sideloadly.
- **Setup (home screen steps):** pair on device (Settings › Privacy & Security › Developer Mode › "Pair with Muse Gadget", use the code the app shows), connect developer services, mount the DDI, add an account (import `pairing.json`, or save the token and pair over Bluetooth as MG-ios from the Muse app on another phone), go online. Optional: turn on Chinese typing (iOS 18–26: Settings › Developer › Enable UI Automation first; hold both volume buttons to stop). Set location permission to "Always" so it stays online when locked.
- **Muse can:** take screenshots, read text and find images, read and act on UI controls and system alerts, tap and gesture (incl. pinch, multi-finger, home-screen multi-select), type (Chinese with Chinese typing on), run action sequences and triggers, list / open / stop / install / uninstall apps and open links, simulate location, read device info and logs, use the clipboard while in front, and message between accounts.
- **Several Muse accounts**, a primary account and a 60 s control lock, notes, import / export through the Files app (same files as the PC and Android hubs), and a chat view.
- **Relay:** Muse › 中转 takes your own relay domain (see `relay-worker/`).
- **Known limits:** unlock the phone first; you type system passwords yourself; the clipboard works only while the app is in front; no shell, file commands, routines, custom commands or proxy; reopen the app after a swipe-kill or reboot; update by sideloading the new ipa.

Third-party notices: [NOTICE](NOTICE).
