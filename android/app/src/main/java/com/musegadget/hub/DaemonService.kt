package com.musegadget.hub

import android.app.AlarmManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.ConnectivityManager
import android.net.Network
import android.net.Uri
import android.os.Build
import android.os.IBinder
import android.os.SystemClock
import android.os.PowerManager
import android.provider.Settings
import android.util.Log

/**
 * Keeps the daemon (droidapp.run) connected in the background, with a
 * notification, a partial wake lock, and a restart after a failure. The
 * notification says what needs the owner (accessibility off, offline, a new
 * version); a network that comes back makes every account retry at once; a
 * 15-minute alarm restarts the service if the system killed it.
 */
class DaemonService : Service() {
    @Volatile private var stopping = false
    private var worker: Thread? = null
    private var wake: PowerManager.WakeLock? = null
    private var monitor: Thread? = null
    private var shown = ""
    private val network = object : ConnectivityManager.NetworkCallback() {
        override fun onAvailable(n: Network) { try { Py.raw("network_up") } catch (e: Exception) {} }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            stopSelf()
            return START_NOT_STICKY
        }
        shown = try { initialState() } catch (e: Exception) {
            Log.w(TAG, "could not inspect permissions before foreground start", e)
            STATE_CONNECTING
        }
        startInForeground()
        if (worker?.isAlive != true) {
            stopping = false
            wake = (getSystemService(Context.POWER_SERVICE) as PowerManager)
                .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "musegadget:daemon").apply { acquire() }
            worker = Thread({ loop() }, "muse-daemon").also { it.start() }
            monitor = Thread({ watch() }, "muse-monitor").also { it.start() }
            if (Build.VERSION.SDK_INT >= 24) try {
                (getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager).registerDefaultNetworkCallback(network)
            } catch (e: Exception) { Log.w(TAG, "no network callback", e) }
            alive = true
        }
        return START_STICKY
    }

    private fun initialState(): String {
        val permissions = Phone.permissions(this)
        return when {
            !permissions.optBoolean("accessibility_enabled", permissions.optBoolean("accessibility")) -> STATE_NO_ACCESSIBILITY
            !permissions.optBoolean("accessibility_connected", permissions.optBoolean("accessibility")) -> STATE_ACCESSIBILITY_DISCONNECTED
            !permissions.optBoolean("battery_unrestricted", true) -> STATE_BATTERY_RESTRICTED
            else -> STATE_CONNECTING
        }
    }

    private fun loop() {
        var delay = 5_000L
        while (!stopping) {
            val started = System.currentTimeMillis()
            try {
                val result = Py.call("run", displayName())
                if (result.has("error")) {
                    Log.w(TAG, "daemon: ${result.getString("error")}")
                    if (result.getString("error") == "not paired") {
                        Prefs.setWantRunning(this, false)   // nothing to connect: no watchdog restarts
                        break
                    }
                }
            } catch (e: Exception) {
                Log.e(TAG, "daemon crashed", e)
            }
            if (stopping) break
            if (System.currentTimeMillis() - started > 300_000) delay = 5_000L
            try { Thread.sleep(delay) } catch (e: InterruptedException) { break }
            delay = (delay * 2).coerceAtMost(300_000L)
        }
        if (!stopping) stopSelf()
    }

    /** Every 30 s: keep the notification true; twice a day: look for a new version. */
    private fun watch() {
        while (!stopping) {
            try {
                val online = Py.call("status").optJSONArray("online")?.length() ?: 0
                val permissions = Phone.permissions(this)
                notifyState(when {
                    !permissions.optBoolean("accessibility_enabled", permissions.optBoolean("accessibility")) -> STATE_NO_ACCESSIBILITY
                    !permissions.optBoolean("accessibility_connected", permissions.optBoolean("accessibility")) -> STATE_ACCESSIBILITY_DISCONNECTED
                    !permissions.optBoolean("battery_unrestricted", true) -> STATE_BATTERY_RESTRICTED
                    online > 0 -> STATE_ONLINE
                    else -> STATE_CONNECTING
                })
                if (ApkUpdate.due(this)) {
                    val r = ApkUpdate.check(this)
                    if (!r.has("error")) Prefs.setLastUpdateCheck(this, System.currentTimeMillis())
                    if (r.optBoolean("newer")) notifyUpdate(r.optString("latest"))
                }
            } catch (e: Exception) { Log.w(TAG, "monitor", e) }
            try { Thread.sleep(30_000) } catch (e: InterruptedException) { break }
        }
    }

    private fun notifyState(state: String) {
        if (state == shown) return
        shown = state
        (getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager).notify(1, build(state))
    }

    private fun notifyUpdate(tag: String) {
        val open = PendingIntent.getActivity(this, 2, Intent(this, MainActivity::class.java)
            .putExtra(MainActivity.EXTRA_UPDATE, true), PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val n = builder().setContentTitle("Muse Gadget 有新版 $tag").setContentText("点这里更新")
            .setSmallIcon(R.drawable.ic_stat_muse).setContentIntent(open).setAutoCancel(true).build()
        (getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager).notify(2, n)
    }

    private fun displayName(): String =
        Settings.Global.getString(contentResolver, "device_name")?.takeIf { it.isNotBlank() }
            ?: "${Build.MANUFACTURER} ${Build.MODEL}"

    override fun onDestroy() {
        stopping = true
        alive = false
        try { Py.raw("stop") } catch (e: Exception) {}
        if (Build.VERSION.SDK_INT >= 24) try {
            (getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager).unregisterNetworkCallback(network)
        } catch (e: Exception) {}
        worker?.interrupt()
        monitor?.interrupt()
        wake?.let { if (it.isHeld) it.release() }
        super.onDestroy()
    }

    private fun builder(): Notification.Builder {
        if (Build.VERSION.SDK_INT >= 26) {
            (getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager)
                .createNotificationChannel(NotificationChannel(CHANNEL, "Muse 连接", NotificationManager.IMPORTANCE_LOW))
            return Notification.Builder(this, CHANNEL)
        }
        @Suppress("DEPRECATION") return Notification.Builder(this)
    }

    private fun build(state: String): Notification {
        val (text, target) = when (state) {
            STATE_NO_ACCESSIBILITY -> "无障碍服务已关闭，点此前往设置手动开启" to Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS)
            STATE_ACCESSIBILITY_DISCONNECTED -> "无障碍已开启但服务未连接，点此检查设置" to Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS)
            STATE_BATTERY_RESTRICTED -> "后台电池限制可能导致中断，点此管理" to
                Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:$packageName"))
            STATE_ONLINE -> "在线，你的 Muse 可以操作这台手机" to Intent(this, MainActivity::class.java)
            else -> "正在连接 Muse…" to Intent(this, MainActivity::class.java)
        }
        val open = PendingIntent.getActivity(this, 0, target, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        return builder().setContentTitle("Muse Gadget").setContentText(text)
            .setSmallIcon(R.drawable.ic_stat_muse).setContentIntent(open).setOngoing(true).build()
    }

    private fun startInForeground() {
        val notification = build(shown.ifEmpty { STATE_CONNECTING })
        if (Build.VERSION.SDK_INT >= 34) {
            startForeground(1, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE)
        } else {
            startForeground(1, notification)
        }
    }

    companion object {
        private const val TAG = "DaemonService"
        private const val CHANNEL = "daemon"
        const val ACTION_STOP = "stop"
        const val ACTION_WATCHDOG = "com.musegadget.hub.WATCHDOG"
        private const val STATE_ONLINE = "online"
        private const val STATE_CONNECTING = "connecting"
        private const val STATE_NO_ACCESSIBILITY = "no_accessibility"
        private const val STATE_ACCESSIBILITY_DISCONNECTED = "accessibility_disconnected"
        private const val STATE_BATTERY_RESTRICTED = "battery_restricted"
        private const val WATCHDOG_MS = 15 * 60_000L

        /** The service is running in this process (the watchdog's check). */
        @Volatile var alive = false

        private fun watchdog(c: Context): PendingIntent = PendingIntent.getBroadcast(c, 0,
            Intent(c, BootReceiver::class.java).setAction(ACTION_WATCHDOG), PendingIntent.FLAG_IMMUTABLE)

        fun start(c: Context): Boolean {
            Prefs.setWantRunning(c, true)
            return try {
                val intent = Intent(c, DaemonService::class.java)
                (c.getSystemService(Context.ALARM_SERVICE) as AlarmManager).setInexactRepeating(
                    AlarmManager.ELAPSED_REALTIME_WAKEUP, SystemClock.elapsedRealtime() + WATCHDOG_MS, WATCHDOG_MS, watchdog(c))
                if (Build.VERSION.SDK_INT >= 26) c.startForegroundService(intent) else c.startService(intent)
                true
            } catch (e: Exception) {
                Log.w(TAG, "system blocked foreground-service start", e)
                false
            }
        }

        fun stop(c: Context) {
            Prefs.setWantRunning(c, false)
            (c.getSystemService(Context.ALARM_SERVICE) as AlarmManager).cancel(watchdog(c))
            c.stopService(Intent(c, DaemonService::class.java))
        }
    }
}
