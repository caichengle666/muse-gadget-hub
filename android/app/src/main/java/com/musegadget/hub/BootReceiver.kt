package com.musegadget.hub

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/** After a reboot or an app update: back online if the owner left it running.
 *  Exported only because the system sends BOOT_COMPLETED / MY_PACKAGE_REPLACED;
 *  the watchdog alarm goes to the private WatchdogReceiver instead. */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        when (intent.action) {
            Intent.ACTION_BOOT_COMPLETED, Intent.ACTION_LOCKED_BOOT_COMPLETED,
            Intent.ACTION_MY_PACKAGE_REPLACED, "android.intent.action.QUICKBOOT_POWERON",
            "com.htc.intent.action.QUICKBOOT_POWERON" -> Unit
            DaemonService.ACTION_WATCHDOG -> Unit     // an alarm set by an older version (cancelled on next start)
            else -> return                            // anything else another app sends is ignored
        }
        if (!Prefs.wantRunning(context)) return
        // The daemon's run() brings back every paired account and the kept triggers (kept.restore).
        try { DaemonService.scheduleWatchdog(context) } catch (e: Exception) {
            android.util.Log.w("BootReceiver", "watchdog alarm", e)  // still start the daemon below
        }
        if (!DaemonService.alive) DaemonService.startFromBackground(context)
    }
}

/** The watchdog alarm (not exported): sets the next one, restarts the daemon if it is gone. */
class WatchdogReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != DaemonService.ACTION_WATCHDOG) return
        if (!Prefs.wantRunning(context)) return
        DaemonService.scheduleWatchdog(context)
        if (!DaemonService.alive) DaemonService.startFromBackground(context)
    }
}
