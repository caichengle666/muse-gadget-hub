# iOS 平台开发文档

## 结构
- `App/Sources/`（SwiftUI）：`MuseGadgetApp.swift` 入口；`Commands.swift`/`CommandsMore.swift` 命令与 `static let guide`；`Automation.swift`、`MGXCT.h/.m` 走 XCTest 自动化（触摸、多指、按键、中文打字）；`ActionOutcome.swift` 三态结果；`HumanInput.swift` 人类输入近似；`Guard.swift` 拦截；`Proxy.swift` 代理；`ShotGrid.swift` 截图网格；`Accounts*.swift` 多账号；`ChatLog.swift` 对话页；`KeepAlive.swift`、`PortFinder.swift`、`PairingVault.swift`、`Bridge.swift`（调 Rust 桥）。
- `bridge/`：Rust 静态库（连接、配对、协议）。
- `project.yml`：xcodegen 工程定义。

## 构建
- CI：`.github/workflows/ios.yml`，xcodegen + xcodebuild 出未签名 IPA（另出 WebDriverAgent IPA）。
- 直接用 Intel runner：`POST actions/workflows/ios.yml/dispatches {"ref":"main"}`。卡在 Build the app 超过 10 分钟就取消重跑（正常约 4 分钟）。
- 下载产物后检查 `Payload/MuseGadget.app/MuseGadget` 存在、Info.plist 版本正确。
- 版本：`ios-v0.1.x`（MARKETING_VERSION 不能带 rc），预发布手动建 release 上传 IPA；移动 tag 会触发 tag 构建。
- 沙盒无 swiftc/cargo，只能靠 CI 编译。

## Swift 规则（避免 CI 编译失败或卡死）
- 不写带闭包的复杂字面量（类型检查超时）；`await` 不放进 `||`/`&&`，从 `??` 里拆出来；actor 里不同步调 @MainActor。
- XCTest 绝不在主线程同步调用（回复走主 runloop 会卡死）；XCTRunnerDaemonSession 每进程只能 initiate 一次。
- 中文打字：空闲 90 秒自动停（`idle_close_s`），需要时自动重开；要密码时返回 `not_sent automation_needs_user`。

## 关键约定
- `device.guide` ≤2048 字节（`tests/test_ios_guide_size.py`）。
- 错误文本带 `[outcome <state>: <reason>]`；未知/失效 ref → `ref_stale`。
- 动作不加确认等待。指示器（功能五）iOS 暂未做。
- 不经确认不启用 Muse 键盘扩展。
- 许可：Poki（AGPL）、TouchSynthesis 只借思路不抄；iCTRL、Maestro、WDA 已署名（见 `NOTICE`）。

## 真机验证
- `docs/VERIFY-outcome-human-ios.md`。
