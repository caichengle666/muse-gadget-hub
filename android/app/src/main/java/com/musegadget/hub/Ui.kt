package com.musegadget.hub

import android.content.Context
import android.content.res.ColorStateList
import android.content.res.Configuration
import android.graphics.Typeface
import android.graphics.drawable.Drawable
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.RippleDrawable
import android.graphics.drawable.StateListDrawable
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView

/** The app's look: cards, one accent the owner picks, dark or light, coloured status dots. */
object Palette {
    /** Name, the two accent colours, the header's two colours. */
    class Accent(val name: String, val a: Int, val b: Int, val headA: Int, val headB: Int)

    val accents = listOf(
        Accent("紫", 0xFF6366F1.toInt(), 0xFFA855F7.toInt(), 0xFF312E81.toInt(), 0xFF581C87.toInt()),
        Accent("蓝", 0xFF3B82F6.toInt(), 0xFF06B6D4.toInt(), 0xFF1E3A8A.toInt(), 0xFF155E75.toInt()),
        Accent("粉", 0xFFEC4899.toInt(), 0xFFF43F5E.toInt(), 0xFF831843.toInt(), 0xFF881337.toInt()),
        Accent("红", 0xFFEF4444.toInt(), 0xFFF97316.toInt(), 0xFF7F1D1D.toInt(), 0xFF7C2D12.toInt()),
        Accent("橙", 0xFFF97316.toInt(), 0xFFF59E0B.toInt(), 0xFF7C2D12.toInt(), 0xFF78350F.toInt()),
        Accent("绿", 0xFF22C55E.toInt(), 0xFF14B8A6.toInt(), 0xFF14532D.toInt(), 0xFF134E4A.toInt()),
        Accent("棕", 0xFFA07856.toInt(), 0xFFC49A6C.toInt(), 0xFF3F2E22.toInt(), 0xFF5C4433.toInt()),
        Accent("石墨", 0xFF64748B.toInt(), 0xFF94A3B8.toInt(), 0xFF1E293B.toInt(), 0xFF334155.toInt()),
    )
    val modes = listOf("dark" to "深色", "light" to "浅色", "system" to "跟随系统")

    var dark = true
    var accent = accents[0]
    var BG = 0; var CARD = 0; var FIELD = 0; var LINE = 0; var TEXT = 0; var SUB = 0; var HINT = 0; var MONO = 0
    val ACCENT get() = accent.a
    val ACCENT2 get() = accent.b
    const val ON_HEAD = 0xFFFFFFFF.toInt()
    const val ON_HEAD_SUB = 0xCCFFFFFF.toInt()
    const val CYAN = 0xFF22D3EE.toInt()
    const val OK = 0xFF22C55E.toInt()
    const val WARN = 0xFFF59E0B.toInt()
    const val BAD = 0xFFEF4444.toInt()

    /** Load the owner's choice; call before building any view. */
    fun load(c: Context) {
        accent = accents.getOrElse(Prefs.accent(c)) { accents[0] }
        dark = when (Prefs.mode(c)) {
            "light" -> false
            "system" -> (c.resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK) != Configuration.UI_MODE_NIGHT_NO
            else -> true
        }
        if (dark) {
            BG = 0xFF0D0F14.toInt(); CARD = 0xFF171A21.toInt(); FIELD = 0xFF10131A.toInt(); LINE = 0xFF262B35.toInt()
            TEXT = 0xFFF1F2F5.toInt(); SUB = 0xFF8E95A3.toInt(); HINT = 0xFF5B6170.toInt(); MONO = 0xFFB4BAC6.toInt()
        } else {
            BG = 0xFFF3F4F7.toInt(); CARD = 0xFFFFFFFF.toInt(); FIELD = 0xFFF1F2F6.toInt(); LINE = 0xFFE2E5EB.toInt()
            TEXT = 0xFF14161B.toInt(); SUB = 0xFF6B7280.toInt(); HINT = 0xFFA0A6B1.toInt(); MONO = 0xFF374151.toInt()
        }
    }
}

/** Small view builders so screens read as layout, not boilerplate. */
class Ui(private val c: Context) {
    fun dp(v: Number) = (v.toFloat() * c.resources.displayMetrics.density).toInt()

    fun round(color: Int, radius: Number, stroke: Int? = null, strokeWidth: Number = 1) = GradientDrawable().apply {
        setColor(color); cornerRadius = dp(radius).toFloat()
        if (stroke != null) setStroke(dp(strokeWidth), stroke)
    }

    /**
     * D-pad / TV remote: the view takes focus and shows a ring while focused (a foreground,
     * so backgrounds swapped later by status updates keep it). [ring] defaults to the accent.
     */
    fun <T : View> focus(v: T, radius: Number = 14, ring: Int = Palette.ACCENT): T = v.apply {
        isFocusable = true
        foreground = StateListDrawable().apply {
            addState(intArrayOf(android.R.attr.state_focused), round(0, radius, ring, 2.5f))
            addState(intArrayOf(), round(0, radius))
        }
    }

    /** A tappable row or chip: clickable, focusable with a ring, runs [action]. */
    fun <T : View> clickable(v: T, radius: Number = 12, ring: Int = Palette.ACCENT, action: () -> Unit): T =
        focus(v, radius, ring).apply { isClickable = true; setOnClickListener { action() } }

    /** A small rounded chip (section jumps, quick actions). */
    fun chip(t: String, action: () -> Unit) = clickable(text(t, 13f, Palette.TEXT, true).apply {
        gravity = Gravity.CENTER; maxLines = 1
        background = ripple(round(Palette.FIELD, 99, Palette.LINE))
        setPadding(dp(14), dp(8), dp(14), dp(8))
    }, 99, action = action)

    fun gradient(radius: Number, vararg colors: Int) =
        GradientDrawable(GradientDrawable.Orientation.TL_BR, colors).apply { cornerRadius = dp(radius).toFloat() }

    fun ripple(bg: Drawable, mask: Drawable = bg) =
        RippleDrawable(ColorStateList.valueOf(if (Palette.dark) 0x33FFFFFF else 0x22000000), bg, mask)

    fun column(padding: Int = 0) = LinearLayout(c).apply {
        orientation = LinearLayout.VERTICAL; setPadding(padding, padding, padding, padding)
    }

    fun row() = LinearLayout(c).apply { orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL }

    fun text(t: CharSequence = "", size: Float = 14f, color: Int = Palette.TEXT, bold: Boolean = false) = TextView(c).apply {
        text = t; textSize = size; setTextColor(color); setLineSpacing(0f, 1.15f)
        if (bold) typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
    }

    /** A card with a numbered badge and a title; returns the card's body. */
    fun card(parent: LinearLayout, step: String?, title: String, subtitle: String? = null): LinearLayout {
        val card = column(dp(18)).apply { background = round(Palette.CARD, 20, Palette.LINE) }
        val head = row()
        if (step != null) head.addView(text(step, 13f, Palette.TEXT, true).apply {
            gravity = Gravity.CENTER; background = gradient(9, Palette.ACCENT, Palette.ACCENT2)
        }, LinearLayout.LayoutParams(dp(26), dp(26)).apply { marginEnd = dp(10) })
        head.addView(text(title, 17f, Palette.TEXT, true))
        card.addView(head)
        if (subtitle != null) card.addView(text(subtitle, 13f, Palette.SUB).apply { setPadding(0, dp(6), 0, 0) })
        parent.addView(card, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = dp(14) })
        return card
    }

    fun primary(t: String, action: () -> Unit) = button(t, Palette.ON_HEAD, ripple(gradient(14, Palette.ACCENT, Palette.ACCENT2)), action)

    fun secondary(t: String, action: () -> Unit) =
        button(t, Palette.TEXT, ripple(round(Palette.FIELD, 14, Palette.LINE)), action)

    fun flat(t: String, color: Int, action: () -> Unit) =
        button(t, color, ripple(round(0, 14), round(Palette.FIELD, 14)), action)

    private fun button(t: String, color: Int, bg: Drawable, action: () -> Unit) = text(t, 15f, color, true).apply {
        gravity = Gravity.CENTER; background = bg; isClickable = true
        setPadding(dp(16), dp(13), dp(16), dp(13)); setOnClickListener { action() }
        focus(this, 14)
    }

    fun field(hint: String, password: Boolean = false) = EditText(c).apply {
        this.hint = hint; textSize = 15f; setTextColor(Palette.TEXT); setHintTextColor(Palette.HINT)
        background = StateListDrawable().apply {
            addState(intArrayOf(android.R.attr.state_focused), round(Palette.FIELD, 14, Palette.ACCENT, 2))
            addState(intArrayOf(), round(Palette.FIELD, 14, Palette.LINE))
        }
        setPadding(dp(14), dp(13), dp(14), dp(13))
        isSingleLine = true
        inputType = if (password) InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
        else InputType.TYPE_CLASS_TEXT
    }

    fun dot(color: Int) = View(c).apply { background = round(color, 99) }

    /** Adds a view full width with a gap above it. */
    fun add(parent: LinearLayout, v: View, gap: Int = 10) =
        parent.addView(v, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = dp(gap) })
}
