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

Background: "后台常驻" (on by default) keeps the app alive with a silent mixed audio loop, resuming it after calls, Siri or other audio apps. It does not survive a swipe-kill or a reboot; open the app once after either.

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

## 已知限制 / Known limits（2026-12-23 实测）

- **要解锁状态**：手机锁屏时进不了桌面，点按、读控件树都只能在锁屏界面上；要操作 App 得先解锁。
- **密码要本人输**：锁屏密码、Apple ID 密码这类系统密码框，Muse 不代输，需要你自己输入。
- **没装 WebDriverAgent 时**：点按走 HID（touchscreen surface），控件树走 App 内置读取（XCTest from DDI），已能读到前台 App（例如「设置」）。
- **键盘打字 / 剪贴板**：iOS 只让在前台的 App 读写剪贴板，Muse 操作别的 App 时 Muse Gadget 在后台，粘贴打字会落空。所以在后台时英文/数字自动改成逐键输入（中文输入法下会变拼音候选，先切英文键盘），中文和 emoji 由 App 自己的 XCTest 打字，不用装 WebDriverAgent。首页第 5 步「中文打字」点「开启」：iOS 18–26 要先打开「设置 › 开发者 › 启用 UI 自动化」；重启手机后第一次开启会要输入锁屏密码；开启后屏幕显示「自动化正在运行」（系统强制，截图里看不到），同时按住两个音量键可停止。DDI 没挂会自动挂；会话因锁屏、断网失效会自动重开；打字超时不重发（可能已输入），打完会读回输入框确认。英文在自动化已开时也走 XCTest（不受中文输入法影响），否则按键逐个输入。读控件树不需要开自动化，单次读取最长 6 秒，卡住的 App 不再反复读。`input.xctest` 可查看/开启/关闭，`idle_close_s` 设闲置自动关闭（默认不关）。装了 WebDriverAgent 时它只作最后备用；`clipboard.set/get` 在后台会直接报这个原因，不再假装成功。
- **定位保活默认开**：首次启动会请求定位权限，选「始终允许」锁屏后更稳；不想要可在「设置」页关掉。
- **点按/打字的屏幕会话只在操作时开（同 Pinky）**：iOS 只在开着一条屏幕会话（像 iPhone 镜像）时接受注入的点按和按键。现在第一下操作时才开，会话里只用一个 HID 连接和一个虚拟键盘，每秒回 RTCP 接收报告让手机认为会话还有效，最后一次操作 15 秒后关掉（`input.hid_config` 的 idle_close_ms / max_age_s 可调）。以前一直开着、每次重建连接和键盘、不回 RTCP，旧会话会悄悄失效导致点按/打字返回成功却没反应，也更耗电，还会占麦克风和摄像头。每批操作第一下多等约 0.6 秒；打过字后 15 秒内屏幕键盘可能不弹出（系统以为接了实体键盘）。
- **不和通话抢麦克风**：定位是「始终允许」时只用定位保活，不播静音、不占声音会话；否则才用静音保活，而且微信语音/视频、电话、录音等别的 App 占用声音时会立刻让出、不在通话中重新抢回，结束后再恢复。以前的版本会每 20 秒重新激活声音会话，可能导致通话时麦克风、摄像头异常。
- **配对入口**：配对后 App 不再广播，所以设置 › 开发者模式里不会再出现「与 Muse Gadget 配对」，手机「配对设备」里也可能不列 Muse Gadget，这是正常的，连接和控制不受影响。配对丢了在「工具 › 配对 › 重新配对（本机）」重新配。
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
