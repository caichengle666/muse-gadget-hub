// Copyright 2026 notef
// Copyright 2026 muse-gadget-hub contributors (adapted: bridge JSON, focus wait, clipboard restore)
// SPDX-License-Identifier: Apache-2.0
//
// Adapted from MuseDive for Android (https://github.com/notef-neighbor/musedive-android):
// app/.../a11y/TextEntry.kt and core/.../command/TextTyper.kt, TextInsert.kt.

package com.musegadget.hub

import android.accessibilityservice.AccessibilityService
import android.content.ClipData
import android.content.ClipDescription
import android.content.ClipboardManager
import android.content.Context
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.PersistableBundle
import android.os.SystemClock
import android.view.KeyEvent
import android.view.accessibility.AccessibilityNodeInfo
import org.json.JSONObject

/**
 * Text into the focused field, three ways in order (method "auto"):
 *  1. set_text: the field's whole value, set through accessibility (undone exactly when it does
 *     not read back);
 *  2. paste: through the clipboard (the clip marked sensitive, the user's clip put back after);
 *  3. ime: the accessibility input method's commitText (Android 13+, flagInputMethodEditor).
 * Each is read back. A paste or ime commit that does not read back is not followed by another
 * method (the text may be in the field already: a second try could type it twice). A filled
 * password field reads as its mask, so set_text (which rewrites the whole value) is skipped there.
 */
class TextEntry(private val service: AccessibilityService, private val main: Handler) {

    class Field(val node: AccessibilityNodeInfo, val text: String, val start: Int, val end: Int,
                val password: Boolean)

    private class Edit(val value: String, val caret: Int)

    /** The editable field with input focus; after a tap focus can take a moment to land, so
     *  this polls briefly ([waitMs]). Part of typing itself, not a wait after an action. */
    fun focused(waitMs: Long = FOCUS_WAIT_MS): Field? {
        val until = SystemClock.uptimeMillis() + waitMs
        while (true) {
            service.findFocus(AccessibilityNodeInfo.FOCUS_INPUT)?.takeIf { it.isEditable }?.let { return field(it) }
            if (SystemClock.uptimeMillis() >= until) return null
            Thread.sleep(POLL_MS)
        }
    }

    fun reread(f: Field): Field? = if (f.node.refresh()) field(f.node) else null

    /** Types [text]; [method] is auto, set_text, paste or ime. */
    fun type(start: Field, text: String, method: String): JSONObject {
        val ime = Build.VERSION.SDK_INT >= 33
        val methods = when (method.ifEmpty { "auto" }) {
            "auto" -> if (ime) listOf(SET_TEXT, PASTE, IME) else listOf(SET_TEXT, PASTE)
            SET_TEXT -> listOf(SET_TEXT)
            PASTE -> listOf(PASTE)
            IME -> if (ime) listOf(IME) else throw BridgeError("method ime needs Android 13+")
            else -> throw BridgeError("method must be auto, set_text, paste or ime")
        }
        var field = start
        var applied: String? = null
        var masked = false
        for (m in methods) {
            if (m == SET_TEXT && field.password && field.text.isNotEmpty()) { masked = true; continue }
            val edit = insert(field, text)
            HumanInput.markActed()
            val ok = when (m) {
                SET_TEXT -> setText(field.node, edit.value, edit.caret)
                PASTE -> paste(field, text)
                else -> imeCommit(text)
            }
            if (!ok) continue
            applied = m
            val after = readBack(field, m, edit, text)
            if (after != null && committed(m, edit, text, after)) return result(text, m, true, null, masked)
            // Only set_text can be undone exactly; after a paste or an input-method commit
            // another method could type the text a second time.
            if (m != SET_TEXT || field.password) return result(text, m, false, "verify", masked)
            setText(field.node, field.text, field.end.coerceIn(0, field.text.length))
            field = reread(field) ?: return result(text, m, false, "verify", masked)
        }
        if (applied == null) {
            HumanInput.clearActed()     // no method took it: the field is as it was
            throw BridgeError("the field did not take the text" +
                if (masked) " (a filled password field: set_text skipped, paste refused)" else "")
        }
        return result(text, applied, false, "verify", masked)
    }

    private fun result(text: String, method: String, verified: Boolean, stage: String?, masked: Boolean): JSONObject {
        val o = JSONObject().put("typed", text.length).put("chars", Graphemes.count(text))
            .put("method", method).put("verified", verified)
        if (stage != null) o.put("stage", stage)
        if (masked) o.put("password_kept", true)
        return o
    }

    /** The Enter of the focused field: its own IME action (Send, Search, Next…), else an Enter
     *  key through the accessibility input method (Android 13+). */
    fun enter(f: Field): String {
        if (Build.VERSION.SDK_INT >= 30) {
            val id = AccessibilityNodeInfo.AccessibilityAction.ACTION_IME_ENTER.id
            f.node.refresh()
            if (f.node.actionList.any { it.id == id }) {
                HumanInput.markActed()
                if (f.node.performAction(id)) return "ime_enter_action"
            }
        }
        if (Build.VERSION.SDK_INT >= 33) {
            val ic = service.inputMethod?.currentInputConnection
            if (ic != null) {
                HumanInput.markActed()
                ic.sendKeyEvent(KeyEvent(KeyEvent.ACTION_DOWN, KeyEvent.KEYCODE_ENTER))
                ic.sendKeyEvent(KeyEvent(KeyEvent.ACTION_UP, KeyEvent.KEYCODE_ENTER))
                return "ime_key"
            }
        }
        if (Build.VERSION.SDK_INT < 30) throw BridgeError("enter needs Android 11+")
        throw BridgeError("the field did not take enter")
    }

    fun setText(n: AccessibilityNodeInfo, value: String, caret: Int): Boolean {
        val args = Bundle()
        args.putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, value)
        if (!n.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args)) return false
        select(n, caret, caret)
        return true
    }

    private fun select(n: AccessibilityNodeInfo, start: Int, end: Int): Boolean {
        val sel = Bundle()
        sel.putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_SELECTION_START_INT, start)
        sel.putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_SELECTION_END_INT, end)
        return n.performAction(AccessibilityNodeInfo.ACTION_SET_SELECTION, sel)
    }

    /**
     * The clip is marked sensitive (Android 13+: no preview, kept out of clipboard history).
     * Right after the paste the user's own clip is put back when it could be read (Android 10+
     * hides it from a background service, then the clipboard is cleared instead), so typed text,
     * a password above all, never stays on it.
     */
    private fun paste(f: Field, text: String): Boolean {
        val cm = service.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
        val clip = ClipData.newPlainText("Muse", text)
        if (Build.VERSION.SDK_INT >= 33) {
            clip.description.extras = PersistableBundle().apply { putBoolean(ClipDescription.EXTRA_IS_SENSITIVE, true) }
        }
        var original: ClipData? = null
        val set = Bridged.onMain(main) {
            original = try { cm.primaryClip } catch (e: Exception) { null }
            try { cm.setPrimaryClip(clip); true } catch (e: Exception) { false }
        }
        if (!set) return false
        val pasted = try { f.node.performAction(AccessibilityNodeInfo.ACTION_PASTE) } finally {
            Bridged.onMain(main) {
                try {
                    val o = original
                    if (o != null && o.itemCount > 0) cm.setPrimaryClip(o) else clear(cm)
                } catch (e: Exception) {
                    try { clear(cm) } catch (_: Exception) {}
                }
                true
            }
        }
        return pasted
    }

    private fun clear(cm: ClipboardManager) {
        if (Build.VERSION.SDK_INT >= 28) cm.clearPrimaryClip() else cm.setPrimaryClip(ClipData.newPlainText("", ""))
    }

    private fun imeCommit(text: String): Boolean {
        if (Build.VERSION.SDK_INT < 33) return false
        val ic = service.inputMethod?.currentInputConnection ?: return false
        ic.commitText(text, 1, null)
        return true
    }

    /** Fields update a moment after the action: read a few times before calling it a mismatch. */
    private fun readBack(f: Field, method: String, edit: Edit, text: String): Field? {
        var last: Field? = null
        for (attempt in 0..VERIFY_READS) {
            if (attempt > 0) Thread.sleep(VERIFY_GAP_MS)
            last = reread(f) ?: return last
            if (committed(method, edit, text, last)) return last
        }
        return last
    }

    private fun insert(f: Field, text: String): Edit {
        val cur = f.text
        val end = if (f.end in 0..cur.length) f.end else cur.length
        val start = if (f.start in 0..end) f.start else end
        return Edit(cur.substring(0, start) + text + cur.substring(end), start + text.length)
    }

    /** Whether the field reads back what was typed; a password field only shows its length. */
    private fun committed(method: String, expected: Edit, typed: String, after: Field): Boolean = when {
        after.password -> after.text.isEmpty() || after.text.length >= expected.value.length
        method == SET_TEXT -> after.text == expected.value
        else -> after.text.contains(typed)
    }

    private fun field(n: AccessibilityNodeInfo): Field {
        val hint = Build.VERSION.SDK_INT >= 26 && n.isShowingHintText
        val text = if (hint) "" else n.text?.toString() ?: ""
        return Field(n, text, n.textSelectionStart, n.textSelectionEnd, n.isPassword)
    }

    companion object {
        const val SET_TEXT = "set_text"
        const val PASTE = "paste"
        const val IME = "ime"
        const val FOCUS_WAIT_MS = 1_000L
        const val POLL_MS = 100L
        const val VERIFY_READS = 3
        const val VERIFY_GAP_MS = 120L
    }
}

/** User-perceived characters (extended grapheme clusters): a kana with its voicing mark or an
 *  emoji sequence counts once. For 「输入文本（N 字）」 and logs. */
object Graphemes {
    fun count(text: String): Int {
        if (text.isEmpty()) return 0
        val it = android.icu.text.BreakIterator.getCharacterInstance()
        it.setText(text)
        var n = 0
        while (it.next() != android.icu.text.BreakIterator.DONE) n++
        return n
    }
}
