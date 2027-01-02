# Muse Gadget for iOS（实验）

让 iPhone 自己变成 Muse 能控制的设备，不需要电脑或开发板。

English summary at the end.

## 需要

- iOS / iPadOS 17.4 或更新，已开启开发者模式（设置 › 隐私与安全性 › 开发者模式）。
- iOS / iPadOS 26 及以下没有本机配对，要一份电脑为这台设备生成的配对文件：推荐 idevice_pair 用数据线生成的「Remote pairing」文件；iloader、jitterbugpair 或 idevice_pair「Lockdown」生成的 `.mobiledevicepairing` / `.plist` 作备用（有些设备在第 2 步拒绝 Lockdown 文件，报 ConnectionReset）。
- iPhone 和 iPad 都能装（同一个 ipa）；iPad 横竖屏都能用。
- Wi-Fi。
- 一个回环 VPN，让 10.7.0.1 指回本机：LocalDevVPN，或 Shadowrocket（「Include Route 10.7.0.1/32」）、Loon 3.5.3+（IP Rewrite 插件）等。
- Sideloadly（用你的 Apple ID 签名安装）。
- Muse App 的 SDK 令牌（Muse App 设置 › 设备 › 开发者模式），或电脑 / 安卓版导出的 `pairing.json`。

## 安装

1. 下载对应系统的安装包（Release 或 iOS 构建的 Artifacts）：
   - **iOS / iPadOS 27 及以上：`MuseGadget-ios27.ipa`**（不带测试插件 PlugIns/MuseGadgetRunner.xctest，签名面和 2026-12-25 在 iPhone 27 上验证过的一样）。
   - **iOS / iPadOS 26 及以下：`MuseGadget-unsigned.ipa`**（带测试插件，test host 模式要用）。
2. 用 Sideloadly 签名并安装到手机。**必须用开发证书签**（个人 Apple ID 侧载即可）：签名里要有 get-task-allow，企业证书 / 分发证书没有，testmanagerd 就不授权 UI 测试，点按、读界面、打中文都会报 XCTDaemonErrorDomain 41。`device.health` 的 `signing`（`get_task_allow`、`profile_type`：development / ad-hoc / enterprise / app-store / none、`team_name`）和 `build`（`commit`、`variant`：standard / ios27）能看出装的是哪个包、怎么签的；`signing.summary` 一句话说明（例如「开发描述文件（development），证书 Apple Development: …，个人 Apple ID 自动生成的描述文件，有 get-task-allow」），`certificate` / `certificate_kind`（development / distribution）、`profile_name`、`free_apple_id_profile`、`bundle_id` 用来区分手机上签（导入 p12 + 描述文件，常见是分发证书）和电脑上签（Sideloadly 等用个人 Apple ID）。开启自动化时运行记录写一行「签名：…」。报 Fake2 / Anisette 错误时，用 Recover 重新下载 Anisette 数据，并先彻底关掉 Muse Gadget App 再安装。
3. 打开回环 VPN。

## 设置（App 首页按步骤）

1. **本机配对**（App 自动按系统版本显示）：
   - iOS / iPadOS 27 及以上：点「配对」，然后去「设置 › 隐私与安全性 › 开发者模式」，往下拉点「与 Muse Gadget 配对」，按 App 里显示的配对码完成配对。
   - 26 及以下（设置里没有这一项）：第 1 步变成「导入配对文件」。在电脑上用 idevice_pair 为这台设备生成「Remote pairing」文件（推荐；iloader、jitterbugpair 的 Lockdown 文件作备用），在 Mac 上用文本编辑打开它全选复制（或终端 `pbcopy < 文件`），设备上点「导入 › 从剪贴板粘贴」（同一 Apple ID 的通用剪贴板，导入后剪贴板自动清空）；也可以隔空投送后点「导入 › 选择文件」。之后和 27 一样走回环 VPN 连接。「工具 › 配对」里也能随时导入或换一个配对文件。导入时 App 会说是哪种文件（Lockdown / Remote pairing）；导入一种会删掉之前导入的另一种（钥匙串里的也删）；Lockdown 文件带 UDID，是另一台设备的会直接拒绝（这台的 UDID 在第一次连上后记住，没记住时先快速问一次设备，问不到就在连接第 3 步核对）。
2. **连接开发者服务**：点「连接」。
3. **挂载 DDI**：点挂载（第一次要联网下载约 20 MB，还要联网找 Apple 签名）。方式和镜像按系统版本自动选（镜像来自 doronz88/DeveloperDiskImage，固定标签）：

   | 系统版本 | 方式 | 镜像 |
   |---|---|---|
   | iOS / iPadOS 17.0 – 26.3.x | Personalized（image mounter 挂载） | Xcode 27（ddi-27C47） |
   | 26.4 – 26.x | Cryptex（cryptexd 安装） | Xcode 27（ddi-27C47） |
   | 27 及以上 | Personalized（image mounter 挂载） | Xcode 27（ddi-27C47） |

   27 及以上用 Personalized：这是 2026-12-25 / 12-26 在 iPhone（iOS 27.2.1）上点按、读界面、打中文都验证过的镜像；之后改用 cryptex 的版本都出现过 XCTDaemonErrorDomain 41。以前的版本在 27 上装过 DDI cryptex 的，挂载（或开启自动化）时会先把它卸载再挂 Personalized，运行记录写一行「已卸载旧版留下的 DDI cryptex」；卸载失败就重启后再挂载。`device.health` 的 `ddi_mounted_method` 是实际挂着的（personalized / cryptex / none / unknown），`ddi_method` 是按系统版本计划的。

   26.4 起系统用 cryptex 装开发者镜像，这时用老办法挂载会显示成功，但 appservice / HID / testmanagerd 等服务一个都不起。第一次约 20 MB，挂载时第 3 步下面（和「工具 › 开发者镜像」里）有进度条：「测速中…」→「下载 Image.dmg（jsDelivr fastly，最快）12.3 / 19.7 MB · 第 2/5 个文件」→「Apple 签名并安装（cryptex）…」或「挂载（Personalized）…」→「等开发者服务启动…」。**下载地址**在「工具 › 开发者镜像 › 下载地址」选（第 3 步的「下载地址」菜单也能选）：自动（默认：一次并行测速 GitHub 和三个 jsDelivr 镜像 cdn / fastly / gcore，各取 Image.dmg 前 256 KB、5 秒为限，最快的先下，失败再换下一个；测速结果写一行「镜像测速：…」到运行记录）、只用 GitHub、jsDelivr、jsDelivr fastly、jsDelivr gcore，或自定义（填一个网址，后面直接接文件名，例如 `https://…/Xcode_iOS_DDI_Cryptex/Image.dmg`）。每个文件从哪儿下的也写一行到运行记录。**手动导入**：下不动时在电脑上从 github.com/doronz88/DeveloperDiskImage 的 tag `ddi-27C47` 下载 `PersonalizedImages/Xcode_iOS_DDI_Cryptex`（26.4 及以上：BuildManifest.plist、Image.dmg、Image.dmg.trustcache、Image.dmg.cryptex_info、Image.dmg.root_hash）或 `Xcode_iOS_DDI_Personalized`（26.3 及以下：BuildManifest.plist、Image.dmg、Image.dmg.trustcache），文件名不要改，隔空投送到 iPad / iPhone 后点「工具 › 开发者镜像 › 导入镜像文件…」（可一次选多个，也可分几次导入；App 会说还缺哪些，齐了提示点「挂载」，不会自动挂载）。「删除已下载的镜像」清掉下坏的文件，下次挂载重新下载。`device.health` 有 `ddi_source`、`ddi_method`、`ddi_files_missing`。Cryptex 装不上时 App 会自动改用 Personalized 挂载一次，两边的错误都写进运行记录。运行记录里「挂载 DDI：成功 …」带 `method=cryptex` 或 `method=personalized` 和 `image=ddi-27C47`。「卸载」两种都能卸。卸载后截图、点按、打字都会停，要用时再挂载。挂载后 App 会在约 10 秒内几次重开隧道，等 appservice / HID 这些服务出现；仍缺就重启这台 iPad / iPhone 后重新挂载（要联网），还不行把运行记录发给我们（缺服务时记录里有设备提供的完整服务清单，`device.health` 的 `service_names` 也有）。
4. **添加账号**：点「添加账号」，账号名已填好（可改，重名会直接提示），然后选来源：
   - 电脑、安卓或另一台 iPhone 导出过这个账号：「粘贴」或「选择文件」，自动识别 `pairing.json` 还是令牌；粘贴的凭据导入后会从剪贴板清掉。
   - 没有：「用蓝牙配对」，填 SDK 令牌，用另一台手机的 Muse App 添加设备，点出现的 MG-ios。
   - 添加不会覆盖已有账号。
5. **Muse 上线**：打开「上线」，所有已配对的账号一起连上 Muse。
6. **开启 UI 自动化（点按、读界面、打中文都要）**：iOS 18–26 上 Muse 的点按、滑动、读界面（控件树）、方向和中文打字都靠 App 自己的 XCTest，必须先打开「设置 › 开发者 › 启用 UI 自动化」，再在这一步点「开启」；没开时以前会「显示成功但什么都没发生」，现在直接返回 `reason=xctest_unavailable` 和设置路径。重启手机后第一次开启需要输入锁屏密码。开启后屏幕顶部显示「自动化正在运行」，同时按住两个音量键或点同一位置的「停止」可以停止。空闲 90 秒自动停止（横幅消失，`input.xctest` 显示 `automation_state: idle_stopped`、`idle_stopped_s_ago`），之后第一条要用 XCTest 的命令（点按 / 手势、打字、`ui.tree` / `ui.find` / `ui.act` / `ui.windows`、点按前的命中检测）会先按「开启」的方式自动重新开启（横幅回来），再执行命令，结果带 `automation_reopened: true` 和 `reopen_ms`，记录页写「收到命令，自动重新开启自动化（…ms）」；重新开启失败时命令返回 `ok:false`、什么都没发出，`reason=xctest_unavailable` 和提示（要锁屏密码时是 `not_sent` + `automation_needs_user`，解锁输入密码即可）。iOS 27+ 以前空闲停止后点按会改走 HID、英文打字改走 HID 按键，看起来成功其实没落到屏幕上，这一轮改掉了。开关开着仍报 `xctest_unavailable`，说明系统（testmanagerd）没有授权本 App 的 XCTest 会话：把 App 划掉重开再点「开启」，用 `device.selftest` / `input.xctest action=check` 看「UI automation authorized」一步和 `xctest.authorize`（testmanagerd 服务名、授权回复）发给开发者。

后台保活：上线后，定位权限选「始终允许」，锁屏才不会掉线。

### UI 自动化是否真的可用（iOS 18–26）

- 自动化开着不代表能操作：每次点按 / 手势 / 打字前都会用一次只有被授权的 XCTest 才能拿到的读取（SpringBoard 顶层元素、方向）确认。被拒时点按、滑动、`ui.act`、打字都返回 `ok:false`、`reason=xctest_unavailable`、`hint`（「设置 › 开发者 › 启用 UI 自动化」在最前）、`route=none`，不会再报 done/sent。测试时可加 `allow_unauthorized=true` 照样发出。
- **按系统版本分两条 XCTest 路径**：启动时按系统主版本选一次（`input.xctest` 回 `xct_path`）。iOS/iPadOS 27 及以上走 modern：只有在 iPhone（iOS 27）上验证过的进程内 XCTest（和 433cf68 一样：授权本进程、加载 XCTest、打开会话、写入时开自动化、UI 授权用 SpringBoard 读取判断），没有 test host、stage 1、stage 2 重启、`_XCTestMain`、插件加载；`runner_mode` / `auto_relaunch` / `host_config` / `host_ctrl_caps` / `action=relaunch` 在 27+ 回 `ok:false reason=not_applicable_ios27`，什么都不改。27 以下走 legacy（下面的 runner_mode）。代码分在 `XCTPathModern.swift` / `XCTPathLegacy.swift`。legacy 上：UI 授权不再把“关于本 App 自己”的回答（testmanagerd 的自身豁免）当证据，前台 App 变了就重新确认；`runner_mode` / `host_config` / `host_ctrl_caps` 保存后 `action=relaunch`（或重开 App）才生效，回复里 `settings.*.pending / in_use`；`runner_mode=inprocess` 时 `action=relaunch` 以普通方式重启、新进程用进程内 XCTest；ui.tree 拿不到系统应用元素时说明多半是 XCTDaemonErrorDomain 41 并给提示。
- **runner_mode（iOS 18–26 的 test host）**：iPadOS 26.7.3 上 testmanagerd 授权了本 App 的进程（回复 true）、自动化也开了、控件树能读，但每个点按 / 查询都被拒（「Not authorized for performing UI testing actions」）。真正的 UI 测试 runner 和 App 里直接跑的 XCTest 差在两处：XCTest 自己的测试驱动加入了 IDE 的测试会话，而且有一个测试正在运行。现在 App 可以当自己的 UI test host：包里带一个测试插件 `PlugIns/MuseGadgetRunner.xctest`（一个永不结束、只转主线程 run loop 的测试），桥接层当 IDE（testmanagerd 的 control + test 会话、回答 runner 的 testRunnerReady、授权本进程、开始 test plan），App 里调用 XCTest 的 `_XCTestMain` 启动驱动。`input.xctest runner_mode=auto|inprocess|test_host`（默认 auto：27 以下用 test_host，27 起用进程内；被拒时自动以 test host 方式重启 App，10 分钟内最多一次，`auto_relaunch=false` 关闭）；`action=relaunch` 手动重启（stage 2：经开发者服务的 DVT 以 Xcode 启动 test host 的方式重新启动本 App，本进程会结束，约 30 秒后新进程自动连上并开启，命令返回 `reason=relaunching`）。`host_config=ide|local`、`host_ctrl_caps` 供排查。test host 模式下自动化不会空闲停止（停止会结束 App），横幅一直在。记录页写每一步（「test host 第 1/2/3 步」「test host（IDE 侧）：…」「stage 1 …」「stage 2 …」）；`input.xctest` 回 `runner_mode_in_use`、`test_host`、`stage1`。签名时要保留插件（Sideloadly / iloader 默认保留）。
- **stage 1（进程内 runner，27 以下或被拒时）**：开启自动化后补完 UI 自动化初始化：把 IDE 会话写进 XCTest 配置、`finishInitializationForUIAutomation`、`requestAutomationSessionForTestTargetWithPID:`、向 testmanagerd 要 IDE 会话的套接字，每步的回复写进记录页。
- 每个 `input.touch` 结果都带 `route`（`xctest_direct` / `xctest_daemon` / `xctest_daemon_proxy` / `wda` / `hid` / `none`）、`xctest_authorized`（true / false / null）和 `ui_access`；点按的 `hit` 不会再缺：没答案时是 `{"answered": false, "why": ...}`。XCTest 的拒绝（`synthesizeWithError:` 的 NSError、`_XCT_synthesizeEvent:completion:` 的错误、主线程上被吞掉的 XCTest 失败）都会原样返回。`input.xctest event_path=auto|direct|daemon` 可换事件路线。
- 前台 App：XCTest 说不出时，`ui.windows` 返回 `reason=front_unknown`（不再把 SpringBoard 当成确定答案），结果带 `source` / `confidence`。
- 方向：依次用 设定 → testmanagerd → SpringBoard 服务（不需要 XCTest）→ 最近一张原始截图的形状（宽 > 高 = 横屏；左右看重力感应）→ 重力感应 → UIDevice → 上次结果 → 假定竖屏；`orientation_source` 为 interface / device / screenshot / motion / setting / cached / assumed，`orientation_via` 说明是谁答的。有的系统（iPadOS 26）截图本来就是正的，看到一次横向截图后就不再旋转（`shot_delivered=upright`），不会转两次。截图形状和上次截图不同时，按像素点按会返回 `orientation_changed`。
- 滑动是否移动（`moved`）改为比较画面变化比例（忽略状态栏和底部横条，`moved_fraction`），时钟走动或滚动条闪一下不再算移动。

## Muse 能做什么

- 截图（`screen.capture`，默认画坐标网格，标签就是 `input.touch` 要的坐标，`grid=off` 关掉，`grid=lines` 换成 A1 格子，`grid_*` 调间距、颜色、大小，和电脑 / 安卓版一样；`skip_same=true` 画面没变时不传图）、文字识别（`screen.ocr`）、以图找图（`screen.find_image`）。
- 读界面控件并操作：`ui.tree` / `ui.find` / `ui.act` / `ui.wait` / `ui.windows`，以及读写系统弹窗的 `ui.alert`。
- 点按和手势（`input.touch`）：点按、双击、长按、滑动、拖动、双指缩放、多指手势，以及桌面多选（`drag_collect`）。中文打字（自动化）开着时，点按、滑动、拖动走 App 自己的 XCTest 合成触摸（约 0.3 秒，不开投屏流）；没开时用 WebDriverAgent 或 CoreDevice HID。27 及以上：XCTest 拒绝这一下时改走 HID（回复带 `xctest_fallback`），XCTest 没回应的不重发；空闲 90 秒自动停止后点按和英文按键走 HID，不会为了点按重新开启自动化，打中文和 `ui.tree` / `ui.find` / `ui.act` / `ui.windows` 才会重新开启（回复带 `automation_reopened`）。`via=xctest|wda|hid` 指定路线，`points` 让拖动 / 滑动沿折线走不抬手。
- 横屏和竖屏（iPhone、iPad 一样）：`screen.capture` 按前台 App 的方向把截图转正（开发者服务给的原始截图总是竖着的），回复带 `orientation`（`portrait` / `landscape_right`（Home 键或底边在右）/ `landscape_left` / `portrait_upside_down`）、`orientation_source`（`interface` = 向 XCTest 问到的界面方向，`device` = 设备方向，`setting` = 手动固定，`cached` / `assumed` = 没问到）、`rotated`（原图转了几度）、`screen_points`（当前方向下的屏幕点数）、`touch_rotation`。截图像素、`ui.*` 的 bounds / center、`hit` 和 `input.touch` 的坐标是同一套：截图上看到哪里就点哪里。XCTest 点按按 WebDriverAgent 的做法带上界面方向（`touch_rotation=record`，默认）；如果横屏点按位置不对，`input.xctest touch_rotation=portrait` 改为在 App 里换算成竖屏坐标再发；方向读错时 `input.xctest orientation=landscape_left`（等）固定，`orientation=auto` 恢复自动。截图后屏幕转了方向，再用像素坐标点按会回 `orientation_changed`（没点），重新截图即可。点按前的命中测试会核对控件框是否包含这个点，不包含时换竖屏坐标再问一次（`hit.hit_space`，`unverified` 时回 `hint`）。`device.info` / `device.health` 的 `geometry`、`input.xctest` 也报这些；`device.selftest` 多了「orientation」一步。iPad 上 App 在台前调度 / 分屏小窗口里时，控件坐标也按整块屏幕换算。
- 26 及以下没有 CoreDevice HID 触摸：点按、滑动、双指缩放、多指、桌面多选、`ui.act`（含滚动）、`ui.alert` 一律走 XCTest，自动化没开时第一次点按会自动开启；指定 `via=hid` 时回 `reason=hid_unavailable` 并说明改用 XCTest，不再像整个点按失败。
- 操作反馈：点按回复带 `hit`（点到的控件类型、文字、ref；`empty=true` 表示点在空白处）；按方向滑动回复带 `moved`（画面变没变，没变多半是到底了）。`ui.scroll_to` 一直滑到某个控件或文字出现，到底就停。
- 界面树更快：`ui.tree` 默认每个元素最多读 60 个子元素（`max_children`，0 = 不限），长列表也在一秒内；控件几乎没文字时（网页、游戏）自动附上 `ocr_items`；`ui.find` 找不到控件但屏幕上有这段文字时返回 `ocr_matches`。
- 卡住不排队：一个 XCTest 调用超时还没回来时，后面的界面命令立即回 `busy` 并说明是哪个卡住（`device.health` 的 `stuck_calls`），截图和点按不受影响。只读命令（截图、读树、OCR 等）遇到连接断开会自动重连重试一次（回复带 `retried`）。
- 自检和亮屏：`device.selftest` 逐层检查（服务、磁盘镜像、截图、XCTest、前台 App、界面树、OCR、命中测试），不碰屏幕；每步有时限、整次最多 45 秒（27 及以上 55 秒，截图一步 15 秒；超时的步骤 `timed_out`，超出总时限的 `skipped`，`slowest` 说最慢的一步，`elapsed_ms` 总用时）；命中测试按最近的响应时间等 0.6–2 秒，没答案时 `hit.why` 说原因（被 testmanagerd 拒绝 / 时限内没回应 / 该点没有控件）；`device.keep_awake` 让手机在操作期间不自动锁屏：AI 一开始操作就自动开启（20 秒没有任何输入才点一下亮度，净变化为零；2 分钟没有操作（截图、读界面树、状态查询不算）、距上次操作满 30 分钟或手机被锁就停，从不解锁），手动调用可设时长/事件/hold（默认 30 分钟），`on=false` 关掉并让自动模式 10 分钟内不再开启；`input.keyboard keys=wake` 点亮黑屏的锁屏。
- 打字和按键（`input.keyboard`）：英文 / 数字随时可用；中文和 emoji 需要开启「中文打字」。打字最多等几十秒：手机没回应时直接报错（`typing_timeout` / `busy`），连接不断，也不会重复打字。`cps` 调打字速度（默认每秒 12 字，丢字时调低），`slow=false` 不单独慢打第一个字；输入框打字时失去焦点（键盘收起）会报 `field_dropped_focus`，英文会改点屏幕键盘（`soft_keys=false` 关闭，从不按发送 / 回车）。`input.xctest` 可查看 / 开启 / 关闭中文打字，`idle_close_s` 设空闲自动停止秒数（默认 90，0 = 不停）。
- 动作串和触发器：`input.sequence`、`trigger.start` / `trigger.stop` / `trigger.list`。
- 下载大文件：`file.download url=...（或 urls=[分卷...]） dest=...` 在后台下载到本 App 的文件夹（相对路径放进「文件 › 我的 iPhone › Muse Gadget」），立即回 `job_id`；`file.download_status` 看进度（字节、速度、走中转还是直连），`file.download_cancel` 停止并删掉半成品。Muse 官方 `/files/` 链接在设了中转时走中转；断了再用同样参数调用会用 Range 续传，`sha256` 对上才出现目标文件；超过 24 小时没续传的 `.part` 在 App 启动时删掉。下载期间 App 要留在前台或保持后台保活，iOS 挂起 App 时下载会暂停。
- 动作结果：每个动作（点按、打字、按键、`ui.act`、`input.sequence`、`app.*`）的回复都带 `outcome`：`done`（已发出；`outcome_reason=confirmed` 表示已读回确认，`sent` 表示没有现成的确认）、`not_sent`（确定没发，如拦截规则、`busy`、`ref_stale`）、`unknown`（可能已发但没法确认，先截图再决定，不会自动重发）。`input.sequence` 逐步给结果，遇到不是 `done` 的一步就停。
- 有人在用手机时 Muse 先停：iOS 看不到别的 App 里的触摸，只能看到有人点 Muse Gadget 的界面、把它切到前台、解锁手机。之后 3 秒内的动作直接回 `not_sent` + `human_interference`（不执行），并告诉正在操作的 Muse 一次（持续时最多每 10 秒一次）；`device.health` 的 `human_input` 显示状态和信号来源。用户明确要求时 Muse 可以加 `force=true` 照做。
- App：`app.list` / `app.start`（也能打开链接和设置页）/ `app.stop` / `app.install` / `app.uninstall`。`app.start name=` 按完全相同 > 开头相同 > 包含打分，认得系统 App 的中英日韩叫法，并记住用某个名字成功打开过的 App。
- 模拟定位：`location.set` / `location.clear`。
- 设备信息：`device.health`、`device.info`、`device.log`。`device.health` 的 `control_ready` 表示现在能不能点按和读界面（开发者服务已连接且 DDI 已挂载），不能时 `control_reason` 说原因；没配对时错误直接指出 App 里的位置（27 及以上：第 1 步「本机配对」›「配对」；26 及以下：第 1 步「导入配对文件」›「导入」›「从剪贴板粘贴」或「选择文件」）。`version_info` 给当前版本和是否预发布版（App 没有自动更新，`latest_release` 为 null）。
- 在 Muse 里的名字：iPad 上叫「Muse Gadget iPad」，iPhone 上叫「Muse Gadget iPhone」；注册时 `platform` 报 `ios`，并附真实机型标识（如 iPad14,3）和系统版本。如果 Muse 服务器不接受 `ios`（注册被拒且错误提到 platform），App 自动改用 `linux` 重试一次并记住（UserDefaults `muse_register_platform`；删掉 App 数据后重置）。
- 查找：`ui.find` 结果带 `scanned`（读到的控件数）；App 一次读整棵树（10–15 秒内），读不完时回 `count: 0`、`reason: "time_budget"`，和电脑版的 20 秒查找时限一样。`screen.ocr` 的 `score_source` 为 `vision`：原样转交 Apple Vision 的置信度（精确模式只有 0.3 / 0.5 / 1.0 这样的粗档），只能粗略参考。`camera.list` 带 `camera_available` / `microphone_available`，找不到设备时 `note` 说明原因。
- 剪贴板：`clipboard.get` / `clipboard.set`（只在 App 在前台时可用）。
- 多账号与账号间消息：`message.send`、`message.inbox`。

## 多个 Muse 账号

- 一台 iPhone 可以放多个 Muse 账号，每个账号有自己的配对和 SDK 令牌，上线后同时在线。删掉 App 重装后账号会自动恢复。
- 首页「账号」列出每个账号及其状态（主账号 / 辅助账号、是否在控制中、已配对 / 未配对、在线 / 离线）。
- **主账号**：点账号即设为主账号。删除主账号时下一个账号自动接任。
- **控制权**：同一时间只有一个账号能点按、打字、开关 App；用过的账号保持控制 60 秒，主账号可以直接接过来。截图、读界面不受限。
- **账号菜单（⋯）**：只管这个账号自己：设为主账号、写备注（最多 32 字）、更换 SDK 令牌（只收令牌）、重新蓝牙配对、替换配对（只收 `pairing.json`，先确认，会断开）、分享配对 / 令牌文件、忘记配对（令牌保留）、删除账号（Muse 云端的设备记录要在 Muse App 里删）。导入新账号在「添加账号」里。
- **分享（导出）**：文件和电脑版、安卓版通用。用系统分享面板（隔空投送、存到「文件」等）发出，临时文件分享完就删，不留在 App 里。分享配对后会问要不要在这台 iPhone 忘记它：两边不能同时在线。
- **对话**：「对话」标签像群聊一样查看账号之间的消息，可按账号筛选、可清空。
- 运行记录在「工具 › 运行记录」。

## 中转和代理

国内网络直连 Muse 不通时，在「Muse › 中转」填你自己部署的中转域名（只写域名，可带 `:端口`，留空直连官方）。部署方法见 [relay-worker](../relay-worker/README.md)。中转能看到 API 令牌，必须是你自己的。

也可以在「Muse › 网络代理」填代理，写法和电脑版 `proxy.txt` 一样：`http://主机:端口`、`https://...`、`socks5://主机:端口`（都可带 `用户:密码@`），或 `direct`；可写几行，用第一个。代理只给 Muse 的连接（API 和 Noise）用，可以和中转一起用。保存后立即重连。`device.health` 的 `proxy` 显示当前代理（不显示密码）。

## 拦截规则

「设置 › 拦截规则」里可以禁止 Muse 碰某些 App、链接和命令，保存后立即生效，只能在手机上改：

- **禁止的 App**：填 Bundle ID（可从已安装的 App 里选，结尾写 `*` 匹配一组）。Muse 不能打开、安装、卸载这些 App；它们在前台时，点按、打字、`ui.act` 都会被拒绝（Home、锁屏、音量键仍可用，可以先回桌面）。适合支付、银行这类 App。
- **禁止的链接**：以这些开头的链接不让打开（如 `alipay:`、`https://pay.example.com`；只写协议名表示这个协议的所有链接）。
- **禁止的命令**：列出的命令一律拒绝（如 `app.install`、`app.uninstall`、`location.set`，`*` 表示全部）。
- 「读不到前台 App 时也拒绝」：打开后，认不出前台 App 时也不让点按和打字。

被拦截时 Muse 收到 `reason=guard` 和原因。规则存成和电脑版一样的 `guard.json`，可以在页面底部直接粘贴或复制 JSON：

```json
{
  "block_apps": ["com.example.bank", "com.example.pay.*"],
  "block_urls": ["alipay:", "https://pay.example.com"],
  "commands": ["app.uninstall"],
  "strict": false,
  "max_actions": 200,
  "window_s": 600
}
```

`max_actions` / `window_s` 是动作预算：`window_s` 秒内最多做 `max_actions` 个动作（默认 600 秒 200 个，`0` = 不限），超了回 `not_sent` + `reason=budget`，防止 Muse 跑飞了一直点。

电脑版的 `exec`、`timeout_ms` 会保留但不用：iPhone 不能运行检查程序，`commands` 里列出的命令直接拒绝。它防的是误操作，不防故意绕过。

## 自动解锁

「设置 › 自动解锁」可以让 Muse 帮你解开锁屏（默认关）：

- 在这里输入锁屏密码点「保存密码」。密码只存在本机钥匙串（本机专用，不同步 iCloud），不写进设置、文件、运行记录，也不会发给 Muse。「删除密码」会同时关掉开关。
- 打开「允许 AI 解锁」后，Muse 调 `device.unlock`（不带密码）：点亮屏幕、调出密码键盘、用键盘输入保存的密码，再看锁屏状态。没锁时直接回 `already_unlocked`。
- 每次最多试 2 次；看到密码盘后连续 2 次打错，或没看到密码盘盲打、加起来连续 4 次没解开（不论分几次调用），就自动关掉开关并通知，Muse 不能再打开，要你在这里确认密码后重新打开。解开一次失败次数清零。
- Muse 也能用 `device.unlock_enable on=true/false` 开关它（没保存密码时打不开），每次都会记进运行记录并通知你。
- 锁屏用 `device.lock`（或 `input.keyboard keys=lock`）：先走 XCTest（主线程按锁屏键，再试 testmanagerd 的设备事件），不行再走 HID；只有 SpringBoard 读到已锁才算成功，已锁时回 `already_locked`。
- 手机重启后要先手动解锁一次，iOS 才让 App 读到密码。拦截规则的「禁止的命令」和动作预算同样管这两个命令；`device.health` 的 `auto_unlock` 显示状态和上次结果。

## 已知限制

- **要解锁**：手机锁屏时只能操作锁屏界面，要操作 App 得先解锁（可以打开「自动解锁」让 Muse 用你保存的密码解锁）。
- **系统密码要自己输**：Apple ID 密码这类系统密码框，Muse 不代输；锁屏密码只在你打开「自动解锁」后由 App 自己输入。
- **剪贴板 / 粘贴**：iOS 只让前台 App 用剪贴板。Muse Gadget 在后台时 `clipboard.*` 会直接报错说明原因；英文 / 数字改为逐键输入（如果当前是中文输入法，会变成拼音候选，先切到英文键盘），中文请开启「中文打字」。
- **没有选中输入框时不打字**：会返回 `reason=no_focus`，先点一下输入框。打完字后屏幕键盘可能有十几秒不弹出，属正常现象。
- **打字没回应时**：返回 `typing_timeout` 或 `busy`，文字可能已经部分打进去，请截图确认后再补；一直这样就 `input.xctest action=stop` 再 `start`，或把 App 划掉重开。
- **自动化提示**：开启中文打字后屏幕会一直显示「自动化正在运行」（系统强制，截图里看不到）。下线时会自动关闭；再上线后第一次打中文会自动重新开启。
- **后台保活**：只用粗略定位（不用 GPS，不存不传），上线或配对时开，下线就停；「设置 › 后台 › 离线也常驻」默认关。不占用声音和麦克风，通话不受影响。上划关掉 App 或重启手机后要重新打开一次 App。
- **配对入口消失是正常的**：配对后，「开发者模式」里不再出现「与 Muse Gadget 配对」，手机的配对设备列表里也可能看不到 Muse Gadget，不影响使用。本机配对丢了，到「工具 › 配对 › 重新配对（本机）」重新配。
- **没有** `system.run`、文件操作、`routine.*`、触发器通知、自定义命令；拦截规则不能运行检查程序（见上）。
- **更新**：重新用 Sideloadly 侧载新版 ipa。

## 许可

第三方许可见 [NOTICE](NOTICE)。

---

## English summary

Turns the iPhone into a Muse gadget that controls itself, no computer needed.

- **Needs:** iOS / iPadOS 17.4+ (iPhone or iPad, same ipa), Developer Mode, on 26 and older a pairing file made for the device on a computer (recommended: idevice_pair's "Remote pairing" file; lockdown files from iloader / jitterbugpair as fallback, some devices refuse those at step 2 with ConnectionReset), imported from the clipboard (copy its text on the Mac; Universal Clipboard; cleared after import) or as a file, Wi-Fi, a loopback VPN for 10.7.0.1 (LocalDevVPN, Shadowrocket "Include Route 10.7.0.1/32", Loon 3.5.3+ IP Rewrite; the only route), Sideloadly, and an SDK token or a `pairing.json` exported by the PC or Android hub.
- **Install:** iOS / iPadOS 27 and later: `MuseGadget-ios27.ipa` (no PlugIns/MuseGadgetRunner.xctest, the same signing surface as the build device-tested on iOS 27 on 2026-12-25); 26 and older: `MuseGadget-unsigned.ipa` (with the runner plugin the test host needs). Both come from an `ios-v*` pre-release or the iOS run's artifacts. Sign with a **development** certificate (a personal Apple ID in Sideloadly is fine): without get-task-allow (enterprise / distribution signing) testmanagerd refuses UI testing and every tap, read and typed text fails with XCTDaemonErrorDomain 41. `device.health` and `input.xctest` report `signing` (`summary`, `get_task_allow`, `profile_type` development / ad-hoc / enterprise / app-store / none, `team_name`, `certificate` + `certificate_kind` development / distribution, `profile_name`, `free_apple_id_profile`, `bundle_id`: tells an on-device signer's imported p12 + profile from a computer signer's personal Apple ID profile) and `build` (`commit`, `run_id`, `variant` standard / ios27, `plugin_present`); a 41 with no get-task-allow says so in its hint.
- **iOS 27+ baseline (2027-01-02, 蔡总):** 27 and later run what was last verified on an iPhone with iOS 27 (7bf36ac for taps and trees, 7d12a01 for startup and typing): the Personalized ddi-27C47 image (a DDI cryptex left by an earlier build is uninstalled first and logged; `ddi_mounted_method` is what is really mounted), the bridge authorizes with `authorize_test` as 7bf36ac did, automation is enabled on its own thread with no late-answer shortcut, events go direct first and through the daemon only on refusal (`event_path` applies below 27 only), records are portrait (`touch_rotation` default `portrait` on 27+), and the UI access probe is a diagnostic only (never blocks, testmanagerd's orientation is no evidence). Touches use XCTest only while automation is on, else HID; an XCTest refusal falls back to HID (`xctest_fallback`), an unanswered XCTest touch is not repeated. After the 90 s idle stop touches and ASCII typing go HID; Chinese typing and `ui.tree` / `ui.find` / `ui.act` / `ui.windows` reopen automation (`automation_reopened`). `device.selftest` gives the screenshot 15 s there (55 s in all), and a kept screenshot connection gets 3 s before a fresh one.
- **Setup (home screen steps):** pair (chosen by system version: on 27+ pair on device via Settings › Privacy & Security › Developer Mode › "Pair with Muse Gadget" with the code the app shows; on 26 and older import the computer-made pairing file, preferably idevice_pair's "Remote pairing" one; the app names the kind it imported, importing one kind deletes the other (file and Keychain copy), and a lockdown file for another UDID is refused), connect developer services, mount the DDI, add an account (import `pairing.json`, or save the token and pair over Bluetooth as MG-ios from the Muse app on another phone), go online. Then turn on UI automation (step 5; on iOS 18–26 taps, the UI tree and Chinese typing all need it: Settings › Developer › Enable UI Automation first; hold both volume buttons to stop). Set location permission to "Always" so it stays online when locked.
- **Muse can:** take screenshots (with the same coordinate grid as the PC and Android hubs, labels in touch coordinates; `grid=off` turns it off), read text and find images, read and act on UI controls and system alerts, tap and gesture (incl. pinch, multi-finger, home-screen multi-select), type (Chinese with Chinese typing on; typing never hangs: no answer within seconds returns `typing_timeout` / `busy` and nothing is typed twice; `cps`, `slow`, `soft_keys`), run action sequences and triggers, list / open / stop / install / uninstall apps and open links, simulate location, read device info and logs, use the clipboard while in front, and message between accounts.
- **DDI per system version (doronz88/DeveloperDiskImage, pinned tag):** iOS / iPadOS 17.0–26.3.x → Personalized mount through the image mounter, Xcode 27 image (ddi-27C47; newer images give more CoreDevice services); 26.4–26.x → installed as a cryptex through cryptexd, Xcode 27 Cryptex image (ddi-27C47), as Xcode, pymobiledevice3 and StikDebug do from 26.4 (a Personalized mount there reports success but starts no CoreDevice service or testmanagerd); 27 and later → the Personalized mount again (device-tested on iOS 27.2.1 in December 2026; every XCTDaemonErrorDomain 41 so far came with the cryptex route), a leftover DDI cryptex uninstalled first. While mounting, a progress bar under step 3 (and in 工具 › 开发者镜像) shows the speed test, each file's download (MB and file n of m), then the cryptex install / Personalized mount and the wait for the developer services. **Download source** (工具 › 开发者镜像 › 下载地址, also the 下载地址 menu under step 3; UserDefaults `ddi_source` / `ddi_custom_base`): Auto (default: one parallel speed test of GitHub and the jsDelivr mirrors cdn / fastly / gcore, the first 256 KB of Image.dmg with a 5 s limit each, fastest first with fallback to the next; the results go to 运行记录 as one 镜像测速 line), GitHub only, one jsDelivr mirror only, or Custom (a base URL the file names are appended to). Which source each file came from is logged too. **Manual import:** on a computer, download the files from github.com/doronz88/DeveloperDiskImage tag `ddi-27C47`, folder `PersonalizedImages/Xcode_iOS_DDI_Cryptex` (26.4+: 5 files) or `Xcode_iOS_DDI_Personalized` (26.3 and older: BuildManifest.plist, Image.dmg, Image.dmg.trustcache) with their names unchanged, AirDrop them and tap 导入镜像文件… (several at once or in parts; the app says what is still missing and never mounts by itself; BuildManifest.plist must parse). 删除已下载的镜像 clears the folder after a bad download. `device.health` adds `ddi_source`, `ddi_method` (planned), `ddi_mounted_method` (really mounted), `ddi_files_missing`. A download failure does not trigger the fallback. A failed cryptex install falls back once to the Personalized mount and reports both errors. The mount result carries `method` (`cryptex` / `personalized`) and `image` (the tag); 卸载 removes either.
- **Pairing-file round:** import names the file kind and recommends Remote pairing on 17–26; lockdown step-2 ConnectionReset and step-4 refusals point to an idevice_pair Remote pairing file first; lockdown files for another device are refused at import (UDID remembered after a connection, or read from the device in ≤3 s); texts say iPad on an iPad; after mounting the DDI the app reopens the tunnel over ~10 s until appservice/HID are listed, and when services are still missing it logs the full RSD service list to 运行记录 and `device.health` returns `service_names`.
- **Orientation (iPhone and iPad):** `screen.capture` turns the developer services' screenshot (the portrait framebuffer, or already upright on some systems) upright for the app in front and reports `orientation` (`portrait` / `landscape_right` (home button or bottom edge on the right) / `landscape_left` / `portrait_upside_down`), `orientation_source` (`interface` from XCTest, `device`, `setting`, or `cached` / `assumed` when nothing answered), `rotated`, `screen_points` (the screen in points that way up) and `touch_rotation`. Capture pixels, `ui.*` bounds and centers, `hit` and `input.touch` coordinates are one space: tap where the picture shows it. XCTest touches carry the interface orientation in the event record as WebDriverAgent does (`touch_rotation=record`, default); `input.xctest touch_rotation=portrait` turns the points into portrait points in the app instead, and `input.xctest orientation=landscape_left` (etc.) pins the orientation when auto reads it wrong (`orientation=auto` undoes it). Pixel touches after the screen turned answer `orientation_changed` (nothing touched): capture again. The pre-tap hit test checks that the element's frame holds the point and asks again with the portrait point when not (`hit.hit_space`; a `hint` when `unverified`). Frames are measured against the whole screen, also for an iPad app in a Stage Manager or Split View window. `device.info`, `device.health` (`geometry`) and `input.xctest` report the same; `device.selftest` has an orientation step.
- **No HID touch below iOS 27:** taps, swipes, pinch, multi-finger, drag_collect, `ui.act` (incl. scrolling) and `ui.alert` go through XCTest there, starting automation on the first touch; `via=hid` answers `reason=hid_unavailable` naming the XCTest route.
- **This round:** shows in Muse as "Muse Gadget iPad" on an iPad and "Muse Gadget iPhone" on an iPhone, registering `platform: "ios"` with the model identifier and system version in metadata; if Muse refuses the registration with an error about the platform, the app retries once as `linux` and remembers it (UserDefaults `muse_register_platform`). `device.health` has `control_ready` / `control_reason` (developer services connected and DDI mounted) and `version_info`. "Not paired" errors name the exact place in the app for the system version. `ui.find` reports `scanned` and `reason: "time_budget"` when the tree does not arrive in time; `screen.ocr` adds `score_source: "vision"` (Apple Vision's coarse confidence, a rough signal); `camera.list` adds `camera_available` / `microphone_available` and a `note` when none is found.
- **Two XCTest paths by system version:** chosen once at launch by the major version (`input.xctest` answers `xct_path`). iOS/iPadOS 27+ runs modern: only the in-process XCTest as last device-tested on an iPhone with iOS 27 (7bf36ac / 7d12a01; see the iOS 27+ baseline above), with no test host, stage 1, stage 2 relaunch, `_XCTestMain` or plug-in loading; `runner_mode` / `auto_relaunch` / `host_config` / `host_ctrl_caps` / `action=relaunch` answer `ok:false reason=not_applicable_ios27` there and change nothing. Below 27 runs legacy (runner_mode below). Code: `XCTPathModern.swift` / `XCTPathLegacy.swift`. On legacy, UI access never counts an answer about this app itself (testmanagerd's self-exemption) and is checked again when the front app changes; `runner_mode` / `host_config` / `host_ctrl_caps` are saved and take effect after `action=relaunch` (or reopening the app), shown as `settings.*.pending / in_use`; with `runner_mode=inprocess`, `action=relaunch` relaunches as a plain app that uses the in-process runner; a ui.tree with no system application element says it is most likely XCTDaemonErrorDomain 41, with the hint.
- **runner_mode (test host for iOS 18–26):** on iPadOS 26.7.3 testmanagerd authorized the app's pid (reply true), automation came on and trees read fine, yet every tap and query was refused ("Not authorized for performing UI testing actions"). A real UI test runner differs from XCTest run inside the app in two ways: XCTest's own driver joins the IDE's test session, and a test is running. The app can now be its own UI test host: it carries `PlugIns/MuseGadgetRunner.xctest` (one test that never ends and keeps the main run loop turning), the bridge is the IDE (testmanagerd control + test sessions, answers the runner's testRunnerReady, authorizes this pid, starts the test plan) and the app starts XCTest's driver with `_XCTestMain`. `input.xctest runner_mode=auto|inprocess|test_host` (auto: test_host below 27, in-process from 27, and on a refusal the app relaunches itself as a test host, at most once per 10 minutes; `auto_relaunch=false` turns that off); `action=relaunch` does it now (stage 2: DVT launches the app again the way Xcode launches a test host; this process ends and the new one reconnects and starts by itself in about 30 s; commands meanwhile answer `reason=relaunching`). `host_config=ide|local` and `host_ctrl_caps` are for diagnosis. In test_host mode automation never idle-stops (stopping would end the app), so the banner stays. Every step goes to 记录 ("test host 第 1/2/3 步", "test host（IDE 侧）", "stage 1", "stage 2"); `input.xctest` answers `runner_mode_in_use`, `test_host`, `stage1`. Keep the plug-in when signing.
- **Stage 1 (in-process runner, below 27 or when refused):** after automation is on, the app finishes XCTest's UI-automation setup the way a runner does (the IDE session in XCTest's configuration, `finishInitializationForUIAutomation`, `requestAutomationSessionForTestTargetWithPID:`, the daemon's socket to the IDE session) and logs each reply.
- **Idle stop and reopen (27+):** automation stops after `idle_close_s` idle seconds (default 90; the banner goes away; `input.xctest` answers `automation:false`, `automation_state: idle_stopped`, `idle_stopped_s_ago`, `note`). After that touches and gestures go HID and ASCII typing goes out as HID keys, as on the iOS 27 iPhone (no reopen just for them; the hit test does not ask the released session and says why). Chinese typing and `ui.tree` / `ui.find` / `ui.act` / `ui.windows` (also lock and opening a link in the background) reopen it first the way 开启 does (new session, automation on, banner back), then run, and answer `automation_reopened: true` + `reopen_ms`. A failed reopen answers `ok:false`, nothing sent, `reason=xctest_unavailable` (or `automation_needs_user`) with the hint. 运行记录: 「空闲 90 秒已停止自动化」, 「收到命令，自动重新开启自动化（…ms）」. Below 27 unchanged (commands already start XCTest; the test host never idle-stops).
- **`device.selftest`** has a budget per step and at most 45 s in all (`timed_out`, `skipped`, `slowest`, `elapsed_ms`); the hit test waits 0.6–2 s depending on recent answers and says why when there is no answer (`hit.why`: refused with testmanagerd's error / no reply within the budget / nothing there).
- **UI automation is required on iOS 18–26:** taps, swipes, the UI tree, the orientation from XCTest and Chinese typing all need Settings › Developer › Enable UI Automation plus step 5 「开启」. Before, with it missing (or testmanagerd not authorizing the app's XCTest session) every tap reported done/sent and nothing happened; now each touch / gesture / type first proves the runner is authorized (a SpringBoard read or testmanagerd's orientation) and otherwise answers `ok:false`, `reason=xctest_unavailable`, a hint with the setting path first, `route=none` (`allow_unauthorized=true` sends anyway for testing). Every touch result has `route` (`xctest_direct` / `xctest_daemon` / `wda` / `hid` / `none`), `xctest_authorized` and `ui_access`; `hit` is never missing (`{"answered": false, "why": ...}`); XCTest refusals (NSError, daemon completion error, swallowed XCTest failures) are returned as errors; `input.xctest event_path=auto|direct|daemon`, `action=check`. `ui.windows` answers `reason=front_unknown` instead of naming SpringBoard as if sure. Orientation order: setting → testmanagerd → SpringBoard services (no XCTest) → the last raw screenshot's shape (wider than tall = landscape, side by gravity) → gravity → UIDevice → cached → assumed (`orientation_source` interface / device / screenshot / motion / setting / cached / assumed, `orientation_via`); screenshots a system already delivers upright are not turned again (`shot_delivered`). `moved` compares how much of the picture changed (status bar left out, `moved_fraction`). `device.selftest` has a step "UI automation authorized" with the setting path first; `xctest.authorize` shows the testmanagerd service, its authorize reply and the RSD testmanagerd names.
- **Several Muse accounts**, a primary account and a 60 s control lock, notes, import / export through the Files app (same files as the PC and Android hubs), and a chat view.
- **Relay and proxy:** Muse › 中转 takes your own relay domain (see `relay-worker/`); Muse › 网络代理 takes a proxy written like the PC's `proxy.txt` (`http://`, `https://`, `socks5://`, optional `user:pass@`, or `direct`) for the Muse connection.
- **Interception rules (Settings › 拦截规则):** blocked apps (never opened, installed, uninstalled, touched or typed into while in front), blocked link prefixes and blocked commands, stored as a desktop-style `guard.json` (no checking program on iPhone: listed commands are refused).
- **Auto-unlock (Settings › 自动解锁, off by default):** the owner saves the lock-screen passcode (Keychain, this device only); with 「允许 AI 解锁」 on, `device.unlock` (no passcode parameter) wakes the screen, types it and checks the lock state; 2 wrong passcodes in a row with the pad seen (or 4 failures in all, counting blind tries when OCR missed the pad) turn it off until the owner turns it on again. `device.unlock_enable on=` toggles it; the owner is told.
- **Known limits:** unlock the phone first (or use auto-unlock); you type system passwords yourself; the clipboard works only while the app is in front; no shell, file commands, routines or custom commands; reopen the app after a swipe-kill or reboot; update by sideloading the new ipa.

Third-party notices: [NOTICE](NOTICE).
