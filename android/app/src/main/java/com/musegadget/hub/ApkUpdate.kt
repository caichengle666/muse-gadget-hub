package com.musegadget.hub

import android.app.Activity
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller
import android.net.Uri
import android.os.Build
import android.provider.Settings
import android.util.Log
import android.widget.Toast
import org.json.JSONObject
import java.io.File

/** Updates the app itself from the newest GitHub release (the owner confirms the install). */
object ApkUpdate {
    private const val CHECK_EVERY_MS = 12 * 3600_000L
    private const val RETRY_FIRST_MS = 15 * 60_000L

    /** {current, latest, newer, notes} or {error}; with download, also the verified APK's path.
     *  Every attempt is recorded, so a failing check backs off instead of retrying every 30 s. */
    fun check(c: Context, download: Boolean = false): JSONObject {
        val r = try {
            Py.call("apk_update", File(c.cacheDir, "update").absolutePath, download)
        } catch (e: Exception) {
            JSONObject().put("error", e.message ?: e.javaClass.simpleName)
        }
        record(c, !r.has("error"))
        return r
    }

    /** Remember when we asked and whether it worked (failures double the wait, up to 12 h). */
    fun record(c: Context, ok: Boolean) {
        Prefs.setLastUpdateCheck(c, System.currentTimeMillis())
        Prefs.setUpdateFailures(c, if (ok) 0 else (Prefs.updateFailures(c) + 1).coerceAtMost(30))
    }

    /** The wait before the next check: 12 h after a good one; 15 min, 30 min, 1 h … 12 h after failures. */
    fun interval(c: Context): Long {
        val failures = Prefs.updateFailures(c)
        if (failures <= 0) return CHECK_EVERY_MS
        val shift = (failures - 1).coerceAtMost(10)
        return (RETRY_FIRST_MS shl shift).coerceAtMost(CHECK_EVERY_MS)
    }

    /** A check is due (GitHub is not asked on every screen open, nor hammered while it fails). */
    fun due(c: Context): Boolean {
        val now = System.currentTimeMillis()
        val last = Prefs.lastUpdateCheck(c)
        return last > now || now - last > interval(c)     // clock moved back: check again
    }

    fun canInstall(c: Context): Boolean = Build.VERSION.SDK_INT < 26 || c.packageManager.canRequestPackageInstalls()

    fun askInstallPermission(a: Activity) {
        a.startActivity(Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:${a.packageName}")))
    }

    /** Hand the APK to the system installer; InstallReceiver shows its confirm screen. */
    fun install(c: Context, apk: File) {
        val installer = c.packageManager.packageInstaller
        val params = PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL)
        // With UPDATE_PACKAGES_WITHOUT_USER_ACTION (manifest) Android 12+ may skip the confirm
        // screen for our own update; otherwise the system still asks and InstallReceiver shows it.
        if (Build.VERSION.SDK_INT >= 31) params.setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_NOT_REQUIRED)
        val id = installer.createSession(params)
        try {
            installer.openSession(id).use { session ->
                apk.inputStream().use { input ->
                    session.openWrite("muse-gadget.apk", 0, apk.length()).use { out -> input.copyTo(out); session.fsync(out) }
                }
                val flags = PendingIntent.FLAG_UPDATE_CURRENT or (if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0)
                session.commit(PendingIntent.getBroadcast(c, id, Intent(c, InstallReceiver::class.java), flags).intentSender)
            }
        } catch (e: Exception) {
            // A failed write leaves the session open: abandon it, or they pile up to the system's limit.
            try { installer.abandonSession(id) } catch (_: Exception) {}
            throw e
        }
    }

    /** Where the owner downloads a release by hand when the in-app update cannot finish. */
    const val RELEASES_URL = "https://github.com/caichengle666/muse-gadget-hub/releases/latest"

    /** The release APK that fits this process (32-bit armeabi-v7a or 64-bit), the same rule as
     *  droidapp.apk_asset (the process's pointer size). Plain Kotlin, never Python: it runs on the
     *  main thread (dialogs, InstallReceiver), where a Python call waits for the daemon's GIL. */
    fun assetName(): String =
        if (!android.os.Process.is64Bit()) "muse-gadget-android-armv7.apk" else "muse-gadget-android.apk"

    /** The manual-download line shown under every failure. */
    fun manualHint(): String = "可以手动下载安装：\n$RELEASES_URL\n本机请选文件：${assetName()}"

    /** A check or download that failed (Python's error), in words the owner can act on. */
    fun downloadFailureText(error: String): String {
        val e = error.lowercase()
        return when {
            "no space" in e || "enospc" in e -> "手机存储空间不足，清理后再试。"
            "sha256" in e || "incomplete" in e || "not a zip" in e -> "下载的文件不完整或校验没通过，请再试一次。"
            "rate limit" in e -> "GitHub 接口限流（不登录每小时 60 次），过一会儿再试，或按下面手动下载。"
            "none of" in e -> "这个版本没有适合本机的安装包（${assetName()}）。"
            else -> "网络或下载出错，检查网络或代理后再试。"
        } + (if (error.isNotBlank()) "（$error）" else "")
    }

    /** An exception while handing the APK to the installer. */
    fun installErrorText(e: Exception): String {
        val m = (e.message ?: e.javaClass.simpleName)
        return if ("space" in m.lowercase() || "ENOSPC" in m) "手机存储空间不足，清理后再试。（$m）"
        else "交给系统安装时出错（$m）"
    }

    /** The installer's status, in words the owner can act on. */
    fun failureText(status: Int, message: String?): String {
        val detail = message?.takeIf { it.isNotBlank() }?.let { "（$it）" } ?: ""
        val m = message.orEmpty()
        when {      // the system's own reason is more precise than the status code
            "INSTALL_FAILED_UPDATE_INCOMPATIBLE" in m || "INCONSISTENT_CERTIFICATES" in m ->
                return "签名不一致：新版和已装的 App 不是同一个签名，系统拒绝覆盖。请先卸载再装新版" +
                    "（卸载会清掉本机配对，需要重新配对或导入）。$detail"
            "INSTALL_FAILED_NO_MATCHING_ABIS" in m ->
                return "CPU 架构不符：这个安装包不支持本机，本机需要 ${assetName()}。$detail"
            "INSUFFICIENT_STORAGE" in m -> return "手机存储空间不足，清理空间后再试。$detail"
        }
        return when (status) {
            PackageInstaller.STATUS_FAILURE_CONFLICT ->
                "新版和已装的 App 签名不一致或包名冲突，系统拒绝覆盖安装。请先卸载当前 App 再安装新版，" +
                    "或改用正式发布（release 签名）的 APK；卸载会清掉本机配对，需要重新配对或导入。"
            PackageInstaller.STATUS_FAILURE_INCOMPATIBLE ->
                "这个 APK 和本机不兼容（系统版本或 CPU 架构不支持，或版本号不比已装的高）。请下载适合本机的正式版本。"
            PackageInstaller.STATUS_FAILURE_STORAGE -> "手机存储空间不足，清理空间后再试。"
            PackageInstaller.STATUS_FAILURE_INVALID -> "安装包无效或下载不完整，请重新检查更新再试。"
            PackageInstaller.STATUS_FAILURE_BLOCKED -> "系统或安全软件阻止了安装，请在设置里允许本 App 安装应用后再试。"
            PackageInstaller.STATUS_FAILURE_ABORTED -> "你取消了安装。"
            else -> "安装失败（代码 $status）"
        } + detail
    }
}

/** The installer's answer: its confirm screen to show, or why it failed. */
class InstallReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        when (val status = intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE)) {
            PackageInstaller.STATUS_PENDING_USER_ACTION -> {
                val confirm = if (Build.VERSION.SDK_INT >= 33)
                    intent.getParcelableExtra(Intent.EXTRA_INTENT, Intent::class.java)
                else @Suppress("DEPRECATION") intent.getParcelableExtra<Intent>(Intent.EXTRA_INTENT)
                confirm ?: return
                confirm.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                // Android 14 blocks activity starts from the background: only start the confirm
                // screen directly while our screen is in front; otherwise (and as a fallback) a
                // high-priority notification the owner taps opens it.
                var shown = false
                if (App.foreground) shown = try {
                    context.startActivity(confirm); true
                } catch (e: Exception) { Log.w("InstallReceiver", "confirm screen blocked", e); false }
                if (!shown) Alerts.attention(context, Alerts.ID_INSTALL, "Muse Gadget 更新待确认",
                    "新版已下载，点这里确认安装。", confirm)
            }
            PackageInstaller.STATUS_SUCCESS -> Alerts.cancel(context, Alerts.ID_INSTALL)   // MY_PACKAGE_REPLACED brings the daemon back
            else -> {
                Alerts.cancel(context, Alerts.ID_INSTALL)
                val text = ApkUpdate.failureText(status, intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE))
                Toast.makeText(context, "更新没装上：$text", Toast.LENGTH_LONG).show()
                // The screen shows it with the manual download link (now, or the next time it opens).
                Prefs.setUpdateError(context, text)
                if (App.foreground) try {
                    context.startActivity(Intent(context, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                } catch (e: Exception) {}
                if (status != PackageInstaller.STATUS_FAILURE_ABORTED)
                    Alerts.attention(context, Alerts.ID_INSTALL, "Muse Gadget 更新没装上", text,
                        Intent(context, MainActivity::class.java))
            }
        }
    }
}
