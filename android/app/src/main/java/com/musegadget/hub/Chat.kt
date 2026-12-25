package com.musegadget.hub

import android.content.Context
import org.json.JSONObject

/** One AI 对话 entry (musegadget.platforms.android.droidapp.ai_chat): who sent what to whom, as shown now. */
class ChatMsg(
    val seq: Long, val from: String, val to: String,
    val fromName: String, val toName: String, val fromNote: String, val toNote: String,
    val fromRole: String, val toRole: String,
    val time: String, val ok: Boolean, val text: String, val error: String,
) {
    /** The conversation (account pair) it belongs to, the same for both directions. */
    val pair: String get() = Chat.pairKey(from, to)
    val shortTime: String get() = Chat.shortTime(time)
}

/** One conversation in the list: an account pair (or 全部), its newest message and unread count. */
class ChatThread(val key: String, val title: String, val a: String, val b: String,
                 val last: ChatMsg, val unread: Int)

/**
 * AI 对话 shared by the home card and the 对话 screen: parsing, conversations, stable
 * per-account colours, and unread counts (a message is read once its seq is at or below
 * the last seq seen for 全部 or for its own pair, kept in SharedPreferences).
 */
object Chat {
    const val ALL = "*"

    /** Avatar colours; an account always gets the same one (same rule on Windows). */
    val colors = intArrayOf(
        0xFF6366F1.toInt(), 0xFFEC4899.toInt(), 0xFF22C55E.toInt(), 0xFFF97316.toInt(),
        0xFF06B6D4.toInt(), 0xFFA855F7.toInt(), 0xFFEAB308.toInt(), 0xFFEF4444.toInt(),
    )

    fun color(account: String): Int {
        var h = 0
        for (ch in account) h = h * 31 + ch.code
        return colors[(h and 0x7FFFFFFF) % colors.size]
    }

    fun pairKey(a: String, b: String) = if (a <= b) "$a|$b" else "$b|$a"

    /** 2026-12-24T21:13:05+08:00 (local) -> 12-24 21:13. */
    fun shortTime(time: String) = if (time.length >= 16) time.substring(5, 10) + " " + time.substring(11, 16) else time

    /** The first character of a name for its avatar (a whole surrogate pair when it is one). */
    fun initial(name: String): String {
        val t = name.trim()
        if (t.isEmpty()) return "?"
        val end = t.offsetByCodePoints(0, 1)
        return t.substring(0, end).uppercase()
    }

    fun parse(chat: JSONObject): List<ChatMsg> {
        val arr = chat.optJSONArray("messages") ?: return emptyList()
        val out = ArrayList<ChatMsg>(arr.length())
        for (i in 0 until arr.length()) {
            val m = arr.optJSONObject(i) ?: continue
            val from = m.optString("from_account")
            val to = m.optString("to_account")
            out += ChatMsg(
                seq = m.optLong("seq", 0L), from = from, to = to,
                fromName = m.optString("from_name").ifEmpty { m.optString("from_label").ifEmpty { from.ifEmpty { "?" } } },
                toName = m.optString("to_name").ifEmpty { m.optString("to_label").ifEmpty { to.ifEmpty { "?" } } },
                fromNote = m.optString("from_note"), toNote = m.optString("to_note"),
                fromRole = m.optString("from_role"), toRole = m.optString("to_role"),
                time = m.optString("time"), ok = m.optBoolean("ok"),
                text = m.optString("text"), error = m.optString("error"),
            )
        }
        return out   // newest first, as the log keeps them
    }

    private fun prefs(c: Context) = c.getSharedPreferences("muse_chat", Context.MODE_PRIVATE)
    fun seen(c: Context, key: String): Long = prefs(c).getLong("seen:$key", 0L)

    /** Remember that everything up to [seq] in conversation [key] was looked at. */
    fun markSeen(c: Context, key: String, seq: Long) {
        if (seq > seen(c, key)) prefs(c).edit().putLong("seen:$key", seq).apply()
    }

    fun isUnread(c: Context, m: ChatMsg): Boolean =
        m.seq > 0 && m.seq > maxOf(seen(c, ALL), seen(c, m.pair))

    fun unread(c: Context, list: List<ChatMsg>): Int = list.count { isUnread(c, it) }

    /** 全部 first, then one per account pair, newest conversation first. */
    fun threads(c: Context, list: List<ChatMsg>): List<ChatThread> {
        if (list.isEmpty()) return emptyList()
        val out = mutableListOf(ChatThread(ALL, "全部", "", "", list.first(), unread(c, list)))
        val byPair = LinkedHashMap<String, MutableList<ChatMsg>>()
        for (m in list) byPair.getOrPut(m.pair) { mutableListOf() } += m
        for ((key, msgs) in byPair) {
            val last = msgs.first()
            // A fixed order whichever way the newest went: the 主账号 first, else by id.
            val names = HashMap<String, String>(); val roles = HashMap<String, String>()
            for (m in msgs.asReversed()) {
                names[m.from] = m.fromName; names[m.to] = m.toName
                roles[m.from] = m.fromRole; roles[m.to] = m.toRole
            }
            var a = minOf(last.from, last.to); var b = maxOf(last.from, last.to)
            if (roles[b] == "主账号" && roles[a] != "主账号") { val t = a; a = b; b = t }
            out += ChatThread(key, "${names[a] ?: a} ⇄ ${names[b] ?: b}", a, b, last, unread(c, msgs))
        }
        return out
    }
}
