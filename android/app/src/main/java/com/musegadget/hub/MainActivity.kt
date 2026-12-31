package com.musegadget.hub

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.bluetooth.BluetoothAdapter
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.LayerDrawable
import android.graphics.Typeface
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.HandlerThread
import android.os.Looper
import android.os.SystemClock
import android.provider.Settings
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.widget.EditText
import android.widget.HorizontalScrollView
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import org.json.JSONObject
import java.io.File

/** One screen: status and go online, permissions, the SDK token, pairing, the log. */
class MainActivity : Activity() {
    companion object {
        private const val IMPORT_REQUEST = 7
        private const val SCREEN_CAPTURE_REQUEST = 8
        private const val EXPORT_PAIRING_REQUEST = 9
        private const val EXPORT_TOKEN_REQUEST = 10
        const val EXTRA_UPDATE = "update"
        private const val NOTIFICATION_REQUEST = 2
        private const val STORAGE_REQUEST = 3
        private const val CAMERA_REQUEST = 23
        private const val MIC_REQUEST = 24
        private const val STATE_EXPORT_KIND = "export_kind"
        private const val STATE_PENDING_ADD = "pending_add"
        private const val RELAY_WORKER_ASSET = "relay-worker/worker.js"
        private const val CLOUDFLARE_DASH = "https://dash.cloudflare.com/"
        private const val STATE_EXPORT_ACCOUNT = "export_account"
        private const val STATE_PAIRING = "pairing"
        private const val STATE_PAIR_TEXT = "pair_text"
        /**
         * Pairing start/stop (Python pair_start/pair_stop and GadgetBle start/stop) run here, one at
         * a time and never on the main thread: GadgetBle.start waits up to 3 s per GATT service.
         * Process-wide, so a stop posted by a closing screen still runs after a start in flight.
         */
        private val pairOps = Handler(HandlerThread("muse-pair").apply { start() }.looper)
        /**
         * The pairing session as the process has it (GadgetBle and the Python session belong to
         * the process, not a screen): a recreated or second MainActivity sees the same flags.
         * Written on the main thread.
         */
        @Volatile private var pairing = false
        /** A start is running on pairOps. */
        @Volatile private var pairBusy = false
        /** Stop was pressed while that start was running; its stop is queued behind it on pairOps. */
        @Volatile private var pairCancelled = false
    }
    private lateinit var updateState: TextView
    private lateinit var updateButton: TextView
    private lateinit var updateManual: TextView
    private var updateTag = ""
    private val main = Handler(Looper.getMainLooper())
    private val ui = Ui(this)
    private lateinit var pill: TextView
    private lateinit var accountsView: LinearLayout
    private lateinit var runButton: TextView
    private lateinit var pairDot: View
    private lateinit var pairState: TextView
    private lateinit var account: EditText
    private lateinit var token: EditText
    private lateinit var proxy: EditText
    private lateinit var relay: EditText
    private lateinit var proxyTab: TextView
    private lateinit var relayTab: TextView
    private lateinit var proxyPane: LinearLayout
    private lateinit var relayPane: LinearLayout
    private var netRelay = false
    private lateinit var confirm: TextView
    private lateinit var logView: TextView
    private lateinit var statusDetail: TextView
    private val permRows = mutableMapOf<String, Pair<View, TextView>>()
    /** Each permission row's explanation line and its normal text (the screenshot row swaps it). */
    private val permWhy = mutableMapOf<String, Pair<TextView, String>>()
    /** 摄像头 / 麦克风 rows: options.json camera.enabled / microphone.enabled (musegadget/media.py). */
    private val mediaOn = mutableMapOf("camera" to false, "microphone" to false)
    private val mediaSwitch = mutableMapOf<String, TextView>()
    private val mediaAsk = mutableMapOf<String, TextView>()
    /** The cards the chips at the top jump to, by chip label. */
    private val sections = linkedMapOf<String, View>()
    private lateinit var scroll: ScrollView
    private lateinit var checkRows: LinearLayout
    private lateinit var checkState: TextView
    /** Accounts online at the last refresh (delete / forget warn that they drop at once). */
    private var onlineNames = setOf<String>()
    private var logOpen = false
    private lateinit var chatPreview: TextView
    private lateinit var chatBadge: TextView
    private lateinit var chatChip: TextView
    private var accountAutoFilled = false   // the 账号名 field was filled once with the only account
    private var lastRecoveryAttemptMs = 0L
    private var recoveryStartFailed = false
    /** The export waiting for its save location: kind and account, kept across process death. */
    private var pendingExportKind: String? = null
    private var pendingExportAccount: String? = null
    private lateinit var notifyWarning: TextView
    /** Status reads (Python, permissions, log file) run here, never on the main thread. */
    private val worker = HandlerThread("muse-ui-refresh").apply { start() }
    private val background = Handler(worker.looper)
    @Volatile private var refreshing = false
    private var refreshAgain = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        savedInstanceState?.let {
            pendingExportKind = it.getString(STATE_EXPORT_KIND)
            pendingAdd = it.getString(STATE_PENDING_ADD)   // the new account the file picker is for
            pendingExportAccount = it.getString(STATE_EXPORT_ACCOUNT)
            // GadgetBle and the Python pairing session belong to the process, not this Activity:
            // a rotation or theme recreate keeps them running, so pick the session back up.
            // (After the process died the flags start false: the saved one says it was pairing,
            // and the next refresh sees pair_status idle and cleans up.)
            if (it.getBoolean(STATE_PAIRING, false)) pairing = true
        }
        Palette.load(this)
        window.statusBarColor = Palette.BG
        window.navigationBarColor = Palette.BG
        @Suppress("DEPRECATION")
        if (!Palette.dark) window.decorView.systemUiVisibility = View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR or
            (if (Build.VERSION.SDK_INT >= 26) View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR else 0)
        val col = ui.column(ui.dp(16))
        col.addView(header())
        // Jump to a card: one compact row, D-pad focusable (filled in once the cards exist).
        val chips = ui.row().apply { setPadding(0, ui.dp(2), 0, ui.dp(2)) }
        col.addView(HorizontalScrollView(this).apply { isHorizontalScrollBarEnabled = false; addView(chips) },
            LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = ui.dp(12) })
        quickActions(col)
        aiChat(col)

        val perm = ui.card(col, "1", "权限", "点右边按钮去系统设置开启，开好后回到这里自动刷新。")
        sections["权限"] = perm
        permRow(perm, "accessibility", "无障碍服务", "必需：读屏幕、点击、输入") {
            Phone.openSettings(this, Settings.ACTION_ACCESSIBILITY_SETTINGS)
        }
        ui.add(perm, ui.text("如果服务被系统关闭，Android 要求手动重新开启；App 不能静默代开。", 12f, Palette.SUB), 8)
        permRow(perm, "battery_unrestricted", "电池不受限制", "建议：防止后台被系统杀掉") {
            @Suppress("BatteryLife")
            Phone.openSettings(this, Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, withPackage = true)
        }
        permRow(perm, "oem_background", "自启动 / 后台运行", "部分国产系统需在厂商设置允许自启动和后台运行") {
            Phone.openAutostart(this)
        }
        if (Build.VERSION.SDK_INT >= 31) permRow(perm, "exact_alarm", "闹钟和提醒", "建议：让看门狗在后台被杀后能自动恢复服务") {
            Phone.openSettings(this, Settings.ACTION_REQUEST_SCHEDULE_EXACT_ALARM, withPackage = true)
        }
        permRow(perm, "notifications", "通知", "显示在线、连接及需处理提醒") { askNotifications() }
        if (Build.VERSION.SDK_INT >= 30) permRow(perm, "all_files", "所有文件访问", "可选：让 Muse 读写手机文件") {
            Phone.openSettings(this, Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION, withPackage = true)
        } else if (Build.VERSION.SDK_INT >= 23) permRow(perm, "all_files", "存储", "可选：让 Muse 读写 Download 等共享文件夹") {
            openStorage()
        }
        permRow(perm, "screenshots", "截图备用", "无障碍截图不可用时，可授权独立屏幕录制；只支持截图，不支持远程点击") {
            requestProjection()
        }
        mediaRow(perm, "camera", "摄像头", "拍照、录像")
        mediaRow(perm, "microphone", "麦克风", "录音、录像的声音")
        ui.add(perm, ui.text("摄像头和麦克风默认关闭：打开「允许 Muse 使用」后 Muse 才能拍照、录像、录音（系统还没问过时会同时请你授权）；使用时屏幕上会显示提示。", 12f, Palette.SUB), 8)

        val acct = ui.card(col, "2", "账号与令牌", "令牌在 Muse App 的开发者设置里，mgst_ 开头。")
        sections["账号"] = acct
        account = ui.field("账号名（留空 = 主账号）")
        ui.add(acct, account, 14)
        token = ui.field("粘贴 SDK 令牌", password = true)
        ui.add(acct, token)
        // Changes the token of an account already here (after confirming); a new account is
        // made only by 添加账号 below (paste a token there), never by saving over a new name.
        ui.add(acct, ui.primary("更换令牌") {
            val name = account.text.toString().trim()
            val pasted = token.text.toString().trim()
            val who = if (name.isEmpty()) "主账号" else "账号 $name"
            if (pasted.isEmpty()) { toast("先粘贴令牌"); return@primary }
            AlertDialog.Builder(this).setTitle("更换${who}的 SDK 令牌？")
                .setMessage("会覆盖${who}现在的令牌。新账号请用下面的“添加账号 › 粘贴”。")
                .setPositiveButton("更换") { _, _ ->
                    py({ Py.call("change_token", name, pasted) }) { r ->
                        val e = r.optString("error")
                        when {
                            e.startsWith("no account") -> toast("还没有$who：新账号请用“添加账号 › 粘贴”（只有令牌也可以）")
                            r.has("error") -> toast("令牌不对：$e")
                            else -> {
                                clearClipboardIf(pasted); toast("已更换")
                                if (token.text.toString().trim() == pasted) token.setText("")
                                refresh()
                            }
                        }
                    }
                }
                .setNegativeButton("取消", null).show()
        }, 12)
        // The owner's note on the account above, shown beside its name (notes.json, shared with the PC).
        val note = ui.field("账号备注（可选，最多 32 字，留空删除）")
        ui.add(acct, note, 14)
        ui.add(acct, ui.secondary("保存备注") {
            val name = account.text.toString().trim()
            val text = note.text.toString()
            py({ Py.call("set_note", name, text) }) { r ->
                toast(if (r.has("error")) "没保存：${r.optString("error")}" else "已保存")
            }
        }, 8)
        // Network: one card, two side-by-side toggles (代理 / 中转) choosing which input shows.
        // Both values are kept and saved together; with both set the relay goes through the proxy.
        val net = ui.card(col, null, "网络代理与中转", "两项都可选，可以同时设置：同时设置时中转经代理连接。")
        sections["网络"] = net
        val tabs = ui.row()
        proxyTab = ui.text("", 14f, Palette.TEXT, true).apply {
            gravity = Gravity.CENTER; maxLines = 1; setPadding(ui.dp(12), ui.dp(11), ui.dp(12), ui.dp(11))
        }
        relayTab = ui.text("", 14f, Palette.TEXT, true).apply {
            gravity = Gravity.CENTER; maxLines = 1; setPadding(ui.dp(12), ui.dp(11), ui.dp(12), ui.dp(11))
        }
        ui.clickable(proxyTab, 12) { selectNet(false) }
        ui.clickable(relayTab, 12) { selectNet(true) }
        tabs.addView(proxyTab, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply { marginEnd = ui.dp(5) })
        tabs.addView(relayTab, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply { marginStart = ui.dp(5) })
        ui.add(net, tabs, 14)
        proxyPane = ui.column()
        proxyPane.addView(ui.text("代理（可选，多个用逗号隔开，重启生效）", 12f, Palette.SUB))
        proxy = ui.field("http://主机:端口 或 socks5://主机:端口")
        proxy.setText(Prefs.proxy(this))
        ui.add(proxyPane, proxy, 8)
        ui.add(proxyPane, ui.text("支持 http:// 和 socks5://，可带账号密码；留空不走代理。", 11f, Palette.HINT), 6)
        ui.add(net, proxyPane, 14)
        relayPane = ui.column()
        relayPane.addView(ui.text("中转域名（可选，自备）", 12f, Palette.SUB))
        relay = ui.field("relay.example.com（留空走官方）")
        relay.setText(Prefs.relay(this))
        ui.add(relayPane, relay, 8)
        ui.add(relayPane, ui.text("填你自己部署的中转域名，只写域名（可带 :端口），留空直连官方。" +
            "中转转发 API 和 Noise（Noise 端到端加密）；配对仍按官方地址校验；设了代理时经代理连中转。", 11f, Palette.HINT), 6)
        ui.add(relayPane, ui.secondary("部署说明与代码") { showRelayGuide() }, 10)
        ui.add(net, relayPane, 14)
        val netWatch = object : android.text.TextWatcher {
            override fun beforeTextChanged(t: CharSequence?, a: Int, b: Int, c: Int) {}
            override fun onTextChanged(t: CharSequence?, a: Int, b: Int, c: Int) {}
            override fun afterTextChanged(e: android.text.Editable?) { paintNetTabs() }
        }
        selectNet(Prefs.relay(this).isNotEmpty())
        proxy.addTextChangedListener(netWatch)
        relay.addTextChangedListener(netWatch)
        ui.add(net, ui.secondary("保存") {
            val proxyText = proxy.text.toString().trim()
            val relayText = relay.text.toString().trim()
            val stateDir = App.stateDir(this).absolutePath
            val app = applicationContext
            this@MainActivity.background.post {
                val r = try { Py.call("setup", stateDir, proxyText, relayText) }
                        catch (e: Exception) { JSONObject().put("error", e.message ?: "保存出错") }
                main.post {
                    if (r.has("error")) {
                        toast(r.getString("error"))
                    } else {
                        Prefs.setProxy(app, proxyText)
                        Prefs.setRelay(app, relayText)
                        paintNetTabs()
                        toast(if (relayText.isEmpty()) "已保存" else "已保存，中转：${r.optString("relay", relayText)}")
                    }
                }
            }
        }, 14)

        val pair = ui.card(col, "3", "配对",
            "用另一台手机打开 Muse App，添加设备，点 MuseGadget-xxxxxx。配对时本机蓝牙名会临时改掉，结束后改回。")
        sections["配对"] = pair
        val stateRow = ui.row().apply { background = ui.round(Palette.FIELD, 12); setPadding(ui.dp(14), ui.dp(12), ui.dp(14), ui.dp(12)) }
        pairDot = ui.dot(Palette.SUB)
        stateRow.addView(pairDot, LinearLayout.LayoutParams(ui.dp(8), ui.dp(8)).apply { marginEnd = ui.dp(10) })
        pairState = ui.text("未在配对", 14f, Palette.SUB)
        stateRow.addView(pairState)
        ui.add(pair, stateRow, 14)
        confirm = ui.primary("确认配对") { confirmPairing() }.apply { background = ui.ripple(ui.round(Palette.WARN, 14)); setTextColor(0xFF1A1A1A.toInt()) }
        confirm.visibility = View.GONE
        ui.add(pair, confirm, 12)
        val pairButtons = ui.row()
        pairButtons.addView(ui.primary("开始配对") { startPairing() }, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        pairButtons.addView(ui.secondary("停止") { stopPairing("已停止") },
            LinearLayout.LayoutParams(0, WRAP_CONTENT, 0.6f).apply { marginStart = ui.dp(10) })
        ui.add(pair, pairButtons, 12)
        // 添加账号 › 导入: always a new account (named first), never over one already here.
        // One row: the file picker, plus folder and paste for devices without one (TV boxes).
        ui.add(pair, ui.text("添加账号：导入另一台设备导出的配对", 13f, Palette.TEXT, true), 14)
        val importRow = ui.row()
        importRow.addView(ui.secondary("选择文件") { addAccount { pendingAdd = it; pickImportFiles() } }.apply { maxLines = 1; setPadding(ui.dp(6), ui.dp(13), ui.dp(6), ui.dp(13)) }, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        importRow.addView(ui.secondary("从文件夹") { addAccount { importFromFolders(it) } }.apply { maxLines = 1; setPadding(ui.dp(6), ui.dp(13), ui.dp(6), ui.dp(13)) },
            LinearLayout.LayoutParams(0, WRAP_CONTENT, 0.62f).apply { marginStart = ui.dp(8) })
        importRow.addView(ui.secondary("粘贴") { addAccount { importByPaste(it) } }.apply { maxLines = 1; setPadding(ui.dp(6), ui.dp(13), ui.dp(6), ui.dp(13)) },
            LinearLayout.LayoutParams(0, WRAP_CONTENT, 0.45f).apply { marginStart = ui.dp(8) })
        ui.add(pair, importRow, 10)
        // Which account an import goes to: the 账号名 field above (blank = main), said plainly.
        val importTarget = ui.text("", 12f, Palette.WARN)
        fun showTarget() { val n = account.text.toString().trim()
            importTarget.text = "导出/忘记对象：" + (if (n.isEmpty()) "主账号（账号名为空）" else "账号 $n") + "，改上面的账号名或点顶部账号切换。导入总是新建账号。" }
        showTarget()
        account.addTextChangedListener(object : android.text.TextWatcher {
            override fun beforeTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) {}
            override fun onTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) {}
            override fun afterTextChanged(s: android.text.Editable?) { showTarget() }
        })
        ui.add(pair, importTarget, 6)
        ui.add(pair, ui.text("导入会先问新账号的名字，不会覆盖已有账号；要换已有账号的令牌或配对，点顶部的账号。" +
            "选另一台设备导出的 pairing.json 和 sdk_token：另一台手机/电视用下面的导出；" +
            "电脑上在 %LOCALAPPDATA%\\MuseGadgetWin（Linux 在 /var/lib/muse-gadget）。" +
            "导入后原来那台要停掉，同一份配对只能一台在线。", 12f, Palette.SUB), 8)
        val exportRow = ui.row()
        exportRow.addView(ui.secondary("导出配对文件") { confirmExport("pairing") }.apply { maxLines = 1; setPadding(ui.dp(6), ui.dp(13), ui.dp(6), ui.dp(13)) }, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        exportRow.addView(ui.secondary("导出令牌") { confirmExport("token") }.apply { maxLines = 1; setPadding(ui.dp(6), ui.dp(13), ui.dp(6), ui.dp(13)) },
            LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply { marginStart = ui.dp(8) })
        ui.add(pair, exportRow, 10)
        ui.add(pair, ui.text("配对文件含登录凭据，令牌也可用于账号连接；请只保存到可信位置。导出后可在另一台设备选择这两个文件导入，同一份配对不能同时在线。", 12f, Palette.WARN), 8)
        ui.add(pair, ui.flat("忘记这个账号的配对", Palette.BAD) {
            val n = account.text.toString().trim()
            confirmForget(n.ifEmpty { "main" }, n.ifEmpty { "主账号" })
        }, 6)
        if (pairing) {
            setPair(savedInstanceState?.getString(STATE_PAIR_TEXT) ?: "配对中…", Palette.CYAN)
            main.post { refresh() }
        }

        sections["外观"] = appearance(col)

        val dev = ui.card(col, null, "设备名称", "Muse 里显示的名字。留空用默认，保存后自动重新上线。")
        ui.add(dev, ui.text("显示名称（中文可以，最多 64 字）", 12f, Palette.SUB), 14)
        val displayName = ui.field("${Build.MANUFACTURER} ${Build.MODEL}")
        ui.add(dev, displayName, 8)
        ui.add(dev, ui.text("型号 ID（小写字母、数字、-）", 12f, Palette.SUB), 14)
        val modelId = ui.field("")
        ui.add(dev, modelId, 8)
        ui.add(dev, ui.text("型号名称（只能英文）", 12f, Palette.SUB), 14)
        val modelName = ui.field("")
        ui.add(dev, modelName, 8)
        // Read off the main thread; a field the owner already typed into (or restored) is kept.
        // Save waits for it: saving the empty fields first would wipe the saved names.
        var devLoaded = false
        py({ Py.call("device") }) { saved ->
            devLoaded = true
            val names = saved.optJSONObject("saved") ?: JSONObject()
            modelId.hint = saved.optString("model_id")
            modelName.hint = saved.optString("model_name")
            if (displayName.text.isEmpty()) displayName.setText(names.optString("display_name"))
            if (modelId.text.isEmpty()) modelId.setText(names.optString("model_id"))
            if (modelName.text.isEmpty()) modelName.setText(names.optString("model_name"))
        }
        ui.add(dev, ui.primary("保存设备名称") {
            if (!devLoaded) { toast("还在读取已保存的名称，稍等一下再保存"); return@primary }
            val shownName = displayName.text.toString()
            val id = modelId.text.toString()
            val model = modelName.text.toString()
            val wasRunning = Prefs.wantRunning(this)
            py({ Py.call("save_device", shownName, id, model).also { r ->
                // Decided here, off the screen: a closed screen skips the callback, not the restart.
                if (!r.has("error") && wasRunning) DaemonService.restart(applicationContext)
            } }) { r ->
                if (r.has("error")) {
                    val e = r.optString("error")
                    toast(when {
                        e.startsWith("display_name") -> "显示名称最多 64 字，不能换行"
                        e.startsWith("model_id") -> "型号 ID 只能用小写字母、数字和 -"
                        e.startsWith("model_name") -> "型号名称只能用英文字符，不能有引号和反斜杠"
                        else -> "没保存：$e"
                    })
                    return@py
                }
                if (wasRunning) {
                    toast("已保存，正在重新上线")
                    main.postDelayed({ if (!isFinishing && !isDestroyed) refresh() }, 2000)
                } else toast("已保存，下次上线生效")
            }
        }, 12)

        val upd = ui.card(col, null, "更新", "从 GitHub 正式发布的版本更新，装的时候系统会让你确认。")
        sections["更新"] = upd
        updateState = ui.text("当前 v${packageManager.getPackageInfo(packageName, 0).versionName}", 13f, Palette.SUB)
        ui.add(upd, updateState, 12)
        updateButton = ui.secondary("检查更新") { updateClicked() }
        ui.add(upd, updateButton, 10)
        updateManual = ui.flat("打开下载页（手动更新）", Palette.ACCENT) { openUrl(ApkUpdate.RELEASES_URL) }
        updateManual.visibility = View.GONE
        ui.add(upd, updateManual, 6)
        if (intent?.getBooleanExtra(EXTRA_UPDATE, false) == true || ApkUpdate.due(this)) checkUpdate()

        val log = ui.card(col, null, "运行日志")
        sections["日志"] = log
        logView = ui.text("", 11f, Palette.MONO).apply {
            typeface = Typeface.MONOSPACE; background = ui.round(Palette.FIELD, 12)
            setPadding(ui.dp(12), ui.dp(10), ui.dp(12), ui.dp(10)); setTextIsSelectable(true)
        }
        val toggle = ui.flat("展开", Palette.SUB) {}
        toggle.setOnClickListener {
            logOpen = !logOpen
            refresh()
            toggle.text = if (logOpen) "收起" else "展开"
        }
        val logButtons = ui.row()
        logButtons.addView(toggle, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        logButtons.addView(ui.flat("清除日志", Palette.SUB) {
            AlertDialog.Builder(this).setTitle("清除运行日志？").setMessage("删除本机保存的运行日志（最多约 3 MB），不影响账号和配对。")
                .setPositiveButton("清除") { _, _ ->
                    background.post {
                        val r = try { Py.call("clear_log") } catch (e: Exception) { JSONObject().put("error", e.message ?: "出错了") }
                        main.post {
                            if (isFinishing || isDestroyed) return@post
                            toast(if (r.has("error")) "没清除：${r.optString("error")}"
                                else "已清除 ${r.optLong("freed_bytes") / 1024} KB")
                            refresh()
                        }
                    }
                }.setNegativeButton("取消", null).show()
        }, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        logButtons.addView(ui.flat("导出日志", Palette.SUB) { confirmExportLog(diagnose = false) },
            LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        // Buttons first: a long log below them must not push them out of reach (accessibility tree).
        ui.add(log, logButtons, 8)
        ui.add(log, logView, 6)

        val check = ui.card(col, null, "健康自检", "检查权限、代理和账号在线；点黄色或红色的行去处理。")
        sections["自检"] = check
        checkState = ui.text("还没自检", 13f, Palette.SUB)
        ui.add(check, checkState, 12)
        checkRows = ui.column()
        ui.add(check, checkRows, 4)
        ui.add(check, ui.secondary("一键自检") { runSelfCheck() }, 10)
        ui.add(check, ui.flat("报告此设备", Palette.SUB) { reportDevice() }, 6)

        // 对话 opens its own screen; its chip shows how many messages are unread.
        chatChip = ui.chip("对话") { openChat() }
        chips.addView(chatChip, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { marginEnd = ui.dp(8) })
        for ((label, card) in sections) chips.addView(ui.chip(label) { scrollTo(card) },
            LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { marginEnd = ui.dp(8) })

        col.addView(ui.text("Muse Gadget · 开源于 GitHub caichengle666/muse-gadget-hub", 11f, Palette.HINT).apply {
            gravity = Gravity.CENTER; setPadding(0, ui.dp(20), 0, ui.dp(8))
        }, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))

        // A fixed id lets the scroll position survive recreate() after a theme pick.
        scroll = ScrollView(this).apply { id = 1; setBackgroundColor(Palette.BG); addView(col); isFillViewport = true }
        // Android 15 draws apps edge to edge: keep content clear of the status and navigation bars.
        scroll.setOnApplyWindowInsetsListener { v, insets ->
            @Suppress("DEPRECATION")
            v.setPadding(0, insets.systemWindowInsetTop, 0, insets.systemWindowInsetBottom)
            insets
        }
        setContentView(scroll)
        // TV remote: start on the main button, not on the first text field (no keyboard pops up).
        if (savedInstanceState == null) scroll.post { if (!scroll.isInTouchMode) runButton.requestFocus() }
    }

    private fun scrollTo(card: View) {
        scroll.smoothScrollTo(0, (card.top - ui.dp(8)).coerceAtLeast(0))
        // D-pad: move focus into the card too, so the next key press acts there.
        if (!scroll.isInTouchMode) card.post { card.requestFocus(View.FOCUS_DOWN) }
    }

    /** 常用操作: restart the daemon, reconnect, screenshot grant, diagnostics export. */
    private fun quickActions(col: LinearLayout) {
        val card = ui.card(col, null, "常用操作")
        val rowA = ui.row()
        val rowB = ui.row()
        fun add(row: LinearLayout, t: String, first: Boolean, action: () -> Unit) =
            row.addView(ui.secondary(t, action).apply { maxLines = 1; setPadding(ui.dp(6), ui.dp(12), ui.dp(6), ui.dp(12)) },
                LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply { if (!first) marginStart = ui.dp(8) })
        add(rowA, "重启守护", true) { restartDaemon("正在重启守护") }
        add(rowA, "重新连接", false) { reconnect() }
        add(rowB, "授权截图", true) { requestProjection() }
        add(rowB, "导出诊断", false) { confirmExportLog(diagnose = true) }
        ui.add(card, rowA, 12)
        ui.add(card, rowB, 8)
        ui.add(card, ui.secondary("拦截规则与自定义命令") { openRules() }, 8)
    }

    /** Stop the daemon and start it again (all accounts go offline for a moment). */
    private fun restartDaemon(message: String) {
        recoveryStartFailed = false
        toast(message)
        // The old run must end before the new one starts (DaemonService.restart waits): two runs
        // side by side would connect every account twice. It finishes even if this screen closes.
        DaemonService.restart(this) { ok -> afterRestart(ok) }
    }

    private fun afterRestart(ok: Boolean) {
        lastRecoveryAttemptMs = SystemClock.elapsedRealtime()
        recoveryStartFailed = !ok
        if (isFinishing || isDestroyed) return
        if (!ok) toast("系统拦截了后台服务启动。请检查电池限制和厂商自启动设置。")
        refresh()
    }

    /** Accounts waiting to retry try at once (network_up); a stopped daemon is started instead. */
    private fun reconnect() {
        if (!Prefs.wantRunning(this) || !DaemonService.alive) { restartDaemon("正在启动守护"); return }
        background.post {
            val ok = try { Py.raw("network_up"); true } catch (e: Exception) { false }
            main.post {
                if (isFinishing || isDestroyed) return@post
                if (ok) toast("正在重新连接") else restartDaemon("重新连接没成功，正在重启守护")
                main.postDelayed({ refresh() }, 1500)
            }
        }
    }

    /** Screen capture as a fallback for screenshots (MediaProjection). */
    private fun requestProjection() {
        try {
            val manager = getSystemService(MEDIA_PROJECTION_SERVICE) as android.media.projection.MediaProjectionManager
            // Android 14+ offers "single app" capture by default; screenshots need the whole display.
            val capture = if (Build.VERSION.SDK_INT >= 34)
                manager.createScreenCaptureIntent(android.media.projection.MediaProjectionConfig.createConfigForDefaultDisplay())
            else manager.createScreenCaptureIntent()
            startActivityForResult(capture, SCREEN_CAPTURE_REQUEST)
        } catch (e: Exception) { toast("这台设备不支持屏幕录制授权") }
    }

    private fun openStorage() {
        if (Build.VERSION.SDK_INT >= 30)
            Phone.openSettings(this, Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION, withPackage = true)
        else if (Build.VERSION.SDK_INT >= 23) requestPermissions(arrayOf(Manifest.permission.READ_EXTERNAL_STORAGE,
            Manifest.permission.WRITE_EXTERNAL_STORAGE), STORAGE_REQUEST)
    }

    /** What only the app can see, for Python's self_check (read off the main thread). */
    private fun phoneChecks(): JSONObject {
        val p = try { Phone.permissions(applicationContext) } catch (e: Exception) { JSONObject() }
        return p.put("notifications", notificationsGranted())
            .put("sdk", Build.VERSION.SDK_INT)
            .put("projection_granted", Prefs.projectionGranted(this))
            .put("projection_alive", ProjectionService.instance != null)
    }

    private fun selfCheckJson(): JSONObject = try {
        Py.call("self_check", phoneChecks().toString(), Prefs.proxy(this))
    } catch (e: Exception) { JSONObject().put("error", e.message ?: "自检出错") }

    /** A self check under way: a second tap waits for it instead of queueing another run. */
    @Volatile private var checking = false

    private fun runSelfCheck() {
        if (checking) return
        checking = true
        checkState.text = "正在自检…（代理最多等 3 秒）"
        background.post {
            val r = try { selfCheckJson() } finally { checking = false }
            main.post { if (!isFinishing && !isDestroyed) showSelfCheck(r) }
        }
    }

    private fun showSelfCheck(r: JSONObject) {
        checkRows.removeAllViews()
        if (r.has("error")) { checkState.text = "自检没完成：${r.optString("error")}"; return }
        val rows = r.optJSONArray("rows") ?: org.json.JSONArray()
        var bad = 0; var warn = 0
        for (i in 0 until rows.length()) {
            val row = rows.optJSONObject(i) ?: continue
            val level = row.optString("level")
            if (level == "bad") bad++ else if (level == "warn") warn++
            val color = when (level) { "ok" -> Palette.OK; "bad" -> Palette.BAD; else -> Palette.WARN }
            val line = ui.row().apply { setPadding(ui.dp(8), ui.dp(8), ui.dp(8), ui.dp(8)) }
            line.addView(ui.dot(color), LinearLayout.LayoutParams(ui.dp(9), ui.dp(9)).apply { marginEnd = ui.dp(12) })
            val texts = ui.column()
            texts.addView(ui.text("${row.optString("name")}：${row.optString("detail")}", 14f, Palette.TEXT, true))
            val hint = row.optString("hint")
            if (hint.isNotEmpty()) texts.addView(ui.text("→ $hint", 12f, Palette.SUB))
            line.addView(texts, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
            val fix = row.optString("fix")
            if (level != "ok" && fix.isNotEmpty()) ui.clickable(line, 12) { fixCheck(fix) }
            ui.add(checkRows, line, 4)
        }
        checkState.text = "自检 ${r.optString("time")}：" + when {
            bad > 0 -> "$bad 项要处理" + (if (warn > 0) "，$warn 项建议处理" else "")
            warn > 0 -> "$warn 项建议处理"
            else -> "全部正常"
        }
    }

    /** A self-check row's fix: the setting or action the matching permission row opens. */
    private fun fixCheck(fix: String) {
        when (fix) {
            "accessibility" -> Phone.openSettings(this, Settings.ACTION_ACCESSIBILITY_SETTINGS)
            "battery" -> @Suppress("BatteryLife")
                Phone.openSettings(this, Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, withPackage = true)
            "storage" -> openStorage()
            "notifications" -> askNotifications()
            "screenshots" -> requestProjection()
            "proxy" -> { selectNet(false); sections["网络"]?.let { scrollTo(it) }; proxy.requestFocus() }
            "accounts" -> sections["账号"]?.let { scrollTo(it) }
            "run" -> reconnect()
        }
    }

    /** 报告此设备: show the whole redacted report, then open the GitHub form filled with it. */
    private fun reportDevice() {
        toast("正在生成报告…")
        background.post {
            val r = try { Py.call("device_report", phoneChecks().toString()) }
                catch (e: Exception) { JSONObject().put("error", e.message ?: "出错了") }
            main.post {
                if (isFinishing || isDestroyed) return@post
                if (r.has("error")) { toast("没生成：${r.optString("error")}"); return@post }
                AlertDialog.Builder(this).setTitle("报告此设备")
                    .setMessage("下面是要发到 GitHub 的全部内容（不含令牌、设备 ID、IP 和账号），打开后还可以修改：\n\n" +
                        r.optString("text"))
                    .setPositiveButton("打开 GitHub") { _, _ -> openUrl(r.optString("url")) }
                    .setNegativeButton("取消", null).show()
            }
        }
    }

    /** 导出日志 / 导出诊断: warn what it holds, then write a redacted copy. */
    private fun confirmExportLog(diagnose: Boolean) {
        AlertDialog.Builder(this).setTitle(if (diagnose) "导出诊断？" else "导出运行日志？")
            .setMessage("日志可能含设备名、账号名和代理地址；令牌、密码和代理账号密码会去掉。" +
                (if (diagnose) "\n诊断还会附上一次自检结果。" else "") + "\n只发给你信任的人。")
            .setPositiveButton("导出") { _, _ -> exportLog(diagnose) }
            .setNegativeButton("取消", null).show()
    }

    /** Download when writable (TV boxes: adb or a file manager can reach it), else our own folder. */
    private fun exportLog(diagnose: Boolean) {
        toast(if (diagnose) "正在导出诊断…" else "正在导出日志…")
        background.post {
            val summary = if (diagnose) selfCheckJson().toString(2) else ""
            val shared = try {
                File(android.os.Environment.getExternalStorageDirectory(), "Download").takeIf { it.isDirectory && it.canWrite() }
            } catch (e: Exception) { null }
            val folders = listOfNotNull(shared, getExternalFilesDir("export"))
            var r = JSONObject().put("error", "本机没有可写的存储")
            for (dir in folders) {
                r = try { Py.call("export_log", dir.absolutePath, summary) }
                    catch (e: Exception) { JSONObject().put("error", e.message ?: "写入失败") }
                if (!r.has("error")) break
            }
            main.post {
                if (isFinishing || isDestroyed) return@post
                // No FileProvider in this app, so no share sheet: say where the file is.
                toast(if (r.has("error")) "导出失败：${r.optString("error")}" else "已保存：${r.optString("path")}")
            }
        }
    }

    /** Accent colour swatches and dark / light / system; a pick redraws the screen. */
    private fun appearance(col: LinearLayout): View {
        val look = ui.card(col, null, "外观")
        ui.add(look, ui.text("主题色", 12f, Palette.SUB), 14)
        val swatches = ui.row().apply { setPadding(0, ui.dp(4), 0, ui.dp(4)) }
        Palette.accents.forEachIndexed { i, acc ->
            val fill = ui.gradient(99, acc.a, acc.b)
            val dot = View(this).apply {
                contentDescription = acc.name
                background = if (acc === Palette.accent) LayerDrawable(arrayOf(
                    GradientDrawable().apply { shape = GradientDrawable.OVAL; setStroke(ui.dp(2), acc.a) }, fill,
                )).apply { val g = ui.dp(5); setLayerInset(1, g, g, g, g) } else fill
                setOnClickListener { Prefs.setAccent(this@MainActivity, i); recreate() }
                ui.focus(this, 99, Palette.TEXT)
            }
            swatches.addView(dot, LinearLayout.LayoutParams(ui.dp(42), ui.dp(42)).apply { marginEnd = ui.dp(12) })
        }
        ui.add(look, HorizontalScrollView(this).apply { isHorizontalScrollBarEnabled = false; addView(swatches) }, 8)
        ui.add(look, ui.text("背景", 12f, Palette.SUB), 16)
        val seg = ui.row().apply {
            background = ui.round(Palette.FIELD, 14, Palette.LINE); val p = ui.dp(4); setPadding(p, p, p, p)
        }
        val current = Prefs.mode(this)
        for ((key, label) in Palette.modes) {
            val on = key == current
            seg.addView(ui.text(label, 14f, if (on) Palette.ON_HEAD else Palette.SUB, true).apply {
                gravity = Gravity.CENTER; setPadding(0, ui.dp(10), 0, ui.dp(10))
                if (on) background = ui.gradient(11, Palette.ACCENT, Palette.ACCENT2)
                setOnClickListener { Prefs.setMode(this@MainActivity, key); recreate() }
                ui.focus(this, 11)
            }, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        }
        ui.add(look, seg, 8)
        return look
    }

    /** The top card: logo, name, version, online state, accounts and the big start button. */
    private fun header(): View {
        val card = ui.column(ui.dp(20)).apply { background = ui.gradient(24, Palette.accent.headA, Palette.accent.headB) }
        val top = ui.row()
        top.addView(ImageView(this).apply { setImageResource(R.mipmap.ic_launcher) },
            LinearLayout.LayoutParams(ui.dp(52), ui.dp(52)).apply { marginEnd = ui.dp(14) })
        val names = ui.column()
        names.addView(ui.text("Muse Gadget", 21f, Palette.ON_HEAD, true))
        names.addView(ui.text("让 Muse 操作这台手机 · v${packageManager.getPackageInfo(packageName, 0).versionName}",
            12f, Palette.ON_HEAD_SUB))
        top.addView(names, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        pill = ui.text("", 12f, Palette.ON_HEAD, true).apply { setPadding(ui.dp(10), ui.dp(5), ui.dp(10), ui.dp(5)) }
        top.addView(pill)
        card.addView(top)
        accountsView = ui.column()
        ui.add(card, accountsView, 16)
        statusDetail = ui.text("", 12f, Palette.ON_HEAD_SUB)
        ui.add(card, statusDetail, 8)
        notifyWarning = ui.text("⚠ 通知已关闭：无障碍被关、服务停止、更新待确认等提醒都看不到。点这里开启。",
            13f, 0xFFFFFFFF.toInt(), true).apply {
            background = ui.round(0xFFDC2626.toInt(), 12)
            setPadding(ui.dp(12), ui.dp(10), ui.dp(12), ui.dp(10))
            visibility = View.GONE
            setOnClickListener { askNotifications() }
            ui.focus(this, 12, Palette.ON_HEAD)
        }
        ui.add(card, notifyWarning, 10)
        runButton = ui.text("", 16f, Palette.accent.headA, true).apply {
            gravity = Gravity.CENTER; isClickable = true
            background = ui.ripple(ui.round(0xFFFFFFFF.toInt(), 16))
            setPadding(0, ui.dp(15), 0, ui.dp(15))
            setOnClickListener {
                if (Prefs.wantRunning(this@MainActivity) && DaemonService.alive) {
                    DaemonService.stop(this@MainActivity)
                    recoveryStartFailed = false
                } else requestDaemonStart(reportFailure = true)
                main.postDelayed({ refresh() }, 500)
            }
            ui.focus(this, 16)
        }
        ui.add(card, runButton, 16)
        return card
    }

    /** A permission line: dot, name, why, and a button (null action = nothing to open). */
    private fun permRow(parent: LinearLayout, key: String, name: String, why: String, open: (() -> Unit)?) {
        val row = ui.row()
        val dot = ui.dot(Palette.SUB)
        row.addView(dot, LinearLayout.LayoutParams(ui.dp(9), ui.dp(9)).apply { marginEnd = ui.dp(12) })
        val texts = ui.column()
        texts.addView(ui.text(name, 15f, Palette.TEXT, true))
        val whyView = ui.text(why, 12f, Palette.SUB)
        texts.addView(whyView)
        permWhy[key] = whyView to why
        row.addView(texts, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        val state = ui.text("", 13f, Palette.TEXT, true).apply {
            gravity = Gravity.CENTER; setPadding(ui.dp(14), ui.dp(7), ui.dp(14), ui.dp(7))
            if (open != null) setOnClickListener { open() }
            ui.focus(this, 99)
        }
        row.addView(state)
        ui.add(parent, row, 16)
        permRows[key] = dot to state
    }

    private fun showPerm(key: String, ok: Boolean, canOpen: Boolean, label: String? = null) {
        val (dot, state) = permRows[key] ?: return
        dot.background = ui.round(if (ok) Palette.OK else Palette.WARN, 99)
        state.text = label ?: if (ok) "已开启" else if (canOpen) "去开启" else "不可用"
        state.setTextColor(if (ok) Palette.OK else if (canOpen) Palette.ON_HEAD else Palette.SUB)
        state.isClickable = !ok && canOpen
        state.isFocusable = state.isClickable
        state.background = if (ok) ui.round(0x1A22C55E, 99)
        else if (canOpen) ui.ripple(ui.gradient(99, Palette.ACCENT, Palette.ACCENT2)) else ui.round(Palette.FIELD, 99)
    }

    override fun onResume() {
        super.onResume()
        ensureDaemonRunning(reportFailure = true, force = true)
        if (Build.VERSION.SDK_INT >= 33 && !notificationsGranted() && !Prefs.askedNotifications(this)) {
            Prefs.setAskedNotifications(this, true)
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), NOTIFICATION_REQUEST)
        }
        main.post(ticker)
        Prefs.updateError(this)?.let { Prefs.setUpdateError(this, null); showUpdateFailure(it) }
        loadMedia()
    }

    // -- 权限 › 摄像头 / 麦克风 ------------------------------------------------------------

    private fun mediaPermission(kind: String) =
        if (kind == "camera") Manifest.permission.CAMERA else Manifest.permission.RECORD_AUDIO

    /** A 权限 row (status), then 「允许 Muse 使用」, 请求 and 打开设置 under it. */
    private fun mediaRow(parent: LinearLayout, kind: String, name: String, why: String) {
        permRow(parent, kind, name, why, null)
        val row = ui.row()
        val switch = ui.chip("☐ 允许 Muse 使用") { toggleMedia(kind) }
        row.addView(switch, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        val ask = ui.chip("请求") { askMedia(kind) }
        row.addView(ask, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { marginStart = ui.dp(8) })
        row.addView(ui.chip("打开设置") { Phone.openSettings(this, Settings.ACTION_APPLICATION_DETAILS_SETTINGS, withPackage = true) },
            LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { marginStart = ui.dp(8) })
        row.setPadding(ui.dp(21), 0, 0, 0)
        ui.add(parent, row, 8)
        mediaSwitch[kind] = switch
        mediaAsk[kind] = ask
    }

    /** Android asks again after a refusal until the owner picks "don't ask again"; then only the settings page helps. */
    private fun mediaCanAsk(kind: String): Boolean {
        val permission = mediaPermission(kind)
        if (Media.granted(this, permission)) return false
        return !Prefs.askedMedia(this, kind) || shouldShowRequestPermissionRationale(permission)
    }

    private fun showMedia() {
        for (kind in listOf("camera", "microphone")) {
            val granted = Media.granted(this, mediaPermission(kind))
            val asked = Prefs.askedMedia(this, kind)
            val on = mediaOn[kind] == true
            showPerm(kind, granted, false, if (granted) "已允许" else if (asked) "未允许" else "未询问")
            permRows[kind]?.first?.background = ui.round(if (granted) Palette.OK else if (on) Palette.WARN else Palette.SUB, 99)
            mediaSwitch[kind]?.apply {
                text = if (on) "☑ 允许 Muse 使用" else "☐ 允许 Muse 使用"
                setTextColor(if (on) Palette.ACCENT else Palette.TEXT)
                contentDescription = "允许 Muse 使用" + (if (kind == "camera") "摄像头" else "麦克风") + (if (on) "（已开启）" else "（已关闭）")
            }
            val canAsk = mediaCanAsk(kind)
            mediaAsk[kind]?.apply {
                isEnabled = canAsk
                alpha = if (canAsk) 1f else 0.45f
            }
        }
    }

    private fun loadMedia(): Unit = py({ Py.call("media_options") }) { r ->
        if (!r.has("error")) { mediaOn["camera"] = r.optBoolean("camera"); mediaOn["microphone"] = r.optBoolean("microphone") }
        showMedia()
    }

    private fun askMedia(kind: String) {
        if (!mediaCanAsk(kind)) { showMedia(); return }
        Prefs.setAskedMedia(this, kind, true)
        requestPermissions(arrayOf(mediaPermission(kind)), if (kind == "camera") CAMERA_REQUEST else MIC_REQUEST)
    }

    /** 「允许 Muse 使用」: saved at once; turning it on also asks Android when it still can. */
    private fun toggleMedia(kind: String) {
        val on = mediaOn[kind] != true
        py({ Py.call("media_set", kind, if (on) "true" else "false") }) { r ->
            if (r.has("error")) { toast("没有保存：" + r.optString("error")); loadMedia(); return@py }
            mediaOn["camera"] = r.optBoolean("camera"); mediaOn["microphone"] = r.optBoolean("microphone")
            showMedia()
            val name = if (kind == "camera") "摄像头" else "麦克风"
            if (!on) { toast("已关闭${name}"); return@py }
            // The daemon's foreground service picks up the camera / microphone types now.
            DaemonService.start(this)
            when {
                Media.granted(this, mediaPermission(kind)) -> toast("已允许 Muse 使用${name}")
                mediaCanAsk(kind) -> askMedia(kind)
                else -> toast("已打开，但系统没有授权${name}：点“打开设置”在权限里允许")
            }
        }
    }

    private fun notificationsGranted(): Boolean =
        (Build.VERSION.SDK_INT < 33 ||
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED) &&
            Alerts.notificationsEnabled(this)

    /** Ask for POST_NOTIFICATIONS (13+); after a refusal Android only lets the settings page change it. */
    private fun askNotifications() {
        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED &&
            (!Prefs.askedNotifications(this) || shouldShowRequestPermissionRationale(Manifest.permission.POST_NOTIFICATIONS))) {
            Prefs.setAskedNotifications(this, true)
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), NOTIFICATION_REQUEST)
            return
        }
        val intent = if (Build.VERSION.SDK_INT >= 26)
            Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, packageName)
        else Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, android.net.Uri.parse("package:$packageName"))
        try { startActivity(intent) } catch (e: Exception) {
            Phone.openSettings(this, Settings.ACTION_APPLICATION_DETAILS_SETTINGS, withPackage = true)
        }
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        pendingExportKind?.let { outState.putString(STATE_EXPORT_KIND, it) }
        pendingAdd?.let { outState.putString(STATE_PENDING_ADD, it) }
        pendingExportAccount?.let { outState.putString(STATE_EXPORT_ACCOUNT, it) }
        outState.putBoolean(STATE_PAIRING, pairing || pairBusy)
        if (pairing || pairBusy) outState.putString(STATE_PAIR_TEXT, pairState.text.toString())
    }

    override fun onPause() {
        main.removeCallbacks(ticker)
        super.onPause()
    }

    private val ticker = object : Runnable {
        override fun run() {
            refresh()
            main.postDelayed(this, 2000)
        }
    }

    /** What the screen shows, read off the main thread. */
    private class Snapshot(val status: JSONObject, val perms: JSONObject, val pair: JSONObject?, val log: String,
                           val chat: JSONObject = JSONObject())

    /** 对话 on the home page: one line with the newest message and the unread count; tap opens the 对话 screen. */
    private fun aiChat(col: LinearLayout) {
        val card = ui.row().apply {
            setPadding(ui.dp(16), ui.dp(12), ui.dp(16), ui.dp(12))
            background = ui.ripple(ui.round(Palette.CARD, 20, Palette.LINE))
        }
        card.addView(ui.text("对话", 15f, Palette.TEXT, true), LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { marginEnd = ui.dp(10) })
        chatPreview = ui.text("暂无消息", 13f, Palette.SUB).apply { maxLines = 1; ellipsize = android.text.TextUtils.TruncateAt.END }
        card.addView(chatPreview, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        chatBadge = ui.text("", 11f, 0xFFFFFFFF.toInt(), true).apply {
            gravity = Gravity.CENTER; minWidth = ui.dp(20); visibility = View.GONE
            setPadding(ui.dp(6), ui.dp(1), ui.dp(6), ui.dp(1)); background = ui.round(Palette.BAD, 99)
        }
        card.addView(chatBadge, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { marginStart = ui.dp(8) })
        card.addView(ui.text("›", 18f, Palette.SUB), LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { marginStart = ui.dp(8) })
        ui.clickable(card, 20) { openChat() }
        col.addView(card, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = ui.dp(14) })
    }

    private fun openChat() = startActivity(Intent(this, ChatActivity::class.java))

    private fun openRules() = startActivity(Intent(this, RulesActivity::class.java))

    private fun renderChat(chat: JSONObject) {
        val list = Chat.parse(chat)
        val unread = Chat.unread(this, list)
        val m = list.firstOrNull()
        chatPreview.text = if (m == null) "暂无消息" else
            "${m.fromName} → ${m.toName}：${m.text.ifEmpty { "（无正文）" }.replace('\n', ' ')}"
        chatPreview.setTextColor(if (m != null && !m.ok) Palette.BAD else Palette.SUB)
        chatBadge.visibility = if (unread > 0) View.VISIBLE else View.GONE
        chatBadge.text = if (unread > 99) "99+" else unread.toString()
        chatChip.text = if (unread > 0) "对话 · $unread" else "对话"
        chatPreview.contentDescription = (if (m == null) "对话：暂无消息" else "对话：最新 ${m.shortTime} ${chatPreview.text}") +
            (if (unread > 0) "，$unread 条未读" else "")
    }

    /** Reads status off the main thread, then draws it; overlapping calls fold into one more pass. */
    private fun refresh() {
        ensureDaemonRunning()
        if (refreshing) { refreshAgain = true; return }
        refreshing = true
        val wantPair = pairing
        val logLines = if (logOpen) 60 else 8
        val app = applicationContext
        background.post {
            val snap = try {
                val s = try { Py.call("status") } catch (e: Exception) { JSONObject().put("error", e.message) }
                val p = try { Phone.permissions(app) } catch (e: Exception) { JSONObject() }
                val ps = if (wantPair) try { Py.call("pair_status") } catch (e: Exception) { JSONObject() } else null
                val chat = try { Py.call("ai_chat", 200) } catch (e: Exception) { JSONObject() }
                Snapshot(s, p, ps, tail(File(App.stateDir(app), "muse-gadget.log"), logLines), chat)
            } catch (e: Exception) { null }
            main.post {
                refreshing = false
                if (isFinishing || isDestroyed) return@post
                if (snap != null) render(snap)
                if (refreshAgain) { refreshAgain = false; refresh() }
            }
        }
    }

    /** Each account still connecting: the step it is on and its last failure (linkstatus.text). */
    private fun linkLines(s: org.json.JSONObject): String {
        val link = s.optJSONObject("link") ?: return ""
        val online = s.optJSONArray("online")
        val up = (0 until (online?.length() ?: 0)).map { online!!.optString(it) }.toSet()
        val lines = link.keys().asSequence().filter { it !in up }.mapNotNull { name ->
            val text = link.optJSONObject(name)?.optString("text").orEmpty()
            if (text.isEmpty()) null else (if (link.length() > 1) "${name}：" else "") + text
        }.toList()
        return if (lines.isEmpty()) "" else "\n" + lines.joinToString("\n")
    }

    private fun render(snap: Snapshot) {
        val s = snap.status
        val running = Prefs.wantRunning(this)
        val serviceAlive = DaemonService.alive
        val online = s.optJSONArray("online")?.length() ?: 0
        val p = snap.perms
        val accessibilityEnabled = p.optBoolean("accessibility_enabled", p.optBoolean("accessibility"))
        val accessibilityConnected = p.optBoolean("accessibility_connected", p.optBoolean("accessibility"))
        val batteryUnrestricted = p.optBoolean("battery_unrestricted", true)
        val healthy = running && serviceAlive && accessibilityEnabled && accessibilityConnected && online > 0
        val blocked = running && !serviceAlive && recoveryStartFailed
        pill.text = when {
            !running -> "○ 离线"
            blocked -> "! 恢复受限"
            !serviceAlive -> "↻ 恢复中"
            !accessibilityEnabled -> "! 无障碍关闭"
            !accessibilityConnected -> "! 无障碍未连"
            online > 0 -> "● 在线"
            !batteryUnrestricted -> "! 电池限制"
            else -> "● 连接中"
        }
        pill.setTextColor(when {
            healthy -> 0xFF86EFAC.toInt()
            blocked -> Palette.BAD
            !running -> 0xFFD4D4E8.toInt()
            else -> 0xFFFFD166.toInt()
        })
        pill.background = ui.round(when {
            healthy -> 0x3322C55E
            blocked -> 0x33EF4444
            !running -> 0x22FFFFFF
            else -> 0x33F59E0B
        }, 99)
        runButton.text = when {
            !running -> "启动上线"
            serviceAlive -> "停止"
            else -> "立即恢复"
        }
        statusDetail.text = when {
            !running -> "自动上线已关闭。"
            blocked -> "系统未接受后台服务启动；检查电池限制和厂商自启动 / 后台运行设置。"
            !serviceAlive -> "后台守护正在恢复；若持续不在线，请检查电池限制和厂商后台设置。"
            !accessibilityEnabled -> "无障碍服务已关闭：请手动重新开启，App 不能代为打开。"
            !accessibilityConnected -> "无障碍已启用但服务未连接：检查设置后返回此页。"
            !batteryUnrestricted -> "后台服务运行中，但电池优化仍限制后台；部分手机还需单独允许自启动。"
            online > 0 -> "后台守护运行中 · $online 个账号在线"
            else -> "后台守护运行中 · 正在连接 Muse" + linkLines(s)
        } + (s.optString("relay").let { if (it.isEmpty()) "" else "\n经中转：$it" })
        accountsView.removeAllViews()
        onlineNames = (0 until (s.optJSONArray("online")?.length() ?: 0)).map { s.optJSONArray("online")!!.optString(it) }.toSet()
        val accounts = s.optJSONArray("accounts")
        // One account and an empty field: aim imports/exports at it, not at an empty main (once).
        if (!accountAutoFilled && accounts != null && accounts.length() == 1 && account.text.toString().isBlank()) {
            accountAutoFilled = true
            val only = accounts.getJSONObject(0).optString("name")
            if (only.isNotEmpty() && only != "main") account.setText(only)
        }
        if (accounts == null || accounts.length() == 0)
            accountsView.addView(ui.text("还没有账号：先在下面“添加账号”粘贴令牌或导入配对，再配对", 13f, Palette.ON_HEAD_SUB))
        else for (i in 0 until accounts.length()) {
            val a = accounts.getJSONObject(i)
            val paired = a.getBoolean("paired")
            val hasToken = a.getBoolean("sdk_token")
            val runtimeAccounts = s.optJSONObject("control")?.optJSONArray("accounts")
            var runtime: org.json.JSONObject? = null
            if (runtimeAccounts != null) for (j in 0 until runtimeAccounts.length()) {
                val candidate = runtimeAccounts.optJSONObject(j)
                if (candidate?.optString("name") == a.optString("name")) { runtime = candidate; break }
            }
            val controlInfo = s.optJSONObject("control")?.optJSONObject("control")
            val isController = controlInfo?.optString("holder") == a.optString("name")
            val leftS = controlInfo?.optInt("left_s", 0) ?: 0
            val line = ui.row().apply { setPadding(0, ui.dp(3), 0, ui.dp(3)) }
            val onlineNow = runtime?.optBoolean("connected") == true
            line.addView(ui.dot(if (onlineNow) Palette.OK else if (paired && hasToken) Palette.WARN else Palette.SUB),
                LinearLayout.LayoutParams(ui.dp(7), ui.dp(7)).apply { marginEnd = ui.dp(10) })
            val shownName = a.optString("label").ifEmpty { a.getString("name") }
            val noteText = a.optString("note")
            line.addView(ui.text(if (noteText.isEmpty()) shownName else "$shownName · $noteText", 14f, Palette.ON_HEAD, true),
                LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
            val labels = mutableListOf(if (onlineNow) "在线" else "离线",
                if (runtime?.optBoolean("primary") == true) "主账号" else null,
                if (isController) (if (leftS > 0) "控制中 ${leftS}s" else "控制中") else null,
                if (paired) "已配对" else "未配对", if (hasToken) "有令牌" else "缺令牌")
            line.addView(ui.text(labels.filterNotNull()
                .joinToString(" · "), 12f, Palette.ON_HEAD_SUB))
            // Tap: make it the primary account (and pick it for the fields below).
            val rowName = a.getString("name")
            val isPrimary = runtime?.optBoolean("primary") == true
            ui.clickable(line, 10, Palette.ON_HEAD) { choosePrimary(rowName, shownName, paired, isPrimary, onlineNow) }
            accountsView.addView(line)
            val recent = runtime?.optJSONArray("recent_commands")
            val last = recent?.optJSONObject(0)
            val recentText = if (last == null) "最近命令：暂无" else
                "最近命令：${last.optString("command")} · ${if (last.optBoolean("ok")) "成功" else "失败"} · ${last.optLong("duration_ms")} ms" +
                    (if (!last.optBoolean("ok") && last.optString("error").isNotEmpty()) " · ${last.optString("error")}" else "")
            accountsView.addView(ui.text(recentText, 11f, Palette.ON_HEAD_SUB).apply {
                setPadding(ui.dp(17), 0, 0, ui.dp(3))
            })
            // The latest message this account sent to / got from another account (memory only, no text).
            val message = runtime?.optJSONObject("recent_message")
            val messageText = if (message == null) "最近消息：暂无" else {
                val from = message.optString("from_label").ifEmpty { message.optString("from_account") }
                val to = message.optString("to_label").ifEmpty { message.optString("to_account") }
                val time = message.optString("time")   // 2026-12-21T17:30:05+08:00, local
                val shownTime = if (time.length >= 16) time.substring(5, 10) + " " + time.substring(11, 16) else time
                "最近消息：$from → $to · $shownTime · ${if (message.optBoolean("ok")) "成功" else "失败"}"
            }
            accountsView.addView(ui.text(messageText, 11f, Palette.ON_HEAD_SUB).apply {
                setPadding(ui.dp(17), 0, 0, ui.dp(3))
            })
        }
        showPerm("accessibility", accessibilityEnabled && accessibilityConnected, true, when {
            !accessibilityEnabled -> "去开启"
            !accessibilityConnected -> "未连接"
            else -> "已连接"
        })
        showPerm("battery_unrestricted", batteryUnrestricted, true)
        showPerm("oem_background", false, true, "去设置")
        if (Build.VERSION.SDK_INT >= 31) showPerm("exact_alarm", DaemonService.canExact(this), true)
        val notifyOk = notificationsGranted()
        showPerm("notifications", notifyOk, true)
        notifyWarning.visibility = if (notifyOk) View.GONE else View.VISIBLE
        showPerm("screenshots", p.getBoolean("screenshots"), true, when {
            p.optBoolean("media_projection_session_alive") -> "录制中"
            p.optBoolean("accessibility_screenshots") -> "无障碍截图可用"
            else -> "授权截图"
        })
        // MediaProjection never survives a reboot (or the app being killed): say so plainly.
        // (Not when accessibility screenshots work: nothing is lost then, as self_check says.)
        val projectionLost = Prefs.projectionGranted(this) && ProjectionService.instance == null &&
            !p.optBoolean("accessibility_screenshots")
        permWhy["screenshots"]?.let { (view, normal) ->
            view.text = if (projectionLost) "截图授权已失效（重启后需重新授权）" else normal
            view.setTextColor(if (projectionLost) Palette.WARN else Palette.SUB)
        }
        if (projectionLost) showPerm("screenshots", false, true, "重新授权")
        if (p.optBoolean("media_projection_session_alive")) {
            permRows["screenshots"]?.second?.apply {
                text = "停止"
                isClickable = true
                isFocusable = true
                setTextColor(Palette.BAD)
                background = ui.ripple(ui.round(0x22EF4444, 99))
                setOnClickListener {
                    Prefs.setProjectionGranted(this@MainActivity, false)     // stopped on purpose: no "lost" prompt
                    ProjectionService.stop(this@MainActivity); main.postDelayed({ refresh() }, 500)
                }
            }
        } else permRows["screenshots"]?.second?.apply {
            // setOnClickListener makes a view clickable: keep showPerm's choice (not when already OK).
            val clickable = isClickable
            setOnClickListener { requestProjection() }
            isClickable = clickable
        }
        if (p.has("all_files")) showPerm("all_files", p.getBoolean("all_files"), true)
        showMedia()
        val ps = snap.pair
        if (pairing && ps != null && ps.optString("phase") == "idle") {
            // Restored after the process died: the Python session and GadgetBle are gone.
            pairing = false
            confirm.visibility = View.GONE
            setPair("未在配对", Palette.SUB)
            // Put the phone's own Bluetooth name back (GadgetBle.stop restores the saved one),
            // unless a newer session started meanwhile.
            val app = applicationContext
            pairOps.post {
                try {
                    if (Py.call("pair_status").optString("phase") == "idle") GadgetBle.stop(app)
                } catch (e: Exception) {}
            }
        } else if (pairing && ps != null) {
            val phase = ps.optString("phase")
            setPair(when (phase) {
                "waiting" -> "等待 Muse App 连接…（${GadgetBle.lastError.ifEmpty { "广播中" }}）"
                "confirm" -> "Muse App 要求确认：点下面的确认配对"
                "provisioning" -> "正在保存账号…"
                "paired" -> "配对成功"
                "failed" -> "配对失败：${ps.optString("message")}"
                else -> phase
            }, when (phase) { "paired" -> Palette.OK; "failed" -> Palette.BAD; else -> Palette.CYAN })
            confirm.visibility = if (phase == "confirm") View.VISIBLE else View.GONE
            if (phase == "paired") main.postDelayed({ stopPairing("配对成功，点上面的启动上线") }, 1500)
        }
        logView.text = snap.log.ifEmpty { "还没有日志" }
        renderChat(snap.chat)
    }

    private fun ensureDaemonRunning(reportFailure: Boolean = false, force: Boolean = false) {
        if (!Prefs.wantRunning(this)) {
            recoveryStartFailed = false
            return
        }
        if (DaemonService.alive) {
            recoveryStartFailed = false
            return
        }
        val now = SystemClock.elapsedRealtime()
        if (!force && now - lastRecoveryAttemptMs < 15_000L) return
        requestDaemonStart(reportFailure)
    }

    private fun requestDaemonStart(reportFailure: Boolean) {
        lastRecoveryAttemptMs = SystemClock.elapsedRealtime()
        val started = try { DaemonService.start(this) } catch (e: Exception) { false }
        recoveryStartFailed = !started
        if (!started && reportFailure) toast("系统拦截了后台服务启动。请检查电池限制和厂商自启动设置。")
    }

    private fun setPair(message: String, color: Int) {
        pairState.text = message
        pairState.setTextColor(if (color == Palette.SUB) Palette.SUB else Palette.TEXT)
        pairDot.background = ui.round(color, 99)
    }

    private fun tail(file: File, lines: Int): String = try {
        file.readLines().takeLast(lines).joinToString("\n")
    } catch (e: Exception) { "" }

    private fun startPairing() {
        val needed = if (Build.VERSION.SDK_INT >= 31)
            arrayOf(Manifest.permission.BLUETOOTH_ADVERTISE, Manifest.permission.BLUETOOTH_CONNECT) else emptyArray()
        val missing = needed.filter { checkSelfPermission(it) != PackageManager.PERMISSION_GRANTED }
        if (missing.isNotEmpty()) {
            requestPermissions(missing.toTypedArray(), 1)
            return
        }
        val bt = BluetoothAdapter.getDefaultAdapter()
        if (bt == null || !bt.isEnabled) {
            toast("请先打开蓝牙")
            @Suppress("MissingPermission")
            startActivity(Intent(BluetoothAdapter.ACTION_REQUEST_ENABLE))
            return
        }
        if (pairBusy) return
        if (Prefs.wantRunning(this)) DaemonService.stop(this)
        val name = account.text.toString().trim()
        val app = applicationContext
        pairBusy = true
        pairCancelled = false
        setPair("正在开始配对…", Palette.CYAN)
        pairOps.post {
            var started: String? = null
            var error: String? = null
            try {
                val ready = Py.call("pair_start", name, false)
                when {
                    ready.optString("error") == "already paired" ->
                        error = "这个账号已配对；要重新配对，先点“忘记这个账号的配对”"
                    ready.has("error") -> error = ready.getString("error")
                    !GadgetBle.start(app, ready.getString("name"), ready.getString("node_id"), ready.getString("firmware")) -> {
                        error = "蓝牙广播失败：${GadgetBle.lastError}"
                        try { Py.raw("pair_stop") } catch (e: Exception) {}
                    }
                    else -> started = ready.getString("name")
                }
            } catch (e: Exception) {
                error = "开始配对失败：${e.message ?: "出错了"}"
                try { GadgetBle.stop(app) } catch (x: Exception) {}
                try { Py.raw("pair_stop") } catch (x: Exception) {}
            }
            main.post {
                // Process-wide first: a screen recreated meanwhile picks the session up.
                pairBusy = false
                if (started != null && !pairCancelled) pairing = true
                if (isFinishing || isDestroyed) return@post
                if (pairCancelled) return@post
                if (started != null) {
                    setPair("广播中：${started}", Palette.CYAN)
                } else {
                    setPair(error ?: "未在配对", Palette.BAD)
                    toast(error ?: "开始配对失败")
                }
            }
        }
    }

    /**
     * The owner's confirm press. Off the main thread: Python answers over GadgetBle.notify,
     * which waits up to 2 s per packet and throws when the other phone does not take it.
     */
    private fun confirmPairing() {
        confirm.isEnabled = false
        background.post {
            val message = try {
                if (Py.raw("pair_confirm")?.toBoolean() == true) "已确认" else "现在不需要确认"
            } catch (e: Exception) { "确认没发出去：${e.message ?: "蓝牙出错"}" }
            main.post {
                if (isFinishing || isDestroyed) return@post
                confirm.isEnabled = true
                toast(message)
                refresh()
            }
        }
    }

    /** Tap on an account at the top: make it primary, forget its pairing, or delete it. */
    private fun choosePrimary(name: String, shown: String, paired: Boolean, isPrimary: Boolean, online: Boolean) {
        account.setText(if (name == "main") "" else name)
        val actions = mutableListOf<Pair<String, () -> Unit>>()
        if (paired && !isPrimary) actions += "设为主账号\n没指定账号的消息都发给它；不删除任何东西" to {
            runAccountCall("set_primary", name) { "已切换，$shown 是主账号" } }
        actions += "更换 SDK 令牌\n只换令牌，配对不动" to { changeToken(name, shown) }
        actions += (if (paired) "替换配对\n用另一台设备导出的 pairing.json 覆盖这里的配对（先确认）"
                    else "导入配对\n用另一台设备导出的 pairing.json") to { replacePairing(name, shown, paired) }
        if (paired) actions += "忘记配对\n删掉本机这份配对，令牌保留；之后可重新配对" to { confirmForget(name, shown) }
        actions += "删除这个账号\n删掉本机的配对和令牌；Muse 云端仍列着这台设备，需在 Muse App 里移除" to {
            confirmDelete(name, shown) }
        val state = when { isPrimary -> "（主账号）"; !paired -> "（未配对）"; else -> "" } +
            (if (online) " · 在线" else "")
        AlertDialog.Builder(this).setTitle(shown + state)
            .setItems(actions.map { it.first }.toTypedArray()) { _, i -> actions[i].second() }
            .setNegativeButton("取消", null).show()
    }

    /** One more question when the account is online now: the action cuts it off at once. */
    private fun confirmIfOnline(name: String, shown: String, what: String, go: () -> Unit) {
        if (name !in onlineNames && !(name == "main" && "main" in onlineNames)) { go(); return }
        AlertDialog.Builder(this).setTitle("$shown 正在线上")
            .setMessage("${what}后它会立即断开，Muse 发给它的命令会失败。")
            .setPositiveButton("仍然$what") { _, _ -> go() }
            .setNegativeButton("取消", null).show()
    }

    private fun confirmDelete(name: String, shown: String) {
        val what = if (name == "main") "删掉主账号在本机的配对和令牌（文件夹保留）。"
            else "删掉这个账号在本机的配对、令牌、备注和文件夹。"
        AlertDialog.Builder(this).setTitle("删除 $shown？")
            .setMessage(what + "要再用需重新配对。\nMuse 云端仍会列出这台设备，需在 Muse App 里另外移除。" +
                "\n只想换主账号请用“设为主账号”，不会删除任何东西。")
            .setPositiveButton("删除") { _, _ -> confirmIfOnline(name, shown, "删除") {
                runAccountCall("delete_account", name) {
                    if (it.has("primary")) "已删除，主账号换成 ${it.optString("primary")}" else "已删除 $shown" } } }
            .setNegativeButton("取消", null).show()
    }

    private fun confirmForget(name: String, shown: String) {
        AlertDialog.Builder(this).setTitle("忘记 $shown 的配对？")
            .setMessage("删掉本机这份配对，令牌保留；之后可重新配对或导入配对文件。\nMuse 云端的设备记录不受影响。")
            .setPositiveButton("忘记配对") { _, _ -> confirmIfOnline(name, shown, "忘记配对") {
                forgetPairing(if (name == "main") "" else name) } }
            .setNegativeButton("取消", null).show()
    }

    private fun runAccountCall(fn: String, name: String, done: (JSONObject) -> String) {
        background.post {
            val r = try { Py.call(fn, name) } catch (e: Exception) { JSONObject().put("error", e.message ?: "出错了") }
            main.post {
                if (isFinishing || isDestroyed) return@post
                toast(if (r.has("error")) "没成功：${r.optString("error")}" else done(r))
                if (!r.has("error") && fn == "delete_account") account.setText("")
                main.postDelayed({ refresh() }, 2500)
            }
        }
    }

    /** Off the main thread: forget rejects bad account names (ValueError) and touches files. */
    private fun forgetPairing(name: String) {
        background.post {
            val error = try {
                val r = Py.call("forget", name)
                if (r.has("error")) r.optString("error") else ""
            } catch (e: Exception) { e.message ?: "出错了" }
            main.post {
                if (isFinishing || isDestroyed) return@post
                toast(if (error.isEmpty()) "已忘记，可以重新配对" else "没能忘记：$error")
                refresh()
            }
        }
    }

    private fun stopPairing(message: String) {
        if (!pairing && !pairBusy) return
        if (pairBusy) pairCancelled = true
        pairing = false
        val app = applicationContext
        pairOps.post {
            val error = try {
                GadgetBle.stop(app)
                ""
            } catch (e: Exception) { e.message ?: "蓝牙出错" }
            val pyError = try { Py.raw("pair_stop"); "" } catch (e: Exception) { e.message ?: "出错了" }
            val problem = error.ifEmpty { pyError }
            if (problem.isNotEmpty()) main.post {
                if (isFinishing || isDestroyed) return@post
                setPair("停止配对时出错：$problem", Palette.BAD)
            }
        }
        confirm.visibility = View.GONE
        setPair(message.ifEmpty { "未在配对" }, if (message.startsWith("配对成功")) Palette.OK else Palette.SUB)
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == 1 && grantResults.isNotEmpty() && grantResults.all { it == PackageManager.PERMISSION_GRANTED }) startPairing()
        if (requestCode == NOTIFICATION_REQUEST || requestCode == STORAGE_REQUEST) refresh()
        if (requestCode == CAMERA_REQUEST || requestCode == MIC_REQUEST) {
            val kind = if (requestCode == CAMERA_REQUEST) "camera" else "microphone"
            val ok = grantResults.isNotEmpty() && grantResults[0] == PackageManager.PERMISSION_GRANTED
            if (ok && mediaOn[kind] == true) DaemonService.start(this)
            if (!ok) toast("没有授权" + (if (kind == "camera") "摄像头" else "麦克风") + "：需要时点“打开设置”在权限里允许")
            showMedia()
        }
    }

    @Deprecated("Activity result API needs AndroidX; this app has none")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode == SCREEN_CAPTURE_REQUEST) {
            if (resultCode == RESULT_OK && data != null) {
                val started = ProjectionService.start(this, resultCode, data)
                if (started) Prefs.setProjectionGranted(this, true)
                toast(if (started) "屏幕录制授权已提交；只可截图，远程点击仍需无障碍服务"
                    else "系统未能启动屏幕截图服务")
                main.postDelayed({ refresh() }, 800)
            } else toast("未授权屏幕截图")
            return
        }
        if (requestCode == EXPORT_PAIRING_REQUEST || requestCode == EXPORT_TOKEN_REQUEST) {
            // The content is read again now, not kept in memory: the process may have been
            // killed while the file picker was open.
            val kind = pendingExportKind ?: if (requestCode == EXPORT_PAIRING_REQUEST) "pairing" else "token"
            val acct = pendingExportAccount ?: account.text.toString().trim()
            pendingExportKind = null
            pendingExportAccount = null
            val uri = data?.data
            if (resultCode == RESULT_OK && uri != null) {
                py({
                    val r = Py.call("export_file", acct, kind)
                    if (r.has("error")) throw IllegalStateException(r.optString("error"))
                    val text = r.optString("text")
                    if (text.isEmpty()) throw IllegalStateException("没有可导出的内容")
                    contentResolver.openOutputStream(uri, "wt")?.use { it.write(text.toByteArray(Charsets.UTF_8)) }
                        ?: throw IllegalStateException("无法打开所选位置")
                    JSONObject()
                }) { r ->
                    if (r.has("error")) toast("导出失败：${r.optString("error")}")
                    else if (kind == "pairing") offerStopAfterExport(acct) else toast("凭据文件已导出")
                }
            }
            return
        }
        if (requestCode != IMPORT_REQUEST) return
        val acct = pendingAdd ?: return
        pendingAdd = null
        if (resultCode != RESULT_OK || data == null) return
        val uris = data.clipData?.let { c -> (0 until c.itemCount).map { c.getItemAt(it).uri } } ?: listOfNotNull(data.data)
        background.post {
            val texts = uris.map { uri ->
                try {
                    val bytes = contentResolver.openInputStream(uri)?.use { it.readNBytesCompat(65536) } ?: ByteArray(0)
                    decodeText(bytes)
                } catch (e: Exception) { null }
            }
            main.post { if (!isFinishing && !isDestroyed) importTexts(acct, texts, force = false) }
        }
    }

    /**
     * Import the files read (null: could not be read) into ``acct`` and show the result.
     * A pairing refused because this phone holds newer tokens for it can be imported again
     * with force from the dialog ("导入旧配对（覆盖）").
     */
    private fun importTexts(acct: String, texts: List<String?>, force: Boolean, pasted: String? = null) {
        // Python reads and writes the files on the background thread; the result shows here after.
        // 添加账号 › 导入: a new account (add_account refuses a name already here).
        background.post {
            val results = try {
                val list = org.json.JSONArray(); texts.forEach { list.put(it ?: JSONObject.NULL) }
                val r = Py.call("add_account", acct, list.toString(), force).optJSONArray("results")
                texts.indices.map { r?.optJSONObject(it) ?: JSONObject().put("error", "读取失败") }
            } catch (e: Exception) { texts.map { JSONObject().put("error", e.message ?: "读取失败") } }
            main.post {
                if (isFinishing || isDestroyed) return@post
                if (pasted != null && results.any { it.has("imported") }) clearClipboardIf(pasted)
                importDone(acct, texts, force, results)
            }
        }
    }

    /** 添加账号 › 导入 goes into this new account (named before the picker opened); "" is
     *  main. Kept across process death like pendingExportKind (the picker may outlive us). */
    private var pendingAdd: String? = null

    /** 添加账号: the new account's name first (none for the phone's first account, which is
     *  the main one), then the import. Importing never lands on an account already here. */
    private fun addAccount(then: (String) -> Unit) {
        py({ Py.call("suggest_account") }) { r ->
            val suggested = r.optString("name")
            if (suggested.isEmpty()) { then(""); return@py }
            val field = EditText(this).apply {
                setText(suggested); setSelection(suggested.length); hint = "字母、数字、- 或 _"
                inputType = android.text.InputType.TYPE_CLASS_TEXT or android.text.InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS
            }
            AlertDialog.Builder(this).setTitle("新账号的名字")
                .setMessage("导入会新建这个账号，不会覆盖已配对的账号（只有令牌、还没配对完的账号可以接着导入）。要换已有账号的令牌或配对，点顶部的账号。")
                .setView(field)
                .setPositiveButton("下一步") { _, _ ->
                    val name = field.text.toString().trim()
                    if (!Regex("[A-Za-z0-9_-]{1,32}").matches(name) || name == "main") toast("名字只能是 1–32 个英文字母、数字、- 或 _")
                    else then(name)
                }
                .setNegativeButton("取消", null).show()
        }
    }

    private fun clipboardText(): String? = try {
        (getSystemService(CLIPBOARD_SERVICE) as android.content.ClipboardManager)
            .primaryClip?.takeIf { it.itemCount > 0 }?.getItemAt(0)?.coerceToText(this)?.toString()
    } catch (e: Exception) { null }

    /** A pasted credential, once imported, does not stay on the clipboard. */
    private fun clearClipboardIf(text: String) {
        try {
            val cm = getSystemService(CLIPBOARD_SERVICE) as android.content.ClipboardManager
            if (clipboardText()?.trim() != text.trim()) return
            if (Build.VERSION.SDK_INT >= 28) cm.clearPrimaryClip()
            else cm.setPrimaryClip(android.content.ClipData.newPlainText("", ""))
        } catch (e: Exception) {}
    }

    /** 更换 SDK 令牌: only a token, for an account already here. */
    private fun changeToken(name: String, shown: String) {
        val field = EditText(this).apply {
            hint = "mgst_ 开头的令牌"
            inputType = android.text.InputType.TYPE_CLASS_TEXT or android.text.InputType.TYPE_TEXT_VARIATION_PASSWORD
            clipboardText()?.trim()?.takeIf { it.startsWith("mgst_") && it.length < 100 }?.let { setText(it) }
        }
        AlertDialog.Builder(this).setTitle("更换 $shown 的 SDK 令牌").setView(field)
            .setPositiveButton("保存") { _, _ ->
                val text = field.text.toString().trim()
                py({ Py.call("change_token", if (name == "main") "" else name, text) }) { r ->
                    if (r.has("error")) toast("令牌不对：${r.optString("error")}")
                    else { clearClipboardIf(text); toast("已更换"); refresh() }
                }
            }
            .setNegativeButton("取消", null).show()
    }

    /** 替换配对: only a pairing.json, over the one here after the owner confirms. */
    private fun replacePairing(name: String, shown: String, paired: Boolean, force: Boolean = false, given: String? = null) {
        fun run(text: String, overwrite: Boolean) {
            py({ Py.call("replace_pairing", if (name == "main") "" else name, text, overwrite) }) { r ->
                val e = r.optString("error")
                when {
                    r.has("imported") -> {
                        clearClipboardIf(text); toast("已替换 $shown 的配对")
                        if (Prefs.wantRunning(this)) DaemonService.restart(this) { ok -> afterRestart(ok) }
                        refresh()
                    }
                    e.contains("newer tokens") -> AlertDialog.Builder(this).setTitle("文件里的令牌更旧")
                        .setMessage("本机这份配对的令牌比文件里的新（令牌会轮换，旧的可能已失效）。仍用文件覆盖吗？")
                        .setPositiveButton("仍然覆盖") { _, _ -> run(text, true) }
                        .setNegativeButton("取消", null).show()
                    e.contains("not a pairing file") -> toast("这是 SDK 令牌，不是配对文件；换令牌请用“更换 SDK 令牌”")
                    else -> toast("没有替换：$e")
                }
            }
        }
        if (given != null) { run(given, force); return }
        val field = EditText(this).apply {
            hint = "粘贴 pairing.json 的全部内容"
            minLines = 4; maxLines = 10
            inputType = android.text.InputType.TYPE_CLASS_TEXT or android.text.InputType.TYPE_TEXT_FLAG_MULTI_LINE or
                android.text.InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS
            clipboardText()?.takeIf { it.contains("node_id") && it.length < 65536 }?.let { setText(it) }
        }
        AlertDialog.Builder(this).setTitle(if (paired) "替换 $shown 的配对" else "给 $shown 导入配对").setView(field)
            .setPositiveButton(if (paired) "替换" else "导入") { _, _ ->
                val text = field.text.toString().trim()
                if (text.isEmpty()) { toast("没有内容"); return@setPositiveButton }
                if (!paired) { run(text, force); return@setPositiveButton }
                AlertDialog.Builder(this).setTitle("替换 $shown 的配对？")
                    .setMessage("原来的配对会被覆盖，无法撤销（除非之前导出过）；令牌保留。")
                    .setPositiveButton("替换") { _, _ -> confirmIfOnline(name, shown, "替换配对") { run(text, force) } }
                    .setNegativeButton("取消", null).show()
            }
            .setNegativeButton("取消", null).show()
    }

    private fun importDone(acct: String, texts: List<String?>, force: Boolean, results: List<JSONObject>) {
        var gotPairing = false; var gotToken = false
        val problems = mutableListOf<String>()
        val older = mutableListOf<String>()
        for ((text, r) in texts.zip(results)) {
            when (r.optString("imported")) {
                "pairing" -> gotPairing = true
                "token" -> gotToken = true
                else -> problems += when (val e = r.optString("error")) {
                    "already paired" -> "这个账号已有别的配对；要换，点顶部的账号选“替换配对”"
                    "not a pairing.json or SDK token file" -> "有文件不是 pairing.json 或 sdk_token"
                    "account ${acct.ifEmpty { "main" }} already exists" -> "已经有叫 ${acct.ifEmpty { "main" }} 的账号了；导入不会覆盖它，换个名字，或点顶部的账号管理它"
                    "this device already has newer tokens for this pairing" -> {
                        if (text != null) older += text
                        "本机这个配对的令牌比导入的文件更新；导入旧文件会用旧令牌覆盖，可能已失效"
                    }
                    else -> e
                }
            }
        }
        val done = listOfNotNull("配对".takeIf { gotPairing }, "令牌".takeIf { gotToken }).joinToString("和")
        val who = if (acct.isEmpty()) "主账号" else "账号 ${acct}"
        val msg = (if (done.isNotEmpty()) "已导入${done}到${who}。" else "") + problems.distinct().joinToString("；")
        // A dialog, not a toast: the result stays until it is read (and can be captured).
        val dialog = AlertDialog.Builder(this).setTitle(if (gotPairing || gotToken) "导入完成" else "导入失败")
            .setMessage(msg.ifEmpty { "没有读到文件，没有导入" }).setPositiveButton("好", null)
        if (older.isNotEmpty() && !force)
            dialog.setNegativeButton("导入旧配对（覆盖）") { _, _ -> importTexts(acct, older, force = true) }
        dialog.show()
        android.util.Log.i("MuseGadget", "import into ${if (acct.isEmpty()) "main" else acct}: files=${texts.size} force=${force} pairing=${gotPairing} token=${gotToken} problems=${problems.distinct()}")
        if (gotPairing || gotToken) {
            if (Prefs.wantRunning(this)) DaemonService.restart(this) { ok -> afterRestart(ok) }
        }
        // Only a token came: the pair button below pairs the account named in the field.
        if (gotToken && !gotPairing) account.setText(acct)
        refresh()
    }

    /**
     * The system file picker, else any app that offers files (GET_CONTENT), else the folders.
     * TV boxes and displays often ship without DocumentsUI: starting the picker there throws.
     */
    private fun pickImportFiles() {
        // pairing.json and sdk_token from the PC's state folder; several at once.
        val intents = listOf(
            Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
                addCategory(Intent.CATEGORY_OPENABLE); type = "*/*"; putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
            },
            Intent(Intent.ACTION_GET_CONTENT).apply {
                addCategory(Intent.CATEGORY_OPENABLE); type = "*/*"; putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
            })
        for (intent in intents) {
            try { startActivityForResult(intent, IMPORT_REQUEST); return }
            catch (e: Exception) { android.util.Log.w("MuseGadget", "import picker ${intent.action}: ${e.javaClass.simpleName}") }
        }
        val acct = pendingAdd ?: return
        pendingAdd = null
        importFromFolders(acct)
    }

    /** Where pairing.json / sdk_token are looked for without a picker: our own folder first (adb can push
     *  there, no permission needed), then Download and MuseGadget on shared storage when readable. */
    private fun importFolders(): List<File> {
        val shared = try { android.os.Environment.getExternalStorageDirectory() } catch (e: Exception) { null }
        return listOfNotNull(getExternalFilesDir("import"),
            shared?.let { File(it, "Download") }, shared?.let { File(it, "MuseGadget") })
    }

    private fun importFromFolders(acct: String) {
        val folders = importFolders()
        val found = mutableMapOf<String, File>()
        for (dir in folders) for (name in listOf("pairing.json", "sdk_token")) {
            val f = File(dir, name)
            val ok = try { f.isFile && f.canRead() } catch (e: Exception) { false }
            if (ok && name !in found) found[name] = f
        }
        val own = folders.firstOrNull()?.absolutePath ?: "（本机没有可用的外部存储）"
        val who = if (acct.isEmpty()) "主账号" else "账号 ${acct}"
        if (found.isEmpty()) {
            AlertDialog.Builder(this).setTitle("从文件夹导入")
                .setMessage("没有找到 pairing.json 或 sdk_token。\n\n把文件放到：\n$own\n\n例如用 adb 运行：\n" +
                    "adb push pairing.json $own/\nadb push sdk_token $own/\n\n" +
                    "（也会找共享存储的 Download 和 MuseGadget 文件夹。）放好后点“再找一次”。")
                .setPositiveButton("再找一次") { _, _ -> importFromFolders(acct) }
                .setNegativeButton("取消", null).show()
            return
        }
        AlertDialog.Builder(this).setTitle("导入为$who？")
            .setMessage(found.values.joinToString("\n") { it.absolutePath } +
                "\n\n文件含账号凭据，导入后建议从这台设备上删掉。")
            .setPositiveButton("导入") { _, _ ->
                val texts = found.values.map { f ->
                    try { decodeText(f.inputStream().use { it.readNBytesCompat(65536) }) } catch (e: Exception) { null }
                }
                importTexts(acct, texts, force = false)
            }
            .setNegativeButton("取消", null).show()
    }

    /** Paste the text of pairing.json or sdk_token (one file at a time); works with no file access at all. */
    private fun importByPaste(acct: String) {
        val who = if (acct.isEmpty()) "主账号" else "账号 ${acct}"
        val field = EditText(this).apply {
            hint = "粘贴 pairing.json 或 sdk_token 的全部内容"
            minLines = 4; maxLines = 10
            inputType = android.text.InputType.TYPE_CLASS_TEXT or android.text.InputType.TYPE_TEXT_FLAG_MULTI_LINE or
                android.text.InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS
        }
        val clip = try {
            (getSystemService(CLIPBOARD_SERVICE) as android.content.ClipboardManager)
                .primaryClip?.takeIf { it.itemCount > 0 }?.getItemAt(0)?.coerceToText(this)?.toString()
        } catch (e: Exception) { null }
        if (!clip.isNullOrBlank() && clip.length < 65536) field.setText(clip)
        AlertDialog.Builder(this).setTitle("粘贴导入为$who")
            .setMessage("粘贴 pairing.json（或只有 SDK 令牌时粘令牌）。令牌之后可以在顶部账号菜单里补上。")
            .setView(field)
            .setPositiveButton("导入") { _, _ ->
                val text = field.text.toString().trim()
                if (text.isEmpty()) toast("没有内容") else importTexts(acct, listOf(text), force = false, pasted = text)
            }
            .setNegativeButton("取消", null).show()
    }

    /** Export without a picker: write into our own folder, which adb can pull. */
    private fun exportToFolder(acct: String, kind: String) = py({
        val r = Py.call("export_file", acct, kind)
        if (r.has("error")) throw IllegalStateException(r.optString("error"))
        val text = r.optString("text")
        if (text.isEmpty()) throw IllegalStateException("没有可导出的内容")
        val dir = getExternalFilesDir("export") ?: throw IllegalStateException("本机没有可用的外部存储")
        val file = File(dir, r.optString("filename").ifEmpty { if (kind == "pairing") "pairing.json" else "sdk_token" })
        file.writeText(text, Charsets.UTF_8)
        JSONObject().put("path", file.absolutePath)
    }) { done ->
        if (done.has("error")) { toast("导出失败：${done.optString("error")}"); return@py }
        val file = File(done.optString("path"))
        AlertDialog.Builder(this).setTitle("已导出到文件夹")
            .setMessage("这台设备没有文件选择器，文件写到了：\n${file.absolutePath}\n\n用 adb 取出：\n" +
                "adb pull ${file.absolutePath}\n\n取出后请删掉设备上的这份。")
            .setPositiveButton("好") { _, _ -> if (kind == "pairing") offerStopAfterExport(acct) }.show()
    }

    /** A file saved on Windows may be UTF-16 (PowerShell) or carry a BOM. */
    private fun decodeText(b: ByteArray): String = when {
        b.size >= 2 && b[0] == 0xFF.toByte() && b[1] == 0xFE.toByte() -> String(b, 2, b.size - 2, Charsets.UTF_16LE)
        b.size >= 2 && b[0] == 0xFE.toByte() && b[1] == 0xFF.toByte() -> String(b, 2, b.size - 2, Charsets.UTF_16BE)
        b.size >= 4 && b[1] == 0.toByte() && b[3] == 0.toByte() -> String(b, Charsets.UTF_16LE)
        else -> String(b, Charsets.UTF_8)
    }.trimStart('\uFEFF')

    private fun java.io.InputStream.readNBytesCompat(max: Int): ByteArray {
        val out = java.io.ByteArrayOutputStream(); val buf = ByteArray(8192)
        while (out.size() < max) { val n = read(buf, 0, minOf(buf.size, max - out.size())); if (n < 0) break; out.write(buf, 0, n) }
        return out.toByteArray()
    }

    private fun confirmExport(kind: String) {
        val acct = account.text.toString().trim()
        py({ Py.call("export_file", acct, kind) }) { result -> confirmExport(kind, acct, result) }
    }

    private fun confirmExport(kind: String, acct: String, result: JSONObject) {
        if (result.has("error")) { toast(result.optString("error").ifEmpty { "读取失败" }); return }
        val request = if (kind == "pairing") EXPORT_PAIRING_REQUEST else EXPORT_TOKEN_REQUEST
        val warning = if (kind == "pairing")
            "pairing.json 含此账号的访问凭据，可代表该配对设备连接。导出后请妥善保管；同一份配对不能在两台设备同时在线。"
        else "SDK 令牌属于账号凭据。导出后可用于其他设备配对，请只保存到可信位置。"
        AlertDialog.Builder(this)
            .setTitle("导出敏感凭据？")
            .setMessage(warning)
            .setNegativeButton("取消", null)
            .setPositiveButton("选择保存位置") { _, _ ->
                pendingExportKind = kind
                pendingExportAccount = acct
                try {
                    startActivityForResult(Intent(Intent.ACTION_CREATE_DOCUMENT).apply {
                        addCategory(Intent.CATEGORY_OPENABLE)
                        type = result.optString("mime", "application/octet-stream")
                        putExtra(Intent.EXTRA_TITLE, result.optString("filename"))
                    }, request)
                } catch (e: Exception) {        // no DocumentsUI (TV boxes, displays)
                    pendingExportKind = null
                    pendingExportAccount = null
                    exportToFolder(acct, kind)
                }
            }.show()
    }

    /** A pairing moved to another device must not stay online here too: offer to stop it locally. */
    private fun offerStopAfterExport(acct: String) {
        val label = acct.ifEmpty { "主账号" }
        AlertDialog.Builder(this)
            .setTitle("配对文件已导出")
            .setMessage("同一份配对不能在两台设备同时在线。准备在另一台设备上使用的话，" +
                "可以现在停掉本机的“$label”：\n\n· 忘记本机配对：删除本机这份配对（令牌保留），之后本机不再用它上线；" +
                "要再用需重新导入或配对。\n· 只停后台服务：本机所有账号下线，随时可以再点“启动上线”。")
            .setPositiveButton("忘记本机配对") { _, _ ->
                val wasRunning = Prefs.wantRunning(this)
                py({
                    Py.call("forget", acct).also { r ->
                        if (!r.has("error") && wasRunning) DaemonService.restart(applicationContext)
                    }
                }) { r ->
                    if (r.has("error")) { toast("没能删除：${r.optString("error")}"); return@py }
                    toast("已删除本机的“$label”配对")
                    main.postDelayed({ if (!isFinishing && !isDestroyed) refresh() }, 2000)
                }
            }
            .setNeutralButton("只停后台服务") { _, _ ->
                DaemonService.stop(this)
                recoveryStartFailed = false
                main.postDelayed({ refresh() }, 500)
            }
            .setNegativeButton("保留", null)
            .show()
    }

    override fun onDestroy() {
        // A rotation / theme recreate is not the owner leaving: the session survives in the process.
        // A start still in flight is stopped too, once it lands (pairOps runs in order).
        if ((pairing || pairBusy) && !isChangingConfigurations) stopPairing("")
        main.removeCallbacksAndMessages(null)
        worker.quitSafely()
        super.onDestroy()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        if (intent.getBooleanExtra(EXTRA_UPDATE, false)) checkUpdate()
    }

    private fun updateClicked() = if (updateTag.isEmpty()) checkUpdate() else installUpdate()

    private fun checkUpdate() {
        updateState.text = "正在检查…"
        Thread {
            val r = ApkUpdate.check(this)      // records the attempt (and backs off after failures)
            main.post {
                when {
                    r.has("error") -> updateState.text = "检查失败：" + ApkUpdate.downloadFailureText(r.optString("error"))
                    r.optBoolean("newer") -> {
                        updateTag = r.optString("latest")
                        updateState.text = "有新版 v$updateTag（当前 v${r.optString("current")}）\n" + r.optString("notes").take(300)
                        updateButton.text = "更新到 v$updateTag"
                    }
                    else -> updateState.text = "已是最新 v${r.optString("current")}"
                }
            }
        }.start()
    }

    private fun installUpdate() {
        if (!ApkUpdate.canInstall(this)) {
            toast("请允许 Muse Gadget 安装应用，回来再点一次更新")
            ApkUpdate.askInstallPermission(this)
            return
        }
        updateState.text = "正在下载 v$updateTag…"
        updateButton.isEnabled = false
        Thread {
            val r = try { ApkUpdate.check(this, download = true) } catch (e: Exception) { JSONObject().put("error", e.message) }
            val path = r.optString("path")
            val error = when {
                r.has("error") -> ApkUpdate.downloadFailureText(r.optString("error"))
                path.isEmpty() -> "没有可装的新版。"
                else -> try { ApkUpdate.install(this, File(path)); "" } catch (e: Exception) { ApkUpdate.installErrorText(e) }
            }
            main.post {
                if (isFinishing || isDestroyed) return@post
                updateButton.isEnabled = true
                if (error.isEmpty()) updateState.text = "已下载，按系统提示安装；装好后自动重新上线"
                else showUpdateFailure(error)
            }
        }.start()
    }

    /** Why the update failed, the manual download page and the file this device needs. */
    private fun showUpdateFailure(reason: String) {
        updateState.text = "没更新：$reason"
        updateManual.visibility = View.VISIBLE
        AlertDialog.Builder(this).setTitle("更新没装上")
            .setMessage(reason + "\n\n" + ApkUpdate.manualHint())
            .setPositiveButton("打开下载页") { _, _ -> openUrl(ApkUpdate.RELEASES_URL) }
            .setNegativeButton("好", null).show()
    }

    /** A link in the browser; devices without one (TV boxes) get the address to type elsewhere. */
    private fun openUrl(url: String, extra: String = "\n\n本机请选文件：${ApkUpdate.assetName()}") {
        try {
            startActivity(Intent(Intent.ACTION_VIEW, android.net.Uri.parse(url)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        } catch (e: Exception) {      // ActivityNotFoundException: no browser
            AlertDialog.Builder(this).setTitle("没有可用的浏览器")
                .setMessage("请在电脑或手机上打开：\n$url$extra")
                .setPositiveButton("好", null).show()
        }
    }

    /** The relay Worker's code, from assets/relay-worker/worker.js (repo relay-worker/worker.js). */
    @Volatile private var relayWorkerCode: String? = null

    /** 部署说明与代码: deploy steps for the user's own Cloudflare Worker relay, its code to copy or
     *  save as a file (TV boxes have no easy clipboard sharing) and a link to the dashboard.
     *  The asset is read on the background thread. */
    private fun showRelayGuide() {
        background.post {
            val code = relayWorkerCode ?: try {
                assets.open(RELAY_WORKER_ASSET).use { String(it.readBytes(), Charsets.UTF_8) }.also { relayWorkerCode = it }
            } catch (e: Exception) { null }
            main.post { if (!isFinishing && !isDestroyed) relayGuideDialog(code) }
        }
    }

    private fun relayGuideDialog(code: String?) {
        val body = ui.column(ui.dp(20)).apply { background = ui.round(Palette.CARD, 0) }
        body.addView(ui.text("1. Cloudflare 控制台 → Workers & Pages → 创建 Worker（名字随意）→ 部署。\n" +
            "2. 点「编辑代码」，粘贴本代码全部替换后部署。\n" +
            "3. Worker 的「设置 → 域和路由」→ 添加自定义域，例如 relay.你的域名（域名需托管在 Cloudflare；workers.dev 国内常连不上）。\n" +
            "4. 把这个域名填到上面的「中转域名」并保存。\n" +
            "5. 状态显示「经中转」且账号在线，就成功了。", 14f, Palette.TEXT))
        ui.add(body, ui.text("Worker 不记日志，别开日志查看请求头（API 段含设备令牌）。", 12f, Palette.WARN), 10)
        if (code == null) ui.add(body, ui.text("安装包里没有 Worker 代码（构建缺 relay-worker/worker.js）。", 12f, Palette.HINT), 10)
        val copy = ui.secondary("复制 Worker 代码") {
            if (code == null) { toast("没有 Worker 代码"); return@secondary }
            try {
                (getSystemService(CLIPBOARD_SERVICE) as android.content.ClipboardManager)
                    .setPrimaryClip(android.content.ClipData.newPlainText("worker.js", code))
                toast("已复制 Worker 代码")
            } catch (e: Exception) { toast("复制失败：${e.message}") }
        }
        val save = ui.secondary("保存为文件") { if (code == null) toast("没有 Worker 代码") else saveRelayWorker(code) }
        val open = ui.secondary("打开 Cloudflare") { openUrl(CLOUDFLARE_DASH, "") }
        for ((v, gap) in listOf(copy to 16, save to 8, open to 8)) {
            v.isEnabled = code != null || v === open
            ui.add(body, v, gap)
        }
        val scrollBody = ScrollView(this).apply { addView(body) }
        AlertDialog.Builder(this).setTitle("部署自己的中转（Cloudflare Worker）")
            .setView(scrollBody)
            .setNegativeButton("关闭", null)
            .show()
        (if (code != null) copy else open).requestFocus()   // D-pad starts on the first action
    }

    /** Same places as the log export: Download when writable (adb / file managers reach it), else our own folder. */
    private fun saveRelayWorker(code: String) {
        background.post {
            val shared = try {
                File(android.os.Environment.getExternalStorageDirectory(), "Download").takeIf { it.isDirectory && it.canWrite() }
            } catch (e: Exception) { null }
            var saved: File? = null
            var error = "本机没有可写的存储"
            for (dir in listOfNotNull(shared, getExternalFilesDir("export"))) {
                try { val f = File(dir, "worker.js"); f.writeText(code, Charsets.UTF_8); saved = f; break }
                catch (e: Exception) { error = e.message ?: "写入失败" }
            }
            main.post {
                if (isFinishing || isDestroyed) return@post
                val f = saved
                if (f == null) toast("保存失败：$error")
                else AlertDialog.Builder(this).setTitle("已保存 worker.js")
                    .setMessage("${f.absolutePath}\n\n用 adb 取出：\nadb pull ${f.absolutePath}\n\n" +
                        "然后在电脑上打开 Cloudflare 控制台粘贴。")
                    .setPositiveButton("好", null).show()
            }
        }
    }

    private fun toast(t: String) = Toast.makeText(this, t, Toast.LENGTH_LONG).show()

    /**
     * Runs [work] (Python calls, file writes) on the background thread, never the main one (the
     * daemon holds the GIL at times), and hands its answer, or the error as {"error": ...}, to
     * [done] on the main thread while this screen is still there.
     */
    private fun py(work: () -> JSONObject, done: (JSONObject) -> Unit) {
        background.post {
            val out = try { work() } catch (e: Exception) { JSONObject().put("error", e.message ?: e.javaClass.simpleName) }
            main.post { if (!isFinishing && !isDestroyed) done(out) }
        }
    }

    /** Show the proxy input (false) or the relay input (true) in the network card. */
    private fun selectNet(relayOn: Boolean) {
        netRelay = relayOn
        proxyPane.visibility = if (relayOn) View.GONE else View.VISIBLE
        relayPane.visibility = if (relayOn) View.VISIBLE else View.GONE
        paintNetTabs()
    }

    /** Segmented toggles: the selected one in the accent; a ✓ on each whose value is filled in. */
    private fun paintNetTabs() {
        fun paint(tab: TextView, label: String, set: Boolean, on: Boolean) {
            tab.text = if (set) "$label ✓" else label
            tab.background = ui.ripple(if (on) ui.gradient(12, Palette.ACCENT, Palette.ACCENT2)
                                       else ui.round(Palette.FIELD, 12, Palette.LINE))
            tab.setTextColor(if (on) Palette.ON_HEAD else Palette.TEXT)
        }
        paint(proxyTab, "代理", proxy.text.toString().isNotBlank(), !netRelay)
        paint(relayTab, "中转", relay.text.toString().isNotBlank(), netRelay)
    }
}
