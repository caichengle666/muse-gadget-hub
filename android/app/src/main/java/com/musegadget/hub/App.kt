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
        installCrashNote(stateDir(this))
        // A simulated location lives only as long as the process that re-sends it: one a crash
        // or a kill left behind (test providers still enabled) is taken away at start.
        runCatching { DeviceExtras.locationClear(this) }
        if (!Python.isStarted()) Python.start(AndroidPlatform(this))
        // On the main thread, so it must stay quick: the proxy pool is loaded but not timed
        // (that is network work, seconds with several proxies); the daemon's run picks one.
        // Relay not set in the app: null keeps relay.txt in the state dir (as before 0.2.18).
        Py.call("setup", stateDir(this).absolutePath, Prefs.proxy(this), Prefs.relay(this).ifEmpty { null }, false)
        // Time the proxies off the main thread, so pairing / update checks before the
        // daemon runs use the fastest one too (setup above only loaded the pool).
        Thread({ runCatching { Py.call("pick_proxy") } }, "mg-pick-proxy").start()
    }

    companion object {
        lateinit var instance: App
            private set

        /** Activities of this app now resumed (on screen); main thread only writes it. */
        @Volatile private var resumed = 0

        /** One of our screens is in front, so starting an activity is not a background launch. */
        val foreground: Boolean get() = resumed > 0

        fun stateDir(context: Context): File = File(context.filesDir, "state")

        /**
         * Before an uncaught JVM exception ends the process, note only its type and where it was
         * thrown (file:line in method, never its message) in jvm-crash.json; the daemon's next run
         * reports it to Muse once (musegadget/crashreport.py). Then Android's own handler runs.
         */
        private fun installCrashNote(dir: File) {
            val previous = Thread.getDefaultUncaughtExceptionHandler()
            Thread.setDefaultUncaughtExceptionHandler { thread, error ->
                try {
                    val frame = error.stackTrace.firstOrNull()
                    val note = JSONObject().put("cause", error.javaClass.simpleName.ifEmpty { "Throwable" }.take(47))
                    if (frame != null) note.put("detail", "${frame.fileName ?: "?"}:${frame.lineNumber} in ${frame.methodName}".take(95))
                    dir.mkdirs()
                    val tmp = File(dir, "jvm-crash.json.tmp")
                    tmp.writeText(note.toString())
                    tmp.renameTo(File(dir, "jvm-crash.json"))
                } catch (_: Throwable) {
                }
                previous?.uncaughtException(thread, error)
            }
        }
    }
}

/** Calls into musegadget.platforms.android.droidapp; answers come back as JSON. */
object Py {
    private val module: PyObject by lazy { Python.getInstance().getModule("musegadget.platforms.android.droidapp") }
    private val json: PyObject by lazy { Python.getInstance().getModule("json") }

    fun raw(name: String, vararg args: Any?): PyObject? = module.callAttr(name, *args)

    fun call(name: String, vararg args: Any?): JSONObject {
        val text = json.callAttr("dumps", raw(name, *args)).toString()
        return if (text.startsWith("{")) JSONObject(text) else JSONObject().put("value", text)
    }

    fun list(name: String, vararg args: Any?): JSONArray =
        JSONArray(json.callAttr("dumps", raw(name, *args)).toString())
}
