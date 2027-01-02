package com.musegadget.hub

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.GestureDescription
import android.app.Notification
import android.graphics.Bitmap
import android.graphics.Path
import android.graphics.Rect
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.util.Base64
import android.view.Display
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import android.view.accessibility.AccessibilityWindowInfo
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger

/** The accessibility service: reads the screen and acts on it for Muse. */
class MuseAccessibility : AccessibilityService() {
    val nodes = Nodes()
    private val main = Handler(Looper.getMainLooper())
    private val shots = Executors.newSingleThreadExecutor()

    override fun onServiceConnected() {
        instance = this
    }

    override fun onDestroy() {
        if (instance === this) instance = null
        Indicator.serviceGone()
        shots.shutdown()
        super.onDestroy()
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        event ?: return
        // The indicator overlay is Muse's own drawing: never a person, never a window to report.
        if (event.className?.toString() == Indicator.ROOT_CLASS) return
        HumanInput.onEvent(event, packageName)
        if (event.eventType == AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED)
            FrontState.onWindowEvent(event.packageName?.toString() ?: "", event.className?.toString() ?: "", event.windowId)
        val kind = when (event.eventType) {
            AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED -> "window"
            AccessibilityEvent.TYPE_NOTIFICATION_STATE_CHANGED -> "notification"
            else -> return
        }
        val o = JSONObject().put("kind", kind).put("package", event.packageName?.toString() ?: "")
            .put("class", event.className?.toString() ?: "")
        val text = event.text.joinToString(" ") { it?.toString() ?: "" }.trim()
        if (text.isNotEmpty()) o.put("text", text.take(500))
        if (kind == "notification") {
            val n = event.parcelableData as? Notification
            if (n == null) o.put("toast", true)
            n?.extras?.getCharSequence(Notification.EXTRA_TITLE)?.let { o.put("title", it.toString().take(200)) }
            n?.extras?.getCharSequence(Notification.EXTRA_TEXT)?.let { o.put("body", it.toString().take(500)) }
        }
        Events.add(o)
    }
    override fun onInterrupt() {}

    // -- windows --------------------------------------------------------------

    fun windowsInfo(): JSONObject {
        val out = JSONArray()
        for (w in windows) {
            // This app's own overlay (the indicator) is not a window Muse works with.
            if (w.type == AccessibilityWindowInfo.TYPE_ACCESSIBILITY_OVERLAY &&
                (w.root == null || w.root?.packageName?.toString() == packageName)) continue
            val r = Rect()
            w.getBoundsInScreen(r)
            val o = JSONObject().put("id", w.id).put("type", windowType(w.type))
                .put("layer", w.layer).put("active", w.isActive).put("focused", w.isFocused)
                .put("bounds", JSONArray(listOf(r.left, r.top, r.right, r.bottom)))
            if (Build.VERSION.SDK_INT >= 24) w.title?.let { o.put("title", it.toString()) }
            w.root?.packageName?.let { o.put("package", it.toString()) }
            out.put(o)
        }
        return JSONObject().put("windows", out)
    }

    private fun windowType(t: Int) = when (t) {
        AccessibilityWindowInfo.TYPE_APPLICATION -> "app"
        AccessibilityWindowInfo.TYPE_INPUT_METHOD -> "keyboard"
        AccessibilityWindowInfo.TYPE_SYSTEM -> "system"
        AccessibilityWindowInfo.TYPE_ACCESSIBILITY_OVERLAY -> "overlay"
        AccessibilityWindowInfo.TYPE_SPLIT_SCREEN_DIVIDER -> "divider"
        else -> if (Build.VERSION.SDK_INT >= 29 && t == AccessibilityWindowInfo.TYPE_MAGNIFICATION_OVERLAY) "magnifier" else "other"
    }

    // -- node actions ---------------------------------------------------------

    fun act(ref: Int, action: String, text: String, staleOk: Boolean = false): JSONObject {
        // Refused when the node changed since ui.tree/ui.find (stale_ok acts anyway); the
        // text-entry actions skip the text comparison: changing it is what they do. Its
        // position counts only for a tap on its place (the gesture fallback below): an
        // action through the node reaches it wherever the layout moved it.
        var node = nodes.checked(ref, staleOk, skipText = action == "set_text" || action == "clear")
        HumanInput.markActed()      // checked: from here the node is acted on
        val done: Boolean
        var via = "accessibility"
        var method: String? = null
        when (action) {
            "click", "long_click", "check" -> {
                val id = if (action == "long_click") AccessibilityNodeInfo.ACTION_LONG_CLICK else AccessibilityNodeInfo.ACTION_CLICK
                // The text is often on a child of the clickable row: the nearest node (itself or an
                // ancestor) that takes the action and still covers the node's center gets it.
                val r = Rect()
                node.getBoundsInScreen(r)
                val target = clickableAncestor(node, r, id)
                if (!r.isEmpty) Indicator.cursorAt(r.centerX().toFloat(), r.centerY().toFloat())
                done = if (target != null && target.performAction(id)) { method = "click_action"; true } else {
                    if (r.isEmpty) false else {
                        nodes.checkPosition(ref, staleOk)
                        via = "gesture"
                        method = "gesture"
                        val ms = if (action == "long_click") 800L else TAP_MS
                        tap(r.centerX().toFloat(), r.centerY().toFloat(), ms)
                    }
                }
            }
            "set_text", "clear" -> {
                val args = Bundle()
                args.putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE,
                    if (action == "clear") "" else text)
                done = node.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args)
            }
            "focus" -> done = node.performAction(AccessibilityNodeInfo.ACTION_FOCUS) ||
                node.performAction(AccessibilityNodeInfo.ACTION_ACCESSIBILITY_FOCUS)
            "scroll_forward", "scroll_backward" -> {
                var target: AccessibilityNodeInfo? = node
                while (target != null && !target.isScrollable) target = target.parent
                node = target ?: throw BridgeError("node $ref is not in anything that scrolls")
                done = node.performAction(if (action == "scroll_forward") AccessibilityNodeInfo.ACTION_SCROLL_FORWARD
                else AccessibilityNodeInfo.ACTION_SCROLL_BACKWARD)
            }
            "expand" -> done = node.performAction(AccessibilityNodeInfo.ACTION_EXPAND)
            "collapse" -> done = node.performAction(AccessibilityNodeInfo.ACTION_COLLAPSE)
            "dismiss" -> done = node.performAction(AccessibilityNodeInfo.ACTION_DISMISS)
            "select" -> done = node.performAction(AccessibilityNodeInfo.ACTION_SELECT)
            "copy" -> done = node.performAction(AccessibilityNodeInfo.ACTION_COPY)
            "paste" -> done = node.performAction(AccessibilityNodeInfo.ACTION_PASTE)
            "cut" -> done = node.performAction(AccessibilityNodeInfo.ACTION_CUT)
            "show_on_screen" -> done = node.performAction(
                AccessibilityNodeInfo.AccessibilityAction.ACTION_SHOW_ON_SCREEN.id)
            else -> throw BridgeError("unknown action $action")
        }
        if (!done) throw BridgeError("the app did not accept $action on node $ref")
        nodes.update(ref)       // our own change is not staleness next time
        val out = JSONObject().put("done", true).put("via", via).put("ref", ref).put("snapshot", nodes.snapshot())
        if (method != null) out.put("method", method)
        return out
    }

    /** [node] or its nearest ancestor that takes [action] and covers the center of [box]
     *  (an empty box: no covering check). At most 12 levels up. */
    private fun clickableAncestor(node: AccessibilityNodeInfo, box: Rect, action: Int): AccessibilityNodeInfo? {
        var current: AccessibilityNodeInfo? = node
        var depth = 0
        while (current != null && depth++ < 12) {
            if (current.actionList.any { it.id == action }) {
                if (box.isEmpty) return current
                val r = Rect()
                current.getBoundsInScreen(r)
                return if (r.contains(box.centerX(), box.centerY())) current else null
            }
            current = current.parent
        }
        return null
    }

    // -- gestures ------------------------------------------------------------

    fun gesture(strokes: JSONArray, ref: Int? = null): JSONObject {
        // A tap on a node (input.touch ref=): its own click action when the node or its nearest
        // clickable ancestor covers the point, else the gesture.
        if (ref != null && strokes.length() == 1) {
            val s = strokes.getJSONObject(0)
            val pts = s.getJSONArray("points")
            if (pts.length() == 1 && s.optLong("duration_ms", TAP_MS) < 500) {
                val x = pts.getJSONArray(0).getDouble(0).toInt()
                val y = pts.getJSONArray(0).getDouble(1).toInt()
                val node = try { nodes.get(ref) } catch (e: BridgeError) { null }
                val target = node?.let { clickableAncestor(it, Rect(x, y, x + 1, y + 1), AccessibilityNodeInfo.ACTION_CLICK) }
                if (target != null) {
                    Indicator.cursorAt(x.toFloat(), y.toFloat())
                    HumanInput.markActed()
                    if (target.performAction(AccessibilityNodeInfo.ACTION_CLICK)) {
                        return JSONObject().put("done", true).put("method", "click_action")
                    }
                }
            }
        }
        val builder = GestureDescription.Builder()
        val count = strokes.length()
        if (count == 0) throw BridgeError("no strokes")
        if (count > GestureDescription.getMaxStrokeCount()) throw BridgeError("too many strokes")
        for (i in 0 until count) {
            val s = strokes.getJSONObject(i)
            val points = s.getJSONArray("points")
            val path = Path()
            for (j in 0 until points.length()) {
                val p = points.getJSONArray(j)
                val x = p.getDouble(0).toFloat().coerceAtLeast(0f)
                val y = p.getDouble(1).toFloat().coerceAtLeast(0f)
                if (j == 0) path.moveTo(x, y) else path.lineTo(x, y)
            }
            // A press shorter than ~30 ms is missed by some views: a single-point stroke is held at least that long.
            val low = if (points.length() <= 1) MIN_PRESS_MS else 1L
            val duration = s.optLong("duration_ms", TAP_MS).coerceIn(low, GestureDescription.getMaxGestureDuration())
            builder.addStroke(GestureDescription.StrokeDescription(path, s.optLong("start_ms", 0), duration))
        }
        strokes.getJSONObject(0).getJSONArray("points").optJSONArray(0)?.let {
            Indicator.cursorAt(it.getDouble(0).toFloat(), it.getDouble(1).toFloat())     // posts only: never waits
        }
        if (!dispatch(builder.build())) throw BridgeError("the gesture was cancelled (another touch or the screen changed)")
        return JSONObject().put("done", true).put("method", "gesture")
    }

    /**
     * Fingers drawn with their own timing: fingers = [[[t_ms, x, y], ...], ...],
     * each finger down from its first point to its last, moving straight between
     * points (a repeated point is a hold). The timeline is cut at every point of
     * every finger; each slice is one gesture, and a finger still down at a cut
     * carries on into the next slice (continueStroke), so it never lifts.
     */
    fun fingers(fingers: JSONArray): JSONObject {
        if (Build.VERSION.SDK_INT < 26) throw BridgeError("timed multi-finger gestures need Android 8.0 or newer")
        val n = fingers.length()
        if (n == 0) throw BridgeError("no fingers")
        if (n > GestureDescription.getMaxStrokeCount()) {
            throw BridgeError("at most ${GestureDescription.getMaxStrokeCount()} fingers on this phone")
        }
        val tracks = (0 until n).map { i ->
            val pts = fingers.getJSONArray(i)
            if (pts.length() == 0) throw BridgeError("finger ${i + 1} has no points")
            val list = (0 until pts.length()).map { j ->
                val p = pts.getJSONArray(j)
                Triple(p.getLong(0), p.getDouble(1).toFloat().coerceAtLeast(0f), p.getDouble(2).toFloat().coerceAtLeast(0f))
            }.toMutableList()
            // A single point is a short tap.
            if (list.last().first == list.first().first) list.add(Triple(list.last().first + 50, list.last().second, list.last().third))
            list
        }
        fun at(f: List<Triple<Long, Float, Float>>, t: Long): Pair<Float, Float> {
            for (k in 1 until f.size) {
                val (t1, x1, y1) = f[k]
                if (t <= t1) {
                    val (t0, x0, y0) = f[k - 1]
                    val r = if (t1 > t0) (t - t0).toFloat() / (t1 - t0) else 1f
                    return Pair(x0 + (x1 - x0) * r, y0 + (y1 - y0) * r)
                }
            }
            return Pair(f.last().second, f.last().third)
        }
        val cuts = tracks.flatMap { f -> f.map { it.first } }.toSortedSet().toList()
        val held = arrayOfNulls<GestureDescription.StrokeDescription>(n)
        var slices = 0
        for (w in 0 until cuts.size - 1) {
            val a = cuts[w]
            val b = cuts[w + 1]
            val builder = GestureDescription.Builder()
            var any = false
            for (i in 0 until n) {
                val f = tracks[i]
                if (a < f.first().first || a >= f.last().first) continue
                val (x0, y0) = at(f, a)
                val (x1, y1) = at(f, b)
                val path = Path().apply { moveTo(x0, y0); if (x1 != x0 || y1 != y0) lineTo(x1, y1) }
                val more = b < f.last().first
                val prev = held[i]
                val stroke = prev?.continueStroke(path, 0, b - a, more)
                    ?: GestureDescription.StrokeDescription(path, 0, b - a, more)
                held[i] = if (more) stroke else null
                builder.addStroke(stroke)
                any = true
            }
            if (!any) { Thread.sleep(b - a); continue }
            if (!dispatch(builder.build())) {
                throw BridgeError("the gesture was cancelled at ${a - cuts.first()} ms (another touch or the screen changed)")
            }
            slices++
        }
        return JSONObject().put("done", true).put("fingers", n).put("slices", slices)
    }

    private fun tap(x: Float, y: Float, ms: Long): Boolean {
        val path = Path().apply { moveTo(x, y) }
        return dispatch(GestureDescription.Builder()
            .addStroke(GestureDescription.StrokeDescription(path, 0, ms)).build())
    }

    private fun dispatch(g: GestureDescription): Boolean {
        HumanInput.markActed()
        val latch = CountDownLatch(1)
        val ok = AtomicBoolean(false)
        val sent = Bridged.onMain(main) {
            dispatchGesture(g, object : GestureResultCallback() {
                override fun onCompleted(d: GestureDescription?) { ok.set(true); latch.countDown() }
                override fun onCancelled(d: GestureDescription?) { latch.countDown() }
            }, null)
        }
        if (!sent) return false
        latch.await(65, TimeUnit.SECONDS)
        return ok.get()
    }

    // -- keys and text ---------------------------------------------------------

    private val entry by lazy { TextEntry(this, main) }

    /** The focused editable field; right after a tap focus may still be on its way (a short poll). */
    private fun focusedField(): TextEntry.Field =
        entry.focused() ?: throw BridgeError("no text field has focus; tap or ui.act click one first")

    private fun currentText(n: AccessibilityNodeInfo): String =
        if (Build.VERSION.SDK_INT >= 26 && n.isShowingHintText) "" else n.text?.toString() ?: ""

    /** Insert at the cursor (replacing a selection), as typing would: set_text, paste, then the
     *  accessibility input method, each read back (TextEntry). */
    fun typeText(text: String, method: String = "auto"): JSONObject = entry.type(focusedField(), text, method)

    fun key(key: String): JSONObject {
        val global = when (key) {
            "back" -> GLOBAL_ACTION_BACK
            "home" -> GLOBAL_ACTION_HOME
            "recents" -> GLOBAL_ACTION_RECENTS
            "notifications" -> GLOBAL_ACTION_NOTIFICATIONS
            "quick_settings" -> GLOBAL_ACTION_QUICK_SETTINGS
            "power" -> GLOBAL_ACTION_POWER_DIALOG
            "split_screen" -> if (Build.VERSION.SDK_INT >= 24) GLOBAL_ACTION_TOGGLE_SPLIT_SCREEN else null
            "lock" -> if (Build.VERSION.SDK_INT >= 28) GLOBAL_ACTION_LOCK_SCREEN else needs(28, key)
            "screenshot" -> if (Build.VERSION.SDK_INT >= 28) GLOBAL_ACTION_TAKE_SCREENSHOT else needs(28, key)
            else -> null
        }
        if (global != null) {
            HumanInput.markActed()
            if (!performGlobalAction(global)) throw BridgeError("the system refused $key")
            return JSONObject().put("done", true)
        }
        when (key) {
            "enter" -> {
                if (Build.VERSION.SDK_INT < 30) needs(30, key)
                return JSONObject().put("done", true).put("method", entry.enter(focusedField()))
            }
            "volume_up", "volume_down", "mute" -> {
                val am = getSystemService(AUDIO_SERVICE) as android.media.AudioManager
                val dir = when (key) {
                    "volume_up" -> android.media.AudioManager.ADJUST_RAISE
                    "volume_down" -> android.media.AudioManager.ADJUST_LOWER
                    else -> if (Build.VERSION.SDK_INT >= 23) android.media.AudioManager.ADJUST_TOGGLE_MUTE else needs(23, key)
                }
                HumanInput.markActed()
                am.adjustSuggestedStreamVolume(dir, android.media.AudioManager.USE_DEFAULT_STREAM_TYPE,
                    android.media.AudioManager.FLAG_SHOW_UI)
                val music = android.media.AudioManager.STREAM_MUSIC
                return JSONObject().put("done", true)
                    .put("volume", am.getStreamVolume(music)).put("volume_max", am.getStreamMaxVolume(music))
            }
            "play_pause", "next_track", "prev_track", "media_stop" -> {
                val am = getSystemService(AUDIO_SERVICE) as android.media.AudioManager
                val code = when (key) {
                    "play_pause" -> android.view.KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE
                    "next_track" -> android.view.KeyEvent.KEYCODE_MEDIA_NEXT
                    "prev_track" -> android.view.KeyEvent.KEYCODE_MEDIA_PREVIOUS
                    else -> android.view.KeyEvent.KEYCODE_MEDIA_STOP
                }
                HumanInput.markActed()
                am.dispatchMediaKeyEvent(android.view.KeyEvent(android.view.KeyEvent.ACTION_DOWN, code))
                am.dispatchMediaKeyEvent(android.view.KeyEvent(android.view.KeyEvent.ACTION_UP, code))
            }
            "backspace" -> {
                val n = focusedField().node
                val old = currentText(n)
                var start = n.textSelectionStart
                var end = n.textSelectionEnd
                if (start < 0 || start > old.length) { start = old.length; end = old.length }
                if (end < start || end > old.length) end = start
                if (start == end) {
                    if (start == 0) return JSONObject().put("done", false)
                    start = old.offsetByCodePoints(start, -1)
                }
                HumanInput.markActed()
                if (!entry.setText(n, old.substring(0, start) + old.substring(end), start))
                    throw BridgeError("the field did not take the change")
            }
            else -> throw BridgeError("unknown key $key")
        }
        return JSONObject().put("done", true)
    }

    private fun needs(sdk: Int, what: String): Nothing =
        throw BridgeError("$what needs Android ${Phone.release(sdk)}+")

    // -- screenshots -----------------------------------------------------------

    /** The whole screen now; retries while the system says it is too soon. */
    private fun capture(what: String): Bitmap {
        if (Build.VERSION.SDK_INT < 30) needs(30, what)
        var bitmap: Bitmap? = null
        var failure = ""
        for (attempt in 0 until 4) {
            val latch = CountDownLatch(1)
            var code = -1
            takeScreenshot(Display.DEFAULT_DISPLAY, shots, object : TakeScreenshotCallback {
                override fun onSuccess(result: ScreenshotResult) {
                    val hw = Bitmap.wrapHardwareBuffer(result.hardwareBuffer, result.colorSpace)
                    bitmap = hw?.copy(Bitmap.Config.ARGB_8888, false)
                    hw?.recycle()
                    result.hardwareBuffer.close()
                    latch.countDown()
                }
                override fun onFailure(errorCode: Int) { code = errorCode; latch.countDown() }
            })
            latch.await(5, TimeUnit.SECONDS)
            if (bitmap != null) break
            failure = when (code) {
                ERROR_TAKE_SCREENSHOT_INTERVAL_TIME_SHORT -> "screenshots too close together"
                ERROR_TAKE_SCREENSHOT_SECURE_WINDOW -> "a secure window is on screen"
                ERROR_TAKE_SCREENSHOT_NO_ACCESSIBILITY_ACCESS -> "no screenshot permission"
                -1 -> "timed out"
                else -> "error $code"
            }
            if (code != ERROR_TAKE_SCREENSHOT_INTERVAL_TIME_SHORT && code != -1) break
            Thread.sleep(400)
        }
        return bitmap ?: throw BridgeError("screenshot failed: $failure")
    }

    /** The whole screen now, for screen.ocr / screen.find_image (a copy of its own). */
    fun frame(what: String): Bitmap = capture(what)

    /** An area as raw BGRA bytes, shrunk to max_side px a side (trigger pixel/change). */
    fun pixels(a: JSONObject): JSONObject {
        val full = capture("trigger pixel/change")
        val area = a.getJSONObject("area")
        val left = area.getInt("x").coerceIn(0, full.width - 1)
        val top = area.getInt("y").coerceIn(0, full.height - 1)
        val w = area.getInt("width").coerceAtMost(full.width - left)
        val h = area.getInt("height").coerceAtMost(full.height - top)
        if (w <= 0 || h <= 0) throw BridgeError("the area is outside the screen")
        var src = if (left == 0 && top == 0 && w == full.width && h == full.height) full
        else Bitmap.createBitmap(full, left, top, w, h)
        val side = a.optInt("max_side", maxOf(w, h)).coerceAtLeast(1)
        if (maxOf(w, h) > side) {
            val k = maxOf(w, h).toDouble() / side
            src = Bitmap.createScaledBitmap(src, (w / k).toInt().coerceAtLeast(1), (h / k).toInt().coerceAtLeast(1), true)
        }
        val count = src.width * src.height
        val px = IntArray(count)
        src.getPixels(px, 0, src.width, 0, 0, src.width, src.height)
        val out = ByteArray(count * 4)
        for (i in 0 until count) {
            val c = px[i]
            out[i * 4] = (c and 0xff).toByte()
            out[i * 4 + 1] = ((c shr 8) and 0xff).toByte()
            out[i * 4 + 2] = ((c shr 16) and 0xff).toByte()
            out[i * 4 + 3] = (c ushr 24).toByte()
        }
        return JSONObject().put("width", src.width).put("height", src.height)
            .put("data_b64", Base64.encodeToString(out, Base64.NO_WRAP))
    }

    fun screenshot(a: JSONObject): JSONObject {
        val full = capture("screen.capture")
        var left = 0
        var top = 0
        var source = full
        a.optJSONObject("area")?.let { area ->
            left = area.getInt("x").coerceIn(0, full.width - 1)
            top = area.getInt("y").coerceIn(0, full.height - 1)
            val w = area.getInt("width").coerceAtMost(full.width - left)
            val h = area.getInt("height").coerceAtMost(full.height - top)
            if (w <= 0 || h <= 0) throw BridgeError("the area is outside the screen")
            source = Bitmap.createBitmap(full, left, top, w, h)
        }
        val maxWidth = a.optInt("max_width", 1280)
        val maxBytes = a.optInt("max_bytes", 600_000)
        var quality = a.optInt("quality", 70)
        var width = minOf(source.width, maxWidth)
        var jpeg: ByteArray
        var scaled: Bitmap
        while (true) {
            val height = (source.height.toLong() * width / source.width).toInt().coerceAtLeast(1)
            scaled = if (width == source.width) source else Bitmap.createScaledBitmap(source, width, height, true)
            a.optJSONObject("grid")?.let { g ->
                if (!scaled.isMutable) scaled = scaled.copy(Bitmap.Config.ARGB_8888, true)
                ShotGrid.drawPlan(scaled, g, source.width)
            }
            val buf = ByteArrayOutputStream()
            scaled.compress(Bitmap.CompressFormat.JPEG, quality, buf)
            jpeg = buf.toByteArray()
            if (jpeg.size <= maxBytes || (width <= 320 && quality <= 30)) break
            if (quality > 40) quality -= 15 else width = (width * 0.8).toInt().coerceAtLeast(320)
        }
        return JSONObject().put("format", "jpeg").put("bytes", jpeg.size)
            .put("width", scaled.width).put("height", scaled.height)
            .put("scale", scaled.width.toDouble() / source.width).put("quality", quality)
            .put("origin", JSONObject().put("x", left).put("y", top))
            .put("source_width", source.width).put("source_height", source.height)
            .put("data_b64", Base64.encodeToString(jpeg, Base64.NO_WRAP))
    }

    companion object {
        @Volatile
        var instance: MuseAccessibility? = null
        const val TAP_MS = 50L
        /** Some views miss a press shorter than about 30 ms. */
        const val MIN_PRESS_MS = 30L
    }
}

/** Runs a block on the main thread and waits for it (Android wants some calls there). */
object Bridged {
    private const val PENDING = 0
    private const val RUNNING = 1
    private const val CANCELLED = 2

    /** If the main thread does not get to [block] within 5 s, the call gives up and the
     *  block is cancelled: a late run would inject a stale gesture after the caller was
     *  already told it failed. A block that has started is waited for. */
    fun onMain(handler: Handler, block: () -> Boolean): Boolean {
        if (Looper.myLooper() == Looper.getMainLooper()) return block()
        val latch = CountDownLatch(1)
        val state = AtomicInteger(PENDING)
        val result = AtomicBoolean(false)
        val posted = handler.post {
            if (state.compareAndSet(PENDING, RUNNING)) {
                try { result.set(block()) } finally { latch.countDown() }
            }
        }
        if (!posted) return false
        if (latch.await(5, TimeUnit.SECONDS)) return result.get()
        if (state.compareAndSet(PENDING, CANCELLED)) return false     // never ran, never will
        latch.await(5, TimeUnit.SECONDS)                              // it started just now: let it finish
        return result.get()
    }
}
