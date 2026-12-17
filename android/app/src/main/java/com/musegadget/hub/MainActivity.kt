package com.musegadget.hub

import android.Manifest
import android.app.Activity
import android.bluetooth.BluetoothAdapter
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Typeface
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.text.InputType
import android.view.View
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import org.json.JSONObject
import java.io.File

/** One screen: permissions, the SDK token, pairing, going online, the log. */
class MainActivity : Activity() {
    private val main = Handler(Looper.getMainLooper())
    private lateinit var status: TextView
    private lateinit var perms: TextView
    private lateinit var pairState: TextView
    private lateinit var account: EditText
    private lateinit var token: EditText
    private lateinit var proxy: EditText
    private lateinit var confirm: Button
    private lateinit var runButton: Button
    private lateinit var logView: TextView
    private var pairing = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val pad = (16 * resources.displayMetrics.density).toInt()
        val col = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(pad, pad, pad, pad) }
        fun title(t: String) = col.addView(TextView(this).apply {
            text = t; textSize = 18f; setTypeface(typeface, Typeface.BOLD); setPadding(0, pad, 0, pad / 3)
        })
        fun button(t: String, action: () -> Unit) = Button(this).apply { text = t; setOnClickListener { action() } }
            .also { col.addView(it) }
        fun field(hint: String, password: Boolean = false) = EditText(this).apply {
            this.hint = hint
            inputType = if (password) InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
            else InputType.TYPE_CLASS_TEXT
        }.also { col.addView(it) }

        status = TextView(this).apply { textSize = 16f }
        col.addView(status)

        title("1. 权限")
        perms = TextView(this)
        col.addView(perms)
        button("打开无障碍设置（开启 Muse Gadget）") { Phone.openSettings(this, Settings.ACTION_ACCESSIBILITY_SETTINGS) }
        button("电池不受限制（防止后台被杀）") {
            @Suppress("BatteryLife")
            Phone.openSettings(this, Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, withPackage = true)
        }
        if (Build.VERSION.SDK_INT >= 30) button("所有文件访问（可选，让 Muse 读写手机文件）") {
            Phone.openSettings(this, Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION, withPackage = true)
        }
        if (Build.VERSION.SDK_INT >= 33) button("允许通知") {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 2)
        }

        title("2. 账号与 SDK 令牌")
        account = field("账号名（留空 = 主账号；加第二个 Muse 账号时填名字）")
        token = field("Muse SDK 令牌（mgst_ 开头）", password = true)
        button("保存令牌") {
            val r = Py.call("save_token", account.text.toString().trim(), token.text.toString())
            toast(if (r.has("error")) "令牌不对：${r.getString("error")}" else "已保存")
            if (!r.has("error")) token.setText("")
        }
        proxy = field("代理（可选，如 http://主机:端口 或 socks5://主机:端口，多个用逗号隔开）")
        proxy.setText(Prefs.proxy(this))
        button("保存代理（重启生效）") {
            Prefs.setProxy(this, proxy.text.toString().trim())
            val r = Py.call("setup", App.stateDir(this).absolutePath, Prefs.proxy(this))
            toast(if (r.has("error")) r.getString("error") else "已保存")
        }

        title("3. 配对")
        col.addView(TextView(this).apply {
            text = "用另一台手机打开 Muse App > 添加设备，点出现的 MuseGadget-xxxxxx。配对期间本机蓝牙名会临时改掉，结束后自动改回。"
        })
        pairState = TextView(this)
        col.addView(pairState)
        button("开始配对") { startPairing() }
        confirm = button("确认配对（Muse App 要求按设备按键时点这里）") {
            toast(if (Py.raw("pair_confirm")?.toBoolean() == true) "已确认" else "现在不需要确认")
        }
        confirm.visibility = View.GONE
        button("停止配对") { stopPairing("已停止") }
        button("忘记这个账号的配对") {
            Py.call("forget", account.text.toString().trim())
            toast("已忘记，可以重新配对")
        }

        title("4. 上线")
        runButton = button("启动") {
            if (Prefs.wantRunning(this)) DaemonService.stop(this) else DaemonService.start(this)
            main.postDelayed({ refresh() }, 500)
        }

        title("日志")
        logView = TextView(this).apply { textSize = 11f; typeface = Typeface.MONOSPACE }
        col.addView(logView)

        setContentView(ScrollView(this).apply { addView(col) })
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
        val accounts = s.optJSONArray("accounts")
        val lines = StringBuilder()
        lines.append(if (Prefs.wantRunning(this)) "● 已启动" else "○ 未启动")
        lines.append("    版本 ").append(packageManager.getPackageInfo(packageName, 0).versionName)
        if (accounts != null) for (i in 0 until accounts.length()) {
            val a = accounts.getJSONObject(i)
            lines.append("\n账号 ").append(a.getString("name")).append("：")
                .append(if (a.getBoolean("paired")) "已配对 ${a.getString("node_id")}" else "未配对")
                .append(if (a.getBoolean("sdk_token")) "，有令牌" else "，没有令牌")
        }
        status.text = lines
        runButton.text = if (Prefs.wantRunning(this)) "停止" else "启动"
        val p = Phone.permissions(this)
        perms.text = listOf(
            mark(p.getBoolean("accessibility")) + " 无障碍服务",
            mark(p.getBoolean("battery_unrestricted")) + " 电池不受限制",
            mark(p.getBoolean("screenshots")) + " 截图（需要安卓 11+）",
        ).joinToString("\n") + if (p.has("all_files")) "\n" + mark(p.getBoolean("all_files")) + " 所有文件访问（可选）" else ""
        if (pairing) {
            val ps = Py.call("pair_status")
            val phase = ps.optString("phase")
            pairState.text = when (phase) {
                "waiting" -> "等待 Muse App 连接…（${GadgetBle.lastError.ifEmpty { "广播中" }}）"
                "confirm" -> "Muse App 要求确认：点下面的确认按钮"
                "provisioning" -> "正在保存账号…"
                "paired" -> "配对成功"
                "failed" -> "配对失败：${ps.optString("message")}"
                else -> phase
            }
            confirm.visibility = if (phase == "confirm") View.VISIBLE else View.GONE
            if (phase == "paired") main.postDelayed({ stopPairing("配对成功，可以点启动上线") }, 1500)
        }
        logView.text = tail(File(App.stateDir(this), "muse-gadget.log"), 40)
    }

    private fun mark(ok: Boolean) = if (ok) "✓" else "✗"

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
        pairState.text = "广播中：${ready.getString("name")}"
    }

    private fun stopPairing(message: String) {
        if (!pairing) return
        pairing = false
        GadgetBle.stop(this)
        Py.raw("pair_stop")
        confirm.visibility = View.GONE
        pairState.text = message
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == 1 && grantResults.isNotEmpty() && grantResults.all { it == PackageManager.PERMISSION_GRANTED }) startPairing()
    }

    override fun onDestroy() {
        if (pairing) stopPairing("")
        super.onDestroy()
    }

    private fun toast(t: String) = Toast.makeText(this, t, Toast.LENGTH_LONG).show()
}
