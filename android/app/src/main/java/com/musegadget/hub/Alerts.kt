package com.musegadget.hub

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.provider.Settings

/**
 * Notification channels and the alerts that need the owner. The ongoing
 * "connected" notification stays on a quiet channel; anything the owner must
 * act on (accessibility off, the service stopped, an install to confirm) goes
 * on a separate high-importance channel so it pops up and is not buried.
 */
object Alerts {
    const val CHANNEL_DAEMON = "daemon"
    const val CHANNEL_ATTENTION = "attention"

    const val ID_DAEMON = 1
    const val ID_UPDATE = 2
    const val ID_PROJECTION = 3          // used by ProjectionService
    const val ID_INSTALL = 5
    const val ID_ATTENTION = 6
    const val ID_RESTORE = 7
    const val ID_PAYMENT = 8

    private fun manager(c: Context) = c.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager

    fun ensureChannels(c: Context) {
        if (Build.VERSION.SDK_INT < 26) return
        val m = manager(c)
        m.createNotificationChannel(NotificationChannel(CHANNEL_DAEMON, "Muse 连接", NotificationManager.IMPORTANCE_LOW))
        m.createNotificationChannel(NotificationChannel(CHANNEL_ATTENTION, "需要处理的提醒",
            NotificationManager.IMPORTANCE_HIGH).apply {
            description = "无障碍被关闭、后台服务停止、更新待确认等需要你操作的情况"
        })
    }

    fun builder(c: Context, channel: String): Notification.Builder {
        ensureChannels(c)
        @Suppress("DEPRECATION")
        val b = if (Build.VERSION.SDK_INT >= 26) Notification.Builder(c, channel) else Notification.Builder(c)
        if (Build.VERSION.SDK_INT < 26 && channel == CHANNEL_ATTENTION) {
            @Suppress("DEPRECATION") b.setPriority(Notification.PRIORITY_HIGH)
            @Suppress("DEPRECATION") b.setDefaults(Notification.DEFAULT_ALL)
        }
        return b.setSmallIcon(R.drawable.ic_stat_muse)
    }

    /** A high-priority alert; tapping it opens [target]. */
    fun attention(c: Context, id: Int, title: String, text: String, target: Intent,
                  action: Pair<String, Intent>? = null) {
        val open = PendingIntent.getActivity(c, id, target.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val b = builder(c, CHANNEL_ATTENTION).setContentTitle(title).setContentText(text)
            .setStyle(Notification.BigTextStyle().bigText(text))
            .setContentIntent(open).setAutoCancel(true)
        if (Build.VERSION.SDK_INT >= 21) b.setCategory(Notification.CATEGORY_ERROR)
        action?.let { (label, intent) ->
            val pi = PendingIntent.getActivity(c, id + 100, intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
            @Suppress("DEPRECATION") b.addAction(Notification.Action.Builder(null, label, pi).build())
        }
        try { manager(c).notify(id, b.build()) } catch (_: Exception) {}   // POST_NOTIFICATIONS denied
    }

    fun cancel(c: Context, id: Int) {
        try { manager(c).cancel(id) } catch (_: Exception) {}
    }

    /** The daemon could not be brought back from the background: the owner taps to restore it. */
    fun restoreNeeded(c: Context) {
        val battery = Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:${c.packageName}"))
        val unrestricted = try {
            (c.getSystemService(Context.POWER_SERVICE) as android.os.PowerManager).isIgnoringBatteryOptimizations(c.packageName)
        } catch (_: Exception) { true }
        attention(c, ID_RESTORE, "Muse Gadget 后台服务已停止",
            "系统不允许在后台自动恢复。点这里打开 App 立即恢复；" +
                (if (unrestricted) "并在厂商设置里允许自启动 / 后台运行，可减少再次中断。"
                 else "建议把电池设为“不受限制”，并允许自启动，可减少再次中断。"),
            Intent(c, MainActivity::class.java),
            if (unrestricted) null else "电池不受限制" to battery)
    }

    /** A payment app (拦截规则 payment_apps) is on screen while Muse works: the owner should
     *  know (after MuseDive for Android's PaymentStop; nothing is refused). Tapping opens the rules. */
    fun paymentApp(c: Context, pkg: String): org.json.JSONObject {
        val label = try {
            c.packageManager.getApplicationLabel(c.packageManager.getApplicationInfo(pkg, 0)).toString()
        } catch (_: Exception) { pkg }
        attention(c, ID_PAYMENT, "Muse 正在操作支付 App",
            "屏幕上出现了「$label」。Muse 正在操作这台手机；如不是你的本意，可在拦截规则里暂停 Muse 或禁止这个 App。",
            Intent(c, RulesActivity::class.java))
        return org.json.JSONObject().put("shown", notificationsEnabled(c))
    }

    /** Notifications are off: the owner would miss every alert above. */
    fun notificationsEnabled(c: Context): Boolean = try {
        manager(c).areNotificationsEnabled()
    } catch (_: Exception) { true }
}
