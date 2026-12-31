package com.musegadget.hub

import android.content.Context

/** The few settings the app keeps itself (the daemon's live in its state folder). */
object Prefs {
    private fun prefs(c: Context) = c.getSharedPreferences("muse", Context.MODE_PRIVATE)

    fun proxy(c: Context): String = prefs(c).getString("proxy", "") ?: ""
    fun setProxy(c: Context, v: String) = prefs(c).edit().putString("proxy", v).apply()
    /** The owner's own relay domain (host or host:port); empty: the official Muse servers. */
    fun relay(c: Context): String = prefs(c).getString("relay", "") ?: ""
    fun setRelay(c: Context, v: String) = prefs(c).edit().putString("relay", v).apply()

    /** Look: accent index into Palette.accents, and dark / light / system. */
    fun accent(c: Context): Int = prefs(c).getInt("accent", 0)
    fun setAccent(c: Context, v: Int) = prefs(c).edit().putInt("accent", v).apply()
    fun mode(c: Context): String = prefs(c).getString("mode", "dark") ?: "dark"
    fun setMode(c: Context, v: String) = prefs(c).edit().putString("mode", v).apply()

    /** The daemon should run (started by the owner; kept across reboots). */
    fun wantRunning(c: Context): Boolean = prefs(c).getBoolean("run", false)
    fun setWantRunning(c: Context, v: Boolean) = prefs(c).edit().putBoolean("run", v).apply()

    /** When the app last asked GitHub for a newer release (ms). */
    fun lastUpdateCheck(c: Context): Long = prefs(c).getLong("update_check", 0)
    fun setLastUpdateCheck(c: Context, v: Long) = prefs(c).edit().putLong("update_check", v).apply()

    /** Update checks that failed in a row since the last one that worked (backoff). */
    fun updateFailures(c: Context): Int = prefs(c).getInt("update_failures", 0)
    fun setUpdateFailures(c: Context, v: Int) = prefs(c).edit().putInt("update_failures", v).apply()

    /** POST_NOTIFICATIONS was already asked for once on this install (Android 13+). */
    fun askedNotifications(c: Context): Boolean = prefs(c).getBoolean("asked_notifications", false)
    fun setAskedNotifications(c: Context, v: Boolean) = prefs(c).edit().putBoolean("asked_notifications", v).apply()

    /** The camera / microphone permission ("camera" / "microphone") was asked for once on this install. */
    fun askedMedia(c: Context, kind: String): Boolean = prefs(c).getBoolean("asked_${kind}", false)
    fun setAskedMedia(c: Context, kind: String, v: Boolean) = prefs(c).edit().putBoolean("asked_${kind}", v).apply()

    /** The Bluetooth name the phone had before pairing renamed it. */
    fun savedBtName(c: Context): String? = prefs(c).getString("bt_name", null)
    fun setSavedBtName(c: Context, v: String?) = prefs(c).edit().putString("bt_name", v).apply()

    /** Screenshot capture (MediaProjection) was granted once; it does not survive a reboot. */
    fun projectionGranted(c: Context): Boolean = prefs(c).getBoolean("projection_granted", false)
    fun setProjectionGranted(c: Context, v: Boolean) = prefs(c).edit().putBoolean("projection_granted", v).apply()

    /** Why the last in-app update failed, to show once the screen is open (null: nothing to show). */
    fun updateError(c: Context): String? = prefs(c).getString("update_error", null)
    fun setUpdateError(c: Context, v: String?) = prefs(c).edit().putString("update_error", v).apply()
}
