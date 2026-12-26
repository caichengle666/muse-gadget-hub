package com.musegadget.hub

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Rect
import com.google.android.gms.tasks.Tasks
import com.google.mlkit.vision.common.InputImage
import com.google.mlkit.vision.text.TextRecognition
import com.google.mlkit.vision.text.TextRecognizer
import com.google.mlkit.vision.text.chinese.ChineseTextRecognizerOptions
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.util.concurrent.Callable
import java.util.concurrent.ExecutionException
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.TimeoutException
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt
import kotlin.math.sqrt

/**
 * screen.ocr and screen.find_image on the phone (musegadget.platforms.android.droidvision
 * checks the parameters and shapes the answers).
 *
 * OCR: Google ML Kit text recognition, Chinese script model bundled in the APK (it reads
 * Latin letters and digits too). It runs on the phone, needs no download and no Google Play.
 * Image search: normalized cross-correlation on brightness, a coarse pass on a shrunk copy
 * and a full-resolution pass around each candidate (the same search as musegadget/imagefind.py).
 * Every coordinate in and out is a screen pixel, the space input.touch takes.
 */
object Vision {
    private const val OCR_TIMEOUT_S = 40L
    private const val MAX_OCR_SIDE = 4096
    private const val MAX_TEMPLATE_PIXELS = 250_000
    private const val MIN_TEMPLATE_SIDE = 4
    private const val FLAT_STD = 2.0
    private const val COARSE_PIXELS = 200_000      // the coarse pass reads about this many screen px
    private const val COARSE_TEMPLATE_PIXELS = 900  // ...with the template shrunk to about this many
    private const val COARSE_MIN_SIDE = 8
    private const val COARSE_SLACK = 0.2
    private const val REFINE_TEMPLATE_PIXELS = 12_000

    @Volatile private var recognizer: TextRecognizer? = null
    private val ocrLock = Any()
    private val pool = Executors.newFixedThreadPool(Runtime.getRuntime().availableProcessors().coerceIn(1, 8)) { r ->
        Thread(r, "muse-vision").apply { isDaemon = true; priority = Thread.NORM_PRIORITY - 1 }
    }

    private fun client(): TextRecognizer = recognizer ?: synchronized(this) {
        recognizer ?: TextRecognition.getClient(ChineseTextRecognizerOptions.Builder().build()).also { recognizer = it }
    }

    // -- areas -------------------------------------------------------------------

    /** The area (screen px) clipped to the screen: left, top, width, height. */
    private fun clip(full: Bitmap, area: JSONObject?): IntArray {
        if (area == null) return intArrayOf(0, 0, full.width, full.height)
        val x = area.optInt("x", 0)
        val y = area.optInt("y", 0)
        val left = x.coerceIn(0, full.width)
        val top = y.coerceIn(0, full.height)
        val right = min(full.width, x + area.optInt("width", 0))
        val bottom = min(full.height, y + area.optInt("height", 0))
        if (right - left <= 0 || bottom - top <= 0)
            throw BridgeError("the area is outside the screen (${full.width}x${full.height})")
        return intArrayOf(left, top, right - left, bottom - top)
    }

    private fun crop(full: Bitmap, r: IntArray): Bitmap =
        if (r[0] == 0 && r[1] == 0 && r[2] == full.width && r[3] == full.height) full
        else Bitmap.createBitmap(full, r[0], r[1], r[2], r[3])

    private fun areaJson(r: IntArray) = JSONObject().put("x", r[0]).put("y", r[1]).put("width", r[2]).put("height", r[3])

    // -- OCR ---------------------------------------------------------------------

    /** {area?, zoom?} -> lines with words, bounds [l, t, r, b] in screen px. */
    fun ocr(a: JSONObject, frame: (String) -> Bitmap): JSONObject {
        val started = System.nanoTime()
        val full = frame("screen.ocr")
        val r = clip(full, a.optJSONObject("area"))
        val captured = System.nanoTime()
        var source = crop(full, r)
        val wanted = if (a.has("zoom") && !a.isNull("zoom")) a.getDouble("zoom") else 1.0
        val zoom = min(wanted.coerceIn(0.25, 4.0), MAX_OCR_SIDE.toDouble() / max(r[2], r[3]))
        if (kotlin.math.abs(zoom - 1.0) > 0.01) {
            source = Bitmap.createScaledBitmap(source, (r[2] * zoom).roundToInt().coerceAtLeast(1),
                (r[3] * zoom).roundToInt().coerceAtLeast(1), true)
        }
        // One recognition at a time: the model holds its buffers, and parallel runs only queue.
        val text = synchronized(ocrLock) {
            try {
                Tasks.await(client().process(InputImage.fromBitmap(source, 0)), OCR_TIMEOUT_S, TimeUnit.SECONDS)
            } catch (e: TimeoutException) {
                throw BridgeError("text recognition took over $OCR_TIMEOUT_S s")
            } catch (e: ExecutionException) {
                throw BridgeError("text recognition failed: ${e.cause?.message ?: e.message}")
            }
        }
        val sx = source.width.toDouble() / r[2]
        val sy = source.height.toDouble() / r[3]
        fun box(b: Rect?): JSONArray? = b?.let {
            JSONArray().put(r[0] + (it.left / sx).toInt()).put(r[1] + (it.top / sy).toInt())
                .put(r[0] + (it.right / sx).roundToInt()).put(r[1] + (it.bottom / sy).roundToInt())
        }
        val lines = JSONArray()
        for ((index, block) in text.textBlocks.withIndex()) {
            for (line in block.lines) {
                val bounds = box(line.boundingBox) ?: continue
                val words = JSONArray()
                for (element in line.elements) {
                    val eb = box(element.boundingBox) ?: continue
                    if (element.text.isBlank()) continue
                    words.put(JSONObject().put("text", element.text).put("bounds", eb)
                        .put("confidence", confidence(element.confidence)))
                }
                lines.put(JSONObject().put("text", line.text).put("bounds", bounds).put("block", index)
                    .put("confidence", confidence(line.confidence)).put("angle", line.angle.toDouble())
                    .put("words", words))
            }
        }
        val done = System.nanoTime()
        return JSONObject().put("lines", lines).put("area", areaJson(r))
            .put("screen", JSONObject().put("width", full.width).put("height", full.height))
            .put("zoom", zoom).put("capture_ms", (captured - started) / 1_000_000)
            .put("ocr_ms", (done - captured) / 1_000_000).put("engine", "mlkit-chinese")
    }

    /** ML Kit gives 0 for "no score" on some lines; report it as unknown (-1). */
    private fun confidence(c: Float): Double = if (c.isNaN() || c <= 0f) -1.0 else (c * 1000).roundToInt() / 1000.0

    // -- templates -----------------------------------------------------------------

    /** Width and height of a saved picture without decoding it. */
    fun imageSize(a: JSONObject): JSONObject {
        val opts = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeFile(a.getString("path"), opts)
        if (opts.outWidth <= 0 || opts.outHeight <= 0) throw BridgeError("not a picture: ${a.getString("path")}")
        return JSONObject().put("width", opts.outWidth).put("height", opts.outHeight)
    }

    private fun loadTemplate(path: String): Bitmap {
        val file = File(path)
        if (!file.isFile) throw BridgeError("no template file $path")
        val opts = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeFile(path, opts)
        if (opts.outWidth <= 0 || opts.outHeight <= 0) throw BridgeError("template $path is not a picture")
        if (opts.outWidth.toLong() * opts.outHeight > MAX_TEMPLATE_PIXELS)
            throw BridgeError("template too large (${opts.outWidth}x${opts.outHeight}); at most $MAX_TEMPLATE_PIXELS pixels")
        return BitmapFactory.decodeFile(path) ?: throw BridgeError("template $path could not be decoded")
    }

    private fun savePng(bitmap: Bitmap, path: String) {
        val target = File(path)
        target.parentFile?.mkdirs()
        val tmp = File(target.parentFile, ".${target.name}.${System.nanoTime()}.tmp")
        try {
            FileOutputStream(tmp).use { out ->
                if (!bitmap.compress(Bitmap.CompressFormat.PNG, 100, out)) throw BridgeError("could not encode the template")
                out.fd.sync()
            }
            if (!tmp.renameTo(target)) throw BridgeError("could not save the template at $path")
        } finally {
            tmp.delete()
        }
    }

    // -- image search ------------------------------------------------------------------

    private class Gray(val w: Int, val h: Int, val px: FloatArray)

    private fun gray(b: Bitmap): Gray {
        val n = b.width * b.height
        val colors = IntArray(n)
        b.getPixels(colors, 0, b.width, 0, 0, b.width, b.height)
        val out = FloatArray(n)
        for (i in 0 until n) {
            val c = colors[i]
            out[i] = 0.299f * ((c shr 16) and 0xff) + 0.587f * ((c shr 8) and 0xff) + 0.114f * (c and 0xff)
        }
        return Gray(b.width, b.height, out)
    }

    private fun shrink(b: Bitmap, factor: Double): Bitmap =
        if (factor >= 0.999) b
        else Bitmap.createScaledBitmap(b, (b.width * factor).roundToInt().coerceAtLeast(1),
            (b.height * factor).roundToInt().coerceAtLeast(1), true)

    private fun stdDev(g: Gray): Double {
        var s = 0.0
        var s2 = 0.0
        for (v in g.px) { s += v; s2 += v.toDouble() * v }
        val n = g.px.size.toDouble()
        return sqrt(max(0.0, s2 / n - (s / n) * (s / n)))
    }

    /** Template minus its mean (sampled every [stride] px), its energy and sample count. */
    private class Tmpl(val dx: IntArray, val dy: IntArray, val t: FloatArray, val energy: Double, val w: Int, val h: Int)

    private fun prepare(g: Gray, stride: Int): Tmpl {
        val xs = ArrayList<Int>()
        val ys = ArrayList<Int>()
        var y = 0
        while (y < g.h) { var x = 0; while (x < g.w) { xs.add(x); ys.add(y); x += stride }; y += stride }
        val n = xs.size
        var mean = 0.0
        for (i in 0 until n) mean += g.px[ys[i] * g.w + xs[i]]
        mean /= n
        val t = FloatArray(n)
        var energy = 0.0
        for (i in 0 until n) { val v = g.px[ys[i] * g.w + xs[i]] - mean; t[i] = v.toFloat(); energy += v * v }
        return Tmpl(xs.toIntArray(), ys.toIntArray(), t, energy, g.w, g.h)
    }

    /** NCC of the (sampled) template with its top-left corner at (x, y). */
    private fun ncc(s: Gray, t: Tmpl, x: Int, y: Int): Double {
        var sum = 0.0
        var sum2 = 0.0
        var cross = 0.0
        val base = y * s.w + x
        val px = s.px
        for (i in t.t.indices) {
            val v = px[base + t.dy[i] * s.w + t.dx[i]].toDouble()
            sum += v; sum2 += v * v; cross += v * t.t[i]
        }
        val n = t.t.size
        val varS = sum2 - sum * sum / n
        if (varS < 1e-3 * n || t.energy < 1e-6) return 0.0
        return (cross / sqrt(varS * t.energy)).coerceIn(-1.0, 1.0)
    }

    /** Scores of every position, rows split across the pool. */
    private fun scoreMap(s: Gray, t: Tmpl): Array<FloatArray> {
        val rows = s.h - t.h + 1
        val cols = s.w - t.w + 1
        if (rows <= 0 || cols <= 0) return emptyArray()
        val out = Array(rows) { FloatArray(cols) }
        val chunk = max(1, rows / (Runtime.getRuntime().availableProcessors() * 4))
        val jobs = (0 until rows step chunk).map { start ->
            Callable {
                for (y in start until min(rows, start + chunk)) {
                    val row = out[y]
                    for (x in 0 until cols) row[x] = ncc(s, t, x, y).toFloat()
                }
            }
        }
        for (f in pool.invokeAll(jobs)) f.get()
        return out
    }

    /** (x, y, score) best first; each blanks the half-template box around it. */
    private fun peaks(map: Array<FloatArray>, threshold: Double, limit: Int, h: Int, w: Int): List<Triple<Int, Int, Double>> {
        val out = ArrayList<Triple<Int, Int, Double>>()
        if (map.isEmpty()) return out
        while (out.size < limit) {
            var best = -2f
            var bx = 0
            var by = 0
            for (y in map.indices) { val row = map[y]; for (x in row.indices) if (row[x] > best) { best = row[x]; bx = x; by = y } }
            if (best < threshold) break
            out.add(Triple(bx, by, best.toDouble()))
            for (y in max(0, by - h / 2)..min(map.size - 1, by + h / 2)) {
                val row = map[y]
                for (x in max(0, bx - w / 2)..min(row.size - 1, bx + w / 2)) row[x] = -2f
            }
        }
        return out
    }

    /** The template's best place inside the window [x0, y0, x1, y1] (top-left corners), full resolution. */
    private fun refine(s: Gray, full: Tmpl, fine: Tmpl, x0: Int, y0: Int, x1: Int, y1: Int): Triple<Int, Int, Double>? {
        var best: Triple<Int, Int, Double>? = null
        // A sampled template over the whole window, then every pixel around its best spot.
        val step = if (fine !== full) 2 else 1
        var y = y0
        while (y <= y1) {
            var x = x0
            while (x <= x1) {
                val sc = ncc(s, fine, x, y)
                if (best == null || sc > best.third) best = Triple(x, y, sc)
                x += step
            }
            y += step
        }
        best ?: return null
        if (fine === full) return best
        var top = Triple(best.first, best.second, -2.0)
        for (dy in -2..2) for (dx in -2..2) {
            val x = best.first + dx
            val yy = best.second + dy
            if (x < x0 || yy < y0 || x > x1 || yy > y1) continue
            val sc = ncc(s, full, x, yy)
            if (sc > top.third) top = Triple(x, yy, sc)
        }
        return top
    }

    private fun search(screen: Bitmap, sGray: Gray, template: Bitmap, threshold: Double, limit: Int): List<Triple<Int, Int, Double>> {
        val tGray = gray(template)
        val h = tGray.h
        val w = tGray.w
        val full = prepare(tGray, 1)
        val fineStride = max(1, kotlin.math.ceil(sqrt(tGray.px.size.toDouble() / REFINE_TEMPLATE_PIXELS)).toInt())
        val fine = if (fineStride > 1) prepare(tGray, fineStride) else full
        var factor = min(1.0, min(sqrt(COARSE_PIXELS.toDouble() / (sGray.w.toLong() * sGray.h)),
            sqrt(COARSE_TEMPLATE_PIXELS.toDouble() / (w.toLong() * h))))
        factor = min(1.0, max(factor, COARSE_MIN_SIDE.toDouble() / min(w, h)))
        if (factor >= 0.999) {
            return peaks(scoreMap(sGray, full), threshold, limit, h, w)
        }
        val small = gray(shrink(screen, factor))
        val tSmall = prepare(gray(shrink(template, factor)), 1)
        val margin = (2 / factor).toInt() + 2
        val found = ArrayList<Triple<Int, Int, Double>>()
        for ((cx, cy, _) in peaks(scoreMap(small, tSmall), max(0.0, threshold - COARSE_SLACK), limit * 3 + 5, tSmall.h, tSmall.w)) {
            val x0 = max(0, (cx / factor).toInt() - margin)
            val y0 = max(0, (cy / factor).toInt() - margin)
            val x1 = min(sGray.w - w, (cx / factor).toInt() + margin)
            val y1 = min(sGray.h - h, (cy / factor).toInt() + margin)
            if (x1 < x0 || y1 < y0) continue
            val best = refine(sGray, full, fine, x0, y0, x1, y1) ?: continue
            if (best.third < threshold) continue
            if (found.all { kotlin.math.abs(best.first - it.first) > w / 2 || kotlin.math.abs(best.second - it.second) > h / 2 })
                found.add(best)
        }
        return found.sortedByDescending { it.third }.take(limit)
    }

    /**
     * {template_path | template_rect, save_path?, area?, threshold, max, scales[]}: matches
     * (x, y, width, height, score, scale) in screen px, best first, at the first scale that finds any.
     */
    fun findImage(a: JSONObject, frame: (String) -> Bitmap): JSONObject {
        val started = System.nanoTime()
        val full = frame("screen.find_image")
        val captured = System.nanoTime()
        val template: Bitmap = a.optJSONObject("template_rect")?.let { rect ->
            val r = clip(full, rect)
            if (r[2] != rect.optInt("width") || r[3] != rect.optInt("height"))
                throw BridgeError("template_rect reaches outside the screen (${full.width}x${full.height})")
            val cut = Bitmap.createBitmap(full, r[0], r[1], r[2], r[3])
            // A copy of its own: the screen frame may be shared (screen recording keeps one).
            if (cut === full) cut.copy(Bitmap.Config.ARGB_8888, false) else cut
        } ?: loadTemplate(a.optString("template_path").ifEmpty { throw BridgeError("give a template") })
        if (min(template.width, template.height) < MIN_TEMPLATE_SIDE)
            throw BridgeError("template too small (${template.width}x${template.height}); at least $MIN_TEMPLATE_SIDE px a side")
        if (template.width.toLong() * template.height > MAX_TEMPLATE_PIXELS)
            throw BridgeError("template too large (${template.width}x${template.height}); at most $MAX_TEMPLATE_PIXELS pixels")
        if (stdDev(gray(template)) < FLAT_STD)
            throw BridgeError("template is a plain colour: nothing to match on (a pixel trigger or screen.capture fits better)")
        a.optString("save_path").takeIf { it.isNotEmpty() }?.let { savePng(template, it) }
        val r = clip(full, a.optJSONObject("area"))
        val screen = crop(full, r)
        val sGray = gray(screen)
        val threshold = a.optDouble("threshold", 0.85).coerceIn(0.05, 1.0)
        val limit = a.optInt("max", 10).coerceIn(1, 100)
        val scales = a.optJSONArray("scales")?.let { arr -> (0 until arr.length()).map { arr.getDouble(it) } } ?: listOf(1.0)
        val matches = JSONArray()
        var usedScale: Double? = null
        for (scale in scales) {
            val sized = if (kotlin.math.abs(scale - 1.0) < 1e-6) template
                else Bitmap.createScaledBitmap(template, (template.width * scale).roundToInt().coerceAtLeast(1),
                    (template.height * scale).roundToInt().coerceAtLeast(1), true)
            if (min(sized.width, sized.height) < MIN_TEMPLATE_SIDE || sized.width > screen.width || sized.height > screen.height) continue
            val found = search(screen, sGray, sized, threshold, limit)
            if (found.isEmpty()) continue
            usedScale = scale
            for ((x, y, score) in found) {
                matches.put(JSONObject().put("x", r[0] + x).put("y", r[1] + y).put("width", sized.width)
                    .put("height", sized.height).put("score", (score * 1000).roundToInt() / 1000.0).put("scale", scale))
            }
            break
        }
        val done = System.nanoTime()
        val out = JSONObject().put("matches", matches).put("area", areaJson(r))
            .put("template", JSONObject().put("width", template.width).put("height", template.height))
            .put("capture_ms", (captured - started) / 1_000_000).put("match_ms", (done - captured) / 1_000_000)
            .put("engine", "ncc")
        usedScale?.let { out.put("scale", it) }
        return out
    }
}
