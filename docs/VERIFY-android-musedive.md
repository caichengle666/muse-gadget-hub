# 验证：安卓端借鉴 MuseDive for Android（打字三段、点击、安全读屏、拦截/暂停、支付提醒、指示器）

适用：安卓 App（`android/`）与 Python 侧 `musegadget/platforms/android/`。
参考来源：MuseDive for Android（https://github.com/notef-neighbor/musedive-android，Apache-2.0）；借用/改写的文件保留其 `Copyright 2026 notef` / `SPDX-License-Identifier: Apache-2.0` 头，署名已并入仓库 `NOTICE`。
状态：单元测试（mock / 源码检查）已通过，CI 已编译 APK；**真机全部未验证**。

## 设计要点

### 打字三段（`TextEntry.kt`，清单 1、4、10）
- `input.keyboard {text, method?}`：`method=auto`（默认）依次 set_text → paste → 无障碍输入法 commit（`AccessibilityService.getInputMethod()`，仅 Android 13+，`accessibility.xml` 已声明 `flagInputMethodEditor`）；也可指定 `set_text` / `paste` / `ime` 只用一种。
- 每段后读回校验（立即读 + 最多 3 次、间隔 120 ms，仅在不一致时才多读）。set_text 读回不符 → 精确撤销（写回原值）再试下一段；paste / ime 读回不符 → 不再尝试（可能已经输入，重试会打两遍），回 `verified=false` + `stage=verify` → outcome `unknown` / `readback_mismatch`。
- 已有内容的密码框读到的是掩码，set_text 会把密码换成圆点 → 跳过 set_text（回 `password_kept`），直接 paste。
- 所有方式都没接受：`HumanInput.clearActed()`，错误回 `acted=false` → `not_sent`。
- 取焦点：找不到聚焦输入框时短轮询 1 s（100 ms 一次）等焦点落到刚点的输入框；这是打字自身取焦点，不是动作后的确认等待。
- 结果：`typed`（UTF-16 长度，兼容旧字段）、`chars`（字素簇数，`android.icu.text.BreakIterator`）、`method`、`verified`。
- Python 侧 `musegadget/textlen.py`：近似字素簇计数（组合符、变体选择符、肤色、ZWJ 序列、国旗、keycap、CRLF、谚文字母），给日志和指示器「输入文本（N 字）」用；日志只记长度，不记内容。

### 剪贴板（清单 2）
- paste 前把剪贴板设为 `ClipData`，Android 13+ 带 `ClipDescription.EXTRA_IS_SENSITIVE`（不预览、不进剪贴板历史）。
- 粘贴后立刻：读得到用户原剪贴板就放回；读不到（Android 10+ 后台服务读不到剪贴板）就清空（API 28+ `clearPrimaryClip`，更早设为空串）。密码因此不会留在剪贴板上。

### 回车（清单 3）
- `keys=enter`：先看输入框 `actionList` 有没有 `ACTION_IME_ENTER`（Android 11+，发送/搜索/下一项），有就用（`method=ime_enter_action`）；没有再经无障碍输入法发 Enter 键（Android 13+，`method=ime_key`）。

### 点击（清单 5）
- `ui.act click/long_click/check`：从该节点往上找最近的、`actionList` 含该动作、且边框覆盖节点中心的祖先（最多 12 层），用它的 click 动作（`method=click_action`）；否则用手势点中心（`method=gesture`，位置变化仍判 `ref_stale`）。
- `input.touch {ref}` 普通点按：同样优先 click 动作，否则手势；按坐标点按一律手势。
- 单点手势按压时长下限 30 ms（`MIN_PRESS_MS`），默认 50 ms。

### 安全读屏（清单 6）
- `ui.tree` / `ui.find`：密码框不输出文字、不按文字匹配；中心点被更高层窗口（对话框、通知栏、键盘、系统窗口）挡住的节点不读（`all=true` 时列出但只标 `covered`、不带文字）；无障碍浮层窗口（本 App 指示器、放大镜）不算遮挡、不搜索；单次遍历最多 4000 个节点。
- `ui.windows` 不列本 App 自己的浮层窗口（focusguard 不会把指示器当前台变化）。

### 拦截、暂停、支付提醒（`droidguard.py`，清单 7、8）
- 每次读屏前（桥 op `screenshot`/`pixels`/`ocr`/`find_image`/`tree`/`find`，在 `droid.call` 统一检查）：暂停中或**任一可见窗口**（不只前台）属拦截 App → 拒绝，不截图、不读树。
- 每一步前：`check_input` 在每个输入发送点检查（动作串、例程、触发器步骤都经过它）；执行器在每条命令前检查。
- `guard-rules.json` 新键：`paused`（布尔；App「拦截规则」页「暂停 Muse」按钮）、`payment_apps`（包名列表；不写=默认列表，`[]`=关闭）。
- 拦截 App 与暂停的拒绝：`outcome_reason=policy`（`not_sent`），错误文字附 `[policy: the owner's choice on this phone; do not retry]`；其他 JSON 规则仍是 `guard_refused`。device.guide 加了一句 `policy: don't retry`（安卓 guide 2020 字节 ≤ 2048）。
- 支付提醒：检查时若可见窗口里有支付 App → 桥 op `payment_alert` 发高优先级通知（点开到拦截规则页）；同一 App 出现时提醒一次，持续在屏 10 分钟后再提醒；不拒绝任何操作。默认列表：支付宝、云闪付、京东金融、PayPal、PayPay、Google Wallet、Samsung Wallet、华为钱包。微信支付页无法与微信其他页面区分，默认不含微信，需要可自行加 `com.tencent.mm`。

### 指示器（功能五安卓版，清单 11）
- Python 平台无关接口 `musegadget/indicator.py`：`show(action_text)` / `hide()` / `set_enabled(bool)`，平台用 `set_backend` 装绘制后端（安卓 `droidindicator.Backend`，桥 op `indicator_show`/`indicator_hide`）。
- 时机：动作命令开始 → 显示「Muse 正在操作 · 动作」；最后一个动作结束 2 s 后隐藏；中途有新动作则取消隐藏（不闪，同一文案不重绘）；只读命令不触发。
- 文案：命令 + 目标（`ui.act find_text`、App 名/包名等）；打字（`input.keyboard text`、`ui.act set_text`）只显示「输入文本（N 字）」，`clipboard.set` 显示「设置剪贴板」，从不显示内容。
- 配置 `indicator.enabled`：状态目录 `options.json`（与 Windows 共用），默认开；关闭后不创建浮层。命令 `device.indicator {enabled?}` 运行时开关并回状态；`device.health.indicator` = on / off / degraded。
- `Indicator.kt`：`TYPE_ACCESSIBILITY_OVERLAY`（无需悬浮窗权限），`FLAG_NOT_TOUCHABLE|FLAG_NOT_FOCUSABLE`，视图 `IMPORTANT_FOR_ACCESSIBILITY_NO_HIDE_DESCENDANTS`；所有调用只 post 到主线程，手势不等 UI 线程；`BadToken`/`InvalidDisplay`/`Security` 捕获 → degraded，命令照常；全屏浮层沿四边画七彩发光边框（实线 3 dp、渐隐 18 dp，SweepGradient 约 4 秒转一圈）；光标（借 MuseDive `MuseCursor`）飞到点击点后淡出。
- 截图：`screenshot`、`pixels`、`ocr`、`find_image` 取像素前隐藏浮层（主线程设 INVISIBLE + 50 ms），取完恢复（无障碍截图和 MediaProjection 两条路径都包）。
- 人类输入感知：浮层的无障碍事件（类名 `com.musegadget.hub.IndicatorRoot`）在 `onAccessibilityEvent` 最前面丢弃，不进 `HumanInput`、不进事件流。

## 真机步骤（全部「未验证」）

| # | 步骤 | 预期 | 结果 |
|---|---|---|---|
| 1 | 普通输入框：`ui.act click` 点输入框后立刻 `input.keyboard {text:"你好👍🏽"}` | 输入成功，`method=set_text`，`verified=true`，`chars=3` | 未验证 |
| 2 | 不支持 set_text 的输入框（部分 WebView / Flutter）`input.keyboard {text:"abc"}` | 回落 paste（或 Android 13+ ime），只输入一次 | 未验证 |
| 3 | 粘贴前手动复制一段文字，再 `input.keyboard {text:"x", method:"paste"}`，然后看剪贴板 | Android 9 及以下恢复原内容；Android 10+ 剪贴板被清空；Android 13+ 无剪贴板预览弹窗 | 未验证 |
| 4 | 已填密码框再 `input.keyboard {text:"1"}` | 不被替换成圆点；`password_kept=true`，走 paste | 未验证 |
| 5 | Android 13+：`input.keyboard {text:"abc", method:"ime"}` | 文字经无障碍输入法提交 | 未验证 |
| 6 | 搜索框 / 聊天框 `input.keyboard {keys:"enter"}` | 搜索/发送；`method=ime_enter_action`（或 `ime_key`） | 未验证 |
| 7 | 列表项文字上 `ui.act click`、`input.touch {ref}` | `method=click_action`；不可点区域回落 `gesture` | 未验证 |
| 8 | 弹出对话框时 `ui.tree` / `ui.find` | 对话框下面的文字不出现；登录页密码框无文字 | 未验证 |
| 9 | 拦截某 App，分屏或画中画让它可见但不在前台，`screen.capture` / `screen.ocr` / `ui.tree` | 全部拒绝，带 `policy` / do not retry | 未验证 |
| 10 | App 拦截规则页点「暂停 Muse」，发 `input.touch`、运行中的动作串、`device.health` | 前两者拒绝（policy），health 正常；点「恢复」后恢复 | 未验证 |
| 11 | Muse 操作中打开支付宝 | 收到「Muse 正在操作支付 App」通知，只一次；操作不被拦 | 未验证 |
| 12 | 执行一次 `ui.act click` | 整屏四周亮起七彩流动发光边框，底部出现「Muse 正在操作 · 点击『…』」，光标飞到点击点后淡出；约 2 s 后消失 | 未验证 |
| 13 | 连续 5 次点按（间隔 <2 s） | 浮层一直在，不闪 | 未验证 |
| 14 | 浮层显示时 `screen.capture`、`screen.ocr` | 截图里没有浮层，OCR 不识别出「Muse 正在操作」 | 未验证 |
| 15 | 浮层显示时手指点它下面的按钮 | 点击穿透到 App；被控 App 输入法/焦点不丢 | 未验证 |
| 16 | 浮层出现/消失后看 `device.health.human_input` | 不因浮层报有人操作 | 未验证 |
| 17 | `device.indicator {enabled:false}` 后再点按；再 `{enabled:true}` | 关闭后不出现浮层；health `indicator=off` / `on` | 未验证 |
| 18 | 打字 `input.keyboard {text:"密码123"}` | 浮层显示「输入文本（5 字）」，不显示内容；App 日志同样只有长度 | 未验证 |

## 已知限制
- Android 10+ 后台无障碍服务读不到剪贴板：paste 后无法恢复用户原剪贴板，只能清空。
- 无障碍输入法 commit 与 Enter 键需要 Android 13+；ACTION_IME_ENTER 需要 Android 11+。Android 10 及以下 enter 不可用（与原来一致）。
- paste / ime 读回不符时不重试；输入框格式化文字（如手机号加空格）时可能回 `verified=false`（outcome `unknown`）而实际已输入。
- 遮挡判断按窗口矩形与节点中心点：异形/半透明系统窗口（如某些厂商的全屏手势层）可能误判为遮挡，导致 `ui.find` 找不到；此时 `include_offscreen=true` 仍可找到。
- 拦截 App 可见时 `ui.wait` / 触发器的读屏也会被拒绝（报 policy 错误）。
- 支付提醒只在 Muse 发动作或读屏时检查，不是持续监听；按包名判断，无法识别某 App 内的支付页。
- 指示器隐藏截图加约 50 ms；截图瞬间浮层会消失一帧。显示在系统导航栏上方约 96 dp，个别设备的手势条/挖孔可能偏移。
- 指示器文案与 degraded 状态是异步的：后端失败在下一次显示时才反映到 `device.health`。

## 单元测试
- `tests/test_android_musedive.py`：字素计数、打字方式参数与日志不含文字、读回失败 → unknown、点击 method、读屏拦截（非前台可见窗口）、暂停（含动作串每步）、policy 原因码、支付提醒（默认/可配置/只一次）、Kotlin 源码要点。
- `tests/test_indicator.py`：show、2 秒后 hide、连续动作不闪、只读不触发、文本不泄露、关闭不创建、后端失败降级、执行器接入与 device.indicator / health、安卓后端桥调用、浮层源码要点。
