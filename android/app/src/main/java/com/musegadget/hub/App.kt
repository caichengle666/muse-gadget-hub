package com.musegadget.hub

import android.app.Activity
import android.app.Application
import android.content.Context
import android.os.Bundle
import com.chaquo.python.PyObject
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

/** Starts Python once and points the daemon at the app's state folder. */
class App : Application() {
    override fun onCreate() {
        super.onCreate()
        instance = this
        registerActivityLifecycleCallbacks(object : ActivityLifecycleCallbacks {
            override fun onActivityResumed(a: Activity) { resumed += 1 }
            override fun onActivityPaused(a: Activity) { resumed = (resumed - 1).coerceAtLeast(0) }
            override fun onActivityCreated(a: Activity, b: Bundle?) {}
            override fun onActivityStarted(a: Activity) {}
            override fun onActivityStopped(a: Activity) {}
            override fun onActivitySaveInstanceState(a: Activity, b: Bundle) {}
            override fun onActivityDestroyed(a: Activity) {}
        })
        if (!Python.isStarted()) Python.start(AndroidPlatform(this))
        Py.call("setup", stateDir(this).absolutePath, Prefs.proxy(this), Prefs.relay(this))
    }

    companion object {
        lateinit var instance: App
            private set

        /** Activities of this app now resumed (on screen); main thread only writes it. */
        @Volatile private var resumed = 0

        /** One of our screens is in front, so starting an activity is not a background launch. */
        val foreground: Boolean get() = resumed > 0

        fun stateDir(context: Context): File = File(context.filesDir, "state")
    }
}

/** Calls into musegadget.droidapp; answers come back as JSON. */
object Py {
    private val module: PyObject by lazy { Python.getInstance().getModule("musegadget.droidapp") }
    private val json: PyObject by lazy { Python.getInstance().getModule("json") }

    fun raw(name: String, vararg args: Any?): PyObject? = module.callAttr(name, *args)

    fun call(name: String, vararg args: Any?): JSONObject {
        val text = json.callAttr("dumps", raw(name, *args)).toString()
        return if (text.startsWith("{")) JSONObject(text) else JSONObject().put("value", text)
    }

    fun list(name: String, vararg args: Any?): JSONArray =
        JSONArray(json.callAttr("dumps", raw(name, *args)).toString())
}
