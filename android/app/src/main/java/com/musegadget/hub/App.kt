package com.musegadget.hub

import android.app.Application
import android.content.Context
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
        if (!Python.isStarted()) Python.start(AndroidPlatform(this))
        Py.call("setup", stateDir(this).absolutePath, Prefs.proxy(this))
    }

    companion object {
        lateinit var instance: App
            private set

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
