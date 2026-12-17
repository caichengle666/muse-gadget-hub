package com.musegadget.hub

import android.app.Activity
import android.content.ClipboardManager
import android.content.Context
import android.os.Bundle
import java.util.concurrent.CountDownLatch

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
        result = if (clip != null && clip.itemCount > 0) clip.getItemAt(0).coerceToText(this).toString() else ""
        pending?.countDown()
        pending = null
        finish()
        overridePendingTransition(0, 0)
    }

    companion object {
        @Volatile var pending: CountDownLatch? = null
        @Volatile var result: String? = null
    }
}
