package com.musegadget.hub

import android.app.Activity
import android.app.AlertDialog
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.HandlerThread
import android.os.Looper
import android.text.TextUtils
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.widget.FrameLayout
import android.widget.HorizontalScrollView
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import org.json.JSONObject

/**
 * 对话: the AI 对话 log (messages the accounts on this phone sent each other) as a group
 * chat. First a conversation list (全部, then one row per account pair with its newest
 * message, time and unread count); a conversation shows its messages oldest first with the
 * newest at the bottom, grouped under the sender's avatar, name and role, each in a bubble
 * with "→ 接收方", time and ✓/✗. 全部 can be narrowed to one account. Opening a
 * conversation marks it read (Chat.markSeen); 清空 empties the log.
 */
class ChatActivity : Activity() {
    companion object {
        const val EXTRA_THREAD = "thread"
        private const val STATE_THREAD = "thread"
        private const val STATE_FILTER = "filter"
    }

    private val ui = Ui(this)
    private val main = Handler(Looper.getMainLooper())
    private val worker = HandlerThread("muse-chat").apply { start() }
    private val background = Handler(worker.looper)
    @Volatile private var loading = false

    private lateinit var titleView: TextView
    private lateinit var back: TextView
    private lateinit var clear: TextView
    private lateinit var filters: LinearLayout
    private lateinit var filterBar: View
    private lateinit var scroll: ScrollView
    private lateinit var content: LinearLayout

    /** The open conversation (Chat.ALL or a pair key); null: the conversation list. */
    private var openKey: String? = null
    /** 全部 narrowed to one account (its id); null: every account. */
    private var filter: String? = null
    private var data = JSONObject()
    private var messages: List<ChatMsg> = emptyList()
    private var drawn = ""          // what is on screen now, so a refresh with nothing new keeps it (and the selection)
    private var jumpToBottom = true

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        openKey = savedInstanceState?.getString(STATE_THREAD) ?: intent.getStringExtra(EXTRA_THREAD)
        filter = savedInstanceState?.getString(STATE_FILTER)
        Palette.load(this)
        window.statusBarColor = Palette.BG
        window.navigationBarColor = Palette.BG
        @Suppress("DEPRECATION")
        if (!Palette.dark) window.decorView.systemUiVisibility = View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR or
            (if (Build.VERSION.SDK_INT >= 26) View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR else 0)

        val root = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setBackgroundColor(Palette.BG) }
        val bar = ui.row().apply { setPadding(ui.dp(8), ui.dp(8), ui.dp(8), ui.dp(8)) }
        back = ui.flat("‹ 返回", Palette.TEXT) { goBack() }
        bar.addView(back, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT))
        titleView = ui.text("对话", 18f, Palette.TEXT, true).apply {
            gravity = Gravity.CENTER; maxLines = 1; ellipsize = TextUtils.TruncateAt.END
        }
        bar.addView(titleView, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        clear = ui.flat("清空", Palette.SUB) { confirmClear() }
        bar.addView(clear, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT))
        root.addView(bar, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
        root.addView(View(this).apply { setBackgroundColor(Palette.LINE) }, LinearLayout.LayoutParams(MATCH_PARENT, 1))

        filters = ui.row().apply { setPadding(ui.dp(12), ui.dp(8), ui.dp(12), ui.dp(8)) }
        filterBar = HorizontalScrollView(this).apply { isHorizontalScrollBarEnabled = false; addView(filters) }
        root.addView(filterBar, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))

        content = ui.column(ui.dp(14))
        scroll = ScrollView(this).apply { id = 2; addView(content); isFillViewport = true }
        root.addView(scroll, LinearLayout.LayoutParams(MATCH_PARENT, 0, 1f))
        root.setOnApplyWindowInsetsListener { v, insets ->
            @Suppress("DEPRECATION")
            v.setPadding(0, insets.systemWindowInsetTop, 0, insets.systemWindowInsetBottom)
            insets
        }
        setContentView(root)
        draw()
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        openKey?.let { outState.putString(STATE_THREAD, it) }
        filter?.let { outState.putString(STATE_FILTER, it) }
    }

    override fun onResume() {
        super.onResume()
        main.post(ticker)
    }

    override fun onPause() {
        main.removeCallbacks(ticker)
        super.onPause()
    }

    override fun onDestroy() {
        worker.quitSafely()
        super.onDestroy()
    }

    private val ticker = object : Runnable {
        override fun run() {
            load()
            main.postDelayed(this, 2000)
        }
    }

    @Deprecated("Activity back handling; kept for API 24-32 and TV remotes")
    override fun onBackPressed() {
        if (openKey != null) goBack() else {
            @Suppress("DEPRECATION")
            super.onBackPressed()
        }
    }

    private fun goBack() {
        if (openKey == null) { finish(); return }
        openKey = null; filter = null
        draw()
    }

    private fun open(key: String) {
        openKey = key; filter = null; jumpToBottom = true
        draw()
    }

    /** Read the log off the main thread (the file, so it works with the daemon stopped). */
    private fun load() {
        if (loading) return
        loading = true
        background.post {
            val chat = try { Py.call("ai_chat", 200) } catch (e: Exception) { null }
            main.post {
                loading = false
                if (isFinishing || isDestroyed || chat == null) return@post
                data = chat
                messages = Chat.parse(chat)
                draw()
            }
        }
    }

    private fun confirmClear() {
        AlertDialog.Builder(this).setTitle("清空 AI 对话？")
            .setMessage("删除本机保存的全部账号间消息记录（所有对话），不影响账号和配对。")
            .setPositiveButton("清空") { _, _ ->
                background.post {
                    val r = try { Py.call("clear_ai_chat") } catch (e: Exception) { JSONObject().put("error", e.message ?: "出错了") }
                    main.post {
                        if (isFinishing || isDestroyed) return@post
                        Toast.makeText(this, if (r.has("error")) "没清空：${r.optString("error")}" else "已清空 ${r.optInt("cleared")} 条",
                            Toast.LENGTH_SHORT).show()
                        if (!r.has("error")) { messages = emptyList(); openKey = null; filter = null; drawn = ""; draw() }
                        load()
                    }
                }
            }.setNegativeButton("取消", null).show()
    }

    // --- drawing ------------------------------------------------------------------------

    private fun draw() {
        val key = openKey
        val signature = "$key|$filter|${data.toString().hashCode()}"
        if (signature == drawn && key != null) { markShown(); return }
        drawn = signature
        clear.visibility = if (messages.isEmpty() || (key != null && key != Chat.ALL)) View.INVISIBLE else View.VISIBLE
        back.text = if (key == null) "‹ 返回" else "‹ 对话"
        if (key == null) drawList() else drawThread(key)
    }

    private fun drawList() {
        titleView.text = "对话"
        filterBar.visibility = View.GONE
        content.removeAllViews()
        val threads = Chat.threads(this, messages)
        if (threads.isEmpty()) {
            content.addView(ui.text("暂无。账号之间用 message.send 或 notify_account 发消息后显示在这里。", 13f, Palette.SUB).apply {
                setPadding(ui.dp(6), ui.dp(12), ui.dp(6), 0)
            })
        }
        for (t in threads) content.addView(threadRow(t), LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { bottomMargin = ui.dp(4) })
        content.addView(ui.text("保存在本机，最多 ${data.optInt("cap", 200)} 条，旧的自动删除。", 11f, Palette.HINT).apply {
            gravity = Gravity.CENTER; setPadding(0, ui.dp(16), 0, ui.dp(8))
        }, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
    }

    private fun threadRow(t: ChatThread): View {
        val row = ui.row().apply { setPadding(ui.dp(10), ui.dp(10), ui.dp(10), ui.dp(10)) }
        row.background = ui.ripple(ui.round(Palette.CARD, 16, Palette.LINE))
        val avatar = if (t.key == Chat.ALL) avatar("全", 0, 46, all = true) else pairAvatar(t)
        row.addView(avatar, LinearLayout.LayoutParams(ui.dp(46), ui.dp(46)).apply { marginEnd = ui.dp(12) })
        val middle = ui.column()
        middle.addView(ui.text(t.title, 15f, Palette.TEXT, true).apply { maxLines = 1; ellipsize = TextUtils.TruncateAt.END })
        val m = t.last
        val body = m.text.ifEmpty { "（无正文）" }.replace('\n', ' ')
        val preview = (if (t.key == Chat.ALL) "${m.fromName} → ${m.toName}：" else "${m.fromName}：") + body
        middle.addView(ui.text(preview, 13f, if (m.ok) Palette.SUB else Palette.BAD).apply {
            maxLines = 1; ellipsize = TextUtils.TruncateAt.END; setPadding(0, ui.dp(3), 0, 0)
        })
        row.addView(middle, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        val right = ui.column().apply { gravity = Gravity.END }
        right.addView(ui.text(m.shortTime, 11f, Palette.HINT).apply { gravity = Gravity.END })
        if (t.unread > 0) right.addView(badge(t.unread), LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply {
            topMargin = ui.dp(6); gravity = Gravity.END
        })
        row.addView(right, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { marginStart = ui.dp(8) })
        val unreadText = if (t.unread > 0) "，${t.unread} 条未读" else ""
        row.contentDescription = "${t.title}，最新 ${m.shortTime} $preview$unreadText"
        return ui.clickable(row, 16) { open(t.key) }
    }

    private fun badge(n: Int) = ui.text(if (n > 99) "99+" else n.toString(), 11f, 0xFFFFFFFF.toInt(), true).apply {
        gravity = Gravity.CENTER; minWidth = ui.dp(20)
        setPadding(ui.dp(6), ui.dp(1), ui.dp(6), ui.dp(1))
        background = ui.round(Palette.BAD, 99)
    }

    /** A round avatar: the name's first character on the account's colour. */
    private fun avatar(text: String, color: Int, sizeDp: Int, all: Boolean = false) =
        ui.text(text, (sizeDp * 0.42f), 0xFFFFFFFF.toInt(), true).apply {
            gravity = Gravity.CENTER; includeFontPadding = false
            background = if (all) ui.gradient(99, Palette.ACCENT, Palette.ACCENT2) else ui.round(color, 99)
            minWidth = ui.dp(sizeDp); minHeight = ui.dp(sizeDp)
        }

    /** Two overlapping avatars for an account pair. */
    private fun pairAvatar(t: ChatThread): View {
        val box = FrameLayout(this)
        val names = HashMap<String, String>()
        for (m in messages) if (m.pair == t.key) { names.putIfAbsent(m.from, m.fromName); names.putIfAbsent(m.to, m.toName) }
        val a = avatar(Chat.initial(names[t.a] ?: t.a), Chat.color(t.a), 30)
        val b = avatar(Chat.initial(names[t.b] ?: t.b), Chat.color(t.b), 30).apply {
            background = android.graphics.drawable.LayerDrawable(arrayOf<android.graphics.drawable.Drawable>(ui.round(Palette.CARD, 99), ui.round(Chat.color(t.b), 99)))
                .apply { setLayerInset(1, ui.dp(2), ui.dp(2), ui.dp(2), ui.dp(2)) }
            minWidth = ui.dp(34); minHeight = ui.dp(34)
        }
        box.addView(a, FrameLayout.LayoutParams(ui.dp(30), ui.dp(30), Gravity.TOP or Gravity.START))
        box.addView(b, FrameLayout.LayoutParams(ui.dp(34), ui.dp(34), Gravity.BOTTOM or Gravity.END))
        return box
    }

    private fun shownIn(key: String): List<ChatMsg> {
        val f = filter
        return messages.filter { m ->
            (key == Chat.ALL || m.pair == key) && (f == null || m.from == f || m.to == f)
        }
    }

    private fun drawThread(key: String) {
        val wasAtBottom = content.height == 0 ||
            scroll.scrollY + scroll.height >= content.height - ui.dp(48)
        val list = shownIn(key).asReversed()      // oldest first, newest at the bottom
        titleView.text = if (key == Chat.ALL) "全部" else Chat.threads(this, messages).firstOrNull { it.key == key }?.title ?: "对话"
        drawFilters(key)
        content.removeAllViews()
        if (list.isEmpty()) {
            content.addView(ui.text(if (messages.isEmpty()) "暂无消息。" else "这个对话没有消息。", 13f, Palette.SUB).apply {
                setPadding(ui.dp(6), ui.dp(12), 0, 0)
            })
        }
        var previous: ChatMsg? = null
        var newMarked = false
        for (m in list) {
            if (!newMarked && Chat.isUnread(this, m)) {
                newMarked = true
                content.addView(ui.text("—— 以下为新消息 ——", 11f, Palette.ACCENT).apply {
                    gravity = Gravity.CENTER; setPadding(0, ui.dp(10), 0, ui.dp(2))
                }, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
                previous = null      // start a new group under the marker
            }
            if (previous == null || previous.from != m.from) content.addView(senderHead(m),
                LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = ui.dp(if (previous == null) 6 else 14) })
            content.addView(bubble(m), LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply {
                marginStart = ui.dp(46); topMargin = ui.dp(4)
            })
            previous = m
        }
        if (jumpToBottom || wasAtBottom) scroll.post { scroll.scrollTo(0, content.height) }
        jumpToBottom = false
        markShown()
    }

    /** Everything in the open conversation is read now (per pair, and 全部 when unfiltered). */
    private fun markShown() {
        val key = openKey ?: return
        val list = shownIn(key)
        val newest = HashMap<String, Long>()
        for (m in list) if (m.seq > (newest[m.pair] ?: 0L)) newest[m.pair] = m.seq
        for ((pair, seq) in newest) Chat.markSeen(this, pair, seq)
        if (key == Chat.ALL && filter == null) list.firstOrNull()?.let { Chat.markSeen(this, Chat.ALL, it.seq) }
    }

    private fun drawFilters(key: String) {
        filters.removeAllViews()
        if (key != Chat.ALL) { filterBar.visibility = View.GONE; return }
        // Accounts on this phone now, plus any still in the log (deleted since).
        val ids = LinkedHashMap<String, String>()
        val accounts = data.optJSONArray("accounts")
        for (i in 0 until (accounts?.length() ?: 0)) {
            val a = accounts!!.optJSONObject(i) ?: continue
            ids[a.optString("name")] = a.optString("label").ifEmpty { a.optString("name") }
        }
        for (m in messages) { ids.putIfAbsent(m.from, m.fromName); if (m.to.isNotEmpty()) ids.putIfAbsent(m.to, m.toName) }
        if (ids.size < 2) { filterBar.visibility = View.GONE; filter = null; return }
        filterBar.visibility = View.VISIBLE
        fun chip(label: String, id: String?) {
            val selected = filter == id
            val c = ui.chip(label) { filter = id; jumpToBottom = true; draw() }
            if (selected) { c.background = ui.gradient(99, Palette.ACCENT, Palette.ACCENT2); c.setTextColor(0xFFFFFFFF.toInt()) }
            filters.addView(c, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { marginEnd = ui.dp(8) })
        }
        chip("全部账号", null)
        for ((id, name) in ids) if (id.isNotEmpty()) chip(name, id)
    }

    /** Avatar, the sender's shown name (and note) and its role tag. */
    private fun senderHead(m: ChatMsg): View {
        val head = ui.row()
        head.addView(avatar(Chat.initial(m.fromName), Chat.color(m.from), 36),
            LinearLayout.LayoutParams(ui.dp(36), ui.dp(36)).apply { marginEnd = ui.dp(10) })
        val name = if (m.fromNote.isNotEmpty() && m.fromNote != m.fromName) "${m.fromName} · ${m.fromNote}" else m.fromName
        head.addView(ui.text(name, 14f, Chat.color(m.from), true).apply { maxLines = 1; ellipsize = TextUtils.TruncateAt.END },
            LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { weight = 0f })
        if (m.fromRole.isNotEmpty()) head.addView(roleTag(m.fromRole), LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply {
            marginStart = ui.dp(8)
        })
        head.contentDescription = "$name ${m.fromRole}"
        return head
    }

    private fun roleTag(role: String) = ui.text(role, 10f, if (role == "主账号") Palette.ACCENT else Palette.SUB, true).apply {
        setPadding(ui.dp(6), ui.dp(1), ui.dp(6), ui.dp(1))
        background = ui.round(Palette.FIELD, 99, Palette.LINE)
    }

    /** The message in a bubble, then "→ 接收方 · time · ✓/✗" and why it failed. */
    private fun bubble(m: ChatMsg): View {
        val box = ui.column()
        val bubble = ui.text(m.text.ifEmpty { "（无正文）" }, 14f, if (m.text.isEmpty()) Palette.HINT else Palette.TEXT).apply {
            setPadding(ui.dp(12), ui.dp(9), ui.dp(12), ui.dp(9))
            background = ui.round(tint(Chat.color(m.from)), 14, Palette.LINE)
            setTextIsSelectable(true)
        }
        box.addView(bubble, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { marginEnd = ui.dp(24) })
        val toRole = if (m.toRole.isNotEmpty()) "（${m.toRole}）" else ""
        val meta = ui.row().apply { setPadding(ui.dp(4), ui.dp(3), 0, 0) }
        meta.addView(ui.text("→ ${m.toName}$toRole · ${m.shortTime} · ", 11f, Palette.SUB))
        meta.addView(ui.text(if (m.ok) "✓ 已送达" else "✗ 未送达", 11f, if (m.ok) Palette.OK else Palette.BAD, true))
        box.addView(meta)
        if (!m.ok && m.error.isNotEmpty()) box.addView(ui.text("原因：${m.error}", 11f, Palette.BAD).apply {
            setPadding(ui.dp(4), ui.dp(1), 0, 0)
        })
        box.contentDescription = "${m.fromName} 发给 ${m.toName}，${m.shortTime}，${if (m.ok) "已送达" else "未送达"}：${m.text}"
        return box
    }

    /** The card colour with a little of the account's colour in it. */
    private fun tint(color: Int): Int {
        val a = if (Palette.dark) 0.16f else 0.10f
        fun mix(shift: Int) = (((color shr shift) and 0xFF) * a + ((Palette.CARD shr shift) and 0xFF) * (1 - a)).toInt()
        return (0xFF shl 24) or (mix(16) shl 16) or (mix(8) shl 8) or mix(0)
    }
}
