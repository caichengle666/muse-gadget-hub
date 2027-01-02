package com.musegadget.hub

import android.accessibilityservice.AccessibilityService
import android.content.Context
import android.graphics.Rect
import android.os.Build
import android.util.DisplayMetrics
import android.view.WindowManager
import android.view.accessibility.AccessibilityNodeInfo
import android.view.accessibility.AccessibilityWindowInfo
import org.json.JSONArray
import org.json.JSONObject
import kotlin.math.abs
import kotlin.math.max

/**
 * Accessibility nodes as Muse sees them: a flat list with refs. A ref names a
 * node until the next tree or find, which starts a new set (a new snapshot); a
 * find with add=true adds to the set instead. Each ref remembers how the node
 * looked when it was handed out, so an action on a node that changed since
 * (other text; moved, for a tap on its place) is refused as stale.
 */
class Nodes {
    /** A handed-out node and what it looked like then. */
    private class Kept(val node: AccessibilityNodeInfo, var text: String, var desc: String,
                       var cls: String, val bounds: Rect)

    private val refs = HashMap<Int, Kept>()
    private val byNode = HashMap<AccessibilityNodeInfo, Int>()
    private var nextRef = 1
    private var snapshot = 0

    @Synchronized
    private fun reset() {
        refs.clear()
        byNode.clear()
        nextRef = 1
        snapshot++
    }

    @Synchronized
    private fun keep(node: AccessibilityNodeInfo): Int {
        val r = Rect()
        node.getBoundsInScreen(r)
        byNode[node]?.let { ref ->
            // Handed out again (an added find): it is compared with how it looks now.
            refs[ref]?.let { k ->
                k.text = label(node.text)
                k.desc = label(node.contentDescription)
                k.cls = className(node)
                k.bounds.set(r)
            }
            return ref
        }
        val ref = nextRef++
        refs[ref] = Kept(node, label(node.text), label(node.contentDescription), className(node), r)
        byNode[node] = ref
        return ref
    }

    private fun label(s: CharSequence?): String = s?.toString() ?: ""
    private fun className(n: AccessibilityNodeInfo): String = n.className?.toString() ?: ""

    @Synchronized
    private fun kept(ref: Int): Kept {
        val k = refs[ref] ?: throw BridgeError("no node with ref $ref; run ui.tree or ui.find again")
        if (!k.node.refresh()) throw BridgeError("node $ref is gone from the screen; run ui.tree or ui.find again")
        return k
    }

    /** The live node, no stale check (read-only use). */
    fun get(ref: Int): AccessibilityNodeInfo = kept(ref).node

    /** The live node to act on: refused when it no longer looks as it did at ui.tree/ui.find,
     *  unless staleOk. skipText: the action itself enters text (set_text/clear). Text is never
     *  compared on an editable node (what is typed in it changes it). byPosition: the action
     *  touches the node's place on screen (a tap), so moving/resizing makes it stale too; an
     *  action done through the node itself (set_text, focus, scroll, accessibility click) still
     *  reaches it after the layout moved it (a keyboard pushing a chat box up). */
    @Synchronized
    fun checked(ref: Int, staleOk: Boolean, skipText: Boolean = false,
                byPosition: Boolean = false): AccessibilityNodeInfo {
        val k = kept(ref)
        if (staleOk) return k.node
        val n = k.node
        val what = ArrayList<String>()
        if (!skipText && !editable(n, k)) {
            val text = label(n.text)
            if (text != k.text) what.add("text \"${k.text.take(40)}\"->\"${text.take(40)}\"")
        }
        if (!skipText) {
            val desc = label(n.contentDescription)
            if (desc != k.desc) what.add("desc \"${k.desc.take(40)}\"->\"${desc.take(40)}\"")
        }
        val cls = className(n)
        if (cls != k.cls) what.add("class ${k.cls.substringAfterLast('.')}->${cls.substringAfterLast('.')}")
        if (byPosition) moved(n, k)?.let { what.add(it) }
        if (what.isNotEmpty())
            throw BridgeError("ref $ref is stale (snapshot $snapshot): ${what.joinToString(", ")}; run ui.find again")
        return n
    }

    /** Before touching a node's place on screen (the gesture fallback of a click):
     *  refused when it moved or resized since it was handed out, unless staleOk. */
    @Synchronized
    fun checkPosition(ref: Int, staleOk: Boolean) {
        if (staleOk) return
        val k = refs[ref] ?: return
        moved(k.node, k)?.let {
            throw BridgeError("ref $ref is stale (snapshot $snapshot): $it; run ui.find again")
        }
    }

    private fun editable(n: AccessibilityNodeInfo, k: Kept): Boolean =
        n.isEditable || k.cls.contains("EditText") || className(n).contains("EditText")

    private fun moved(n: AccessibilityNodeInfo, k: Kept): String? {
        val r = Rect()
        n.getBoundsInScreen(r)
        val b = k.bounds
        val shift = max(abs(r.left - b.left), abs(r.top - b.top))
        val resized = max(abs(r.width() - b.width()), abs(r.height() - b.height()))
        val what = ArrayList<String>()
        if (shift > TOLERANCE) what.add("moved $shift px")
        if (resized > TOLERANCE) what.add("size changed $resized px")
        return if (what.isEmpty()) null else what.joinToString(", ")
    }

    /** After a successful action: remember the node as it is now. */
    @Synchronized
    fun update(ref: Int) {
        val k = refs[ref] ?: return
        if (!k.node.refresh()) return
        k.text = label(k.node.text)
        k.desc = label(k.node.contentDescription)
        k.cls = className(k.node)
        k.node.getBoundsInScreen(k.bounds)
    }

    @Synchronized
    fun snapshot(): Int = snapshot

    fun center(ref: Int, staleOk: Boolean = false): JSONObject {
        val r = Rect()
        checked(ref, staleOk, byPosition = true).getBoundsInScreen(r)
        if (r.isEmpty) throw BridgeError("node $ref has no area on screen")
        // The touch goes to the node as it is now: the next act on it compares with this.
        update(ref)
        return JSONObject().put("x", r.centerX()).put("y", r.centerY()).put("snapshot", snapshot())
    }

    private fun screen(service: AccessibilityService): Rect {
        val m = DisplayMetrics()
        @Suppress("DEPRECATION")
        (service.getSystemService(Context.WINDOW_SERVICE) as WindowManager).defaultDisplay.getRealMetrics(m)
        return Rect(0, 0, m.widthPixels, m.heightPixels)
    }

    private fun offscreen(n: AccessibilityNodeInfo, screen: Rect): Boolean {
        if (!n.isVisibleToUser) return true
        val r = Rect()
        n.getBoundsInScreen(r)
        return r.isEmpty || !Rect.intersects(r, screen)
    }

    /**
     * For each window, the boxes of the windows drawn above it (dialogs, the notification shade,
     * the keyboard): a node whose center is under one is hidden and not read. Accessibility
     * overlays (this app's indicator, a magnifier) cover nothing. (After MuseDive for Android's
     * ScreenTreeReader, Copyright 2026 notef, SPDX-License-Identifier: Apache-2.0.)
     */
    private fun covers(service: AccessibilityService): Map<Int, List<Rect>> {
        val ws = try { service.windows } catch (e: Exception) { emptyList<AccessibilityWindowInfo>() }
        val out = HashMap<Int, List<Rect>>()
        for (w in ws) {
            val above = ArrayList<Rect>()
            for (o in ws) {
                if (o.id == w.id || o.layer <= w.layer || !covering(o.type)) continue
                val r = Rect()
                o.getBoundsInScreen(r)
                if (!r.isEmpty) above.add(r)
            }
            out[w.id] = above
        }
        return out
    }

    private fun covering(type: Int): Boolean = type != AccessibilityWindowInfo.TYPE_ACCESSIBILITY_OVERLAY &&
        type != AccessibilityWindowInfo.TYPE_SPLIT_SCREEN_DIVIDER &&
        !(Build.VERSION.SDK_INT >= 29 && type == AccessibilityWindowInfo.TYPE_MAGNIFICATION_OVERLAY)

    private fun covered(n: AccessibilityNodeInfo, cover: Map<Int, List<Rect>>): Boolean {
        val above = cover[n.windowId] ?: return false
        if (above.isEmpty()) return false
        val r = Rect()
        n.getBoundsInScreen(r)
        return !r.isEmpty && above.any { it.contains(r.centerX(), r.centerY()) }
    }

    /**
     * keep=false (ui.act settle=true reads): no refs handed out and the ones Muse holds
     * stay as they are (no new snapshot). extras=true (format=lines, ui.act diff): also
     * screen_size [w, h] and keyboard (an input method window is on screen).
     */
    fun tree(service: AccessibilityService, windowId: Int?, maxNodes: Int, all: Boolean, budgetMs: Long = 20_000L,
             keep: Boolean = true, extras: Boolean = false): JSONObject {
        val root = if (windowId == null) service.rootInActiveWindow
        else service.windows.firstOrNull { it.id == windowId }?.root
        root ?: throw BridgeError(if (windowId == null) "no active window (screen off or locked?)" else "no window $windowId")
        if (keep) reset()
        val shown = screen(service)
        val cover = covers(service)
        val out = JSONArray()
        var truncated = false
        var budget = MAX_WALK
        val began = android.os.SystemClock.uptimeMillis()
        var scanned = 0
        var timedOut = false
        fun walk(node: AccessibilityNodeInfo, depth: Int, scroller: AccessibilityNodeInfo?) {
            if (timedOut || out.length() >= maxNodes || budget-- <= 0) { truncated = true; return }
            if (budgetMs > 0 && android.os.SystemClock.uptimeMillis() - began >= budgetMs) { timedOut = true; truncated = true; return }
            scanned++
            val visible = node.isVisibleToUser
            if (!visible && !all) return
            // Hidden under a window above it: not read (all=true lists it, marked, without its text).
            val hidden = covered(node, cover)
            if (hidden && all) out.put(describe(node, depth, keep, scroller, shown, hidden = true))
            else if (!hidden && (all || worth(node))) out.put(describe(node, depth, keep, scroller, shown))
            val next = if (node.isScrollable) node else scroller
            for (i in 0 until node.childCount) {
                val child = node.getChild(i) ?: continue
                walk(child, depth + 1, next)
            }
        }
        walk(root, 0, null)
        val o = JSONObject().put("package", root.packageName?.toString() ?: "")
            .put("nodes", out).put("count", out.length()).put("truncated", truncated)
            .put("scanned", scanned).put("timed_out", timedOut)
            .put("snapshot", snapshot())
        if (extras) {
            o.put("screen_size", JSONArray(listOf(shown.width(), shown.height())))
            val keyboard = try {
                service.windows.any { it.type == AccessibilityWindowInfo.TYPE_INPUT_METHOD }
            } catch (e: Exception) { false }
            o.put("keyboard", keyboard)
        }
        return o
    }

    fun find(service: AccessibilityService, a: JSONObject): JSONObject {
        val text = a.optString("text", "").lowercase()
        val desc = a.optString("desc", "").lowercase()
        val any = a.optString("any_text", "").lowercase()     // text or desc (ui.act find_text)
        val id = a.optString("id", "")
        val cls = a.optString("class_name", "").lowercase()
        val pkg = a.optString("package", "")
        val windowId = if (a.has("window")) a.getInt("window") else null
        val clickable = a.optBoolean("clickable", false)
        val includeOffscreen = a.optBoolean("include_offscreen", false)
        val max = a.optInt("max", 20)
        // keep=false (trigger checks, ui.wait polls): answer without replacing the refs Muse holds.
        // add=true (ui.act find_text, ui.wait's hit): hand out refs and keep the ones already held.
        val keepRefs = a.optBoolean("keep", true)
        val addRefs = a.optBoolean("add", false)
        if (keepRefs && !addRefs) reset()
        val shown = screen(service)
        val cover = covers(service)
        val out = JSONArray()
        var budget = MAX_WALK
        // Wall-clock budget (uibudget.BUDGET_MS from Python): stop with what was found.
        val budgetMs = a.optLong("budget_ms", 20_000L)
        val began = android.os.SystemClock.uptimeMillis()
        var scanned = 0
        var timedOut = false
        // Accessibility overlays (this app's indicator) are never searched.
        val roots = service.windows.filter { (windowId == null || it.id == windowId) &&
            it.type != AccessibilityWindowInfo.TYPE_ACCESSIBILITY_OVERLAY }.mapNotNull { it.root }
            .ifEmpty { listOfNotNull(service.rootInActiveWindow) }
        fun has(s: CharSequence?, needle: String) = s?.toString()?.lowercase()?.contains(needle) ?: false
        fun matches(n: AccessibilityNodeInfo): Boolean {
            if (n.isPassword && text.isNotEmpty()) return false        // a password is never matched by its text
            if (text.isNotEmpty() && !has(n.text, text)) return false
            if (desc.isNotEmpty() && !has(n.contentDescription, desc)) return false
            if (any.isNotEmpty() && !has(n.text, any) && !has(n.contentDescription, any)) return false
            if (id.isNotEmpty()) {
                val vid = n.viewIdResourceName ?: return false
                if (vid != id && !vid.endsWith(":id/$id")) return false
            }
            if (cls.isNotEmpty() && !has(n.className, cls)) return false
            if (clickable && !n.isClickable) return false
            return includeOffscreen || (!offscreen(n, shown) && !covered(n, cover))
        }
        fun walk(n: AccessibilityNodeInfo, depth: Int, scroller: AccessibilityNodeInfo?) {
            if (timedOut || out.length() >= max || budget-- <= 0) return
            if (budgetMs > 0 && android.os.SystemClock.uptimeMillis() - began >= budgetMs) { timedOut = true; return }
            scanned++
            if (matches(n)) out.put(describe(n, depth, keepRefs, scroller, shown))
            val next = if (n.isScrollable) n else scroller
            for (i in 0 until n.childCount) walk(n.getChild(i) ?: continue, depth + 1, next)
        }
        for (root in roots) {
            if (pkg.isNotEmpty() && root.packageName?.toString() != pkg) continue
            walk(root, 0, null)
        }
        val o = JSONObject().put("nodes", out).put("count", out.length())
            .put("scanned", scanned).put("timed_out", timedOut)
        if (keepRefs) o.put("snapshot", snapshot())
        return o
    }

    private fun worth(n: AccessibilityNodeInfo): Boolean =
        !n.text.isNullOrEmpty() || !n.contentDescription.isNullOrEmpty() || n.isClickable ||
            n.isLongClickable || n.isEditable || n.isScrollable || n.isCheckable || n.isFocused ||
            n.viewIdResourceName != null

    private fun describe(n: AccessibilityNodeInfo, depth: Int, keepRef: Boolean,
                         scroller: AccessibilityNodeInfo?, shown: Rect, hidden: Boolean = false): JSONObject {
        val r = Rect()
        n.getBoundsInScreen(r)
        val o = JSONObject().put("depth", depth)
        if (keepRef) o.put("ref", keep(n))
        o.put("class", n.className?.toString()?.substringAfterLast('.') ?: "")
        val showingHint = Build.VERSION.SDK_INT >= 26 && n.isShowingHintText
        // A password field's text is never read, and nothing is read under a window above it.
        if (hidden) o.put("covered", true)
        else if (!n.isPassword || showingHint) {
            n.text?.toString()?.takeIf { it.isNotEmpty() }?.let { o.put(if (showingHint) "hint" else "text", it.take(500)) }
        }
        if (!hidden) n.contentDescription?.toString()?.takeIf { it.isNotEmpty() }?.let { o.put("desc", it.take(300)) }
        n.viewIdResourceName?.let { o.put("id", it.substringAfter(":id/")) }
        o.put("bounds", JSONArray(listOf(r.left, r.top, r.right, r.bottom)))
        if (offscreen(n, shown)) o.put("offscreen", true)
        // The nearest thing that scrolls around it: ui.act scroll_forward/backward on that ref.
        if (keepRef && scroller != null) o.put("scroll", keep(scroller))
        val can = ArrayList<String>()
        if (n.isClickable) can.add("click")
        if (n.isLongClickable) can.add("long")
        if (n.isEditable) can.add("edit")
        if (n.isScrollable) can.add("scroll")
        if (n.isCheckable) can.add(if (n.isChecked) "checked" else "check")
        if (n.isFocused) can.add("focused")
        if (n.isSelected) can.add("selected")
        if (!n.isEnabled) can.add("disabled")
        if (n.isPassword) can.add("password")
        if (can.isNotEmpty()) o.put("can", can.joinToString(","))
        return o
    }

    companion object {
        /** Pixels a node may move or resize before its ref counts as stale. */
        const val TOLERANCE = 8
        /** Nodes visited at most in one tree or find (a huge list); real screens have a few hundred. */
        const val MAX_WALK = 4_000
    }
}
