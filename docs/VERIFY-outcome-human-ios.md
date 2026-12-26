# 验证：动作结果三态（outcome）与人类干扰感知 —— iPhone（Muse Gadget iOS 0.1.8）

本文只写 iPhone 部分；电脑 / 安卓见 `docs/VERIFY-outcome-human.md`。
所有「结果」栏都是 **未验证**：CI 只证明能编译出 IPA，没有在真 iPhone 上跑过下面的步骤。

## 功能一：动作结果三态 outcome

### 设计要点

- **一个出口**：Muse 发来的动作命令（`input.touch`、`input.keyboard`、`input.sequence`、`ui.act`、`app.start` / `app.stop` / `app.install` / `app.uninstall`、`clipboard.set`、`location.set` / `location.clear`）全部经过 `Accounts.run` → `ActionOutcome.wrap`（`ios/App/Sources/ActionOutcome.swift`），在这里给回复加 `outcome` / `outcome_reason` / `outcome_detail`。命令内部任何 `return` 都绕不过它，所以没有缺 outcome 的动作路径。成功时三个字段同时放在顶层和 `payload` 里，失败时放在顶层（和原来的 `reason` 一样）。原有字段一个没改。
- **发没发出去靠「发送记录」(ActionTrace)**，不靠猜：每个动作在一个新的 trace 下执行（task-local，随 `Bridge.run` 带到 GCD 工作线程）。会碰到手机的地方在发送时打标记：
  - 桥的输入调用（`Bridge.tap/drag/holdDrag/doubleTap/strokes/button/type/key`、`appLaunch/appKill/appUninstall/install`，统一走 `Bridge.action`）：成功一定算发出；失败时按 Rust 桥的错误前缀区分——`touch:` / `button:` / `key:`（报告已经在发送途中）或 panic 算「可能已发」，连隧道 / 开屏幕会话 / 连 HID 服务这类发送前的错误算「没发」；App 的安装 / 启动 / 结束 / 卸载请求一旦到了手机的服务，报错也算「可能已发」。
  - WebDriverAgent 的点按 / 打字 POST、XCTest 的锁屏键、XCTest 打开链接，在发出前打标记。
- **判定**（`ActionOutcome.stamp`）：
  - 成功：读回已确认的（XCTest 打字后读回输入框 `verified=true`、锁屏后 SpringBoard 报 `locked=true`、剪贴板 changeCount 和读回）→ `done` + `confirmed`；其余没有现成确认的 → `done` + `sent`。读回输入框没看到文字（`verified=false`）→ `unknown` + `not_verified`。
  - 已有的原因码直接映射：`guard` / `busy` / `no_focus` / `stale`（改名 `ref_stale`）/ `control_held`（另一个账号在控制）/ `human_interference` → `not_sent`；`typing_timeout` / `partial` / `field_dropped_focus` / `phone_timeout`（命令在 Muse 超时前先回复）/ `not_locked` / `replay_refused` → `unknown`；XCTest 打字已发出但没回应 → `unknown` + `confirm_timeout`。
  - 其他失败：trace 上有发送标记 → `unknown`（`send_error` 或原 reason），没有 → `not_sent`（参数错、找不到 App、没截过图等，都在发送前返回，无副作用）。同一命令前半已经发出、后半被拒（如 `ui.act set_text` 点了输入框后打字被拒）也算 `unknown`，不会报 `not_sent`。
- **不拖慢**：不为了确认加任何等待、截图、XCTest / 无障碍读取；只用命令原来就做的检查。
- **input.sequence**：每一步（每次 repeat）在自己的 trace 下执行并单独判定，`payload.steps` 列出每步 `outcome`；第一步不是 `done` 就停下，后面的步骤标 `not_sent` + `not_run`。整批：有 `unknown` 就 `unknown`，否则停下的就是 `not_sent`（`outcome_detail` 写停在第几步），全部完成才 `done`。`expect` 没等到算该步 `not_sent` + `expect_not_met`。`ok` / `completed` / `stopped_at` / `error` 含义不变。trigger 的 steps 用同一套。
- **不重放**：
  - Rust 桥：动作调用用 `tunnel(repeatable: false)`，只有在「请求还没到手机」的错误（连不上 10.7.0.1、ServiceNotFound、RSD 握手等）时才重连再试一次；发送途中的错误（Broken pipe、超时……）从不重试。手势中途失败会抬起手指再报错。
  - Muse 连接：同一个 invoke id 重发时，App 运行期间由 InvokeCache 回上次结果或等正在执行的那次（原有）；新增 `ActionLedger`（UserDefaults，10 分钟、64 条）记下已开始的动作 id——App 重启后 Muse 再发同一个 id，直接回 `unknown` + `replay_refused`，不执行。

### 真机验证步骤

| # | 步骤 | 期望 | 结果 |
|---|------|------|------|
| 1 | `screen.capture` 后 `input.touch x=.. y=..`（WDA 没开，走 HID） | `outcome=done`，`outcome_reason=sent` | 未验证 |
| 2 | 不截图直接 `input.touch x=10 y=10`（新装的 App，`imageSize` 为 0） | `not_sent`，没有任何点按 | 未验证 |
| 3 | `ui.find` 拿到 ref，滑动列表让它移动，再 `ui.act ref=N` | `not_sent` + `ref_stale`，屏幕没被点 | 未验证 |
| 4 | 拦截规则里加前台 App，`input.touch` | `not_sent` + `guard` | 未验证 |
| 5 | 别的 App 在前台，开启中文打字后 `input.keyboard text=你好` 到已选中的输入框 | `done` + `confirmed`（verified=true） | 未验证 |
| 6 | 同上但不选输入框 | `not_sent` + `no_focus` | 未验证 |
| 7 | 关掉回环 VPN 后 `input.touch` | `not_sent`（连不上 10.7.0.1，发送前错误） | 未验证 |
| 8 | `input.keyboard keys=lock` | `done` + `confirmed`（locked=true）或 `unknown` + `not_locked` | 未验证 |
| 9 | `input.sequence`：tap、`{"do": "bogus"}`、tap | 第 1 步 `done`，第 2 步 `not_sent`，第 3 步 `not_run` 且没执行，整批 `not_sent`，`outcome_detail` 写 step 1 | 未验证 |
| 10 | `clipboard.set`（App 在前台） | `done` + `confirmed` | 未验证 |
| 11 | 动作执行中划掉 App，重开上线后让 Muse 重发同一个 invoke（看 Muse 端是否重发） | 回 `unknown` + `replay_refused`，动作没第二次发生 | 未验证 |

### 已知限制

- HID 输入没有回执：`done` + `sent` 只表示报告都已发给手机，不代表 App 有反应；要确认请截图。
- 一个 Rust 错误前缀不对的发送途中错误会被当成发送前错误（报 `not_sent`）；目前桥里发送途中的错误全部是 `touch:` / `button:` / `key:` 开头。反过来多点触控的报告构造错误也用 `touch:`，会偏保守地报 `unknown`。
- 两个动作同时进行（trigger 在后台执行步骤）时，标记只记在各自的 trace 上，互不影响。
