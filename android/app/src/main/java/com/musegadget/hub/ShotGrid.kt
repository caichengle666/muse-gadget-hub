package com.musegadget.hub

import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.Rect
import org.json.JSONArray
import org.json.JSONObject

/**
 * screen.capture's overlays. musegadget/grid.py computes both:
 * points (default) - dots labelled with their screen x,y, drawn exactly where the plan says;
 * lines - the older labelled grid, rows A-Z, columns from 1.
 */
object ShotGrid {
    private fun color(hex: String, alpha: Double): Int {
        val rgb = try { java.lang.Long.parseLong(hex.removePrefix("#"), 16).toInt() and 0xFFFFFF } catch (e: NumberFormatException) { 0xFF0080 }
        val a = (alpha.coerceIn(0.0, 1.0) * 255).toInt()
        return (a shl 24) or rgb
    }

    /**
     * Draw a points plan: [style], [points] [[x, y]], [labels] [[left, top, w, h, text]] and
     * [ticks] [[x, y]], all in picture px of a [width] x [height] picture. The only math here is
     * scaling those to this bitmap when the phone shrank the picture below the plan's size.
     */
    fun drawPoints(bitmap: Bitmap, plan: JSONObject) {
        val canvas = Canvas(bitmap)
        val fx = bitmap.width.toDouble() / plan.optDouble("width", bitmap.width.toDouble())
        val fy = bitmap.height.toDouble() / plan.optDouble("height", bitmap.height.toDouble())
        val f = minOf(fx, fy)
        val st = plan.optJSONObject("style") ?: JSONObject()
        val hex = st.optString("color", "#FF0080")
        val alpha = st.optDouble("alpha", 0.9)
        val tickAlpha = st.optDouble("tick_alpha", alpha * 0.55)
        val fill = Paint(Paint.ANTI_ALIAS_FLAG)
        val halo = Paint(Paint.ANTI_ALIAS_FLAG)
        val ticks = plan.optJSONArray("ticks") ?: JSONArray()
        val tick = (st.optDouble("tick_dot", 2.0) * f / 2).toFloat()
        fill.color = color(hex, tickAlpha)
        halo.color = color("#FFFFFF", tickAlpha * 0.8)
        for (i in 0 until ticks.length()) {
            val p = ticks.getJSONArray(i)
            val x = (p.getDouble(0) * fx).toFloat()
            val y = (p.getDouble(1) * fy).toFloat()
            canvas.drawCircle(x, y, tick + 0.6f, halo)
            canvas.drawCircle(x, y, tick, fill)
        }
        val points = plan.optJSONArray("points") ?: JSONArray()
        val r = (st.optDouble("dot", 4.0) * f / 2).toFloat()
        val ring = (st.optDouble("halo", 1.0) * f).toFloat()
        fill.color = color(hex, alpha)
        halo.color = color("#FFFFFF", minOf(1.0, alpha + 0.05))
        for (i in 0 until points.length()) {
            val p = points.getJSONArray(i)
            val x = (p.getDouble(0) * fx).toFloat()
            val y = (p.getDouble(1) * fy).toFloat()
            canvas.drawCircle(x, y, r + ring, halo)
            canvas.drawCircle(x, y, r, fill)
        }
        val labels = plan.optJSONArray("labels") ?: JSONArray()
        val size = (st.optDouble("label_size", 13.0) * f).toFloat().coerceAtLeast(6f)
        val pad = (st.optDouble("label_pad", 3.0) * f).toFloat()
        val text = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = 0xFFFFFFFF.toInt(); textSize = size }
        val back = Paint().apply { color = color("#000000", st.optDouble("label_bg_alpha", 0.6)) }
        val bounds = Rect()
        for (i in 0 until labels.length()) {
            val l = labels.getJSONArray(i)
            val label = l.getString(4)
            text.getTextBounds(label, 0, label.length, bounds)
            val w = maxOf((l.getDouble(2) * f).toFloat(), bounds.width() + 2 * pad)
            val h = (l.getDouble(3) * f).toFloat()
            // A wider real font still stays inside the picture, as grid.py placed it.
            val left = (l.getDouble(0) * fx).toFloat().coerceIn(0f, maxOf(0f, bitmap.width - w))
            val top = (l.getDouble(1) * fy).toFloat().coerceIn(0f, maxOf(0f, bitmap.height - h))
            canvas.drawRect(left, top, left + w, top + h, back)
            canvas.drawText(label, left + pad - bounds.left, top + (h - bounds.height()) / 2f - bounds.top, text)
        }
    }

    /** One capture's overlay from the plan grid.py sent: points, or the older lines grid. */
    fun drawPlan(bitmap: Bitmap, plan: JSONObject, sourceWidth: Int) {
        if (plan.optString("mode") == "points") drawPoints(bitmap, plan)
        else draw(bitmap, plan.getDouble("cell") * bitmap.width / sourceWidth, plan.getInt("cols"), plan.getInt("rows"))
    }

    /** Row label: A..Z, then AA, AB … (grid.py caps rows at 26 today; this keeps labels sane beyond). */
    fun rowLabel(index: Int): String {
        var n = index + 1
        val sb = StringBuilder()
        while (n > 0) {
            val r = (n - 1) % 26
            sb.append('A' + r)
            n = (n - 1) / 26
        }
        return sb.reverse().toString()
    }

    fun draw(bitmap: Bitmap, cell: Double, cols: Int, rows: Int) {
        val canvas = Canvas(bitmap)
        val line = Paint().apply { color = 0x6EFF0060; strokeWidth = 1f }
        for (c in 1 until cols) {
            val x = (c * cell).toFloat()
            canvas.drawLine(x, 0f, x, bitmap.height.toFloat(), line)
        }
        for (r in 1 until rows) {
            val y = (r * cell).toFloat()
            canvas.drawLine(0f, y, bitmap.width.toFloat(), y, line)
        }
        val size = (cell * 0.4).coerceIn(10.0, 16.0).toFloat()
        val text = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = 0xE6FFFFFF.toInt(); textSize = size }
        val back = Paint().apply { color = 0x96000000.toInt() }
        val bounds = Rect()
        fun tag(label: String, cx: Double, cy: Double) {
            text.getTextBounds(label, 0, label.length, bounds)
            val w = bounds.width() + 4f
            val h = size + 2f
            val left = (cx - w / 2).toFloat().coerceIn(0f, maxOf(0f, bitmap.width - w))
            val top = (cy - h / 2).toFloat().coerceIn(0f, maxOf(0f, bitmap.height - h))
            canvas.drawRect(left, top, left + w, top + h, back)
            canvas.drawText(label, left + 2f - bounds.left, top + 1f + size * 0.85f, text)
        }
        for (c in 0 until cols) tag((c + 1).toString(), (c + 0.5) * cell, size / 2.0 + 1)
        for (r in 0 until rows) tag(rowLabel(r), size / 2.0 + 3, maxOf((r + 0.5) * cell, size * 1.8))
    }
}
