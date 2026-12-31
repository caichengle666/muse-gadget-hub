package com.musegadget.hub

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Typeface
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.HandlerThread
import android.os.Looper
import android.os.SystemClock
import android.provider.OpenableColumns
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import org.json.JSONArray
import org.json.JSONObject

/**
 * 拦截规则与自定义命令: the owner's rules for what Muse may do on this phone (blocked apps
 * picked from a list, and the rest as JSON: droidguard), and the 自定义命令 folder
 * (droidcustom: import, new, delete; registered when the daemon starts again).
 * Python does every check and write; this screen only shows and passes text.
 */
class RulesActivity : Activity() {
    companion object {
        private const val IMPORT_RULES_REQUEST = 21
        private const val IMPORT_COMMANDS_REQUEST = 22
        private const val MAX_IMPORT_BYTES = 64 * 1024
        private const val CAMERA_REQUEST = 23
        private const val MIC_REQUEST = 24
    }

    private val ui = Ui(this)
    private val main = Handler(Looper.getMainLooper())
    private val worker = HandlerThread("muse-rules").apply { start() }
    private val background = Handler(worker.looper)

    private lateinit var blockedView: TextView
    private lateinit var pauseState: TextView
    private lateinit var pauseButton: TextView
    private var paused = false
    private lateinit var feedbackState: TextView
    private lateinit var feedbackButton: TextView
    private var feedbackChat = false
    private lateinit var mediaState: TextView
    private lateinit var cameraButton: TextView
    private lateinit var micButton: TextView
    private var cameraOn = false
    private var micOn = false
    private lateinit var rulesState: TextView
    private lateinit var editor: EditText
    private lateinit var commandsState: TextView
    private lateinit var commandRows: LinearLayout

    private var rules = JSONObject()
    /** The rules text last put in the editor (null: none yet): different now means unsaved edits. */
    private var loadedText: String? = null
    private var blocked: List<String> = emptyList()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        Palette.load(this)
        window.statusBarColor = Palette.BG
        window.navigationBarColor = Palette.BG
        @Suppress("DEPRECATION")
        if (!Palette.dark) window.decorView.systemUiVisibility = View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR or
            (if (Build.VERSION.SDK_INT >= 26) View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR else 0)

        val root = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setBackgroundColor(Palette.BG) }
        val bar = ui.row().apply { setPadding(ui.dp(8), ui.dp(8), ui.dp(8), ui.dp(8)) }
        bar.addView(ui.flat("‹ 返回", Palette.TEXT) { finish() }, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT))
        bar.addView(ui.text("拦截规则与权限", 18f, Palette.TEXT, true).apply { gravity = Gravity.CENTER; maxLines = 1 },
            LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        bar.addView(View(this), LinearLayout.LayoutParams(ui.dp(64), 1))
        root.addView(bar, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
        root.addView(View(this).apply { setBackgroundColor(Palette.LINE) }, LinearLayout.LayoutParams(MATCH_PARENT, 1))

        val col = ui.column(ui.dp(14))

        // 暂停
        val pause = ui.card(col, null, "暂停 Muse", "暂停时 Muse 的命令一律被拒绝（动作串、触发器的每一步也一样），并告诉 Muse 不要重试；状态查询仍可用。")
        pauseState = ui.text("读取中…", 13f, Palette.SUB)
        ui.add(pause, pauseState, 12)
        pauseButton = ui.secondary("暂停") { setPaused(!paused) }
        ui.add(pause, pauseButton, 10)

        // 操作反馈
        val fb = ui.card(col, null, "操作反馈发到聊天", "如「有人正在操作这台手机」这类提示。默认关：不出现在聊天里，只附在 Muse 下一条命令的回复里给它自己看。打开后只发到发起操作的那个聊天（Muse 注明了是哪个聊天时），不会落到别的聊天。")
        feedbackState = ui.text("读取中…", 13f, Palette.SUB)
        ui.add(fb, feedbackState, 12)
        feedbackButton = ui.secondary("打开") { setFeedback(!feedbackChat) }
        ui.add(fb, feedbackButton, 10)

        // 摄像头与麦克风 (musegadget/media.py)
        val media = ui.card(col, null, "摄像头与麦克风", "默认关闭。打开后 Muse 才能拍照、录像、录音（camera.capture / camera.record / audio.record），使用时屏幕上会显示提示。打开时系统会请你授权；随时可以在这里关掉，或在系统设置里收回权限。")
        mediaState = ui.text("读取中…", 13f, Palette.SUB)
        ui.add(media, mediaState, 12)
        cameraButton = ui.secondary("允许使用摄像头") { toggleMedia("camera") }
        ui.add(media, cameraButton, 10)
        micButton = ui.secondary("允许使用麦克风") { toggleMedia("microphone") }
        ui.add(media, micButton, 8)

        // 禁止操作的 App
        val apps = ui.card(col, null, "禁止操作的 App", "选中的 App 不能被 Muse 打开；它在前台时 Muse 不能点击、输入（返回、主页键仍可用）；屏幕上有它的任何窗口时 Muse 不截图、不读屏。支付 App 出现时会通知你（JSON 里 payment_apps 可改，[] 关闭）。")
        blockedView = ui.text("读取中…", 13f, Palette.SUB)
        ui.add(apps, blockedView, 12)
        ui.add(apps, ui.secondary("选择 App") { pickApps() }, 10)

        // 拦截规则（JSON）
        val json = ui.card(col, null, "拦截规则（JSON）",
            "按命令、前台 App、路径、关键字拦截，reason 是告诉 Muse 的理由。保存后下一条命令起生效，不用重启。")
        rulesState = ui.text("", 13f, Palette.SUB)
        ui.add(json, rulesState, 12)
        editor = ui.field("{\"rules\": [...]}").apply {
            isSingleLine = false; minLines = 8; maxLines = 20; gravity = Gravity.TOP or Gravity.START
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_MULTI_LINE or InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS
            typeface = Typeface.MONOSPACE; textSize = 12f; setHorizontallyScrolling(false)
        }
        ui.add(json, editor, 8)
        val rowA = ui.row()
        val rowB = ui.row()
        fun add(row: LinearLayout, t: String, first: Boolean, primary: Boolean = false, action: () -> Unit) =
            row.addView((if (primary) ui.primary(t, action) else ui.secondary(t, action)).apply {
                maxLines = 1; setPadding(ui.dp(6), ui.dp(12), ui.dp(6), ui.dp(12))
            }, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply { if (!first) marginStart = ui.dp(8) })
        add(rowA, "保存", true, primary = true) { saveRules() }
        add(rowA, "导入", false) { pick(IMPORT_RULES_REQUEST, multiple = false) }
        add(rowB, "填入示例", true) { fillExample() }
        add(rowB, "清空规则", false) { confirmClearRules() }
        ui.add(json, rowA, 10)
        ui.add(json, rowB, 8)

        // 自定义命令
        val cmds = ui.card(col, null, "自定义命令",
            "每条命令一个 JSON 文件：steps（点按、滑动、输入、打开 App 等动作串）或 exec（运行脚本）。新增或删除后重启守护才注册到 Muse。")
        commandsState = ui.text("读取中…", 13f, Palette.SUB)
        ui.add(cmds, commandsState, 12)
        commandRows = ui.column()
        ui.add(cmds, commandRows, 4)
        val rowC = ui.row()
        add(rowC, "新建", true) { editCommand("", null) }
        add(rowC, "导入", false) { pick(IMPORT_COMMANDS_REQUEST, multiple = true) }
        ui.add(cmds, rowC, 10)
        ui.add(cmds, ui.primary("重启守护使命令生效") { restartDaemon() }, 8)

        val scroll = ScrollView(this).apply { id = 3; addView(col); isFillViewport = true }
        root.addView(scroll, LinearLayout.LayoutParams(MATCH_PARENT, 0, 1f))
        root.setOnApplyWindowInsetsListener { v, insets ->
            @Suppress("DEPRECATION")
            v.setPadding(0, insets.systemWindowInsetTop, 0, insets.systemWindowInsetBottom)
            insets
        }
        setContentView(root)
        loadRules(fillEditor = savedInstanceState == null)
        loadCommands()
        loadFeedback()
        loadMedia()
    }

    override fun onDestroy() {
        worker.quitSafely()
        super.onDestroy()
    }

    private fun toast(t: String) = Toast.makeText(this, t, Toast.LENGTH_LONG).show()

    /** Runs [work] off the main thread and hands its answer (or the error) to [done] on it. */
    private fun py(work: () -> JSONObject, done: (JSONObject) -> Unit) {
        background.post {
            val out = try { work() } catch (e: Exception) { JSONObject().put("error", e.message ?: e.javaClass.simpleName) }
            main.post { if (!isFinishing && !isDestroyed) done(out) }
        }
    }

    // -- 拦截规则 ------------------------------------------------------------------

    private fun loadRules(fillEditor: Boolean): Unit = py({ Py.call("guard_rules") }) { r ->
        rules = r
        val list = r.optJSONArray("blocked_apps") ?: JSONArray()
        blocked = (0 until list.length()).map { list.getString(it) }
        blockedView.text = if (blocked.isEmpty()) "未选择（不限制）" else "已禁止 ${blocked.size} 个：" + blocked.joinToString("、")
        blockedView.setTextColor(if (blocked.isEmpty()) Palette.SUB else Palette.TEXT)
        paused = r.optBoolean("paused")
        pauseState.text = if (paused) "已暂停：Muse 现在不能操作这台手机。" else "未暂停。"
        pauseState.setTextColor(if (paused) Palette.BAD else Palette.SUB)
        pauseButton.text = if (paused) "恢复" else "暂停"
        val problem = r.optString("problem")
        rulesState.text = when {
            r.has("error") -> "读取失败：" + r.optString("error")
            problem.isNotEmpty() -> "规则文件有错，Muse 的命令都会被拒绝，直到改好：$problem"
            !r.optBoolean("exists") -> "还没有规则（不限制）。"
            else -> "生效中：${blocked.size} 个禁止的 App，${r.optInt("rules")} 条规则。"
        }
        rulesState.setTextColor(if (r.has("error") || problem.isNotEmpty()) Palette.BAD else Palette.SUB)
        if (paused && DeviceExtras.locationActive) {
            // Paused: no mock location left pushing for an app Muse may no longer touch.
            try { DeviceExtras.locationClear(this) } catch (e: Exception) {}
        }
        if (r.has("error")) return@py
        val text = r.optString("text")
        val current = editor.text.toString()
        // Refill only an editor that holds what was last loaded (or nothing yet): edits the owner
        // has not saved stay, and the card says so.
        if (fillEditor && (current == (loadedText ?: "") || current == text)) editor.setText(text)
        else if (fillEditor && current != text) {
            rulesState.text = rulesState.text.toString() + "\n编辑框里有未保存的修改（没有被覆盖），点保存才生效。"
        }
        loadedText = text
    }

    private fun saveRules() {
        val text = editor.text.toString()
        py({ Py.call("guard_save", text) }) { r ->
            if (r.has("error")) {
                rulesState.text = "没有保存：" + r.optString("error")
                rulesState.setTextColor(Palette.BAD)
            } else {
                toast("已保存，下一条命令起生效")
                loadedText = text          // what was saved is no longer an unsaved edit
                loadRules(fillEditor = true)
            }
        }
    }

    private fun fillExample() {
        val example = rules.optString("example")
        if (editor.text.isNotBlank()) {
            AlertDialog.Builder(this).setTitle("替换编辑框里的内容？").setMessage("用示例替换当前文字（还没保存，点保存才生效）。")
                .setPositiveButton("替换") { _, _ -> editor.setText(example) }
                .setNegativeButton("取消", null).show()
        } else editor.setText(example)
    }

    private fun confirmClearRules() {
        AlertDialog.Builder(this).setTitle("清空拦截规则？").setMessage("删除全部规则和禁止的 App，Muse 不再受限制。")
            .setPositiveButton("清空") { _, _ ->
                py({ Py.call("guard_save", "") }) { r ->
                    if (r.has("error")) toast("没有清空：" + r.optString("error"))
                    else { toast("已清空"); loadRules(fillEditor = true) }
                }
            }
            .setNegativeButton("取消", null).show()
    }

    private fun loadFeedback(): Unit = py({ Py.call("feedback") }) { r ->
        feedbackChat = r.optBoolean("chat")
        feedbackState.text = when {
            r.has("error") -> "读取失败：" + r.optString("error")
            feedbackChat -> "已打开：操作反馈发到发起操作的那个聊天（Muse 注明了是哪个聊天时；没注明就只随回复）。"
            else -> "已关闭：只附在 Muse 的回复里，聊天里看不到。"
        }
        feedbackState.setTextColor(if (r.has("error")) Palette.BAD else Palette.SUB)
        feedbackButton.text = if (feedbackChat) "关闭" else "打开"
    }

    private fun setFeedback(on: Boolean) {
        py({ Py.call("feedback_set", if (on) "true" else "false") }) { r ->
            if (r.has("error")) {
                toast("没有保存：" + r.optString("error"))
                feedbackState.text = "没有保存：" + r.optString("error")
                feedbackState.setTextColor(Palette.BAD)
                feedbackChat = r.optBoolean("chat", feedbackChat)
                feedbackButton.text = if (feedbackChat) "关闭" else "打开"
            } else loadFeedback()
        }
    }

    // -- 摄像头与麦克风 ----------------------------------------------------------------

    private fun loadMedia(): Unit = py({ Py.call("media_options") }) { r -> showMedia(r) }

    private fun showMedia(r: JSONObject) {
        cameraOn = r.optBoolean("camera")
        micOn = r.optBoolean("microphone")
        val camPerm = Media.granted(this, Manifest.permission.CAMERA)
        val micPerm = Media.granted(this, Manifest.permission.RECORD_AUDIO)
        fun line(name: String, on: Boolean, perm: Boolean) =
            name + if (!on) "：关闭" else if (perm) "：已允许" else "：已打开，但系统权限被收回（再点一次重新授权）"
        mediaState.text = if (r.has("error")) "没有保存：" + r.optString("error")
            else line("摄像头", cameraOn, camPerm) + "\n" + line("麦克风", micOn, micPerm)
        mediaState.setTextColor(if (r.has("error")) Palette.BAD else Palette.SUB)
        cameraButton.text = if (cameraOn && camPerm) "关闭摄像头" else "允许使用摄像头"
        micButton.text = if (micOn && micPerm) "关闭麦克风" else "允许使用麦克风"
    }

    private fun toggleMedia(kind: String) {
        val permission = if (kind == "camera") Manifest.permission.CAMERA else Manifest.permission.RECORD_AUDIO
        val on = if (kind == "camera") cameraOn else micOn
        if (on && Media.granted(this, permission)) { saveMedia(kind, false); return }
        if (!Media.granted(this, permission) && Build.VERSION.SDK_INT >= 23) {
            requestPermissions(arrayOf(permission), if (kind == "camera") CAMERA_REQUEST else MIC_REQUEST)
            return
        }
        saveMedia(kind, true)
    }

    private fun saveMedia(kind: String, on: Boolean) {
        py({ Py.call("media_set", kind, if (on) "true" else "false") }) { r ->
            showMedia(r)
            if (r.has("error")) toast("没有保存：" + r.optString("error"))
            // The daemon's foreground service picks up the camera / microphone types now.
            else if (on) DaemonService.start(this)
        }
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        val kind = when (requestCode) { CAMERA_REQUEST -> "camera"; MIC_REQUEST -> "microphone"; else -> return }
        if (grantResults.isNotEmpty() && grantResults[0] == PackageManager.PERMISSION_GRANTED) saveMedia(kind, true)
        else { toast("没有授权，" + (if (kind == "camera") "摄像头" else "麦克风") + "保持关闭"); loadMedia() }
    }

    private fun setPaused(on: Boolean) {
        if (rules.optString("problem").isNotEmpty()) { toast("请先改好或清空规则 JSON"); return }
        py({ Py.call("guard_set_paused", if (on) "true" else "false") }) { s ->
            if (s.has("error")) toast("没有保存：" + s.optString("error"))
            else {
                if (on) try { DeviceExtras.locationClear(this) } catch (e: Exception) {}
                toast(if (on) "已暂停，下一条命令起生效" else "已恢复")
                loadRules(fillEditor = true)
            }
        }
    }

    /** Every launcher app, checked when blocked; blocked packages not installed stay listed. */
    private fun pickApps() {
        if (rules.optString("problem").isNotEmpty()) { toast("请先改好或清空规则 JSON"); return }
        py({ Phone.apps(this, "") }) { r ->
            val list = r.optJSONArray("apps") ?: JSONArray()
            val found = (0 until list.length()).map { list.getJSONObject(it) }
                .map { it.optString("package") to it.optString("label") }
                .sortedWith(compareBy<Pair<String, String>>({ it.first !in blocked }, { it.second.lowercase() }))
            val known = found.map { it.first }.toSet()
            val items = blocked.filter { it !in known }.map { it to it } + found
            if (items.isEmpty()) { toast("没读到已安装的 App"); return@py }
            val checked = BooleanArray(items.size) { items[it].first in blocked }
            val labels = items.map { (pkg, label) -> if (label == pkg) pkg else "$label\n$pkg" }.toTypedArray()
            AlertDialog.Builder(this).setTitle("禁止操作的 App")
                .setMultiChoiceItems(labels, checked) { _, i, on -> checked[i] = on }
                .setPositiveButton("保存") { _, _ ->
                    val chosen = JSONArray(items.indices.filter { checked[it] }.map { items[it].first })
                    py({ Py.call("guard_set_blocked_apps", chosen.toString()) }) { s ->
                        if (s.has("error")) toast("没有保存：" + s.optString("error"))
                        else { toast("已保存，下一条命令起生效"); loadRules(fillEditor = true) }
                    }
                }
                .setNegativeButton("取消", null).show()
        }
    }

    // -- 自定义命令 ----------------------------------------------------------------

    private fun loadCommands(): Unit = py({ Py.call("custom_commands") }) { r ->
        commandRows.removeAllViews()
        val list = r.optJSONArray("commands") ?: JSONArray()
        commandsState.text = when {
            r.has("error") -> "读取失败：" + r.optString("error")
            list.length() == 0 -> "还没有自定义命令。"
            else -> "${list.length()} 个命令（文件夹 ${r.optString("dir")}）"
        }
        commandsState.setTextColor(if (r.has("error")) Palette.BAD else Palette.SUB)
        for (i in 0 until list.length()) commandRow(list.getJSONObject(i))
    }

    private fun commandRow(item: JSONObject) {
        val name = item.optString("name")
        val problem = item.optString("problem")
        val row = ui.row().apply {
            setPadding(ui.dp(12), ui.dp(10), ui.dp(8), ui.dp(10)); background = ui.round(Palette.FIELD, 12, Palette.LINE)
        }
        val texts = ui.column()
        val kind = when (item.optString("kind")) { "steps" -> "动作串"; "exec" -> "脚本"; else -> "无效" }
        texts.addView(ui.text("$name · $kind", 14f, Palette.TEXT, true))
        texts.addView(ui.text(if (problem.isNotEmpty()) "有错，未注册：$problem" else item.optString("description"), 12f,
            if (problem.isNotEmpty()) Palette.BAD else Palette.SUB).apply { maxLines = 3 })
        row.addView(texts, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        row.addView(ui.flat("删除", Palette.BAD) { confirmDelete(name) }, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT))
        ui.clickable(row, 12) {
            py({ Py.call("custom_command_read", name) }) { r ->
                if (r.has("error")) toast(r.optString("error")) else editCommand(name, r.optString("text"))
            }
        }
        ui.add(commandRows, row, 8)
    }

    /** New (name empty: the example to start from) or edit one command file. */
    private fun editCommand(name: String, text: String?) {
        val box = ui.column(ui.dp(18))
        val nameField = ui.field("命令名，如 wechat.send").apply { setText(name) }
        box.addView(nameField, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
        val body = ui.field("{\"description\": ..., \"steps\": [...]}").apply {
            isSingleLine = false; minLines = 8; maxLines = 16; gravity = Gravity.TOP or Gravity.START
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_MULTI_LINE or InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS
            typeface = Typeface.MONOSPACE; textSize = 12f
            setText(text ?: "")
        }
        ui.add(box, body, 10)
        val dialog = AlertDialog.Builder(this).setTitle(if (name.isEmpty()) "新建自定义命令" else "编辑 $name")
            .setView(ScrollView(this).apply { addView(box) })
            .setPositiveButton("保存", null)
            .setNeutralButton("填入示例", null)
            .setNegativeButton("取消", null).create()
        dialog.setOnShowListener {
            dialog.getButton(AlertDialog.BUTTON_NEUTRAL).setOnClickListener {
                py({ Py.call("custom_commands") }) { r ->
                    body.setText(r.optString("example"))
                    if (nameField.text.isBlank()) nameField.setText(r.optString("example_name"))
                }
            }
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                val wanted = nameField.text.toString().trim()
                val content = body.text.toString()
                py({ Py.call("custom_command_save", wanted, content) }) { r ->
                    if (r.has("error")) toast("没有保存：" + r.optString("error"))
                    else {
                        dialog.dismiss()
                        // A rename leaves the old file behind: remove it.
                        val saved = r.optString("saved")
                        if (name.isNotEmpty() && saved != name) py({ Py.call("custom_command_delete", name) }) { loadCommands() }
                        else loadCommands()
                        toast("已保存 $saved；重启守护后生效")
                    }
                }
            }
        }
        dialog.show()
    }

    private fun confirmDelete(name: String) {
        AlertDialog.Builder(this).setTitle("删除命令 $name？").setMessage("删除它的文件；重启守护后 Muse 不再有这个命令。")
            .setPositiveButton("删除") { _, _ ->
                py({ Py.call("custom_command_delete", name) }) { r ->
                    if (r.has("error")) toast(r.optString("error")) else { toast("已删除；重启守护后生效"); loadCommands() }
                }
            }
            .setNegativeButton("取消", null).show()
    }

    // -- 导入 ----------------------------------------------------------------------

    private fun pick(request: Int, multiple: Boolean) {
        val intents = listOf(Intent.ACTION_OPEN_DOCUMENT, Intent.ACTION_GET_CONTENT).map { action ->
            Intent(action).apply {
                addCategory(Intent.CATEGORY_OPENABLE); type = "*/*"
                if (multiple) putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
            }
        }
        for (intent in intents) {
            try { startActivityForResult(intent, request); return } catch (e: Exception) {}
        }
        toast("这台设备没有文件选择器")
    }

    @Deprecated("Activity result API needs AndroidX; this app has none")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (resultCode != RESULT_OK || data == null) return
        val uris = ArrayList<Uri>()
        data.clipData?.let { clip -> for (i in 0 until clip.itemCount) clip.getItemAt(i).uri?.let { uris.add(it) } }
        if (uris.isEmpty()) data.data?.let { uris.add(it) }
        if (uris.isEmpty()) return
        when (requestCode) {
            IMPORT_RULES_REQUEST -> background.post {
                val text = try { readText(uris[0]) } catch (e: Exception) { null }
                main.post {
                    if (isFinishing || isDestroyed) return@post
                    if (text == null) toast("读不了这个文件（最大 64 KB 的文本）")
                    else { editor.setText(text); toast("已导入到编辑框，检查后点保存") }
                }
            }
            IMPORT_COMMANDS_REQUEST -> py({
                val done = ArrayList<String>()
                val failed = ArrayList<String>()
                for (uri in uris) {
                    val file = displayName(uri)
                    val r = try {
                        Py.call("custom_command_save", file.removeSuffix(".json").removeSuffix(".JSON"), readText(uri))
                    } catch (e: Exception) { JSONObject().put("error", e.message ?: "读不了") }
                    if (r.has("error")) failed.add("$file：${r.optString("error")}") else done.add(r.optString("saved"))
                }
                JSONObject().put("done", JSONArray(done)).put("failed", JSONArray(failed))
            }) { r ->
                loadCommands()
                val done = r.optJSONArray("done") ?: JSONArray()
                val failed = r.optJSONArray("failed") ?: JSONArray()
                val lines = ArrayList<String>()
                if (done.length() > 0) lines.add("已导入：" + (0 until done.length()).joinToString("、") { done.getString(it) } +
                    "\n重启守护后生效。")
                if (failed.length() > 0) lines.add("没导入：\n" + (0 until failed.length()).joinToString("\n") { failed.getString(it) })
                AlertDialog.Builder(this).setTitle(if (failed.length() == 0) "导入完成" else "部分没导入")
                    .setMessage(lines.joinToString("\n\n")).setPositiveButton("好", null).show()
            }
        }
    }

    private fun readText(uri: Uri): String {
        val bytes = contentResolver.openInputStream(uri)?.use { input ->
            val out = java.io.ByteArrayOutputStream()
            val buf = ByteArray(8192)
            while (true) {
                val n = input.read(buf)
                if (n < 0) break
                out.write(buf, 0, n)
                if (out.size() > MAX_IMPORT_BYTES) throw IllegalArgumentException("文件超过 64 KB")
            }
            out.toByteArray()
        } ?: throw IllegalArgumentException("打不开文件")
        return String(bytes, Charsets.UTF_8).removePrefix("\uFEFF")
    }

    private fun displayName(uri: Uri): String {
        try {
            contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
                if (c.moveToFirst() && !c.isNull(0)) return c.getString(0)
            }
        } catch (e: Exception) {}
        return uri.lastPathSegment?.substringAfterLast('/') ?: "command.json"
    }

    // -- 守护 ----------------------------------------------------------------------

    /** As 常用操作's 重启守护: the old run ends before the new one starts (commands load at start). */
    private fun restartDaemon() {
        toast("正在重启守护")
        DaemonService.restart(this) { ok ->
            if (!ok && !isFinishing && !isDestroyed) toast("系统拦截了后台服务启动。请检查电池限制和厂商自启动设置。")
        }
    }
}
