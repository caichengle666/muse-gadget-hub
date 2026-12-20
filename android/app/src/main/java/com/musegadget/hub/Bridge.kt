package com.musegadget.hub

import org.json.JSONObject

/**
 * What Python's musegadget.droid calls: one operation by name, JSON in and
 * out. Any failure comes back as {"error": "..."} for the command's result.
 */
object Bridge {
    @JvmStatic
    fun call(op: String, json: String): String {
        val args = try { JSONObject(json) } catch (e: Exception) { JSONObject() }
        val answer = try {
            dispatch(op, args)
        } catch (e: BridgeError) {
            JSONObject().put("error", e.message)
        } catch (e: Exception) {
            JSONObject().put("error", "$op: ${e.javaClass.simpleName}: ${e.message}")
        }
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
            "windows" -> service().windowsInfo()
            "tree" -> service().nodes.tree(service(), if (a.has("window")) a.getInt("window") else null,
                a.optInt("max_nodes", 300), a.optBoolean("all", false))
            "find" -> service().nodes.find(service(), a)
            "act" -> service().act(a.getInt("ref"), a.getString("action"), a.optString("text", ""),
                a.optBoolean("stale_ok", false))
            "center" -> service().nodes.center(a.getInt("ref"), a.optBoolean("stale_ok", false))
            "gesture" -> service().gesture(a.getJSONArray("strokes"))
            "type" -> service().typeText(a.getString("text"))
            "key" -> service().key(a.getString("key"))
            "screenshot" -> screenshot(a)
            "pixels" -> pixels(a)
            "events" -> Events.since(a.optLong("after", -1))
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
            if (ProjectionService.instance == null) throw e
        }
        return ProjectionService.screenshot(a)
    }

    private fun pixels(a: JSONObject): JSONObject {
        val accessibility = MuseAccessibility.instance
        if (accessibility != null) try { return accessibility.pixels(a) } catch (e: BridgeError) {
            if (ProjectionService.instance == null) throw e
        }
        return ProjectionService.pixels(a)
    }
}

class BridgeError(message: String) : Exception(message)
