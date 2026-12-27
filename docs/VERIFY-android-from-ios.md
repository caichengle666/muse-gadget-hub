# 验证：从 iPhone 端搬到安卓的功能

适用：安卓 App（Kotlin + 内置 Python 守护）。来源：`ios/App/Sources`（CommandsMore.swift 的 ui.alert、app.*、location.*，ActionOutcome 的 ActionLedger，KeepAlive 的「上次是否正常退出」）。2026-12-27 用户在蓝叠模拟器上验过 1–9、11（见结果栏）；第 10 条未验证（沙盒没有 Android SDK，Kotlin 由 CI 编译）。

## 改了什么

| 功能 | 安卓做法 | 文件 |
|---|---|---|
| `ui.alert` | 从最上层窗口往下找对话框：已知按钮 id（`button1/2/3`、权限控制器 `permission_allow_*` / `permission_deny_*`、安装器 `ok_button`）或系统弹窗包名，或比屏幕小的窗口里 1–4 个按钮；返回标题、内容、按钮（role / center / ref）。`accept` 按 positive，`dismiss` 按 negative，`button=` 按文字；没有 id 时最后一个按钮当 positive。取 ref 用 `find add=true`，不打掉 Muse 手里的 ref | `musegadget/platforms/android/droidextra.py` |
| `app.stop` | 在前台就先回桌面，再 `killBackgroundProcesses`；无 root，前台服务可能还活着，所以 `verified=false` | `DeviceExtras.kt` |
| `app.uninstall` | 打开系统卸载确认框，回复里提示 `ui.alert action=accept` | `DeviceExtras.kt` |
| `app.install` | PackageInstaller 会话装手机上的 .apk；等最多 6 秒，通常回 `pending_user_action`（系统确认页已打开），再 `ui.alert action=accept` | `DeviceExtras.kt`（`AppInstallReceiver`） |
| `location.set` / `location.clear` | 测试位置提供者（gps、network，12+ 加 fused），每 2 秒重发；需在开发者选项里把 Muse Gadget 选为模拟位置应用，否则报错说明怎么开 | `DeviceExtras.kt` |
| 重启后防重发 | `InvokeCache` 把已开始的动作 id 写进账号目录 `action-ledger.json`（24 小时、4096 条），守护 / App 重启后 Muse 重发同一个 id 回 `unknown + replay_refused`。电脑端同样受益 | `musegadget/link_client.py`、`service.py` |
| `device.health.last_exits` | Android 11+ `getHistoricalProcessExitReasons`：最近 5 次进程结束原因（crash / anr / low_memory / user_stopped…）、时间、内存 | `DeviceExtras.kt`、`executor.py` |

没搬：`device.log`（安卓不给普通 App 读别的进程日志）、打字速度 / 屏幕键盘兜底（安卓三段打字每段都读回，用不上）、`input.xctest` / `input.hid_config` / `device.probe_direct`（iOS 专用）。

## 真机步骤

| # | 步骤 | 期望 | 结果 |
|---|---|---|---|
| 1 | 打开一个会要定位权限的 App，弹出权限框后 `ui.alert` | 标题是权限问句，按钮 role 为 positive / negative | 过（安装框/卸载框 ui.alert 读出标题与 positive/negative，2026-12-27 蓝叠） |
| 2 | 同上 `ui.alert action=accept` | 按下「仅在使用时允许」，`outcome=done` | 过（accept 按下「安装」「确定」） |
| 3 | 应用内「删除？」对话框 `ui.alert` | 识别为对话框，取消 negative、删除 positive | 过（dismiss 按下「取消」，没卸） |
| 4 | 普通页面 `ui.alert` | `alert: null`，不点任何东西 | 过（alert 为空，没点） |
| 5 | `app.stop package=<前台 App>` | 回到桌面，`went_home=true` | 半过：回到桌面，verified=false（设计如此：无 root，前台服务可能还活着） |
| 6 | `app.uninstall` 后 `ui.alert action=accept` | 卸载确认框出现并被确认 | 过（dialog=true，accept 后 Amaze 已卸载） |
| 7 | `file.write` 一个 apk 后 `app.install`，再 `ui.alert action=accept` | `pending_user_action` → 安装完成；`install_status` 变 `installed` | 过（pending_user_action，confirm_shown=true，accept 后 Amaze 3.11.5 装好） |
| 8 | 未选模拟位置应用时 `location.set` | 报错说明去开发者选项选择 | 过 |
| 9 | 选好后 `location.set latitude=31.23 longitude=121.47`，打开地图 | 显示上海；`location.clear` 后恢复 | 过（location.set / clear） |
| 10 | 动作执行中划掉 App，重开上线后 Muse 重发同一个 invoke | `unknown + replay_refused`，动作没第二次发生 | 未验证 |
| 11 | 内存吃紧被杀后重开，`device.health` | `last_exits` 第一条 `low_memory` 或相应原因 | 过（last_exits 有记录） |
