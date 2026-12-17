package com.musegadget.hub

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/** After a reboot or an app update, go back online if the owner left it running. */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (Prefs.wantRunning(context)) DaemonService.start(context)
    }
}
