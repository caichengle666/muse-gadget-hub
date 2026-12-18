package com.musegadget.hub

import android.Manifest
import android.app.Activity
import android.bluetooth.BluetoothAdapter
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.LayerDrawable
import android.graphics.Typeface
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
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
        const val EXTRA_UPDATE = "update"
    }
    private lateinit var updateState: TextView
    private lateinit var updateButton: TextView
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
    private lateinit var confirm: TextView
    private lateinit var logView: TextView
    private val permRows = mutableMapOf<String, Pair<View, TextView>>()
    private var pairing = false
    private var logOpen = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        Palette.load(this)
        window.statusBarColor = Palette.BG
        window.navigationBarColor = Palette.BG
        @Suppress("DEPRECATION")
        if (!Palette.dark) window.decorView.systemUiVisibility = View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR or
            (if (Build.VERSION.SDK_INT >= 26) View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR else 0)
        val col = ui.column(ui.dp(16))
        col.addView(header())

        val perm = ui.card(col, "1", "权限", "点右边按钮去系统设置开启，开好后回到这里自动刷新。")
        permRow(perm, "accessibility", "无障碍服务", "必需：读屏幕、点击、输入") {
            Phone.openSettings(this, Settings.ACTION_ACCESSIBILITY_SETTINGS)
        }
        permRow(perm, "battery_unrestricted", "电池不受限制", "建议：防止后台被系统杀掉") {
            @Suppress("BatteryLife")
            Phone.openSettings(this, Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, withPackage = true)
        }
        if (Build.VERSION.SDK_INT >= 33) permRow(perm, "notifications", "通知", "显示在线状态") {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 2)
        }
        if (Build.VERSION.SDK_INT >= 30) permRow(perm, "all_files", "所有文件访问", "可选：让 Muse 读写手机文件") {
            Phone.openSettings(this, Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION, withPackage = true)
        }
        permRow(perm, "screenshots", "截图", "安卓 11 及以上自动可用", null)

        val acct = ui.card(col, "2", "账号与令牌", "令牌在 Muse App 的开发者设置里，mgst_ 开头。")
        account = ui.field("账号名（留空 = 主账号）")
        ui.add(acct, account, 14)
        token = ui.field("粘贴 SDK 令牌", password = true)
        ui.add(acct, token)
        ui.add(acct, ui.primary("保存令牌") {
            val r = Py.call("save_token", account.text.toString().trim(), token.text.toString())
            toast(if (r.has("error")) "令牌不对：${r.getString("error")}" else "已保存")
            if (!r.has("error")) token.setText("")
        }, 12)
        ui.add(acct, ui.text("代理（可选，多个用逗号隔开，重启生效）", 12f, Palette.SUB), 18)
        proxy = ui.field("http://主机:端口 或 socks5://主机:端口")
        proxy.setText(Prefs.proxy(this))
        ui.add(acct, proxy, 8)
        ui.add(acct, ui.secondary("保存代理") {
            Prefs.setProxy(this, proxy.text.toString().trim())
            val r = Py.call("setup", App.stateDir(this).absolutePath, Prefs.proxy(this))
            toast(if (r.has("error")) r.getString("error") else "已保存")
        })

        val pair = ui.card(col, "3", "配对",
            "用另一台手机打开 Muse App，添加设备，点 MuseGadget-xxxxxx。配对时本机蓝牙名会临时改掉，结束后改回。")
        val stateRow = ui.row().apply { background = ui.round(Palette.FIELD, 12); setPadding(ui.dp(14), ui.dp(12), ui.dp(14), ui.dp(12)) }
        pairDot = ui.dot(Palette.SUB)
        stateRow.addView(pairDot, LinearLayout.LayoutParams(ui.dp(8), ui.dp(8)).apply { marginEnd = ui.dp(10) })
        pairState = ui.text("未在配对", 14f, Palette.SUB)
        stateRow.addView(pairState)
        ui.add(pair, stateRow, 14)
        confirm = ui.primary("确认配对") {
            toast(if (Py.raw("pair_confirm")?.toBoolean() == true) "已确认" else "现在不需要确认")
        }.apply { background = ui.ripple(ui.round(Palette.WARN, 14)); setTextColor(0xFF1A1A1A.toInt()) }
        confirm.visibility = View.GONE
        ui.add(pair, confirm, 12)
        val pairButtons = ui.row()
        pairButtons.addView(ui.primary("开始配对") { startPairing() }, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        pairButtons.addView(ui.secondary("停止") { stopPairing("已停止") },
            LinearLayout.LayoutParams(0, WRAP_CONTENT, 0.6f).apply { marginStart = ui.dp(10) })
        ui.add(pair, pairButtons, 12)
        ui.add(pair, ui.secondary("导入电脑上的配对文件") {
            // pairing.json and sdk_token from the PC's state folder; several at once.
            startActivityForResult(Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
                addCategory(Intent.CATEGORY_OPENABLE); type = "*/*"; putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
            }, IMPORT_REQUEST)
        }, 10)
        ui.add(pair, ui.text("电脑上在 %LOCALAPPDATA%\\MuseGadgetWin（Linux 在 /var/lib/muse-gadget），选 pairing.json 和 sdk_token。" +
            "导入后电脑那边要停掉，同一份配对只能一台在线。", 12f, Palette.SUB), 8)
        ui.add(pair, ui.flat("忘记这个账号的配对", Palette.BAD) {

            Py.call("forget", account.text.toString().trim())
            toast("已忘记，可以重新配对")
        }, 6)

        appearance(col)

        val dev = ui.card(col, null, "设备名称", "Muse 里显示的名字。留空用默认，保存后自动重新上线。")
        val saved = try { Py.call("device") } catch (e: Exception) { JSONObject() }
        val names = saved.optJSONObject("saved") ?: JSONObject()
        ui.add(dev, ui.text("显示名称（中文可以，最多 64 字）", 12f, Palette.SUB), 14)
        val displayName = ui.field("${Build.MANUFACTURER} ${Build.MODEL}").apply { setText(names.optString("display_name")) }
        ui.add(dev, displayName, 8)
        ui.add(dev, ui.text("型号 ID（小写字母、数字、-）", 12f, Palette.SUB), 14)
        val modelId = ui.field(saved.optString("model_id")).apply { setText(names.optString("model_id")) }
        ui.add(dev, modelId, 8)
        ui.add(dev, ui.text("型号名称（只能英文）", 12f, Palette.SUB), 14)
        val modelName = ui.field(saved.optString("model_name")).apply { setText(names.optString("model_name")) }
        ui.add(dev, modelName, 8)
        ui.add(dev, ui.primary("保存设备名称") {
            val r = Py.call("save_device", displayName.text.toString(), modelId.text.toString(), modelName.text.toString())
            if (r.has("error")) {
                val e = r.getString("error")
                toast(when {
                    e.startsWith("display_name") -> "显示名称最多 64 字，不能换行"
                    e.startsWith("model_id") -> "型号 ID 只能用小写字母、数字和 -"
                    e.startsWith("model_name") -> "型号名称只能用英文字符，不能有引号和反斜杠"
                    else -> "没保存：$e"
                })
                return@primary
            }
            if (Prefs.wantRunning(this)) {
                DaemonService.stop(this)
                main.postDelayed({ DaemonService.start(this); refresh() }, 1500)
                toast("已保存，正在重新上线")
            } else toast("已保存，下次上线生效")
        }, 12)

        val upd = ui.card(col, null, "更新", "从 GitHub 正式发布的版本更新，装的时候系统会让你确认。")
        updateState = ui.text("当前 v${packageManager.getPackageInfo(packageName, 0).versionName}", 13f, Palette.SUB)
        ui.add(upd, updateState, 12)
        updateButton = ui.secondary("检查更新") { updateClicked() }
        ui.add(upd, updateButton, 10)
        if (intent?.getBooleanExtra(EXTRA_UPDATE, false) == true || ApkUpdate.due(this)) checkUpdate()

        val log = ui.card(col, null, "运行日志")
        logView = ui.text("", 11f, Palette.MONO).apply {
            typeface = Typeface.MONOSPACE; background = ui.round(Palette.FIELD, 12)
            setPadding(ui.dp(12), ui.dp(10), ui.dp(12), ui.dp(10)); setTextIsSelectable(true)
        }
        ui.add(log, logView, 12)
        val toggle = ui.flat("展开", Palette.SUB) {}
        toggle.setOnClickListener {
            logOpen = !logOpen
            refresh()
            toggle.text = if (logOpen) "收起" else "展开"
        }
        ui.add(log, toggle, 4)

        col.addView(ui.text("Muse Gadget · 开源于 GitHub caichengle666/muse-gadget-hub", 11f, Palette.HINT).apply {
            gravity = Gravity.CENTER; setPadding(0, ui.dp(20), 0, ui.dp(8))
        }, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))

        // A fixed id lets the scroll position survive recreate() after a theme pick.
        val scroll = ScrollView(this).apply { id = 1; setBackgroundColor(Palette.BG); addView(col); isFillViewport = true }
        // Android 15 draws apps edge to edge: keep content clear of the status and navigation bars.
        scroll.setOnApplyWindowInsetsListener { v, insets ->
            @Suppress("DEPRECATION")
            v.setPadding(0, insets.systemWindowInsetTop, 0, insets.systemWindowInsetBottom)
            insets
        }
        setContentView(scroll)
    }

    /** Accent colour swatches and dark / light / system; a pick redraws the screen. */
    private fun appearance(col: LinearLayout) {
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
            }, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        }
        ui.add(look, seg, 8)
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
        runButton = ui.text("", 16f, Palette.accent.headA, true).apply {
            gravity = Gravity.CENTER; isClickable = true
            background = ui.ripple(ui.round(0xFFFFFFFF.toInt(), 16))
            setPadding(0, ui.dp(15), 0, ui.dp(15))
            setOnClickListener {
                if (Prefs.wantRunning(this@MainActivity)) DaemonService.stop(this@MainActivity)
                else DaemonService.start(this@MainActivity)
                main.postDelayed({ refresh() }, 500)
            }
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
        texts.addView(ui.text(why, 12f, Palette.SUB))
        row.addView(texts, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        val state = ui.text("", 13f, Palette.TEXT, true).apply {
            gravity = Gravity.CENTER; setPadding(ui.dp(14), ui.dp(7), ui.dp(14), ui.dp(7))
            if (open != null) setOnClickListener { open() }
        }
        row.addView(state)
        ui.add(parent, row, 16)
        permRows[key] = dot to state
    }

    private fun showPerm(key: String, ok: Boolean, canOpen: Boolean) {
        val (dot, state) = permRows[key] ?: return
        dot.background = ui.round(if (ok) Palette.OK else Palette.WARN, 99)
        state.text = if (ok) "已开启" else if (canOpen) "去开启" else "不可用"
        state.setTextColor(if (ok) Palette.OK else if (canOpen) Palette.ON_HEAD else Palette.SUB)
        state.isClickable = !ok && canOpen
        state.background = if (ok) ui.round(0x1A22C55E, 99)
        else if (canOpen) ui.ripple(ui.gradient(99, Palette.ACCENT, Palette.ACCENT2)) else ui.round(Palette.FIELD, 99)
    }

    override fun onResume() {
        super.onResume()
        main.post(ticker)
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

    private fun refresh() {
        val s = try { Py.call("status") } catch (e: Exception) { JSONObject().put("error", e.message) }
        val running = Prefs.wantRunning(this)
        pill.text = if (running) "● 在线" else "○ 离线"
        pill.setTextColor(if (running) 0xFF86EFAC.toInt() else 0xFFD4D4E8.toInt())
        pill.background = ui.round(if (running) 0x3322C55E else 0x22FFFFFF, 99)
        runButton.text = if (running) "停止" else "启动上线"
        accountsView.removeAllViews()
        val accounts = s.optJSONArray("accounts")
        if (accounts == null || accounts.length() == 0)
            accountsView.addView(ui.text("还没有账号：先保存令牌，再配对", 13f, Palette.ON_HEAD_SUB))
        else for (i in 0 until accounts.length()) {
            val a = accounts.getJSONObject(i)
            val paired = a.getBoolean("paired")
            val hasToken = a.getBoolean("sdk_token")
            val line = ui.row().apply { setPadding(0, ui.dp(3), 0, ui.dp(3)) }
            line.addView(ui.dot(if (paired && hasToken) Palette.OK else Palette.WARN),
                LinearLayout.LayoutParams(ui.dp(7), ui.dp(7)).apply { marginEnd = ui.dp(10) })
            line.addView(ui.text(a.getString("name"), 14f, Palette.ON_HEAD, true),
                LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
            line.addView(ui.text(listOf(if (paired) "已配对" else "未配对", if (hasToken) "有令牌" else "缺令牌")
                .joinToString(" · "), 12f, Palette.ON_HEAD_SUB))
            accountsView.addView(line)
        }
        val p = Phone.permissions(this)
        showPerm("accessibility", p.getBoolean("accessibility"), true)
        showPerm("battery_unrestricted", p.getBoolean("battery_unrestricted"), true)
        showPerm("screenshots", p.getBoolean("screenshots"), false)
        if (p.has("all_files")) showPerm("all_files", p.getBoolean("all_files"), true)
        if (Build.VERSION.SDK_INT >= 33) showPerm("notifications",
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED, true)
        if (pairing) {
            val ps = Py.call("pair_status")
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
        logView.text = tail(File(App.stateDir(this), "muse-gadget.log"), if (logOpen) 200 else 8).ifEmpty { "还没有日志" }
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
        if (Prefs.wantRunning(this)) DaemonService.stop(this)
        val name = account.text.toString().trim()
        val ready = Py.call("pair_start", name, false)
        if (ready.optString("error") == "already paired") {
            toast("这个账号已配对；要重新配对，先点“忘记这个账号的配对”")
            return
        }
        if (ready.has("error")) {
            toast(ready.getString("error"))
            return
        }
        if (!GadgetBle.start(this, ready.getString("name"), ready.getString("node_id"), ready.getString("firmware"))) {
            Py.raw("pair_stop")
            toast("蓝牙广播失败：${GadgetBle.lastError}")
            return
        }
        pairing = true
        setPair("广播中：${ready.getString("name")}", Palette.CYAN)
    }

    private fun stopPairing(message: String) {
        if (!pairing) return
        pairing = false
        GadgetBle.stop(this)
        Py.raw("pair_stop")
        confirm.visibility = View.GONE
        setPair(message.ifEmpty { "未在配对" }, if (message.startsWith("配对成功")) Palette.OK else Palette.SUB)
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == 1 && grantResults.isNotEmpty() && grantResults.all { it == PackageManager.PERMISSION_GRANTED }) startPairing()
    }

    @Deprecated("Activity result API needs AndroidX; this app has none")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode != IMPORT_REQUEST || resultCode != RESULT_OK || data == null) return
        val uris = data.clipData?.let { c -> (0 until c.itemCount).map { c.getItemAt(it).uri } } ?: listOfNotNull(data.data)
        val acct = account.text.toString().trim()
        var gotPairing = false; var gotToken = false
        val problems = mutableListOf<String>()
        for (uri in uris) {
            val r = try {
                val bytes = contentResolver.openInputStream(uri)?.use { it.readNBytesCompat(65536) } ?: ByteArray(0)
                Py.call("import_file", acct, String(bytes, Charsets.UTF_8))
            } catch (e: Exception) { JSONObject().put("error", e.message ?: "读取失败") }
            when (r.optString("imported")) {
                "pairing" -> gotPairing = true
                "token" -> gotToken = true
                else -> problems += when (val e = r.optString("error")) {
                    "already paired" -> "这个账号已有别的配对，先点“忘记这个账号的配对”"
                    "not a pairing.json or SDK token file" -> "有文件不是 pairing.json 或 sdk_token"
                    else -> e
                }
            }
        }
        val done = listOfNotNull("配对".takeIf { gotPairing }, "令牌".takeIf { gotToken }).joinToString("和")
        toast((if (done.isNotEmpty()) "已导入$done。" else "") + problems.distinct().joinToString("；"))
        if (gotPairing || gotToken) {
            if (Prefs.wantRunning(this)) DaemonService.stop(this)
            main.postDelayed({ DaemonService.start(this); refresh() }, 1500)
        }
        refresh()
    }

    private fun java.io.InputStream.readNBytesCompat(max: Int): ByteArray {
        val out = java.io.ByteArrayOutputStream(); val buf = ByteArray(8192)
        while (out.size() < max) { val n = read(buf, 0, minOf(buf.size, max - out.size())); if (n < 0) break; out.write(buf, 0, n) }
        return out.toByteArray()
    }

    override fun onDestroy() {
        if (pairing) stopPairing("")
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
            val r = try { ApkUpdate.check(this) } catch (e: Exception) { JSONObject().put("error", e.message) }
            if (!r.has("error")) Prefs.setLastUpdateCheck(this, System.currentTimeMillis())
            main.post {
                when {
                    r.has("error") -> updateState.text = "检查失败：${r.optString("error")}"
                    r.optBoolean("newer") -> {
                        updateTag = r.optString("latest")
                        updateState.text = "有新版 $updateTag（当前 v${r.optString("current")}）\n" + r.optString("notes").take(300)
                        updateButton.text = "更新到 $updateTag"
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
        updateState.text = "正在下载 $updateTag…"
        updateButton.isEnabled = false
        Thread {
            val r = try { ApkUpdate.check(this, download = true) } catch (e: Exception) { JSONObject().put("error", e.message) }
            val path = r.optString("path")
            val error = if (path.isEmpty()) r.optString("error", "没有可装的新版") else
                try { ApkUpdate.install(this, File(path)); "" } catch (e: Exception) { e.message ?: "安装失败" }
            main.post {
                updateButton.isEnabled = true
                updateState.text = if (error.isEmpty()) "已下载，按系统提示安装；装好后自动重新上线" else "没更新：$error"
            }
        }.start()
    }

    private fun toast(t: String) = Toast.makeText(this, t, Toast.LENGTH_LONG).show()
}
