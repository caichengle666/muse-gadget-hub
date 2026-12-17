package com.musegadget.hub

import android.accessibilityservice.AccessibilityService
import android.graphics.Rect
import android.os.Build
import android.view.accessibility.AccessibilityNodeInfo
import org.json.JSONArray
import org.json.JSONObject

/**
 * Accessibility nodes as Muse sees them: a flat list with refs. A ref names a
 * node until the next tree or find, which starts a new set.
 */
class Nodes {
    private val refs = HashMap<Int, AccessibilityNodeInfo>()
    private var nextRef = 1

    @Synchronized
    private fun reset() {
        refs.clear()
        nextRef = 1
    }

    @Synchronized
    private fun keep(node: AccessibilityNodeInfo): Int {
        val ref = nextRef++
        refs[ref] = node
        return ref
    }

    @Synchronized
    fun get(ref: Int): AccessibilityNodeInfo {
        val node = refs[ref] ?: throw BridgeError("no node with ref $ref; run ui.tree or ui.find again")
        if (!node.refresh()) throw BridgeError("node $ref is gone from the screen; run ui.tree or ui.find again")
        return node
    }

    fun center(ref: Int): JSONObject {
        val r = Rect()
        get(ref).getBoundsInScreen(r)
        if (r.isEmpty) throw BridgeError("node $ref has no area on screen")
        return JSONObject().put("x", r.centerX()).put("y", r.centerY())
    }

    fun tree(service: AccessibilityService, windowId: Int?, maxNodes: Int, all: Boolean): JSONObject {
        val root = if (windowId == null) service.rootInActiveWindow
        else service.windows.firstOrNull { it.id == windowId }?.root
        root ?: throw BridgeError(if (windowId == null) "no active window (screen off or locked?)" else "no window $windowId")
        reset()
        val out = JSONArray()
        var truncated = false
        fun walk(node: AccessibilityNodeInfo, depth: Int) {
            if (out.length() >= maxNodes) { truncated = true; return }
            val visible = node.isVisibleToUser
            if (!visible && !all) return
            if (all || worth(node)) out.put(describe(node, depth))
            for (i in 0 until node.childCount) {
                val child = node.getChild(i) ?: continue
                walk(child, depth + 1)
            }
        }
        walk(root, 0)
        return JSONObject().put("package", root.packageName?.toString() ?: "")
            .put("nodes", out).put("count", out.length()).put("truncated", truncated)
    }

    fun find(service: AccessibilityService, a: JSONObject): JSONObject {
        val text = a.optString("text", "").lowercase()
        val desc = a.optString("desc", "").lowercase()
        val id = a.optString("id", "")
        val cls = a.optString("class_name", "").lowercase()
        val pkg = a.optString("package", "")
        val windowId = if (a.has("window")) a.getInt("window") else null
        val clickable = a.optBoolean("clickable", false)
        val max = a.optInt("max", 20)
        // keep=false (trigger checks): answer without replacing the refs Muse holds.
        val keepRefs = a.optBoolean("keep", true)
        if (keepRefs) reset()
        val out = JSONArray()
        val roots = service.windows.filter { windowId == null || it.id == windowId }.mapNotNull { it.root }
            .ifEmpty { listOfNotNull(service.rootInActiveWindow) }
        fun matches(n: AccessibilityNodeInfo): Boolean {
            if (text.isNotEmpty() && !(n.text?.toString()?.lowercase()?.contains(text) ?: false)) return false
            if (desc.isNotEmpty() && !(n.contentDescription?.toString()?.lowercase()?.contains(desc) ?: false)) return false
            if (id.isNotEmpty()) {
                val vid = n.viewIdResourceName ?: return false
                if (vid != id && !vid.endsWith(":id/$id")) return false
            }
            if (cls.isNotEmpty() && !(n.className?.toString()?.lowercase()?.contains(cls) ?: false)) return false
            if (clickable && !n.isClickable) return false
            return n.isVisibleToUser
        }
        fun walk(n: AccessibilityNodeInfo, depth: Int) {
            if (out.length() >= max) return
            if (matches(n)) out.put(describe(n, depth, keepRefs))
            for (i in 0 until n.childCount) walk(n.getChild(i) ?: continue, depth + 1)
        }
        for (root in roots) {
            if (pkg.isNotEmpty() && root.packageName?.toString() != pkg) continue
            walk(root, 0)
        }
        return JSONObject().put("nodes", out).put("count", out.length())
    }

    private fun worth(n: AccessibilityNodeInfo): Boolean =
        !n.text.isNullOrEmpty() || !n.contentDescription.isNullOrEmpty() || n.isClickable ||
            n.isLongClickable || n.isEditable || n.isScrollable || n.isCheckable || n.isFocused ||
            n.viewIdResourceName != null

    private fun describe(n: AccessibilityNodeInfo, depth: Int, keepRef: Boolean = true): JSONObject {
        val r = Rect()
        n.getBoundsInScreen(r)
        val o = JSONObject().put("depth", depth)
        if (keepRef) o.put("ref", keep(n))
            .put("class", n.className?.toString()?.substringAfterLast('.') ?: "")
        val showingHint = Build.VERSION.SDK_INT >= 26 && n.isShowingHintText
        n.text?.toString()?.takeIf { it.isNotEmpty() }?.let { o.put(if (showingHint) "hint" else "text", it.take(500)) }
        n.contentDescription?.toString()?.takeIf { it.isNotEmpty() }?.let { o.put("desc", it.take(300)) }
        n.viewIdResourceName?.let { o.put("id", it.substringAfter(":id/")) }
        o.put("bounds", JSONArray(listOf(r.left, r.top, r.right, r.bottom)))
        val can = ArrayList<String>()
        if (n.isClickable) can.add("click")
        if (n.isLongClickable) can.add("long")
        if (n.isEditable) can.add("edit")
        if (n.isScrollable) can.add("scroll")
        if (n.isCheckable) can.add(if (n.isChecked) "checked" else "check")
        if (n.isFocused) can.add("focused")
        if (n.isSelected) can.add("selected")
        if (!n.isEnabled) can.add("disabled")
        if (Build.VERSION.SDK_INT >= 26 && n.isPassword) can.add("password")
        if (can.isNotEmpty()) o.put("can", can.joinToString(","))
        return o
    }
}
