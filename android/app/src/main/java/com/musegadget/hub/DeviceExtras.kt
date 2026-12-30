package com.musegadget.hub

import android.accessibilityservice.AccessibilityService
import android.app.ActivityManager
import android.app.ApplicationExitInfo
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller
import android.content.pm.PackageManager
import android.location.Criteria
import android.location.Location
import android.location.LocationManager
import android.net.Uri
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.util.Log
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.ConcurrentHashMap

/**
 * What the iPhone app does through its developer services, done the Android way (no root):
 * app.stop / app.uninstall / app.install, location.set / location.clear, and how the app's
 * last runs ended (device.health last_exits). Python's droidextra checks parameters and rules.
 */
object DeviceExtras {
    private fun installed(c: Context, pkg: String) {
        if (pkg == c.packageName) throw BridgeError("not on Muse Gadget itself")
        try {
            c.packageManager.getPackageInfo(pkg, 0)
        } catch (e: PackageManager.NameNotFoundException) {
            throw BridgeError("no app $pkg is installed (app.list)")
        }
    }

    /** Home first when it is in front, then its background processes ended. Without root a
     *  foreground service can keep running, so this is never claimed as verified. */
    fun appStop(c: Context, pkg: String): JSONObject {
        installed(c, pkg)
        val service = MuseAccessibility.instance
        val front = service?.rootInActiveWindow?.packageName?.toString()
        var home = false
        if (front == pkg && service != null) {
            HumanInput.markActed()
            home = service.performGlobalAction(AccessibilityService.GLOBAL_ACTION_HOME)
            Thread.sleep(HOME_SETTLE_MS)
        }
        HumanInput.markActed()
        (c.getSystemService(Context.ACTIVITY_SERVICE) as ActivityManager).killBackgroundProcesses(pkg)
        return JSONObject().put("stopped", pkg).put("went_home", home)
            .put("method", "kill_background").put("verified", false)
    }

    /** The system's uninstall dialog for [pkg]; the owner (or ui.alert accept) confirms. */
    fun appUninstall(c: Context, pkg: String): JSONObject {
        installed(c, pkg)
        val ctx: Context = MuseAccessibility.instance ?: c
        @Suppress("DEPRECATION")
        val intent = Intent(Intent.ACTION_UNINSTALL_PACKAGE, Uri.parse("package:$pkg"))
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        HumanInput.markActed()
        try {
            ctx.startActivity(intent)
        } catch (e: Exception) {
            throw BridgeError("could not open the uninstall dialog: ${e.message}")
        }
        return JSONObject().put("package", pkg).put("dialog", true)
    }

    // -- app.install ------------------------------------------------------------------------

    private val installs = ConcurrentHashMap<Int, JSONObject>()

    fun appInstall(c: Context, path: String): JSONObject {
        val apk = File(path)
        if (!apk.isFile) throw BridgeError("no file $path")
        if (!ApkUpdate.canInstall(c)) throw BridgeError("Muse Gadget may not install apps yet: " +
            "Settings › Apps › Special app access › Install unknown apps › Muse Gadget › allow")
        val installer = c.packageManager.packageInstaller
        val id = installer.createSession(PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL))
        installs[id] = JSONObject().put("state", "installing")
        HumanInput.markActed()
        try {
            installer.openSession(id).use { session ->
                apk.inputStream().use { input ->
                    session.openWrite("app.apk", 0, apk.length()).use { out -> input.copyTo(out); session.fsync(out) }
                }
                val flags = PendingIntent.FLAG_UPDATE_CURRENT or (if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0)
                val answer = Intent(c, AppInstallReceiver::class.java).putExtra(EXTRA_SESSION, id)
                session.commit(PendingIntent.getBroadcast(c, id, answer, flags).intentSender)
            }
        } catch (e: Exception) {
            // A failed write leaves the session open: abandon it, or they pile up to the system's limit.
            try { installer.abandonSession(id) } catch (_: Exception) {}
            installs[id] = JSONObject().put("state", "failed").put("message", e.message ?: e.toString())
            throw e
        }
        return JSONObject().put("session", id).put("state", "installing")
    }

    fun installStatus(id: Int): JSONObject =
        installs[id]?.let { JSONObject(it.toString()).put("session", id) } ?: throw BridgeError("no install session $id")

    fun installUpdate(id: Int, state: JSONObject) { installs[id] = state }

    // -- location.set / location.clear -----------------------------------------------------

    private val main = Handler(Looper.getMainLooper())
    @Volatile private var mock: DoubleArray? = null     // lat, lon, accuracy, altitude

    /** A simulated location is being pushed now (location.set, not cleared since). */
    val locationActive: Boolean get() = mock != null

    private fun providers(): List<String> {
        val out = mutableListOf(LocationManager.GPS_PROVIDER, LocationManager.NETWORK_PROVIDER)
        if (Build.VERSION.SDK_INT >= 31) out.add(LocationManager.FUSED_PROVIDER)
        return out
    }

    private val repeat = object : Runnable {
        override fun run() {
            val m = mock ?: return
            try {
                push(App.instance, m)
            } catch (e: SecurityException) {
                // No longer the mock location app (the owner picked another, or none): stop
                // re-sending and take our test providers away instead of failing every 2 s.
                Log.w(TAG, "mock location: not the mock location app any more; stopped")
                runCatching { locationClear(App.instance) }
                return
            } catch (e: Exception) {
                Log.w(TAG, "mock location", e)
            }
            if (mock === m) main.postDelayed(this, REPEAT_MS)
        }
    }

    private fun mockAppError() = BridgeError("pick Muse Gadget as the mock location app first: Settings › Developer options › " +
        "Select mock location app (选择模拟位置信息应用) › Muse Gadget")

    /** Sends the simulated fix to every test provider; a SecurityException (not the mock
     *  location app) reaches the caller. */
    private fun push(c: Context, m: DoubleArray): List<String> {
        val lm = c.getSystemService(Context.LOCATION_SERVICE) as LocationManager
        val done = ArrayList<String>()
        for (p in providers()) {
            val l = Location(p)
            l.latitude = m[0]; l.longitude = m[1]; l.accuracy = m[2].toFloat(); l.altitude = m[3]
            l.time = System.currentTimeMillis()
            l.elapsedRealtimeNanos = SystemClock.elapsedRealtimeNanos()
            try { lm.setTestProviderLocation(p, l); done.add(p) } catch (e: IllegalArgumentException) { }
        }
        return done
    }

    @Suppress("DEPRECATION")
    fun locationSet(c: Context, lat: Double, lon: Double, accuracy: Double, altitude: Double): JSONObject {
        val lm = c.getSystemService(Context.LOCATION_SERVICE) as LocationManager
        try {
            for (p in providers()) {
                try { lm.removeTestProvider(p) } catch (e: IllegalArgumentException) { }
                try {
                    lm.addTestProvider(p, false, false, false, false, true, true, true,
                        Criteria.POWER_LOW, Criteria.ACCURACY_FINE)
                    lm.setTestProviderEnabled(p, true)
                } catch (e: IllegalArgumentException) { }
            }
            val m = doubleArrayOf(lat, lon, accuracy, altitude)
            HumanInput.markActed()
            val done = push(c, m)
            if (done.isEmpty()) throw BridgeError("the system took no simulated location")
            mock = m
            main.removeCallbacks(repeat)
            main.postDelayed(repeat, REPEAT_MS)       // re-sent so apps asking for a fresh fix get it
            return JSONObject().put("latitude", lat).put("longitude", lon).put("accuracy", accuracy)
                .put("providers", JSONArray(done))
                .put("note", "apps that read Google Play's location may still see the real position")
        } catch (e: Exception) {
            // Whatever failed, no test provider stays enabled (it would hide the real position).
            runCatching { locationClear(c) }
            if (e is SecurityException) throw mockAppError()
            throw e
        }
    }

    /** Also run when the app's process starts: a simulation a crash or a kill left behind
     *  (test providers still enabled, nothing re-sending) does not outlive the process. */
    fun locationClear(c: Context): JSONObject {
        val was = mock != null
        mock = null
        main.removeCallbacks(repeat)
        val lm = c.getSystemService(Context.LOCATION_SERVICE) as LocationManager
        for (p in providers()) try { lm.removeTestProvider(p) } catch (e: Exception) { }
        return JSONObject().put("cleared", was)
    }

    // -- how the last runs ended ---------------------------------------------------------

    fun exitInfo(c: Context): JSONObject {
        if (Build.VERSION.SDK_INT < 30) return JSONObject().put("supported", false)
        val am = c.getSystemService(Context.ACTIVITY_SERVICE) as ActivityManager
        val out = JSONArray()
        val when_ = SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.US)
        for (e in am.getHistoricalProcessExitReasons(c.packageName, 0, MAX_EXITS)) {
            val o = JSONObject().put("time", when_.format(Date(e.timestamp))).put("reason", reason(e.reason))
                .put("process", e.processName).put("pss_mb", e.pss / 1024).put("rss_mb", e.rss / 1024)
                .put("importance", if (e.importance <= ActivityManager.RunningAppProcessInfo.IMPORTANCE_FOREGROUND_SERVICE) "foreground" else "background")
            e.description?.takeIf { it.isNotBlank() }?.let { o.put("description", it.take(200)) }
            out.put(o)
        }
        return JSONObject().put("supported", true).put("exits", out)
    }

    private fun reason(r: Int): String = when (r) {
        ApplicationExitInfo.REASON_EXIT_SELF -> "exit_self"
        ApplicationExitInfo.REASON_SIGNALED -> "signaled"
        ApplicationExitInfo.REASON_LOW_MEMORY -> "low_memory"
        ApplicationExitInfo.REASON_CRASH -> "crash"
        ApplicationExitInfo.REASON_CRASH_NATIVE -> "crash_native"
        ApplicationExitInfo.REASON_ANR -> "anr"
        ApplicationExitInfo.REASON_INITIALIZATION_FAILURE -> "initialization_failure"
        ApplicationExitInfo.REASON_PERMISSION_CHANGE -> "permission_change"
        ApplicationExitInfo.REASON_EXCESSIVE_RESOURCE_USAGE -> "excessive_resource_usage"
        ApplicationExitInfo.REASON_USER_REQUESTED -> "user_requested"
        ApplicationExitInfo.REASON_USER_STOPPED -> "user_stopped"
        ApplicationExitInfo.REASON_DEPENDENCY_DIED -> "dependency_died"
        14 -> "freezer"
        15 -> "package_state_change"
        16 -> "package_updated"
        else -> "other"
    }

    const val EXTRA_SESSION = "com.musegadget.hub.session"
    private const val TAG = "DeviceExtras"
    private const val HOME_SETTLE_MS = 400L
    private const val REPEAT_MS = 2_000L
    private const val MAX_EXITS = 5
}

/** The installer's answer for app.install: its confirm screen opened, success, or why not. */
class AppInstallReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val id = intent.getIntExtra(DeviceExtras.EXTRA_SESSION, -1)
        val status = intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE)
        val state = JSONObject().put("status", status)
        intent.getStringExtra(PackageInstaller.EXTRA_PACKAGE_NAME)?.let { state.put("package", it) }
        when (status) {
            PackageInstaller.STATUS_PENDING_USER_ACTION -> {
                val confirm = if (Build.VERSION.SDK_INT >= 33)
                    intent.getParcelableExtra(Intent.EXTRA_INTENT, Intent::class.java)
                else @Suppress("DEPRECATION") intent.getParcelableExtra<Intent>(Intent.EXTRA_INTENT)
                state.put("state", "pending_user_action")
                if (confirm != null) {
                    confirm.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    // From the accessibility service the confirm screen may open from the background.
                    val ctx: Context = MuseAccessibility.instance ?: context
                    val shown = try { ctx.startActivity(confirm); true } catch (e: Exception) { false }
                    state.put("confirm_shown", shown)
                    if (!shown) Alerts.attention(context, Alerts.ID_INSTALL, "安装待确认", "Muse 请求安装一个应用，点这里确认。", confirm)
                }
            }
            PackageInstaller.STATUS_SUCCESS -> state.put("state", "installed")
            else -> state.put("state", "failed")
                .put("message", ApkUpdate.failureText(status, intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE)))
        }
        if (id >= 0) DeviceExtras.installUpdate(id, state)
    }
}
