# Muse Gadget for iOS (experimental)

Lets the iPhone control itself through its own developer services, so Muse can
operate it without a board or a computer.

Needs: iOS 17.4+ (built for iOS 27), Developer Mode on, Wi-Fi, and a loopback
VPN that reflects 10.7.0.1 (LocalDevVPN, Shadowrocket "Include Route
10.7.0.1/32", Loon 3.5.3+ IP Rewrite plugin...).

This build: pair with the phone, connect, mount the Developer Disk Image, then import a
pairing.json (exported by the PC or Android hub), or pair a new device over Bluetooth
(advertises MG-ios; add it in the Muse app on another phone), and go online: Muse gets
screen.capture, input.touch, input.keyboard, clipboard.*, device.health, and
ui.tree / ui.find / ui.act / ui.wait / ui.windows (accessibility tree through WebDriverAgent:
install a WebDriverAgentRunner *.xctrunner signed with the same Apple ID; the app starts it over
XCTest), screen.ocr (Apple Vision), screen.find_image, input.sequence, trigger.start/stop/list,
app.list / app.start / app.stop / app.install / app.uninstall, location.set / location.clear,
device.log and device.info.

Relay (中转): Muse › 中转 takes your own relay domain, like the PC hub's relay.txt: the API goes to
https://<relay>/api and https://<relay>/hatch-api, Noise to wss://<relay>/v1/noise (still end to end).

Background: coarse location updates (3 km, no GPS, "Always" permission) keep the app alive while Muse is online or pairing, and stop when it goes offline (going offline also ends automation mode and its banner; the next Chinese typing destroys the old XCTest session and builds a new one, no app restart); "离线也常驻" (off by default) keeps them on while offline. No silent audio (removed 2026-12-25 to save battery), so calls and the microphone are never touched. It does not survive a swipe-kill or a reboot; open the app once after either.

Build: CI (.github/workflows/ios.yml) makes MuseGadget-unsigned.ipa; sign it
with Sideloadly. ios/bridge is the Rust side (idevice, vendored in ios/bridge/vendor/idevice with XCUITestService::run_on_rsd added), ios/App the SwiftUI app,
ios/project.yml the XcodeGen project.

## 稳定性 / Robustness

- 断线重连：已上线的连接断开后约 1 秒重连；连不上的按 2、4、8…最多 30 秒退避。
- 同一条指令不会执行两次：Muse 因为结果丢失而用同一个编号重发时，App 记得最近 64 条（10 分钟内）的结果，直接回上次的结果；第一次还在执行时等它做完再回。点按、打字、启动 App 都不会重复。
- 刷新令牌：先在 `rotation.json` 记下（只有令牌哈希），没收到回答（断网、App 被杀）时 5 分钟内不再用同一个令牌刷新，因为服务器只认落后一次的旧令牌；网络连不上就退避重试；被拒（401）连续 3 次且超过 10 分钟才提示重新导入配对。以前任何一次刷新失败都会停止连接。
- 桥接库的 webpki-roots 在 CI 里检查，不能含被泄露的 `emSign ECC Root CA - G3`（CVE-2026-144304）；1.0.12 不含。

- Reconnects about 1 s after an online link drops; a link that never came up backs off 2, 4, 8… up to 30 s.
- A command never runs twice: when Muse resends an invoke id because its result got lost, the last 64 results (10 minutes) answer it; a repeat while the first still runs waits for it.
- Token refresh is journalled in `rotation.json` (token hash only). One that got no answer (network drop, app killed) is not sent again with the same token for 5 minutes, as the server accepts a token one refresh behind but not two; a network failure backs off and retries; only 3 refusals (401) in a row over 10 minutes ask to import the pairing again. Before, any failed refresh stopped the connection.
- CI checks that the bridge's webpki-roots holds no compromised root (`emSign ECC Root CA - G3`, CVE-2026-144304); 1.0.12 does not.

## 多账号 / Several Muse accounts（同安卓）

- **一台 iPhone 放多个 Muse 账号**：首页「账号」列出每个账号（显示 Muse 的名字，重名时加 1、2…；没有就显示账号 ID），下面一行是「主账号 / 辅助账号 · 控制中 N s · 已配对 / 未配对 · 有令牌 / 缺令牌」，右边是在线 / 离线标签。每个账号有自己的配对和 SDK 令牌，存在 `Application Support/accounts/<账号名>/`（pairing.json、sdk_token、rotation.json、inbox.json、muse.json），同时也存进钥匙串（每个账号一份，删 App 重装后自动恢复）。打开「上线」后所有已配对账号同时连 Muse。
- **从旧版本升级**：原来唯一的配对自动变成账号 `main`（主账号），不用重新导入。本机开发者配对（rp_pairing.plist）是整台手机共用的，不分账号。
- **主账号**：点账号即设为主账号（存在 `primary.txt`）。删除或忘记主账号时，下一个已配对账号自动接任。
- **控制锁**：同一时间只有一个账号能点按、打字、开关 App（input.touch / input.keyboard / input.sequence / ui.act / app.* / clipboard.set / location.*）。用过的账号保持控制 60 秒，别的账号这期间被拒（返回持有者和剩余秒数）；主账号可以直接接过来。只有一个账号时不检查。触发器的步骤按启动它的账号算。读屏、截图不受限。
- **备注**：每个账号最多 32 个字（`notes.json`），只在本机显示。
- **账号菜单（⋯）**：设为主账号、写备注、保存/更换 SDK 令牌、蓝牙配对 / 重新配对（Muse 页的蓝牙配对填上账号名，成功后才替换旧配对）、导入配对或令牌文件、从剪贴板导入、导出配对文件、导出令牌文件、忘记配对（令牌保留）、删除账号（配对、令牌、备注、钥匙串都删；Muse 云端的设备记录要在 Muse App 里删）。
- **导入 / 导出**：文件格式和电脑版、安卓一样：`pairing.json`（JSON，含 access_token_saved_at，旧令牌不会覆盖新令牌，除非你选「仍然导入」）和 `sdk_token`（一行 mgst_ 令牌）。导出写到「文件 App › 我的 iPhone › Muse Gadget › <账号名>/」。配对导入到别的设备后，这里要「忘记配对」，两边不能同时用。导出的文件是登录凭据，用完删掉。
- **账号间发消息**：`message.send`（to_account 用账号 ID 或显示的名字，text，可选 chat）以当前账号身份给另一个账号的 Muse 发一条聊天消息，带上发送者；同一对账号每 5 秒最多 1 条、每小时最多 60 条；对方要在线。`message.inbox` 查看 / 设置 / 清除默认会话（只能改自己的，可以看别人的）。iOS 的 trigger.start 没有 notify 选项，所以没有 notify_account。
- **「对话」页**：像群聊一样看账号之间的消息：先是会话列表（「全部」和每一对账号「龙王 ⇄ 小弟」，最后一条、时间、未读数），点进去是聊天记录（最新在最下面，头像用账号名第一个字和固定颜色，名字旁标主账号 / 辅助账号，气泡下面是「→ 接收方」、时间、✓ 送达 / ✗ 失败原因），「全部」里可以按账号筛选；右上角「清空」。记录存在 `ai-chat.json`，最多 200 条，重启还在。首页账号下面有一行最新消息，点了跳到「对话」。`device.health` 里有 `recent_messages`（谁发给谁、时间、成功与否，不含正文）和多账号时的 `accounts` / `control`。
- 运行记录移到了「工具 › 运行记录」（底部标签超过 5 个 iOS 会收进「更多」）。

- Several Muse accounts on one iPhone, each with its own pairing.json and SDK token (folder + Keychain item per account), all online at once; the old single pairing becomes account `main`. Primary account (primary.txt), a control lock (one account drives touch/keys at a time, 60 s hold, primary preempts), notes (≤32 chars), per-account BLE pairing / re-pairing, import/export in the hubs' formats through the Files app, delete / forget. `message.send` / `message.inbox` between accounts (1 per 5 s, 60/hour per pair), the 对话 tab (Telegram-style threads), ai-chat.json (newest 200), and `recent_messages` in device.health.

## 已知限制 / Known limits（2026-12-23 实测）

- **要解锁状态**：手机锁屏时进不了桌面，点按、读控件树都只能在锁屏界面上；要操作 App 得先解锁。
- **密码要本人输**：锁屏密码、Apple ID 密码这类系统密码框，Muse 不代输，需要你自己输入。
- **没装 WebDriverAgent 时**：点按走 HID（touchscreen surface），控件树走 App 内置读取（XCTest from DDI），已能读到前台 App（例如「设置」）。
- **键盘打字 / 剪贴板**：iOS 只让在前台的 App 读写剪贴板，Muse 操作别的 App 时 Muse Gadget 在后台，粘贴打字会落空。所以在后台时英文/数字自动改成逐键输入（中文输入法下会变拼音候选，先切英文键盘），中文和 emoji 由 App 自己的 XCTest 打字，不用装 WebDriverAgent。首页第 5 步「中文打字」点「开启」：iOS 18–26 要先打开「设置 › 开发者 › 启用 UI 自动化」；重启手机后第一次开启会要输入锁屏密码；开启后屏幕显示「自动化正在运行」（系统强制，截图里看不到），同时按住两个音量键可停止。DDI 没挂会自动挂；会话因锁屏、断网失效会自动重开；打字超时不重发（可能已输入）；打完不再读回输入框，结果里的 `keyboard_before/after`、`field_before` 说明键盘和输入框的情况。英文在自动化已开时也走 XCTest（不受中文输入法影响），否则按键逐个输入。读控件树不需要开自动化，单次读取默认最多等 10 秒（桌面 SpringBoard 15 秒，`ui.tree timeout_ms` 可调）。`input.xctest` 可查看/开启/关闭，`idle_close_s` 设闲置自动关闭（默认不关）。装了 WebDriverAgent 时它只作最后备用；`clipboard.set/get` 在后台会直接报这个原因，不再假装成功。
- **后台保活只用定位（2026-12-25）**：上线或配对时开启粗略定位（3 公里，不用 GPS，不存不传），下线就停，省电；定位权限要选「始终允许」，锁屏才不掉。「设置 › 后台 › 离线也常驻」默认关。去掉了静音播放（太耗电），不再占声音会话和麦克风，通话不受影响。`device.health` 里看 `location_keepalive`、`location_permission`。下线时同时关掉自动化（「自动化正在运行」提示消失）；再上线后第一次打中文会自动重建 XCTest 会话（旧会话先销毁，`input.xctest` 的 `session_rebuilds` 计数），不用重开 App；重建失败才会报 session_dead。
- **点按/打字的屏幕会话只在操作时开（同 Pinky）**：iOS 只在开着一条屏幕会话（像 iPhone 镜像）时接受注入的点按和按键。现在第一下操作时才开，会话里只用一个 HID 连接和一个虚拟键盘，每秒回 RTCP 接收报告让手机认为会话还有效，最后一次操作 15 秒后关掉（`input.hid_config` 的 idle_close_ms / max_age_s 可调）。以前一直开着、每次重建连接和键盘、不回 RTCP，旧会话会悄悄失效导致点按/打字返回成功却没反应，也更耗电，还会占麦克风和摄像头。每批操作第一下多等约 0.6 秒；打过字后 15 秒内屏幕键盘可能不弹出（系统以为接了实体键盘）。
- **配对入口**：配对后 App 不再广播，所以设置 › 开发者模式里不会再出现「与 Muse Gadget 配对」，手机「配对设备」里也可能不列 Muse Gadget，这是正常的，连接和控制不受影响。配对丢了在「工具 › 配对 › 重新配对（本机）」重新配。
- **控件树更快（2026-12-25）**：手机只走 30 层（`ui.tree depth` 可调，结果带 `depth`、`read_ms`），屏幕外的子树不展开，长列表里看得见的行不再被截掉；每次无障碍请求 5 秒超时；前台 App 用 pid 一次查到；`waitForQuiescence…` 这类等待全部关掉。
- **打字更稳**：第一个字单独发并停 0.5 秒，其余 12 字/秒（`type_cps` 可调）；打之前先查有没有键盘或选中的输入框，没有就不发（`reason=no_focus`）；结果带 `field_before`、`keyboard_before/after`，键盘被收起时 `keyboard_dismissed=true` 并提醒截图确认。
- **手势**：按时间表发报文，时长和请求一致；中途出错会抬指；双击在同一会话里 80 ms 间隔；上下滑动停住 120 ms 再抬（不甩），左右滑动是 180 ms 快速甩动，桌面翻页更快（`fling` 可改）；新增 `pinch`（双指缩放）、`drag_collect`（按住一个图标、另一指点其他图标叠上去再一起拖走，即桌面多选）、`multi`（自定义最多 5 指）。
- **其他**：截图复用 DVT 连接，`screen.capture skip_same=true` 画面没变时不传图；后台时 `app.start uri=` 经 XCTest 打开任何链接；新增 `ui.alert`（读系统/App 弹窗，accept / dismiss / button=）；锁屏状态改读 SpringBoard 的 lockstate，没设密码的手机也准。
- **安装（Sideloadly）**：Fake2 / Anisette 报错崩溃时，用 Recover 重新下载 Anisette 数据，并先彻底关掉 Muse Gadget App 再安装。

## Credits / 参考

Input timing (HID timestamps in 24 MHz mach ticks), typing through a registered
virtual keyboard instead of Indigo key events, keeping one display stream up for
the whole session (and reading it), the lock state from lockdown's
`PasswordProtected`, and the LocalDevVPN address check follow what
[Pinky](https://github.com/DIYgod/pinky) (Apache-2.0, DIYgod) found and documents
in `internal/driver/ios` and `docs/notes/iphone-app.md`. No Pinky code is copied;
the behaviour is reimplemented on idevice.

触摸时间戳单位、虚拟键盘打字、整段会话保持一条显示流、锁屏状态、LocalDevVPN 地址检查，
参考了 Pinky（Apache-2.0）的实测结论，代码为在 idevice 上重新实现。

The snapshot depth limit (XCAXClient_iOS defaultParameters maxDepth), the
accessibility request timeout (_setAXTimeout), the front app from
activeApplications + _XCT_requestBundleIDForPID, opening links through
openDefaultApplicationForURL, the quiescence waits switched off and the
SpringBoard lockstate notification follow
[WebDriverAgent](https://github.com/appium/WebDriverAgent) (BSD-3-Clause,
Facebook / Appium); see NOTICE.

控件树限深度、无障碍请求超时、用 pid 找前台 App、经 XCTest 打开链接、关闭等空闲、锁屏状态，
参照 WebDriverAgent（BSD-3-Clause）的做法实现。
