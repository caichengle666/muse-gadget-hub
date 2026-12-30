package com.musegadget.hub

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.graphics.Bitmap
import android.graphics.PixelFormat
import android.hardware.display.DisplayManager
import android.hardware.display.VirtualDisplay
import android.media.Image
import android.media.ImageReader
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.os.IBinder
import android.util.Base64
import android.util.DisplayMetrics
import android.view.WindowManager
import org.json.JSONObject
import java.io.ByteArrayOutputStream

/** User-authorized, screenshot-only fallback. MediaProjection never injects input. */
class ProjectionService : Service() {
    private var projection: MediaProjection? = null
    private var reader: ImageReader? = null
    private var display: VirtualDisplay? = null
    private var thread: HandlerThread? = null
    private var handler: Handler? = null
    @Volatile private var width = 0
    @Volatile private var height = 0
    private var density = 0
    /** The newest frame, copied out of the ImageReader as soon as it arrives (the Image is
     *  closed at once). A static screen produces no new frames, so this is what is on screen. */
    @Volatile private var latest: Bitmap? = null
    /** System.nanoTime() base: when [latest] was composed (its image timestamp, else when it was read). */
    @Volatile private var latestAt = 0L
    private var lastConvertMs = 0L
    private var drainPending = false
    private var displayListener: DisplayManager.DisplayListener? = null
    @Volatile private var contentVisible = true

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        createChannel()
        val open = PendingIntent.getActivity(this, 4, Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        @Suppress("DEPRECATION")
        val builder = if (Build.VERSION.SDK_INT >= 26) Notification.Builder(this, CHANNEL)
            else Notification.Builder(this)
        val notification = builder
            .setContentTitle("Muse Gadget 屏幕录制已授权")
            .setContentText("仅用于截图；远程触摸仍需要开启无障碍服务")
            .setSmallIcon(R.drawable.ic_stat_muse)
            .setContentIntent(open).setOngoing(true).build()
        if (Build.VERSION.SDK_INT >= 34) {
            startForeground(NOTIFICATION_ID, notification,
                ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION)
        } else startForeground(NOTIFICATION_ID, notification)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val code = intent?.getIntExtra(EXTRA_RESULT_CODE, 0) ?: 0
        val data = if (Build.VERSION.SDK_INT >= 33)
            intent?.getParcelableExtra(EXTRA_RESULT_DATA, Intent::class.java)
        else @Suppress("DEPRECATION") intent?.getParcelableExtra(EXTRA_RESULT_DATA)
        if (data == null || code != android.app.Activity.RESULT_OK) {
            stopSelf()
            return START_NOT_STICKY
        }
        try {
            startProjection(code, data)
        } catch (e: Exception) {
            android.util.Log.w(TAG, "MediaProjection could not start", e)
            stopSelf()
        }
        return START_NOT_STICKY
    }

    private fun startProjection(code: Int, data: Intent) {
        if (projection != null) return
        val metrics = DisplayMetrics()
        @Suppress("DEPRECATION")
        (getSystemService(Context.WINDOW_SERVICE) as WindowManager).defaultDisplay.getRealMetrics(metrics)
        width = metrics.widthPixels
        height = metrics.heightPixels
        density = metrics.densityDpi
        if (width <= 0 || height <= 0 || density <= 0) throw BridgeError("screen size is unavailable")

        val manager = getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
        val media = manager.getMediaProjection(code, data)
            ?: throw BridgeError("screen recording permission was not granted")
        val worker = HandlerThread("muse-projection").also { it.start() }
        thread = worker
        handler = Handler(worker.looper)
        val imageReader = newReader(width, height)
        reader = imageReader
        media.registerCallback(object : MediaProjection.Callback() {
            override fun onStop() {
                // The owner (or the system) ended the session: drop the frame and leave cleanly.
                latest = null
                try { stopSelf() } catch (e: Exception) { android.util.Log.w(TAG, "stop after projection end", e) }
            }

            // Android 14+: whether what we capture is on screen (single-app capture whose app went
            // to the background, or a locked screen). Hidden content is not served as a stale frame.
            override fun onCapturedContentVisibilityChanged(isVisible: Boolean) {
                contentVisible = isVisible
                if (!isVisible) latest = null
            }

            // Android 14+: the captured content changed size (rotation, fold, resize).
            override fun onCapturedContentResize(w: Int, h: Int) {
                resize(w, h)
            }
        }, handler)
        projection = media
        display = media.createVirtualDisplay("Muse Gadget screen capture", width, height, density,
            DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR, imageReader.surface, null, handler)
            ?: throw BridgeError("could not create a screen capture session")
        // Before Android 14 there is no resize callback: follow the default display instead.
        val dm = getSystemService(Context.DISPLAY_SERVICE) as DisplayManager
        val listener = object : DisplayManager.DisplayListener {
            override fun onDisplayAdded(id: Int) {}
            override fun onDisplayRemoved(id: Int) {}
            override fun onDisplayChanged(id: Int) {
                if (id != android.view.Display.DEFAULT_DISPLAY) return
                val m = DisplayMetrics()
                @Suppress("DEPRECATION")
                (getSystemService(Context.WINDOW_SERVICE) as WindowManager).defaultDisplay.getRealMetrics(m)
                resize(m.widthPixels, m.heightPixels)
            }
        }
        dm.registerDisplayListener(listener, handler)
        displayListener = listener
        instance = this
    }

    private fun newReader(w: Int, h: Int): ImageReader =
        ImageReader.newInstance(w, h, PixelFormat.RGBA_8888, 3).also { r ->
            r.setOnImageAvailableListener({ onFrame(it) }, handler)
        }

    /** On the capture thread: keep a Bitmap copy of the newest frame (at most ~4 a second). */
    private fun onFrame(source: ImageReader) {
        if (source !== reader) return
        val now = android.os.SystemClock.uptimeMillis()
        val wait = FRAME_EVERY_MS - (now - lastConvertMs)
        if (wait > 0) {
            // Leave the frame queued; take the newest one when the wait is over, so the last
            // frame of an animation is never lost.
            if (!drainPending) {
                drainPending = true
                handler?.postDelayed({ drainPending = false; reader?.let { onFrame(it) } }, wait)
            }
            return
        }
        val image = try { source.acquireLatestImage() } catch (e: Exception) { null } ?: return
        lastConvertMs = now
        try {
            val bitmap = toBitmap(image)
            val read = System.nanoTime()
            val ts = image.timestamp      // SurfaceFlinger's monotonic clock, System.nanoTime()'s base
            latestAt = if (ts > 0 && Math.abs(read - ts) < 10_000_000_000L) minOf(ts, read) else read
            latest = bitmap
        } catch (e: Exception) {
            android.util.Log.w(TAG, "frame copy failed", e)
        } finally {
            image.close()
        }
    }

    // toBitmap's slow path: its copy buffers for frames of slowW x slowH.
    private var slowW = 0
    private var slowH = 0
    private var slowTight: java.nio.ByteBuffer? = null
    private var slowRow: ByteArray? = null

    private fun toBitmap(img: Image): Bitmap {
        val plane = img.planes.firstOrNull() ?: throw BridgeError("screen frame has no image plane")
        val pixelStride = plane.pixelStride
        val rowStride = plane.rowStride
        val w = img.width
        val h = img.height
        val buffer = plane.buffer
        // Fast path: rows padded all the way to the buffer's end, one bulk copy.
        if (pixelStride == 4 && rowStride % 4 == 0 && buffer.remaining() >= rowStride * h) {
            val padded = Bitmap.createBitmap(rowStride / 4, h, Bitmap.Config.ARGB_8888)
            padded.copyPixelsFromBuffer(buffer)
            if (padded.width == w) return padded
            val cropped = Bitmap.createBitmap(padded, 0, 0, minOf(w, padded.width), h)
            if (cropped !== padded) padded.recycle()
            return cropped
        }
        // Some devices leave the last row unpadded (buffer shorter than rowStride * height), or
        // use another pixel stride: copy row by row, pixel by pixel when the stride is not 4.
        // The copy buffers are kept for the next frame of this size (capture thread only);
        // the Bitmap is new each time, since the newest frame is shared with readers.
        val out = Bitmap.createBitmap(w, h, Bitmap.Config.ARGB_8888)
        if (slowW != w || slowH != h) {
            slowTight = java.nio.ByteBuffer.allocate(w * h * 4)
            slowRow = ByteArray(w * 4)
            slowW = w; slowH = h
        }
        val tight = slowTight!!
        val row = slowRow!!
        tight.clear()
        val base = buffer.position()
        val limit = buffer.limit()
        for (y in 0 until h) {
            val start = base + y * rowStride
            java.util.Arrays.fill(row, 0.toByte())
            if (pixelStride == 4) {
                val n = minOf(row.size, limit - start)
                if (n > 0) {
                    buffer.position(start)
                    buffer.get(row, 0, n)
                }
            } else {
                for (x in 0 until w) {
                    val at = start + x * pixelStride
                    for (k in 0 until 4) if (at + k < limit) row[x * 4 + k] = buffer.get(at + k)
                }
            }
            tight.put(row)
        }
        buffer.position(base)
        tight.rewind()
        out.copyPixelsFromBuffer(tight)
        return out
    }

    /** New size (rotation / resize): a matching ImageReader and VirtualDisplay size. */
    private fun resize(w: Int, h: Int) {
        if (w <= 0 || h <= 0 || (w == width && h == height)) return
        val vd = display ?: return
        try {
            val old = reader
            val fresh = newReader(w, h)
            width = w
            height = h
            reader = fresh
            vd.resize(w, h, density)
            vd.surface = fresh.surface
            latest = null                       // the old frame has the old shape
            try { old?.close() } catch (_: Exception) {}
        } catch (e: Exception) {
            android.util.Log.w(TAG, "capture resize failed", e)
        }
    }

    private val HIDDEN = "the captured content is not visible; unlock the phone or bring it to the front"

    /** The newest frame (shared: callers must not draw on it). Waits for the first one. */
    private fun capture(): Bitmap = try {
        if (reader == null) throw BridgeError("screen capture session is not active")
        if (!contentVisible) throw BridgeError(HIDDEN)
        val deadline = System.currentTimeMillis() + 4000
        var frame = latest
        while (frame == null && System.currentTimeMillis() < deadline) {
            if (reader == null) throw BridgeError("screen capture session ended")
            if (!contentVisible) throw BridgeError(HIDDEN)
            Thread.sleep(50)
            frame = latest
        }
        // The indicator was hidden for this capture: a frame from before that may still show it.
        // Wait (bounded) for one composed after the hide; past the bound use the newest there is.
        val hidAt = Indicator.hiddenAtNanos
        if (frame != null && hidAt != 0L && latestAt < hidAt) {
            val until = System.currentTimeMillis() + FRESH_WAIT_MS
            while (latestAt < hidAt && System.currentTimeMillis() < until) {
                if (reader == null) throw BridgeError("screen capture session ended")
                if (!contentVisible) throw BridgeError(HIDDEN)
                Thread.sleep(20)
            }
            frame = latest ?: frame
        }
        // Content hidden during the wait clears `latest`: say so instead of a generic timeout.
        if (!contentVisible) throw BridgeError(HIDDEN)
        frame ?: throw BridgeError("no screen frame arrived; unlock the phone and try again")
    } catch (e: IllegalStateException) {
        // The session was torn down underneath us (projection stopped, service destroyed).
        throw BridgeError("screen capture session ended: ${e.message ?: "stopped"}")
    }

    fun screenshot(args: JSONObject): JSONObject = encodeScreenshot(capture(), args)

    fun pixels(args: JSONObject): JSONObject {
        val full = capture()
        val area = args.getJSONObject("area")
        val left = area.getInt("x").coerceIn(0, full.width - 1)
        val top = area.getInt("y").coerceIn(0, full.height - 1)
        val w = area.getInt("width").coerceAtMost(full.width - left)
        val h = area.getInt("height").coerceAtMost(full.height - top)
        if (w <= 0 || h <= 0) throw BridgeError("the area is outside the screen")
        var src = if (left == 0 && top == 0 && w == full.width && h == full.height) full
            else Bitmap.createBitmap(full, left, top, w, h)
        val side = args.optInt("max_side", maxOf(w, h)).coerceAtLeast(1)
        if (maxOf(w, h) > side) {
            val k = maxOf(w, h).toDouble() / side
            src = Bitmap.createScaledBitmap(src, (w / k).toInt().coerceAtLeast(1),
                (h / k).toInt().coerceAtLeast(1), true)
        }
        val count = src.width * src.height
        val colors = IntArray(count)
        src.getPixels(colors, 0, src.width, 0, 0, src.width, src.height)
        val bytes = ByteArray(count * 4)
        for (i in 0 until count) {
            val color = colors[i]
            bytes[i * 4] = (color and 0xff).toByte()
            bytes[i * 4 + 1] = ((color shr 8) and 0xff).toByte()
            bytes[i * 4 + 2] = ((color shr 16) and 0xff).toByte()
            bytes[i * 4 + 3] = (color ushr 24).toByte()
        }
        return JSONObject().put("width", src.width).put("height", src.height)
            .put("data_b64", Base64.encodeToString(bytes, Base64.NO_WRAP))
    }

    private fun encodeScreenshot(full: Bitmap, args: JSONObject): JSONObject {
        var left = 0
        var top = 0
        var source = full
        args.optJSONObject("area")?.let { area ->
            left = area.getInt("x").coerceIn(0, full.width - 1)
            top = area.getInt("y").coerceIn(0, full.height - 1)
            val w = area.getInt("width").coerceAtMost(full.width - left)
            val h = area.getInt("height").coerceAtMost(full.height - top)
            if (w <= 0 || h <= 0) throw BridgeError("the area is outside the screen")
            source = Bitmap.createBitmap(full, left, top, w, h)
        }
        val maxWidth = args.optInt("max_width", 1280).coerceIn(1, 4096)
        val maxBytes = args.optInt("max_bytes", 600_000).coerceIn(16_384, 2_000_000)
        var quality = args.optInt("quality", 70).coerceIn(10, 95)
        var width = minOf(source.width, maxWidth)
        var scaled: Bitmap
        var jpeg: ByteArray
        while (true) {
            val height = (source.height.toLong() * width / source.width).toInt().coerceAtLeast(1)
            scaled = if (width == source.width) source else Bitmap.createScaledBitmap(source, width, height, true)
            args.optJSONObject("grid")?.let { g ->
                // Never draw on the cached frame itself: it is shared by later captures.
                if (!scaled.isMutable || scaled === full) scaled = scaled.copy(Bitmap.Config.ARGB_8888, true)
                ShotGrid.drawPlan(scaled, g, source.width)
            }
            val buffer = ByteArrayOutputStream()
            scaled.compress(Bitmap.CompressFormat.JPEG, quality, buffer)
            jpeg = buffer.toByteArray()
            if (jpeg.size <= maxBytes || (width <= 320 && quality <= 30)) break
            if (quality > 40) quality -= 15 else width = (width * 0.8).toInt().coerceAtLeast(320)
        }
        return JSONObject().put("format", "jpeg").put("bytes", jpeg.size)
            .put("width", scaled.width).put("height", scaled.height)
            .put("scale", scaled.width.toDouble() / source.width).put("quality", quality)
            .put("origin", JSONObject().put("x", left).put("y", top))
            .put("source_width", source.width).put("source_height", source.height)
            .put("data_b64", Base64.encodeToString(jpeg, Base64.NO_WRAP))
    }

    override fun onDestroy() {
        instance = null
        displayListener?.let { l ->
            try { (getSystemService(Context.DISPLAY_SERVICE) as DisplayManager).unregisterDisplayListener(l) } catch (_: Exception) {}
        }
        displayListener = null
        latest = null
        try { display?.release() } catch (_: Exception) {}
        display = null
        try { reader?.close() } catch (_: Exception) {}
        reader = null
        try { projection?.stop() } catch (_: Exception) {}
        projection = null
        thread?.quitSafely()
        thread = null
        stopForeground(STOP_FOREGROUND_REMOVE)
        super.onDestroy()
    }

    private fun createChannel() {
        if (Build.VERSION.SDK_INT >= 26) {
            (getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager).createNotificationChannel(
                NotificationChannel(CHANNEL, "屏幕截图备用", NotificationManager.IMPORTANCE_LOW))
        }
    }

    companion object {
        private const val TAG = "ProjectionService"
        private const val CHANNEL = "projection"
        private const val NOTIFICATION_ID = Alerts.ID_PROJECTION
        private const val FRAME_EVERY_MS = 250L
        private const val FRESH_WAIT_MS = 500L
        private const val EXTRA_RESULT_CODE = "projection_result_code"
        private const val EXTRA_RESULT_DATA = "projection_result_data"

        @Volatile var instance: ProjectionService? = null
            private set

        fun start(context: Context, resultCode: Int, resultData: Intent): Boolean = try {
            val intent = Intent(context, ProjectionService::class.java)
                .putExtra(EXTRA_RESULT_CODE, resultCode)
                .putExtra(EXTRA_RESULT_DATA, resultData)
            if (Build.VERSION.SDK_INT >= 26) context.startForegroundService(intent)
            else context.startService(intent)
            true
        } catch (e: Exception) {
            android.util.Log.w(TAG, "system blocked screen-capture service", e)
            false
        }

        fun stop(context: Context) {
            context.stopService(Intent(context, ProjectionService::class.java))
        }

        fun screenshot(args: JSONObject): JSONObject =
            (instance ?: throw BridgeError("screen recording is not authorized; open Muse Gadget and authorize screenshot capture"))
                .screenshot(args)

        /** The newest frame (shared: read it, never draw on it). */
        fun frame(): Bitmap =
            (instance ?: throw BridgeError("screen recording is not authorized; open Muse Gadget and authorize screenshot capture"))
                .capture()

        fun pixels(args: JSONObject): JSONObject =
            (instance ?: throw BridgeError("screen recording is not authorized; open Muse Gadget and authorize screenshot capture"))
                .pixels(args)
    }
}
