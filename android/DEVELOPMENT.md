# 安卓平台开发说明

面向改安卓端的开发者。用户怎么用见根目录 `README.md`「安卓手机」一节。

## 结构：两半，一座桥

App 是 Kotlin（`android/app`），守护进程是 Python（`musegadget/`，由 Chaquopy 打进 APK）。Python 管 Muse 协议、命令、规则、结果；Kotlin 管蓝牙、无障碍、截图、通知和界面。两边只通过一座桥通信：Python `droid.call(op, **args)` → Kotlin `Bridge.call(op, json)`，JSON 进出，`{"error": ...}` 变成 `DroidError`。

### Kotlin（`android/app/src/main/java/com/musegadget/hub/`）
| 文件 | 职责 |
|---|---|
| `Bridge.kt` | 桥：按 op 名分发；动作 op 失败时回 `acted` |
| `MuseAccessibility.kt` | 无障碍服务：窗口列表、节点动作（`act`）、手势、按键、截图 |
| `Nodes.kt` | 界面树 / 查找、ref 与过期判断（`ref_stale`）、遮挡与密码过滤 |
| `TextEntry.kt` | 打字三段（set_text → paste → 无障碍输入法）、回车、字素计数（借自 MuseDive） |
| `Indicator.kt` | 「Muse 正在操作」浮层与光标（借自 MuseDive 的光标） |
| `HumanInput.kt` | 人类输入感知（无障碍事件近似）、动作是否已作用到屏幕 |
| `Vision.kt` / `ShotGrid.kt` | ML Kit 离线中文 OCR、以图找图；截图网格 |
| `ProjectionService.kt` | 截图备用（MediaProjection，只截图不点按） |
| `Phone.kt` / `ClipActivity.kt` | 手机信息、App 列表/启动、剪贴板（读剪贴板要短暂前台） |
| `GadgetBle.kt` | 蓝牙配对外设 |
| `DeviceExtras.kt` | 从 iPhone 端搬来：app.stop / app.install / app.uninstall、模拟定位、进程退出原因（`AppInstallReceiver`） |
| `DaemonService.kt` / `BootReceiver.kt` / `App.kt` | 前台服务跑 Python 守护、开机启动、启动 Python |
| `MainActivity.kt` / `RulesActivity.kt` / `ChatActivity.kt` | 主界面、拦截规则与自定义命令（含暂停）、AI 对话 |
| `Alerts.kt` / `ApkUpdate.kt` / `Prefs.kt` / `Ui.kt` / `Events.kt` | 通知（含支付提醒）、自更新、设置、界面样式、事件流 |

### Python（`musegadget/platforms/android/`）
| 模块 | 职责 |
|---|---|
| `droid.py` | 桥调用；动作 op 标记 `outcome.sending()`；读屏 op 先过 `droidguard.check_read` |
| `droidcmds.py` | ui.* / screen.capture / input.* / app.* / clipboard.*：参数校验、focusguard、规则检查 |
| `droidguard.py` | 拦截规则 `guard-rules.json`：禁止 App、暂停、支付提醒、JSON 规则 |
| `droidsteps.py` / `droidtrig.py` | 动作串与例程、触发器（每步经 droidcmds，同样受规则约束） |
| `droidvision.py` | screen.ocr / screen.find_image |
| `droidhuman.py` | 轮询桥 `human`，喂给共用 `humaninput` |
| `droidindicator.py` | 指示器的安卓后端（桥 `indicator_show` / `indicator_hide`） |
| `droidcustom.py` | 自定义命令 |
| `droidextra.py` | 从 iPhone 端搬来：ui.alert、app.stop/install/uninstall、location.set/clear |
| `droidapp.py` | App 调 Python 的入口：配对、启动守护、规则页、导入导出 |

平台无关的共用部分：`executor.py`（命令总入口）、`outcome.py`、`humaninput.py`、`indicator.py`、`textlen.py`、`device_guide.py`。

## 构建与安装

- 沙盒/本机没有 Android SDK 时无法本地编译 Kotlin，靠 CI：`.github/workflows/release.yml` 手动触发（workflow_dispatch，选分支）只构建产物，不发布（`publish` 只在 tag 上跑）。
- APK：`muse-gadget-android.apk`（arm64-v8a + x86_64，Python 3.13；x86_64 供模拟器/x86 设备，含 ML Kit 中文 OCR 的 x86_64 库）与 `muse-gadget-android-armv7.apk`（`-PmuseAbi32=true`，armeabi-v7a，Python 3.11）。
- 本机有 SDK：`cd android && ./gradlew assembleDebug`（JDK 17）；安装 `adb install -r app/build/outputs/apk/debug/*.apk`。覆盖安装保留令牌和配对；release 包签名见 release.yml 注释。
- 版本号来自 `musegadget/__init__.py`；`minSdk 24`、`targetSdk/compileSdk 35`。

## 测试

```bash
python3 -m venv /tmp/mgh-venv && /tmp/mgh-venv/bin/pip install -q pytest -r requirements.txt
/tmp/mgh-venv/bin/pytest -q tests
```

- 安卓 Python 侧用假桥测试：`droid.use(fake)`，fake 是 `(op, args) -> dict`（见 `tests/test_android*.py`、`test_android_musedive.py`、`test_indicator.py`）。
- Kotlin 没有本地单测，测试里对源码做关键字检查（`HUB / "Xxx.kt"`），编译交给 CI。改 Kotlin 时注意 `Build.VERSION.SDK_INT` 守卫（例如 IME 33+、ACTION_IME_ENTER 30+、截图 30+）。
- 真机验证清单见下。

## 关键约定

- **无障碍服务**：`res/xml/accessibility.xml` 声明事件、`flagRetrieveInteractiveWindows`、`flagInputMethodEditor`（无障碍输入法，Android 13+）、手势与截图能力。服务随时可能被关，桥对此回明确错误。
- **打字三段**：set_text → paste → ime，每段读回；paste / ime 读回不符不重试（防打两遍）；已填密码框不用 set_text；paste 用敏感剪贴板并在粘贴后恢复/清空；回车先 `ACTION_IME_ENTER`。打字前可短轮询等焦点（这是取焦点，不是确认等待）。
- **点击**：优先覆盖该点的最近可点击祖先的 click 动作，否则手势（≥30 ms）；结果带 `method`。
- **读屏**：密码框不读文字，被上层窗口挡住的不读，自己的浮层不读、不出现在 `ui.windows`，遍历上限 4000 节点。
- **拦截规则 / 暂停**：每条命令前（执行器）、每个输入发送点（每一步）、每次读屏前（`droid.call` 的读屏 op）都查；任一可见窗口属禁止 App 就不截图不读树；禁止 App 与暂停的拒绝 `outcome_reason=policy`，文字提示不要重试。支付 App 只提醒不拦截，列表 `payment_apps` 可配。
- **指示器**：动作开始显示、最后一个动作结束 2 秒后隐藏、只读命令不触发；打字只显示「输入文本（N 字）」；桥调用只 post 不等 UI 线程；取像素前隐藏；浮层事件不算人；`indicator.enabled`（状态目录 `options.json`，与 Windows 共用）默认开，`device.indicator` 运行时开关，health 报 on/off/degraded。
- **人类输入感知**：`HumanInput.kt` + `droidhuman.py`，别破坏：新的动作路径在作用屏幕前调用 `HumanInput.markActed()`；全部方式都没成功时 `clearActed()`，让结果是 `not_sent`。
- **不加确认等待**：动作确认不得加额外等待/截图/读树；没要 `observe` 的动作结果是 `done` + `sent`（打字读回属于已有确认）。
- **ref**：未知或失效的 ref → 错误文字含 `no node with ref` / `is stale` / `is gone from the screen`，归为 `ref_stale`。
- **device.guide ≤ 2048 字节**：安卓 guide 在 `musegadget/device_guide.py` 的 `ANDROID_GUIDE`，`tests/test_device_guide.py` 检查字节数（当前约 2020）。加内容前先删。
- **文档**：README 只写功能用法；设计要点、真机步骤、已知限制写 `docs/VERIFY-*.md`。

## 借用 MuseDive for Android

参考仓库 https://github.com/notef-neighbor/musedive-android（Apache-2.0）。借用或改写的文件/片段（目前 `TextEntry.kt`、`Indicator.kt`，`Nodes.kt` 的遮挡判断注明出处）保留头：

```
// Copyright 2026 notef
// Copyright 2026 muse-gadget-hub contributors (我们的改动说明)
// SPDX-License-Identifier: Apache-2.0
```

它的 NOTICE（含 Meta Muse Gadget SDK 署名）已并入仓库根 `NOTICE`；再借新文件时同样加头、在 NOTICE 那段补一句。

## 真机验证

- `docs/VERIFY-android-musedive.md`：打字、点击、读屏、拦截/暂停/支付提醒、指示器。
- `docs/VERIFY-outcome-human.md`：动作结果三态与人类输入感知（含安卓）。
- `docs/VERIFY-android-from-ios.md`：从 iPhone 端搬来的弹窗处理、App 停止/安装/卸载、模拟定位、重启防重发、退出原因。

## 已知坑

- 模拟器、云手机没有真蓝牙，配不了对；用「导入配对文件」。
- Android 10+ 后台读不到剪贴板：读剪贴板要 `ClipActivity` 短暂到前台；paste 后无法恢复用户原剪贴板，只能清空。
- 无障碍截图需要 Android 11+，更低版本只能用截图备用（MediaProjection），且两者间隔太近会失败（`capture` 内已重试）。
- 安全窗口（FLAG_SECURE）截图是黑的，也可能拒绝输入。
- 国产系统会杀后台：电池不受限制 + 自启动；服务被系统关掉后无障碍需重新打开。
- 无障碍浮层会被截图拍到，必须走 `Indicator.hiddenForCapture`；新加取像素的 op 也要包一层。
- `TYPE_ACCESSIBILITY_OVERLAY` 窗口的 token 在服务重连时失效（BadToken），只能降级，不能让命令失败。
- 自绘界面（游戏、Flutter、WebGL）没有界面树：`ui.find` 会提示改用 screen.ocr / 坐标。
