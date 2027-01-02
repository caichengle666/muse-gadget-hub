package com.musegadget.hub

import android.graphics.Bitmap
import android.os.Build
import org.json.JSONObject

/**
 * What Python's musegadget.platforms.android.droid calls: one operation by name, JSON in and
 * out. Any failure comes back as {"error": "..."} for the command's result.
 */
object Bridge {
    @JvmStatic
    fun call(op: String, json: String): String {
        val args = try { JSONObject(json) } catch (e: Exception) { JSONObject() }
        val action = op in HumanInput.ACTION_OPS
        if (action) HumanInput.begin()
        val answer = try {
            dispatch(op, args)
        } catch (e: BridgeError) {
            JSONObject().put("error", e.message)
        } catch (e: Exception) {
            JSONObject().put("error", "$op: ${e.javaClass.simpleName}: ${e.message}")
        } finally {
            if (action) HumanInput.end()
        }
        // An action's failure says whether the screen was touched before it (outcome).
        if (action && answer.has("error")) answer.put("acted", HumanInput.actedHere())
        return answer.toString()
    }

    private fun dispatch(op: String, a: JSONObject): JSONObject {
        val app = App.instance
        return when (op) {
            "ping" -> JSONObject()
            "info" -> Phone.info(app)
            "state" -> Phone.state(app)
            "apps" -> Phone.apps(app, a.optString("query", ""))
            "launch" -> Phone.launch(app, a.optString("package", ""), a.optString("name", ""), a.optString("uri", ""))
            "clipboard_get" -> Phone.clipboardGet(app)
            "clipboard_set" -> Phone.clipboardSet(app, a.getString("text"))
            "app_stop" -> DeviceExtras.appStop(app, a.getString("package"))
            "app_uninstall" -> DeviceExtras.appUninstall(app, a.getString("package"))
            "app_install" -> DeviceExtras.appInstall(app, a.getString("path"))
            "install_status" -> DeviceExtras.installStatus(a.getInt("session"))
            "location_set" -> DeviceExtras.locationSet(app, a.getDouble("latitude"), a.getDouble("longitude"),
                a.optDouble("accuracy", 5.0), a.optDouble("altitude", 0.0))
            "location_clear" -> DeviceExtras.locationClear(app)
            "exit_info" -> DeviceExtras.exitInfo(app)
            "windows" -> service().windowsInfo()
            "tree" -> service().nodes.tree(service(), if (a.has("window")) a.getInt("window") else null,
                a.optInt("max_nodes", 300), a.optBoolean("all", false), a.optLong("budget_ms", 20_000L),
                a.optBoolean("keep", true), a.optBoolean("extras", false))
            "find" -> service().nodes.find(service(), a)
            // ui.windows / ui.tree / ui.app_switcher: app, home_screen, lock_screen, app_switcher...
            "front_state" -> FrontState.read(service(), a.optBoolean("cards", false))
            "switcher_open" -> FrontState.open(service(), a.getString("package"))
            "act" -> service().act(a.getInt("ref"), a.getString("action"), a.optString("text", ""),
                a.optBoolean("stale_ok", false))
            "center" -> service().nodes.center(a.getInt("ref"), a.optBoolean("stale_ok", false))
            "gesture" -> service().gesture(a.getJSONArray("strokes"), if (a.has("ref")) a.getInt("ref") else null)
            "fingers" -> service().fingers(a.getJSONArray("fingers"))
            "type" -> service().typeText(a.getString("text"), a.optString("method", "auto"))
            "key" -> service().key(a.getString("key"))
            // Every read of the screen's pixels is taken with the indicator hidden.
            "screenshot" -> Indicator.hiddenForCapture { screenshot(a) }
            "pixels" -> Indicator.hiddenForCapture { pixels(a) }
            "ocr" -> Vision.ocr(a, ::frame)
            "find_image" -> Vision.findImage(a, ::frame)
            "image_size" -> Vision.imageSize(a)
            "events" -> Events.since(a.optLong("after", -1))
            "human" -> HumanInput.state()
            "payment_alert" -> Alerts.paymentApp(app, a.getString("package"))
            "indicator_show" -> Indicator.show(a.optString("title", "Muse 正在操作"), a.optString("text", ""))
            "indicator_hide" -> Indicator.hide()
            // camera.* / audio.record (musegadget/media.py keeps the switches, files and uploads)
            "camera_list" -> Media.list(app)
            "camera_photo" -> Media.photo(app, a)
            "camera_record" -> Media.recordVideo(app, a)
            "audio_record" -> Media.recordAudio(app, a)
            "media_info" -> Media.info(a)
            "video_frames" -> Media.frames(a)
            "ble_notify" -> GadgetBle.notify(a.getJSONArray("packets"))
            "ble_disconnect" -> GadgetBle.disconnect(a.optLong("delay_ms", 0))
            else -> throw BridgeError("unknown operation $op")
        }
    }

    private fun service(): MuseAccessibility = MuseAccessibility.instance
        ?: throw BridgeError("the accessibility service is off: turn on Muse Gadget in Settings > Accessibility")

    private fun screenshot(a: JSONObject): JSONObject {
        val accessibility = MuseAccessibility.instance
        if (accessibility != null) try { return accessibility.screenshot(a) } catch (e: BridgeError) {
            if (ProjectionService.instance == null) throw BridgeError(projectionHint(e))
        }
        if (ProjectionService.instance == null && Build.VERSION.SDK_INT < 30)
            throw BridgeError("screenshots need Android 11+ through accessibility; on this Android " +
                "${Build.VERSION.RELEASE} grant 截图备用 (screen recording) in the Muse Gadget app once")
        return ProjectionService.screenshot(a)
    }

    /** The whole screen for OCR / find_image, with the indicator hidden. */
    private fun frame(what: String): Bitmap = Indicator.hiddenForCapture { rawFrame(what) }

    /** The whole screen as a Bitmap: accessibility (Android 11+), else screen recording. */
    private fun rawFrame(what: String): Bitmap {
        val accessibility = MuseAccessibility.instance
        if (accessibility != null) try { return accessibility.frame(what) } catch (e: BridgeError) {
            if (ProjectionService.instance == null) throw BridgeError(projectionHint(e))
        }
        if (ProjectionService.instance == null && Build.VERSION.SDK_INT < 30)
            throw BridgeError("$what needs a screenshot: Android 11+ through accessibility; on this Android " +
                "${Build.VERSION.RELEASE} grant 截图备用 (screen recording) in the Muse Gadget app once")
        return ProjectionService.frame()
    }

    private fun projectionHint(e: BridgeError): String =
        if (Build.VERSION.SDK_INT < 30) "${e.message}; on this device grant 截图备用 (screen recording) in the Muse Gadget app"
        else e.message ?: "screenshot failed"

    private fun pixels(a: JSONObject): JSONObject {
        val accessibility = MuseAccessibility.instance
        if (accessibility != null) try { return accessibility.pixels(a) } catch (e: BridgeError) {
            if (ProjectionService.instance == null) throw e
        }
        return ProjectionService.pixels(a)
    }
}

class BridgeError(message: String) : Exception(message)
