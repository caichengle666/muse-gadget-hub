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
