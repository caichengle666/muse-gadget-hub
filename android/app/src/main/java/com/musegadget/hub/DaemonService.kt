package com.musegadget.hub

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import android.provider.Settings
import android.util.Log

/**
 * Keeps the daemon (droidapp.run) connected in the background, with a
 * notification, a partial wake lock, and a restart after a failure.
 */
class DaemonService : Service() {
    @Volatile private var stopping = false
    private var worker: Thread? = null
    private var wake: PowerManager.WakeLock? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            stopSelf()
            return START_NOT_STICKY
        }
        startInForeground()
        if (worker?.isAlive != true) {
            stopping = false
            wake = (getSystemService(Context.POWER_SERVICE) as PowerManager)
                .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "musegadget:daemon").apply { acquire() }
            worker = Thread({ loop() }, "muse-daemon").also { it.start() }
        }
        return START_STICKY
    }

    private fun loop() {
        var delay = 5_000L
        while (!stopping) {
            val started = System.currentTimeMillis()
            try {
                val result = Py.call("run", displayName())
                if (result.has("error")) {
                    Log.w(TAG, "daemon: ${result.getString("error")}")
                    if (result.getString("error") == "not paired") break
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

    private fun displayName(): String =
        Settings.Global.getString(contentResolver, "device_name")?.takeIf { it.isNotBlank() }
            ?: "${Build.MANUFACTURER} ${Build.MODEL}"

    override fun onDestroy() {
        stopping = true
        try { Py.raw("stop") } catch (e: Exception) {}
        worker?.interrupt()
        wake?.let { if (it.isHeld) it.release() }
        super.onDestroy()
    }

    private fun startInForeground() {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        if (Build.VERSION.SDK_INT >= 26) {
            nm.createNotificationChannel(NotificationChannel(CHANNEL, "Muse 连接", NotificationManager.IMPORTANCE_LOW))
        }
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE)
        val builder = if (Build.VERSION.SDK_INT >= 26) Notification.Builder(this, CHANNEL)
        else @Suppress("DEPRECATION") Notification.Builder(this)
        val notification = builder.setContentTitle("Muse Gadget 在线")
            .setContentText("你的 Muse 可以操作这台手机")
            .setSmallIcon(android.R.drawable.stat_sys_data_bluetooth)
            .setContentIntent(open).setOngoing(true).build()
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

        fun start(c: Context) {
            Prefs.setWantRunning(c, true)
            val intent = Intent(c, DaemonService::class.java)
            if (Build.VERSION.SDK_INT >= 26) c.startForegroundService(intent) else c.startService(intent)
        }

        fun stop(c: Context) {
            Prefs.setWantRunning(c, false)
            c.stopService(Intent(c, DaemonService::class.java))
        }
    }
}
