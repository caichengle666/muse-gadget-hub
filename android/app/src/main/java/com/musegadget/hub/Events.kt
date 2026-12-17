package com.musegadget.hub

import org.json.JSONArray
import org.json.JSONObject

/**
 * Recent accessibility events (screens coming to front, notifications and
 * toasts), numbered, so a trigger reads what happened since its last check.
 */
object Events {
    private const val KEEP = 200
    private val recent = ArrayDeque<JSONObject>()
    private var seq = 0L

    @Synchronized
    fun add(event: JSONObject) {
        seq += 1
        recent.addLast(event.put("seq", seq).put("at_ms", System.currentTimeMillis()))
        while (recent.size > KEEP) recent.removeFirst()
    }

    /** Events after [after]; after < 0 gives only the current number. */
    @Synchronized
    fun since(after: Long): JSONObject {
        val out = JSONObject().put("seq", seq)
        if (after < 0) return out
        val events = JSONArray()
        for (e in recent) if (e.getLong("seq") > after) events.put(e)
        val oldest = recent.firstOrNull()?.getLong("seq") ?: (seq + 1)
        if (oldest > after + 1 && seq > after) out.put("lost", oldest - after - 1)
        return out.put("events", events)
    }
}
