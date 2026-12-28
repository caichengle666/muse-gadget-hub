// Copyright 2026 notef
// Copyright 2026 muse-gadget-hub contributors (label, capture hiding, bridge ops)
// SPDX-License-Identifier: Apache-2.0
//
// The cursor (CursorMotion and its arrow) is adapted from MuseDive for Android
// (https://github.com/notef-neighbor/musedive-android): app/.../a11y/MuseCursor.kt.

package com.musegadget.hub

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.Canvas
import android.graphics.Matrix
import android.graphics.Paint
import android.graphics.Path
import android.graphics.PixelFormat
import android.graphics.RectF
import android.graphics.SweepGradient
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.view.Gravity
import android.view.View
import android.view.WindowManager
import org.json.JSONObject
import java.util.concurrent.atomic.AtomicInteger

internal class CursorMotion(
    val start: Long, private val x0: Float, private val y0: Float,
    val targetX: Float, val targetY: Float, private val travel: Long, val hold: Long,
) {
    private fun progress(now: Long): Float {
        val t = ((now - start).toFloat() / travel.coerceAtLeast(1)).coerceIn(0f, 1f)
        return 1 - (1 - t) * (1 - t) * (1 - t)
    }
    fun x(now: Long) = x0 + (targetX - x0) * progress(now)
    fun y(now: Long) = y0 + (targetY - y0) * progress(now)
    fun opacity(now: Long) = 1f - ((now - start - hold - 480) / 240f).coerceIn(0f, 1f)
}

/**
 * 「Muse 正在操作 · <action>」 while Muse acts: one full-screen accessibility overlay
 * (TYPE_ACCESSIBILITY_OVERLAY: no overlay permission), not touchable, not focusable, hidden from
 * accessibility, with a cursor that flies to a tap and fades. Python (indicator.py) decides when it
 * shows and hides and what the line says (typing: only its length). Every call only posts to the main
 * thread: a gesture never waits for it. A lost token or display is caught: the overlay goes away and
 * [degraded] says why, the command goes on. Screenshots are taken with it hidden ([hiddenForCapture]).
 */
object Indicator {
    /** The overlay's view class: its accessibility events are never taken for a person (HumanInput). */
    const val ROOT_CLASS = "com.musegadget.hub.IndicatorRoot"
    private const val HIDE_SETTLE_MS = 50L

    private val main = Handler(Looper.getMainLooper())
    private var root: IndicatorRoot? = null           // main thread only
    @Volatile private var attached = false
    @Volatile private var wanted = false
    @Volatile internal var heading = ""
    @Volatile internal var line = ""
    @Volatile internal var motion: CursorMotion? = null
    @Volatile var degraded = ""
    private val capturing = AtomicInteger(0)

    /**
     * System.nanoTime() when [hiddenForCapture] hid the overlay, 0 when it is not hidden for one:
     * a screen frame stamped before this may still show the indicator.
     */
    @Volatile var hiddenAtNanos = 0L
        private set

    fun show(title: String, text: String): JSONObject {
        heading = title
        line = text
        wanted = true
        val s = MuseAccessibility.instance
            ?: return JSONObject().put("shown", false).put("degraded", "the accessibility service is off")
        main.post { attach(s) }
        return JSONObject().put("shown", true).put("degraded", degraded)
    }

    fun hide(): JSONObject {
        wanted = false
        main.post { detach() }
        return JSONObject().put("hidden", true).put("degraded", degraded)
    }

    /** The cursor flies to (x, y) and fades; only while the overlay is up. Never waits. */
    fun cursorAt(x: Float, y: Float) {
        if (!wanted) return
        val start = SystemClock.uptimeMillis()
        main.post {
            val r = root ?: return@post
            val old = motion
            motion = CursorMotion(start, old?.x(start) ?: x, old?.y(start) ?: y, x, y, 125, 50)
            r.invalidate()
        }
    }

    /** The service went away: its window token with it. */
    fun serviceGone() {
        main.post { detach() }
    }

    /** Runs [block] (a screenshot) with the overlay hidden, then shows it again. */
    fun <T> hiddenForCapture(block: () -> T): T {
        if (!attached) return block()
        val first = capturing.incrementAndGet() == 1
        try {
            val shown = Bridged.onMain(main) {
                val r = root
                val was = r != null && r.visibility == View.VISIBLE
                r?.visibility = View.INVISIBLE
                was
            }
            // Frames composed before this moment may still show it (the capture fallback keeps
            // a cached frame): ProjectionService waits for one stamped after it.
            if (first && shown) hiddenAtNanos = System.nanoTime()
            Thread.sleep(HIDE_SETTLE_MS)        // a frame without it on screen
            return block()
        } finally {
            if (capturing.decrementAndGet() == 0) {
                hiddenAtNanos = 0L
                main.post { if (capturing.get() == 0) root?.visibility = View.VISIBLE }
            }
        }
    }

    private fun attach(s: MuseAccessibility) {
        if (!wanted || MuseAccessibility.instance !== s) return
        root?.let { it.invalidate(); return }
        val wm = s.getSystemService(Context.WINDOW_SERVICE) as WindowManager
        val view = IndicatorRoot(s)
        if (capturing.get() > 0) view.visibility = View.INVISIBLE
        val flags = WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE or WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
            WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN or WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS
        val params = WindowManager.LayoutParams(WindowManager.LayoutParams.MATCH_PARENT,
            WindowManager.LayoutParams.MATCH_PARENT, WindowManager.LayoutParams.TYPE_ACCESSIBILITY_OVERLAY,
            flags, PixelFormat.TRANSLUCENT).apply {
            gravity = Gravity.TOP or Gravity.START
            title = "Muse indicator"
            if (Build.VERSION.SDK_INT >= 30) {
                setFitInsetsTypes(0)
                layoutInDisplayCutoutMode = WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_ALWAYS
            }
        }
        try {
            wm.addView(view, params)
            root = view
            attached = true
            degraded = ""
        } catch (e: WindowManager.BadTokenException) {
            degraded = "BadToken: ${e.message ?: "the window token is gone"}"
        } catch (e: WindowManager.InvalidDisplayException) {
            degraded = "InvalidDisplay: ${e.message ?: "no display"}"
        } catch (e: SecurityException) {
            degraded = "Security: ${e.message ?: ""}"
        } catch (e: RuntimeException) {
            degraded = "${e.javaClass.simpleName}: ${e.message ?: ""}"
        }
    }

    private fun detach() {
        motion = null
        val view = root ?: return
        root = null
        attached = false
        try {
            (view.context.getSystemService(Context.WINDOW_SERVICE) as WindowManager).removeViewImmediate(view)
        } catch (_: RuntimeException) {}
    }

    internal fun motionDone(m: CursorMotion) {
        main.post { if (motion === m) { motion = null; root?.invalidate() } }
    }
}

/** The overlay's one view: the label at the bottom and the cursor. */
@SuppressLint("ViewConstructor")
class IndicatorRoot(context: Context) : View(context) {
    private val density = resources.displayMetrics.density
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply { strokeJoin = Paint.Join.ROUND }
    private val textPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = 0xFFFFFFFF.toInt()
        textSize = 14f * resources.displayMetrics.scaledDensity
    }
    private val pill = RectF()
    private val origin = IntArray(2)
    private val arrow = Path().apply {
        moveTo(0f, 0f); lineTo(4f, 25f); lineTo(10f, 19f); lineTo(15f, 29f)
        lineTo(20f, 26f); lineTo(15f, 16f); lineTo(24f, 15f); close()
    }

    init {
        importantForAccessibility = IMPORTANT_FOR_ACCESSIBILITY_NO_HIDE_DESCENDANTS
        isFocusable = false
        isClickable = false
    }

    override fun onDraw(canvas: Canvas) {
        drawFrame(canvas)
        drawLabel(canvas)
        val m = Indicator.motion ?: return
        val now = SystemClock.uptimeMillis()
        val alpha = m.opacity(now)
        if (alpha <= 0f) { Indicator.motionDone(m); return }
        getLocationOnScreen(origin)
        canvas.save()
        canvas.translate(-origin[0].toFloat(), -origin[1].toFloat())
        canvas.translate(m.x(now), m.y(now))
        canvas.scale(density, density)
        paint.style = Paint.Style.STROKE
        paint.strokeWidth = 4f
        paint.color = 0xFF321A14.toInt()
        paint.alpha = (125 * alpha).toInt()
        canvas.drawPath(arrow, paint)
        paint.style = Paint.Style.FILL
        paint.color = ACCENT
        paint.alpha = (255 * alpha).toInt()
        canvas.drawPath(arrow, paint)
        canvas.restore()
        postInvalidateOnAnimation()
    }

    private val rainbow = intArrayOf(0xFFFF0000.toInt(), 0xFFFFFF00.toInt(), 0xFF00FF00.toInt(),
        0xFF00FFFF.toInt(), 0xFF0000FF.toInt(), 0xFFFF00FF.toInt(), 0xFFFF0000.toInt())
    private var sweep: SweepGradient? = null
    private val spin = Matrix()

    override fun onSizeChanged(w: Int, h: Int, oldw: Int, oldh: Int) {
        sweep = SweepGradient(w / 2f, h / 2f, rainbow, null)
    }

    /** A rainbow glow along all four edges of the screen, flowing around it (as on Windows). */
    private fun drawFrame(canvas: Canvas) {
        if (Indicator.heading.isEmpty() && Indicator.line.isEmpty()) return
        val shader = sweep ?: SweepGradient(width / 2f, height / 2f, rainbow, null).also { sweep = it }
        val turn = (SystemClock.uptimeMillis() % RAINBOW_PERIOD_MS) * 360f / RAINBOW_PERIOD_MS
        spin.setRotate(turn, width / 2f, height / 2f)
        shader.setLocalMatrix(spin)
        paint.shader = shader
        val solid = 3 * density
        val glow = 18 * density
        val steps = 12
        paint.style = Paint.Style.STROKE
        paint.color = ACCENT
        val w = width.toFloat()
        val h = height.toFloat()
        // the glow: rings from the edge inwards, fading out
        val ring = (glow - solid) / steps
        paint.strokeWidth = ring + 0.5f
        for (i in 0 until steps) {
            val t = 1f - i.toFloat() / steps
            paint.alpha = (230 * t * t).toInt()
            val inset = solid + ring * i + ring / 2
            canvas.drawRect(inset, inset, w - inset, h - inset, paint)
        }
        paint.alpha = 230
        paint.strokeWidth = solid
        canvas.drawRect(solid / 2, solid / 2, w - solid / 2, h - solid / 2, paint)
        paint.shader = null
        paint.style = Paint.Style.FILL
        paint.alpha = 255
        postInvalidateOnAnimation()          // keeps flowing while the overlay is up
    }

    private fun drawLabel(canvas: Canvas) {
        val text = listOf(Indicator.heading, Indicator.line).filter { it.isNotEmpty() }.joinToString(" · ")
        if (text.isEmpty()) return
        val pad = 14 * density
        val maxWidth = width - 4 * pad
        var shown = text
        while (shown.length > 1 && textPaint.measureText(shown) > maxWidth) shown = shown.dropLast(2) + "…"
        val w = textPaint.measureText(shown) + 2.6f * pad
        val h = textPaint.textSize + 1.6f * pad
        val bottom = height - 96 * density
        pill.set((width - w) / 2, bottom - h, (width + w) / 2, bottom)
        paint.style = Paint.Style.FILL
        paint.color = 0xD91C1C1E.toInt()
        canvas.drawRoundRect(pill, h / 2, h / 2, paint)
        paint.color = ACCENT
        canvas.drawCircle(pill.left + pad * 0.9f, pill.centerY(), 4 * density, paint)
        val baseline = pill.centerY() - (textPaint.ascent() + textPaint.descent()) / 2
        canvas.drawText(shown, pill.left + pad * 1.6f, baseline, textPaint)
    }

    private companion object {
        const val ACCENT = 0xFFE5532D.toInt()
        const val RAINBOW_PERIOD_MS = 4000L
    }
}
