# Muse Gadget for iOS (experimental)

Lets the iPhone control itself through its own developer services, so Muse can
operate it without a board or a computer.

Needs: iOS 17.4+ (built for iOS 27), Developer Mode on, Wi-Fi, and a loopback
VPN that reflects 10.7.0.1 (LocalDevVPN, Shadowrocket "Include Route
10.7.0.1/32", Loon 3.5.3+ IP Rewrite plugin...).

Step 1 (this build): pair, connect, mount the Developer Disk Image, screenshot,
tap, swipe, Home, typing. The Muse link comes next.

Build: CI (.github/workflows/ios.yml) makes MuseGadget-unsigned.ipa; sign it
with Sideloadly. ios/bridge is the Rust side (idevice), ios/App the SwiftUI app,
ios/project.yml the XcodeGen project.
