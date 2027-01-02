package com.musegadget.hub

import android.app.KeyguardManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Rect
import android.os.Build
import android.os.SystemClock
import android.view.accessibility.AccessibilityNodeInfo
import android.view.accessibility.AccessibilityWindowInfo
import org.json.JSONArray
import org.json.JSONObject

/**
 * What is in front, for ui.windows, ui.tree and ui.app_switcher (the same front_state values
 * as the iPhone): app, home_screen, lock_screen, app_switcher (Recents / 多任务界面) or
 * springboard (the notification shade, quick settings or other system UI over an app).
 *
 * Generic, no per-device lists:
 * - lock_screen: KeyguardManager.isKeyguardLocked (front_state_by lock_state).
 * - springboard: the active/focused window is a system window (not an app window) covering
 *   at least half the screen: the expanded notification shade or quick settings.
 * - app_switcher: the front app window's tree shows the Recents view ids AOSP uses in both
 *   recents implementations (Launcher3 Quickstep overview_panel / clear_all, SystemUI
 *   recents_view / task_view_bar / dismiss_task) (by tree), or the last activity the system
 *   reported for that window's package is a *Recents* activity (Quickstep's RecentsActivity
 *   with a third-party launcher, SystemUI's on Android 9 and older) (by active_window).
 *   Cards: the labels on the task views (icon / title content descriptions) matched to the
 *   installed apps' labels, so switcher_cards are package names.
 * - home_screen: the front app window is the default launcher (resolved from the HOME
 *   intent) (by launcher).
 * - app: otherwise (by active_window; self when it is Muse Gadget itself).
 */
object FrontState {
    const val SWITCHER_NOTE = "多任务界面（App 切换器）在前台，不是某个 App；点卡片或上滑回到 App"

    /** View ids (after the "package:id/") that only the Recents screen has. */
    private val SWITCHER_IDS = setOf(
        "overview_panel", "recents_view", "recents_container", "recents_list", "recent_apps",
        "recents_view_container", "clear_all", "clear_all_button", "task_view_bar",
        "task_view_thumbnail", "dismiss_task")
    /** Views on a task card that carry its app's label. */
    private val CARD_IDS = setOf("icon", "task_icon", "title", "task_title", "app_title",
        "task_view", "task_view_thumbnail", "snapshot", "thumbnail")
    private const val MAX_SCAN = 800
    private const val SCAN_MS = 600L

    @Volatile private var eventPackage = ""
    @Volatile private var eventClass = ""
    /** The window the kept event came from, and when (SystemClock.uptimeMillis). */
    @Volatile private var eventWindow = -1
    @Volatile private var eventAt = 0L
    /** A Recents activity event is trusted this long at most, and only for its own window. */
    const val RECENTS_EVENT_MAX_MS = 10 * 60_000L

    /** Every TYPE_WINDOW_STATE_CHANGED: the activity the system put in front per package. */
    fun onWindowEvent(pkg: String, cls: String, windowId: Int = -1) {
        if (pkg.isEmpty()) return
        // A dialog or popup in the same app keeps the activity it came from. Anything else in
        // the same package replaces a kept Recents activity (Quickstep: Recents -> home is the
        // launcher's own class, which does not end with "Activity"; the old rule kept
        // "RecentsActivity" and read home as the switcher; audit of b5adc89, item 9).
        val popup = cls.startsWith("android.widget.") || cls.startsWith("android.app.Dialog") ||
            cls.contains("Dialog") || cls.contains("Popup") || cls.contains("Menu")
        if (pkg != eventPackage || cls.endsWith("Activity") ||
            (eventClass.lowercase().contains("recents") && !popup)) {
            eventPackage = pkg
            eventClass = cls
            eventWindow = windowId
            eventAt = SystemClock.uptimeMillis()
        }
    }

    private class Card(val pkg: String, val label: String, val node: AccessibilityNodeInfo, val bounds: Rect)
    /** [obtained]: every node this scan got from the framework (children, parents), handed
     *  back with [release] once the answer is built. */
    private class Scan(val switcher: Boolean, val byTree: Boolean, val cards: List<Card>,
                       val obtained: List<AccessibilityNodeInfo> = emptyList())

    /** Give nodes back to the pool below API 33 (recycle() is a no-op from 33 on). */
    @Suppress("DEPRECATION")
    private fun recycle(nodes: Iterable<AccessibilityNodeInfo?>) {
        if (Build.VERSION.SDK_INT >= 33) return
        val done = java.util.Collections.newSetFromMap(java.util.IdentityHashMap<AccessibilityNodeInfo, Boolean>())
        for (n in nodes) {
            if (n == null || !done.add(n)) continue
            try { n.recycle() } catch (e: Exception) {}
        }
    }

    private fun release(scan: Scan, vararg more: AccessibilityNodeInfo?) {
        recycle(scan.obtained + more.toList())
    }

    private fun tail(n: AccessibilityNodeInfo): String =
        n.viewIdResourceName?.substringAfterLast('/')?.lowercase() ?: ""

    private fun appRoot(s: MuseAccessibility): AccessibilityNodeInfo? {
        val wins = try { s.windows.toList() } catch (e: Exception) { emptyList<AccessibilityWindowInfo>() }
        val apps = wins.filter { it.type == AccessibilityWindowInfo.TYPE_APPLICATION }
        val win = apps.firstOrNull { it.isActive } ?: apps.maxByOrNull { it.layer }
        return win?.root ?: s.rootInActiveWindow
    }

    /** The last activity reported for [pkg] is a Recents one, and it is still the window in
     *  front: the same window id as the root read now (when the event had one), under
     *  RECENTS_EVENT_MAX_MS old. A stale event is never trusted on its own. */
    private fun recentsEvent(pkg: String, root: AccessibilityNodeInfo): Boolean {
        if (pkg.isEmpty() || pkg != eventPackage || !eventClass.lowercase().contains("recents")) return false
        if (SystemClock.uptimeMillis() - eventAt > RECENTS_EVENT_MAX_MS) return false
        val now = try { root.windowId } catch (e: Exception) { -1 }
        return eventWindow < 0 || now < 0 || now == eventWindow
    }

    private fun scan(s: MuseAccessibility, root: AccessibilityNodeInfo): Scan {
        val screen = screenRect(s)
        var switcher = false
        val candidates = ArrayList<Pair<String, AccessibilityNodeInfo>>()
        var budget = MAX_SCAN
        val began = SystemClock.uptimeMillis()
        val obtained = ArrayList<AccessibilityNodeInfo>()
        fun walk(n: AccessibilityNodeInfo, depth: Int) {
            if (budget-- <= 0 || depth > 40 || SystemClock.uptimeMillis() - began > SCAN_MS) return
            if (!n.isVisibleToUser) return
            val id = tail(n)
            val cls = n.className?.toString() ?: ""
            if (id in SWITCHER_IDS || cls.contains("RecentsView") || cls.contains("RecentsPanel")) switcher = true
            val label = (n.contentDescription ?: n.text)?.toString()?.trim() ?: ""
            if (label.isNotEmpty() && (id in CARD_IDS || n.isClickable)) candidates.add(label to n)
            for (i in 0 until n.childCount) n.getChild(i)?.let { obtained.add(it); walk(it, depth + 1) }
        }
        walk(root, 0)
        val pkg = root.packageName?.toString() ?: ""
        if (!switcher && !recentsEvent(pkg, root)) return Scan(false, false, emptyList(), obtained)
        val cards = ArrayList<Card>()
        for ((label, node) in candidates) {
            val app = resolve(s, label) ?: continue
            if (cards.any { it.pkg == app }) continue
            val target = cardTarget(node, screen, obtained)
            val r = Rect()
            target.getBoundsInScreen(r)
            cards.add(Card(app, label, target, r))
        }
        return Scan(true, switcher, cards, obtained)
    }

    /** The card itself: the largest clickable node at most three levels up (the task view
     *  around its icon or title), never the Recents list around all cards. */
    private fun cardTarget(n: AccessibilityNodeInfo, screen: Rect, obtained: MutableList<AccessibilityNodeInfo>): AccessibilityNodeInfo {
        var best: AccessibilityNodeInfo? = null
        var bestArea = -1L
        var c: AccessibilityNodeInfo? = n
        var level = 0
        val screenArea = screen.width().toLong() * screen.height()
        while (c != null && level <= 3) {
            if (c.isClickable && tail(c) !in SWITCHER_IDS) {
                val r = Rect()
                c.getBoundsInScreen(r)
                val area = r.width().toLong() * r.height()
                if (area in (bestArea + 1) until (screenArea * 8 / 10)) { best = c; bestArea = area }
            }
            c = c.parent?.also { obtained.add(it) }
            level++
        }
        return best ?: n
    }

    // -- apps by label, the launcher ------------------------------------------------

    @Volatile private var labels: Map<String, String> = emptyMap()
    @Volatile private var labelsAt = 0L

    @Suppress("DEPRECATION")
    private fun labelMap(c: Context): Map<String, String> {
        val now = SystemClock.uptimeMillis()
        if (labels.isNotEmpty() && now - labelsAt < 60_000L) return labels
        val pm = c.packageManager
        val out = HashMap<String, String>()
        try {
            val launcher = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
            for (info in pm.queryIntentActivities(launcher, 0)) {
                val pkg = info.activityInfo.packageName
                for (l in listOf(info.loadLabel(pm), info.activityInfo.applicationInfo.loadLabel(pm))) {
                    val key = l.toString().trim().lowercase()
                    if (key.isNotEmpty() && key !in out) out[key] = pkg
                }
            }
        } catch (e: Exception) {}
        labels = out
        labelsAt = now
        return out
    }

    /** The package of the app a card label names ("Calculator", "Calculator, 5 min left"). */
    private fun resolve(c: Context, label: String): String? {
        val map = labelMap(c)
        val l = label.trim()
        map[l.lowercase()]?.let { return it }
        if (l.contains('.') && !l.contains(' ')) {
            try { c.packageManager.getPackageInfo(l, 0); return l } catch (e: Exception) {}
        }
        val first = l.split(',', '，', ':', '：', '-', '—').first().trim()
        return if (first != l && first.isNotEmpty()) map[first.lowercase()] else null
    }

    /** The default launcher's package; null when none is set (then any launcher counts). */
    @Suppress("DEPRECATION")
    private fun homes(c: Context): Pair<String?, Set<String>> {
        val pm = c.packageManager
        val home = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_HOME)
        return try {
            // Negative priority: Settings' FallbackHome (boot only), not a launcher.
            val all = pm.queryIntentActivities(home, 0).filter { it.priority >= 0 }
                .map { it.activityInfo.packageName }.toSet()
            val def = pm.resolveActivity(home, PackageManager.MATCH_DEFAULT_ONLY)?.activityInfo?.packageName
            (if (def != null && def in all) def else null) to all
        } catch (e: Exception) { null to emptySet() }
    }

    private fun screenRect(s: MuseAccessibility): Rect {
        val m = s.resources.displayMetrics
        return Rect(0, 0, m.widthPixels, m.heightPixels)
    }

    // -- the answers ----------------------------------------------------------------

    /** front_state, front_state_by, switcher_cards, note, package; cards=true adds each card's
     *  bounds (ui.app_switcher). Empty front_state when nothing can be read (screen off). */
    fun read(s: MuseAccessibility, withCards: Boolean = false): JSONObject {
        val out = JSONObject()
        val km = s.getSystemService(Context.KEYGUARD_SERVICE) as KeyguardManager
        val root = appRoot(s)
        val pkg = root?.packageName?.toString() ?: ""
        out.put("package", pkg)
        if (km.isKeyguardLocked) {
            recycle(listOf(root))
            return out.put("front_state", "lock_screen").put("front_state_by", "lock_state")
        }
        root ?: return out
        // System UI over the app: the expanded notification shade or quick settings.
        val screen = screenRect(s)
        val wins = try { s.windows.toList() } catch (e: Exception) { emptyList<AccessibilityWindowInfo>() }
        val system = wins.firstOrNull { w ->
            if (w.type != AccessibilityWindowInfo.TYPE_SYSTEM || !(w.isActive || w.isFocused)) return@firstOrNull false
            val r = Rect()
            w.getBoundsInScreen(r)
            if (r.height() * 2 < screen.height() || r.width() * 2 < screen.width()) return@firstOrNull false
            val wr = w.root
            val mine = wr?.packageName?.toString() == s.packageName
            recycle(listOf(wr))
            !mine
        }
        if (system != null) {
            recycle(listOf(root))
            return out.put("front_state", "springboard").put("front_state_by", "active_window")
                .put("note", "系统界面在前台（没有多任务卡片：通知栏、快捷设置或其他系统界面），${pkg} 仍在下面")
        }
        val found = scan(s, root)
        try {
            return answer(s, out, found, pkg, screen, withCards)
        } finally {
            release(found, root)
        }
    }

    private fun answer(s: MuseAccessibility, out: JSONObject, found: Scan, pkg: String, screen: Rect, withCards: Boolean): JSONObject {
        if (found.switcher) {
            out.put("front_state", "app_switcher")
                .put("front_state_by", if (found.byTree) "tree" else "active_window")
                .put("switcher_cards", JSONArray(found.cards.map { it.pkg }))
                .put("note", SWITCHER_NOTE)
            if (withCards) {
                val arr = JSONArray()
                for (c in found.cards) arr.put(JSONObject().put("package", c.pkg).put("label", c.label)
                    .put("bounds", JSONArray(listOf(c.bounds.left, c.bounds.top, c.bounds.right, c.bounds.bottom))))
                out.put("cards", arr).put("screen", JSONArray(listOf(screen.width(), screen.height())))
            }
            return out
        }
        if (pkg == s.packageName) return out.put("front_state", "app").put("front_state_by", "self")
        val (def, all) = homes(s)
        if (pkg.isNotEmpty() && (pkg == def || (def == null && pkg in all)))
            return out.put("front_state", "home_screen").put("front_state_by", "launcher")
        return out.put("front_state", "app").put("front_state_by", "active_window")
    }

    /** ui.app_switcher open=: click the card of [pkg] (its task view's own click action).
     *  clicked=false with bounds: the view refused the action; the caller taps there. */
    fun open(s: MuseAccessibility, pkg: String): JSONObject {
        val root = appRoot(s) ?: throw BridgeError("no window to read; nothing was tapped")
        val found = scan(s, root)
        try {
            return openIn(s, found, pkg)
        } finally {
            release(found, root)
        }
    }

    private fun openIn(s: MuseAccessibility, found: Scan, pkg: String): JSONObject {
        if (!found.switcher) throw BridgeError("the App Switcher is not on screen; nothing was tapped")
        val card = found.cards.firstOrNull { it.pkg == pkg }
            ?: throw BridgeError("no card for $pkg in the App Switcher; nothing was tapped")
        val screen = screenRect(s)
        val visible = Rect(card.bounds)
        if (!visible.intersect(screen) || visible.width() < 40 || visible.height() < 40)
            throw BridgeError("the card of $pkg is off screen; swipe the cards sideways first; nothing was tapped")
        val tapped = JSONArray(listOf(
            Math.round(visible.exactCenterX() / screen.width() * 1000) / 1000.0,
            Math.round(visible.exactCenterY() / screen.height() * 1000) / 1000.0))
        val o = JSONObject().put("tapped", tapped)
            .put("bounds", JSONArray(listOf(visible.left, visible.top, visible.right, visible.bottom)))
        HumanInput.markActed()
        if (card.node.isClickable && card.node.performAction(AccessibilityNodeInfo.ACTION_CLICK))
            return o.put("clicked", true).put("method", "click_action")
        HumanInput.clearActed()
        return o.put("clicked", false)
    }
}
