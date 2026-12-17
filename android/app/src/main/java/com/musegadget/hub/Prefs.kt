package com.musegadget.hub

import android.content.Context

/** The few settings the app keeps itself (the daemon's live in its state folder). */
object Prefs {
    private fun prefs(c: Context) = c.getSharedPreferences("muse", Context.MODE_PRIVATE)

    fun proxy(c: Context): String = prefs(c).getString("proxy", "") ?: ""
    fun setProxy(c: Context, v: String) = prefs(c).edit().putString("proxy", v).apply()

    /** The daemon should run (started by the owner; kept across reboots). */
    fun wantRunning(c: Context): Boolean = prefs(c).getBoolean("run", false)
    fun setWantRunning(c: Context, v: Boolean) = prefs(c).edit().putBoolean("run", v).apply()

    /** The Bluetooth name the phone had before pairing renamed it. */
    fun savedBtName(c: Context): String? = prefs(c).getString("bt_name", null)
    fun setSavedBtName(c: Context, v: String?) = prefs(c).edit().putString("bt_name", v).apply()
}
