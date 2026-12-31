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
    @Volatile private var generation = 0
    private var worker: Thread? = null
    private var wake: PowerManager.WakeLock? = null
    private var monitor: Thread? = null
    private var shown = ""
    private var networkRegistered = false
    private val network = object : ConnectivityManager.NetworkCallback() {
        override fun onAvailable(n: Network) { try { Py.raw("network_up") } catch (e: Exception) {} }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            leaveForeground()
            return START_NOT_STICKY
        }
        shown = try { initialState() } catch (e: Exception) {
            Log.w(TAG, "could not inspect permissions before foreground start", e)
            STATE_CONNECTING
        }
        // Android 12+ refuses a foreground start from the background (a START_STICKY restart by the
        // system, a late alarm): ask the owner to tap the restore notification instead of crashing.
        if (!startInForeground()) {
            if (worker?.isAlive != true) {
                Alerts.restoreNeeded(this)
                leaveForeground()
                return START_NOT_STICKY
            }
            return START_STICKY      // already running in the foreground from an earlier start
        }
        Alerts.cancel(this, Alerts.ID_RESTORE)
        if (worker?.isAlive != true) {
            stopping = false
            // A re-entry after the worker ended: drop the old monitor and wake lock before new ones.
            val gen = ++generation
            monitor?.interrupt()
            releaseWake()
            wake = (getSystemService(Context.POWER_SERVICE) as PowerManager)
                .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "musegadget:daemon").apply {
                    setReferenceCounted(false)
                    acquire(WAKE_MS)            // renewed by the monitor every 30 s while it runs
                }
            worker = Thread({ loop() }, "muse-daemon").also { it.start() }
            monitor = Thread({ watch(gen) }, "muse-monitor").also { it.start() }
            if (!networkRegistered && Build.VERSION.SDK_INT >= 24) try {
                (getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager).registerDefaultNetworkCallback(network)
                networkRegistered = true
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
            // A run from before a stop/restart may still be ending (its finally stops every
            // trigger): starting beside it would connect each account twice and lose the new
            // run's restored triggers. Wait for it, at most 10 s.
            try {
                val until = SystemClock.elapsedRealtime() + 10_000
                while (!stopping && SystemClock.elapsedRealtime() < until &&
                    (try { Py.raw("running")?.toBoolean() == true } catch (e: Exception) { false })) Thread.sleep(300)
            } catch (e: InterruptedException) { break }
            if (stopping) break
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
    private fun watch(gen: Int) {
        while (!stopping && gen == generation) {
            try { wake?.acquire(WAKE_MS) } catch (e: Exception) { Log.w(TAG, "wake lock renew", e) }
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
                    val r = ApkUpdate.check(this)        // records the attempt; failures back off
                    if (r.optBoolean("newer")) notifyUpdate(r.optString("latest"))
                }
            } catch (e: Exception) { Log.w(TAG, "monitor", e) }
            try { Thread.sleep(30_000) } catch (e: InterruptedException) { break }
        }
    }

    private fun notifyState(state: String) {
        if (state == shown) return
        shown = state
        try {
            (getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager).notify(Alerts.ID_DAEMON, build(state))
        } catch (e: Exception) { Log.w(TAG, "notify", e) }
        attention(state)
    }

    /** Accessibility off / not connected also pops up on the high-importance channel. */
    private fun attention(state: String) {
        when (state) {
            STATE_NO_ACCESSIBILITY -> Alerts.attention(this, Alerts.ID_ATTENTION, "Muse 无法操作这台手机",
                "无障碍服务已被关闭，点这里去设置重新开启 Muse Gadget。", Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
            STATE_ACCESSIBILITY_DISCONNECTED -> Alerts.attention(this, Alerts.ID_ATTENTION, "Muse 无法操作这台手机",
                "无障碍已开启但服务未连接，点这里检查设置（可关掉再打开一次）。", Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
            else -> Alerts.cancel(this, Alerts.ID_ATTENTION)
        }
    }

    private fun notifyUpdate(tag: String) {
        val open = PendingIntent.getActivity(this, 2, Intent(this, MainActivity::class.java)
            .putExtra(MainActivity.EXTRA_UPDATE, true), PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val n = builder().setContentTitle("Muse Gadget 有新版 v$tag").setContentText("点这里更新")
            .setSmallIcon(R.drawable.ic_stat_muse).setContentIntent(open).setAutoCancel(true).build()
        try {
            (getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager).notify(Alerts.ID_UPDATE, n)
        } catch (e: Exception) { Log.w(TAG, "notify", e) }
    }

    private fun displayName(): String =
        Settings.Global.getString(contentResolver, "device_name")?.takeIf { it.isNotBlank() }
            ?: "${Build.MANUFACTURER} ${Build.MODEL}"

    override fun onDestroy() {
        stopping = true
        generation += 1
        alive = false
        try { Py.raw("stop") } catch (e: Exception) {}
        try { DeviceExtras.locationClear(this) } catch (e: Exception) {}   // no mock location left pushing
        if (networkRegistered && Build.VERSION.SDK_INT >= 24) try {
            (getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager).unregisterNetworkCallback(network)
        } catch (e: Exception) {}
        networkRegistered = false
        worker?.interrupt()
        monitor?.interrupt()
        releaseWake()
        Alerts.cancel(this, Alerts.ID_ATTENTION)
        // Stopped while the owner still wants it online (not their Stop button): say so.
        if (Prefs.wantRunning(this)) Alerts.restoreNeeded(this)
        super.onDestroy()
    }

    private fun releaseWake() {
        wake?.let { try { if (it.isHeld) it.release() } catch (e: Exception) {} }
        wake = null
    }

    private fun builder(): Notification.Builder = Alerts.builder(this, Alerts.CHANNEL_DAEMON)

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

    /**
     * False when the system refused: ForegroundServiceStartNotAllowedException on 12+, but also a
     * SecurityException (missing FGS type permission), IllegalArgumentException (bad type /
     * notification) or anything else. Those others get one more try with a plain notification and
     * no explicit type (the manifest's), since a service started with startForegroundService that
     * never reaches the foreground is crashed by the system; the caller falls back the same way
     * (restore notification + stop) when that fails too.
     */
    private fun startInForeground(): Boolean {
        val media = mediaTypes()
        if (media != 0) try {
            // camera.* / audio.record from the background need the camera / microphone types;
            // Android 14+ refuses them in some states (started from the background): then without.
            startForeground(Alerts.ID_DAEMON, build(shown.ifEmpty { STATE_CONNECTING }), baseType() or media)
            return true
        } catch (e: Exception) {
            Log.w(TAG, "foreground start with camera/microphone types refused", e)
            if (Build.VERSION.SDK_INT >= 31 && e is android.app.ForegroundServiceStartNotAllowedException) return false
        }
        try {
            val notification = build(shown.ifEmpty { STATE_CONNECTING })
            if (Build.VERSION.SDK_INT >= 29) {
                startForeground(Alerts.ID_DAEMON, notification, baseType())
            } else {
                startForeground(Alerts.ID_DAEMON, notification)
            }
            return true
        } catch (e: Exception) {
            Log.w(TAG, "foreground start refused", e)
            // The background-start refusal will refuse again; only retry the other kinds.
            if (Build.VERSION.SDK_INT >= 31 && e is android.app.ForegroundServiceStartNotAllowedException) return false
        }
        return try {
            val plain = builder().setContentTitle("Muse Gadget")
                .setContentText("正在连接 Muse…").setSmallIcon(R.drawable.ic_stat_muse).setOngoing(true).build()
            if (Build.VERSION.SDK_INT >= 29) startForeground(Alerts.ID_DAEMON, plain, baseType())
            else startForeground(Alerts.ID_DAEMON, plain)
            true
        } catch (e: Exception) {
            Log.w(TAG, "plain foreground start refused too", e)
            false
        }
    }

    /** specialUse on 14+; before that no type of its own (the manifest also lists camera and
     *  microphone, which must not be claimed without their permissions). */
    private fun baseType(): Int =
        if (Build.VERSION.SDK_INT >= 34) ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE
        else ServiceInfo.FOREGROUND_SERVICE_TYPE_NONE

    /** The camera / microphone types the owner has granted (Android 11+ enforces them). */
    private fun mediaTypes(): Int {
        if (Build.VERSION.SDK_INT < 30) return 0
        var types = 0
        if (Media.granted(this, android.Manifest.permission.CAMERA)) types = types or ServiceInfo.FOREGROUND_SERVICE_TYPE_CAMERA
        if (Media.granted(this, android.Manifest.permission.RECORD_AUDIO)) types = types or ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE
        return types
    }

    /**
     * Stop without leaving a startForegroundService() unanswered (the system crashes a service
     * that stops before calling startForeground): one last try with the barest notification,
     * then out of the foreground and stopped. A refusal (background start on 12+) is logged.
     */
    private fun leaveForeground() {
        try {
            val bare = builder().setContentTitle("Muse Gadget").setSmallIcon(R.drawable.ic_stat_muse).build()
            if (Build.VERSION.SDK_INT >= 29) startForeground(Alerts.ID_DAEMON, bare, baseType())
            else startForeground(Alerts.ID_DAEMON, bare)
        } catch (e: Exception) {
            Log.w(TAG, "minimal foreground start refused", e)
        }
        try { stopForeground(STOP_FOREGROUND_REMOVE) } catch (e: Exception) {}
        stopSelf()
    }

    companion object {
        private const val TAG = "DaemonService"
        private const val WAKE_MS = 10 * 60_000L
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
            Intent(c, WatchdogReceiver::class.java).setAction(ACTION_WATCHDOG),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)

        /** The repeating alarm older versions aimed at the exported BootReceiver. */
        private fun legacyWatchdog(c: Context): PendingIntent? = PendingIntent.getBroadcast(c, 0,
            Intent(c, BootReceiver::class.java).setAction(ACTION_WATCHDOG),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_NO_CREATE)

        /** Exact alarms may be scheduled (Android 12+ asks the owner; earlier always yes). */
        fun canExact(c: Context): Boolean = Build.VERSION.SDK_INT < 31 ||
            (c.getSystemService(Context.ALARM_SERVICE) as AlarmManager).canScheduleExactAlarms()

        /**
         * The next watchdog check in 15 min, one-shot (the receiver sets the following one).
         * An exact allow-while-idle alarm lets its receiver start a foreground service on
         * Android 12+; without the exact-alarm permission it is inexact and the start may be
         * refused, which startFromBackground turns into a tap-to-restore notification.
         */
        fun scheduleWatchdog(c: Context) {
            val am = c.getSystemService(Context.ALARM_SERVICE) as AlarmManager
            legacyWatchdog(c)?.let { try { am.cancel(it); it.cancel() } catch (e: Exception) {} }
            val at = SystemClock.elapsedRealtime() + WATCHDOG_MS
            try {
                if (canExact(c)) am.setExactAndAllowWhileIdle(AlarmManager.ELAPSED_REALTIME_WAKEUP, at, watchdog(c))
                else am.setAndAllowWhileIdle(AlarmManager.ELAPSED_REALTIME_WAKEUP, at, watchdog(c))
            } catch (e: SecurityException) {      // exact permission revoked between check and set
                am.setAndAllowWhileIdle(AlarmManager.ELAPSED_REALTIME_WAKEUP, at, watchdog(c))
            }
        }

        fun start(c: Context): Boolean {
            Prefs.setWantRunning(c, true)
            try { scheduleWatchdog(c) } catch (e: Exception) { Log.w(TAG, "watchdog alarm", e) }
            return try {
                val intent = Intent(c, DaemonService::class.java)
                if (Build.VERSION.SDK_INT >= 26) c.startForegroundService(intent) else c.startService(intent)
                true
            } catch (e: Exception) {
                Log.w(TAG, "system blocked foreground-service start", e)
                false
            }
        }

        /** From a receiver: start, and if Android refuses a background start, ask the owner to tap. */
        fun startFromBackground(c: Context) {
            val ok = try {
                val intent = Intent(c, DaemonService::class.java)
                if (Build.VERSION.SDK_INT >= 26) c.startForegroundService(intent) else c.startService(intent)
                true
            } catch (e: Exception) {
                // ForegroundServiceStartNotAllowedException (Android 12+) or IllegalStateException
                // (8-11 background-start limits): the next alarm retries, the owner can tap now.
                Log.w(TAG, "background start refused", e)
                false
            }
            if (!ok) Alerts.restoreNeeded(c)
        }

        /**
         * Stop, wait for the old Python run to end, then start again. Runs on the application
         * context and its own thread, so it finishes even if the screen that asked is closed
         * (rotated, backed out) in between. If Android refuses the start, the owner gets the
         * tap-to-restore notification instead of a daemon that silently stays off.
         */
        fun restart(c: Context, done: ((Boolean) -> Unit)? = null) {
            val app = c.applicationContext
            stop(app)
            Thread({
                val until = SystemClock.elapsedRealtime() + 10_000
                try {
                    Thread.sleep(1500)
                    while (SystemClock.elapsedRealtime() < until &&
                        (try { Py.raw("running")?.toBoolean() == true } catch (e: Exception) { false })) Thread.sleep(300)
                } catch (e: InterruptedException) {}
                android.os.Handler(android.os.Looper.getMainLooper()).post {
                    val ok = try { start(app) } catch (e: Exception) { false }
                    if (!ok) Alerts.restoreNeeded(app)
                    done?.invoke(ok)
                }
            }, "muse-restart").start()
        }

        fun stop(c: Context) {
            Prefs.setWantRunning(c, false)
            val am = c.getSystemService(Context.ALARM_SERVICE) as AlarmManager
            am.cancel(watchdog(c))
            legacyWatchdog(c)?.let { am.cancel(it) }
            Alerts.cancel(c, Alerts.ID_RESTORE)
            c.stopService(Intent(c, DaemonService::class.java))
        }
    }
}
