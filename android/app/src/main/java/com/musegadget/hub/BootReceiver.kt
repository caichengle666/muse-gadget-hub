package com.musegadget.hub

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.util.Log

/** After a reboot, an app update, or the watchdog alarm: back online if the owner
 *  left it running and the system has stopped it. */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (!Prefs.wantRunning(context)) return
        if (intent.action == DaemonService.ACTION_WATCHDOG && DaemonService.alive) return
        try {
            DaemonService.start(context)
        } catch (e: Exception) {      // Android 12+ may refuse a background start; the next alarm retries
            Log.w("BootReceiver", "could not start the daemon", e)
        }
    }
}
