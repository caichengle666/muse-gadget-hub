package com.musegadget.hub

import android.os.SystemClock
import android.view.accessibility.AccessibilityEvent
import org.json.JSONObject
import java.util.concurrent.atomic.AtomicInteger

/**
 * Two things Python's outcome and humaninput need from the phone.
 *
 * Whether a bridge action reached the screen: [markActed] is called right before the
 * accessibility service acts (a gesture, a node action, typing, a key, a launch, the
 * clipboard). An error answer says acted=false when it came before that point (a stale
 * node, no focused field), so the command reports not_sent rather than unknown.
 *
 * A person touching the phone, approximated: an accessibility service cannot see raw
 * touches, so clicks, long clicks, text edits and the app in front changing count,
 * unless they come while Muse acts (and [GRACE_MS] after), or from this app.
 * Python polls [state] (op "human"); source = "accessibility_events".
 */
object HumanInput {
    const val GRACE_MS = 1500L
    val ACTION_OPS = setOf("launch", "clipboard_set", "act", "gesture", "fingers", "type", "key",
        "app_stop", "app_install", "app_uninstall", "location_set", "switcher_open")

    private val acted = ThreadLocal<Boolean>()
    private val busy = AtomicInteger(0)
    @Volatile private var museUntil = 0L
    @Volatile private var lastHuman = -1L
    @Volatile private var lastKind = ""
    @Volatile private var frontPackage = ""
    @Volatile private var events = 0L

    /** A bridge action op starts (its thread). */
    fun begin() {
        acted.set(false)
        busy.incrementAndGet()
        museUntil = SystemClock.uptimeMillis() + GRACE_MS
    }

    /** It ended: what the screen does for the next moment is still Muse's doing. */
    fun end() {
        museUntil = SystemClock.uptimeMillis() + GRACE_MS
        busy.decrementAndGet()
    }

    /** Right before the service acts on the screen (or the clipboard, or opens an app). */
    fun markActed() {
        acted.set(true)
        museUntil = SystemClock.uptimeMillis() + GRACE_MS
    }

    /** The action was refused by every way it tried: nothing on screen changed after all. */
    fun clearActed() {
        acted.set(false)
    }

    fun actedHere(): Boolean = acted.get() == true

    fun onEvent(event: AccessibilityEvent, ownPackage: String) {
        val pkg = event.packageName?.toString() ?: ""
        val kind = when (event.eventType) {
            AccessibilityEvent.TYPE_VIEW_CLICKED -> "click"
            AccessibilityEvent.TYPE_VIEW_LONG_CLICKED -> "long_click"
            AccessibilityEvent.TYPE_VIEW_TEXT_CHANGED -> "text"
            AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED -> {
                val before = frontPackage
                if (pkg.isEmpty() || pkg == "com.android.systemui") return
                frontPackage = pkg
                if (before.isEmpty() || before == pkg) return   // first seen, or the same app
                "app_switch"
            }
            else -> return
        }
        if (pkg == ownPackage) return                   // our own screens and indicator
        val now = SystemClock.uptimeMillis()
        if (busy.get() > 0 || now < museUntil) return   // Muse's own action echoing back
        lastHuman = now
        lastKind = kind
        events += 1
    }

    fun state(): JSONObject {
        val now = SystemClock.uptimeMillis()
        return JSONObject().put("source", "accessibility_events")
            .put("available", MuseAccessibility.instance != null)
            .put("at_ms", lastHuman).put("now_ms", now)
            .put("last_ms_ago", if (lastHuman < 0) -1 else now - lastHuman)
            .put("kind", lastKind).put("count", events)
    }
}
