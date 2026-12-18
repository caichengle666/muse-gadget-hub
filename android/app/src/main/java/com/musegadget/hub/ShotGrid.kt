package com.musegadget.hub

import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.Rect

/** screen.capture's labelled grid (musegadget/grid.py sizes it): rows A-Z, columns from 1. */
object ShotGrid {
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
        for (r in 0 until rows) tag(('A' + r).toString(), size / 2.0 + 3, maxOf((r + 0.5) * cell, size * 1.8))
    }
}
