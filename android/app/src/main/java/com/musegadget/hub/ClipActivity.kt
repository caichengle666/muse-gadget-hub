package com.musegadget.hub

import android.app.Activity
import android.content.ClipboardManager
import android.content.Context
import android.os.Bundle
import java.util.concurrent.CountDownLatch
import java.util.concurrent.locks.ReentrantLock

/** A see-through screen that reads the clipboard once it has focus, then closes. */
class ClipActivity : Activity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        overridePendingTransition(0, 0)
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (!hasFocus) return
        val cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
        val clip = cm.primaryClip
        val text = if (clip != null && clip.itemCount > 0) clip.getItemAt(0).coerceToText(this).toString() else ""
        // Answer only the read that is waiting (none after its timeout), result first.
        val waiting = pending
        if (waiting != null) {
            result = text
            pending = null
            waiting.countDown()
        }
        finish()
        overridePendingTransition(0, 0)
    }

    companion object {
        /** Held by Phone.clipboardGet for a whole read, so only one caller uses pending/result. */
        val lock = ReentrantLock()
        @Volatile var pending: CountDownLatch? = null
        @Volatile var result: String? = null
    }
}
