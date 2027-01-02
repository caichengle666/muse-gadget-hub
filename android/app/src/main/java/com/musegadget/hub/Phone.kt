package com.musegadget.hub

import android.app.KeyguardManager
import android.content.ClipData
import android.content.ClipboardManager
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.BatteryManager
import android.os.Build
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.provider.Settings
import android.util.DisplayMetrics
import android.view.WindowManager
import android.view.accessibility.AccessibilityManager
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/** Phone facts, apps and the clipboard: what needs no accessibility node. */
object Phone {
    private val main = Handler(Looper.getMainLooper())

    fun release(sdk: Int): String = mapOf(24 to "7.0", 26 to "8.0", 28 to "9", 29 to "10", 30 to "11",
        31 to "12", 33 to "13", 34 to "14", 35 to "15")[sdk] ?: "API $sdk"

    private fun battery(c: Context): JSONObject {
        val bm = c.getSystemService(Context.BATTERY_SERVICE) as BatteryManager
        return JSONObject().put("percent", bm.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY))
            .put("charging", Build.VERSION.SDK_INT >= 23 && bm.isCharging)
    }

    fun permissions(c: Context): JSONObject {
        val pm = c.getSystemService(Context.POWER_SERVICE) as PowerManager
        val accessibility = c.getSystemService(Context.ACCESSIBILITY_SERVICE) as AccessibilityManager
        val target = ComponentName(c, MuseAccessibility::class.java)
        val enabledServices = Settings.Secure.getString(
            c.contentResolver, Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES,
        ).orEmpty()
        val accessibilityEnabled = accessibility.isEnabled && enabledServices.split(':').any {
            ComponentName.unflattenFromString(it) == target
        }
        val accessibilityConnected = MuseAccessibility.instance != null
        val accessibilityScreenshots = Build.VERSION.SDK_INT >= 30 && accessibilityConnected
        val projectionActive = ProjectionService.instance != null
        val o = JSONObject()
            .put("accessibility", accessibilityConnected)
            .put("accessibility_enabled", accessibilityEnabled)
            .put("accessibility_connected", accessibilityConnected)
            .put("accessibility_screenshots", accessibilityScreenshots)
            .put("media_projection_session_alive", projectionActive)
            .put("screenshot_available", accessibilityScreenshots || projectionActive)
            .put("screenshots", accessibilityScreenshots || projectionActive)
            .put("battery_unrestricted", pm.isIgnoringBatteryOptimizations(c.packageName))
        if (Build.VERSION.SDK_INT >= 30) o.put("all_files", Environment.isExternalStorageManager())
        else if (Build.VERSION.SDK_INT >= 23) o.put("all_files",
            c.checkSelfPermission(android.Manifest.permission.WRITE_EXTERNAL_STORAGE) == android.content.pm.PackageManager.PERMISSION_GRANTED)
        return o
    }

    fun info(c: Context): JSONObject {
        val metrics = DisplayMetrics()
        @Suppress("DEPRECATION")
        (c.getSystemService(Context.WINDOW_SERVICE) as WindowManager).defaultDisplay.getRealMetrics(metrics)
        val version = c.packageManager.getPackageInfo(c.packageName, 0).versionName
        return JSONObject()
            .put("android", Build.VERSION.RELEASE).put("sdk", Build.VERSION.SDK_INT)
            .put("manufacturer", Build.MANUFACTURER).put("model", Build.MODEL)
            .put("app_version", version)
            .put("screen", JSONObject().put("width", metrics.widthPixels).put("height", metrics.heightPixels)
                .put("density_dpi", metrics.densityDpi))
            .put("battery", battery(c))
            // Battery saver (PowerManager.isPowerSaveMode): device.health low_power_mode, the
            // same key as iOS Low Power Mode and Windows battery saver.
            .put("low_power_mode", (c.getSystemService(Context.POWER_SERVICE) as PowerManager).isPowerSaveMode)
            .put("permissions", permissions(c))
            .put("storage", Environment.getExternalStorageDirectory().absolutePath)
    }

    fun state(c: Context): JSONObject {
        val pm = c.getSystemService(Context.POWER_SERVICE) as PowerManager
        val km = c.getSystemService(Context.KEYGUARD_SERVICE) as KeyguardManager
        val o = JSONObject().put("screen_on", pm.isInteractive).put("locked", km.isKeyguardLocked)
            .put("battery", battery(c)).put("permissions", permissions(c))
        MuseAccessibility.instance?.rootInActiveWindow?.packageName?.let { o.put("app_in_front", it.toString()) }
        return o
    }

    fun apps(c: Context, query: String): JSONObject {
        val pm = c.packageManager
        val launcher = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
        val q = query.lowercase()
        val seen = HashSet<String>()
        val out = JSONArray()
        @Suppress("DEPRECATION")
        for (info in pm.queryIntentActivities(launcher, 0)) {
            val pkg = info.activityInfo.packageName
            if (!seen.add(pkg)) continue
            val label = info.loadLabel(pm).toString()
            if (q.isNotEmpty() && !label.lowercase().contains(q) && !pkg.lowercase().contains(q)) continue
            val version = try { pm.getPackageInfo(pkg, 0).versionName ?: "" } catch (e: Exception) { "" }
            out.put(JSONObject().put("package", pkg).put("label", label).put("version", version))
        }
        return JSONObject().put("apps", out).put("count", out.length())
    }

    fun launch(c: Context, pkg: String, name: String, uri: String): JSONObject {
        // From the accessibility service, Android lets the app open activities from the background.
        val ctx: Context = MuseAccessibility.instance ?: c
        val pm = c.packageManager
        val target = when {
            pkg.isNotEmpty() -> pkg
            name.isNotEmpty() -> {
                val found = apps(c, name).getJSONArray("apps")
                if (found.length() == 0) throw BridgeError("no app named like '$name'")
                val exact = (0 until found.length()).map { found.getJSONObject(it) }
                    .firstOrNull { it.getString("label").equals(name, ignoreCase = true) } ?: found.getJSONObject(0)
                exact.getString("package")
            }
            else -> ""
        }
        val intent = if (uri.isNotEmpty()) {
            Intent(Intent.ACTION_VIEW, Uri.parse(uri)).also { if (target.isNotEmpty()) it.setPackage(target) }
        } else {
            pm.getLaunchIntentForPackage(target) ?: throw BridgeError("$target has nothing to open")
        }
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        HumanInput.markActed()
        try {
            ctx.startActivity(intent)
        } catch (e: Exception) {
            throw BridgeError("could not open: ${e.message}")
        }
        return JSONObject().put("opened", if (target.isNotEmpty()) target else uri)
    }

    fun clipboardSet(c: Context, text: String): JSONObject {
        HumanInput.markActed()
        val ok = Bridged.onMain(main) {
            val cm = c.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
            cm.setPrimaryClip(ClipData.newPlainText("Muse", text))
            true
        }
        if (!ok) throw BridgeError("could not set the clipboard")
        return JSONObject().put("set", text.length)
    }

    fun clipboardGet(c: Context): JSONObject {
        // One read at a time: ClipActivity hands its answer back through one static latch/result,
        // so concurrent callers would otherwise overwrite each other's.
        if (!ClipActivity.lock.tryLock(10, TimeUnit.SECONDS)) throw BridgeError("the clipboard is busy; try again")
        try {
            // Android 10+ shows the clipboard only to the app in front: open a see-through screen for a moment.
            val latch = CountDownLatch(1)
            ClipActivity.result = null
            ClipActivity.pending = latch
            val ctx: Context = MuseAccessibility.instance ?: c
            ctx.startActivity(Intent(c, ClipActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK
                or Intent.FLAG_ACTIVITY_NO_ANIMATION))
            if (!latch.await(4, TimeUnit.SECONDS)) {
                ClipActivity.pending = null
                throw BridgeError("could not read the clipboard (screen locked?)")
            }
            return JSONObject().put("text", ClipActivity.result ?: "")
        } finally {
            ClipActivity.lock.unlock()
        }
    }

    /** Vendor "autostart / background" screens, by brand; each tried in order. */
    private val autostart: List<Pair<List<String>, List<Pair<String, String>>>> = listOf(
        listOf("xiaomi", "redmi", "poco") to listOf(
            "com.miui.securitycenter" to "com.miui.permcenter.autostart.AutoStartManagementActivity",
            "com.miui.securitycenter" to "com.miui.powercenter.PowerSettings"),
        listOf("huawei") to listOf(
            "com.huawei.systemmanager" to "com.huawei.systemmanager.startupmgr.ui.StartupNormalAppListActivity",
            "com.huawei.systemmanager" to "com.huawei.systemmanager.appcontrol.activity.StartupAppControlActivity",
            "com.huawei.systemmanager" to "com.huawei.systemmanager.optimize.process.ProtectActivity"),
        listOf("honor") to listOf(
            "com.hihonor.systemmanager" to "com.hihonor.systemmanager.startupmgr.ui.StartupNormalAppListActivity",
            "com.huawei.systemmanager" to "com.huawei.systemmanager.startupmgr.ui.StartupNormalAppListActivity",
            "com.huawei.systemmanager" to "com.huawei.systemmanager.appcontrol.activity.StartupAppControlActivity"),
        listOf("oppo", "realme", "oneplus") to listOf(
            "com.coloros.safecenter" to "com.coloros.safecenter.permission.startup.StartupAppListActivity",
            "com.coloros.safecenter" to "com.coloros.safecenter.startupapp.StartupAppListActivity",
            "com.oplus.safecenter" to "com.oplus.safecenter.permission.startup.StartupAppListActivity",
            "com.oppo.safe" to "com.oppo.safe.permission.startup.StartupAppListActivity",
            "com.oneplus.security" to "com.oneplus.security.chainlaunch.view.ChainLaunchAppListActivity"),
        listOf("vivo", "iqoo") to listOf(
            "com.vivo.permissionmanager" to "com.vivo.permissionmanager.activity.BgStartUpManagerActivity",
            "com.iqoo.secure" to "com.iqoo.secure.ui.phoneoptimize.BgStartUpManager",
            "com.iqoo.secure" to "com.iqoo.secure.ui.phoneoptimize.AddWhiteListActivity"),
        listOf("samsung") to listOf(
            "com.samsung.android.sm_cn" to "com.samsung.android.sm.ui.ram.AutoRunActivity",
            "com.samsung.android.lool" to "com.samsung.android.sm.battery.ui.BatteryActivity",
            "com.samsung.android.sm" to "com.samsung.android.sm.battery.ui.BatteryActivity"),
    )

    /** Opens this phone maker's autostart / background-run settings; falls back to the app's details page. */
    fun openAutostart(c: Context) {
        val brand = "${Build.MANUFACTURER} ${Build.BRAND}".lowercase()
        val candidates = autostart.filter { (names, _) -> names.any { brand.contains(it) } }.flatMap { it.second }
        for ((pkg, cls) in candidates) {
            val intent = Intent().setComponent(ComponentName(pkg, cls)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            try {
                if (intent.resolveActivity(c.packageManager) == null) continue
                c.startActivity(intent)
                return
            } catch (e: Exception) { /* not exported / moved on this ROM version: try the next */ }
        }
        openSettings(c, Settings.ACTION_APPLICATION_DETAILS_SETTINGS, withPackage = true)
    }

    fun openSettings(c: Context, action: String, withPackage: Boolean = false) {
        val intent = Intent(action)
        if (withPackage) intent.data = Uri.parse("package:${c.packageName}")
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        try { c.startActivity(intent) } catch (e: Exception) {
            c.startActivity(Intent(Settings.ACTION_SETTINGS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        }
    }
}
