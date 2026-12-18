package com.musegadget.hub

import android.content.Context

/** The few settings the app keeps itself (the daemon's live in its state folder). */
object Prefs {
    private fun prefs(c: Context) = c.getSharedPreferences("muse", Context.MODE_PRIVATE)

    fun proxy(c: Context): String = prefs(c).getString("proxy", "") ?: ""
    fun setProxy(c: Context, v: String) = prefs(c).edit().putString("proxy", v).apply()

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

    /** The Bluetooth name the phone had before pairing renamed it. */
    fun savedBtName(c: Context): String? = prefs(c).getString("bt_name", null)
    fun setSavedBtName(c: Context, v: String?) = prefs(c).edit().putString("bt_name", v).apply()
}
