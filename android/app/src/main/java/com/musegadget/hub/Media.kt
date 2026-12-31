package com.musegadget.hub

import android.Manifest
import android.annotation.SuppressLint
import android.content.Context
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.ImageFormat
import android.graphics.Matrix
import android.hardware.camera2.CameraCaptureSession
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraDevice
import android.hardware.camera2.CameraManager
import android.hardware.camera2.CaptureRequest
import android.media.AudioDeviceInfo
import android.media.AudioManager
import android.media.ImageReader
import android.media.MediaMetadataRetriever
import android.media.MediaRecorder
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.util.Base64
import android.util.Size
import android.view.Surface
import android.view.WindowManager
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference

/**
 * camera.list / camera.capture / camera.record / audio.record for musegadget/media.py (the
 * owner's on/off switches, the indicator, files and uploads are on the Python side). Camera2
 * and MediaRecorder, blocking on the Python thread that called the bridge.
 */
object Media {
    private const val WARMUP_MS = 1000L         // a camera's first frames are dark while it adjusts
    private const val PHOTO_WIDTH = 1920

    fun granted(c: Context, permission: String): Boolean =
        Build.VERSION.SDK_INT < 23 || c.checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED

    private fun need(c: Context, permission: String, what: String) {
        if (!granted(c, permission)) throw BridgeError("the app has no $what permission: the owner allows it in Muse Gadget › " +
            "拦截规则、摄像头与自定义命令 › 摄像头与麦克风")
    }

    private fun cameras(c: Context): CameraManager = c.getSystemService(Context.CAMERA_SERVICE) as CameraManager

    fun list(c: Context): JSONObject {
        val cams = JSONArray()
        try {
            val manager = cameras(c)
            for (id in manager.cameraIdList) {
                val facing = facing(manager.getCameraCharacteristics(id))
                val label = when (facing) { "front" -> "前置摄像头"; "back" -> "后置摄像头"; "external" -> "外接摄像头"; else -> "摄像头" }
                cams.put(JSONObject().put("id", id).put("name", "$label $id").put("facing", facing))
            }
        } catch (e: Exception) {
            // no camera service (an emulator without cameras): an empty list
        }
        val mics = JSONArray().put(JSONObject().put("id", "default").put("name", "默认麦克风"))
        val audio = c.getSystemService(Context.AUDIO_SERVICE) as AudioManager
        for (d in audio.getDevices(AudioManager.GET_DEVICES_INPUTS)) {
            val kind = when (d.type) {
                AudioDeviceInfo.TYPE_BUILTIN_MIC -> "内置"
                AudioDeviceInfo.TYPE_WIRED_HEADSET -> "耳机"
                AudioDeviceInfo.TYPE_USB_DEVICE, AudioDeviceInfo.TYPE_USB_HEADSET -> "USB"
                AudioDeviceInfo.TYPE_BLUETOOTH_SCO -> "蓝牙"
                else -> continue
            }
            mics.put(JSONObject().put("id", d.id.toString()).put("name", "${d.productName} ($kind)"))
        }
        return JSONObject().put("cameras", cams).put("microphones", mics)
            .put("camera_permission", granted(c, Manifest.permission.CAMERA))
            .put("microphone_permission", granted(c, Manifest.permission.RECORD_AUDIO))
    }

    private fun facing(ch: CameraCharacteristics): String = when (ch.get(CameraCharacteristics.LENS_FACING)) {
        CameraCharacteristics.LENS_FACING_FRONT -> "front"
        CameraCharacteristics.LENS_FACING_BACK -> "back"
        CameraCharacteristics.LENS_FACING_EXTERNAL -> "external"
        else -> "unknown"
    }

    /** Degrees to turn the sensor's picture upright for how the phone is held now. */
    @Suppress("DEPRECATION")
    private fun rotation(c: Context, ch: CameraCharacteristics): Int {
        val sensor = ch.get(CameraCharacteristics.SENSOR_ORIENTATION) ?: 0
        val display = try {
            when ((c.getSystemService(Context.WINDOW_SERVICE) as WindowManager).defaultDisplay.rotation) {
                Surface.ROTATION_90 -> 90; Surface.ROTATION_180 -> 180; Surface.ROTATION_270 -> 270; else -> 0
            }
        } catch (e: Exception) { 0 }
        return if (facing(ch) == "front") (sensor + display) % 360 else (sensor - display + 360) % 360
    }

    /** The largest size no wider (on its long side) than [limit]; the smallest when none is. */
    private fun pick(sizes: Array<Size>?, limit: Int): Size {
        if (sizes.isNullOrEmpty()) throw BridgeError("the camera lists no picture sizes")
        val fit = sizes.filter { maxOf(it.width, it.height) <= limit }
        return (if (fit.isEmpty()) sizes.toList() else fit)
            .maxByOrNull { it.width.toLong() * it.height } ?: sizes[0]
    }

    private class Opened(val thread: HandlerThread, val handler: Handler) {
        var device: CameraDevice? = null
        var session: CameraCaptureSession? = null
        val error = AtomicReference<String?>()
        fun close() {
            try { session?.close() } catch (e: Exception) {}
            try { device?.close() } catch (e: Exception) {}
            thread.quitSafely()
        }
    }

    /** Opens camera [id] with a session on [surfaces]; the caller closes it. */
    @SuppressLint("MissingPermission")
    @Suppress("DEPRECATION")
    private fun open(c: Context, id: String, surfaces: List<Surface>, onLost: () -> Unit): Opened {
        val thread = HandlerThread("muse-camera").apply { start() }
        val o = Opened(thread, Handler(thread.looper))
        try {
            val opened = CountDownLatch(1)
            cameras(c).openCamera(id, object : CameraDevice.StateCallback() {
                override fun onOpened(d: CameraDevice) { o.device = d; opened.countDown() }
                override fun onDisconnected(d: CameraDevice) {
                    d.close(); o.error.set("the camera was taken by another app"); opened.countDown(); onLost()
                }
                override fun onError(d: CameraDevice, code: Int) {
                    d.close()
                    o.error.set(if (code == CameraDevice.StateCallback.ERROR_CAMERA_DISABLED) "the camera is disabled (the system or a policy, " +
                        "or the app is in the background without camera access)" else "camera error $code")
                    opened.countDown(); onLost()
                }
            }, o.handler)
            if (!opened.await(10, TimeUnit.SECONDS)) throw BridgeError("the camera did not open within 10 s")
            val d = o.device ?: throw BridgeError(o.error.get() ?: "the camera did not open")
            val configured = CountDownLatch(1)
            d.createCaptureSession(surfaces, object : CameraCaptureSession.StateCallback() {
                override fun onConfigured(s: CameraCaptureSession) { o.session = s; configured.countDown() }
                override fun onConfigureFailed(s: CameraCaptureSession) {
                    o.error.set("the camera refused the session"); configured.countDown()
                }
            }, o.handler)
            if (!configured.await(10, TimeUnit.SECONDS)) throw BridgeError("the camera session did not start within 10 s")
            if (o.session == null) throw BridgeError(o.error.get() ?: "the camera session did not start")
            return o
        } catch (e: SecurityException) {
            o.close()
            throw BridgeError("the system refused the camera: ${e.message}")
        } catch (e: Exception) {
            o.close()
            throw e
        }
    }

    fun photo(c: Context, a: JSONObject): JSONObject {
        need(c, Manifest.permission.CAMERA, "camera")
        val id = a.getString("camera")
        val ch = cameras(c).getCameraCharacteristics(id)
        val map = ch.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP)
            ?: throw BridgeError("camera $id gives no pictures")
        val size = pick(map.getOutputSizes(ImageFormat.JPEG), PHOTO_WIDTH)
        val reader = ImageReader.newInstance(size.width, size.height, ImageFormat.JPEG, 2)
        val picture = AtomicReference<ByteArray?>()
        val done = CountDownLatch(1)
        val started = System.currentTimeMillis()
        val rotate = rotation(c, ch)
        var o: Opened? = null
        try {
            o = open(c, id, listOf(reader.surface)) { done.countDown() }
            reader.setOnImageAvailableListener({ r ->
                val image = try { r.acquireLatestImage() } catch (e: Exception) { null }
                if (image != null) try {
                    if (System.currentTimeMillis() - started >= WARMUP_MS && picture.get() == null) {
                        val buffer = image.planes[0].buffer
                        val bytes = ByteArray(buffer.remaining())
                        buffer.get(bytes)
                        picture.set(bytes)
                        done.countDown()
                    }
                } finally { image.close() }
            }, o.handler)
            val request = o.device!!.createCaptureRequest(CameraDevice.TEMPLATE_PREVIEW).apply {
                addTarget(reader.surface)
                set(CaptureRequest.CONTROL_MODE, CaptureRequest.CONTROL_MODE_AUTO)
            }
            o.session!!.setRepeatingRequest(request.build(), null, o.handler)
            if (!done.await(15, TimeUnit.SECONDS)) throw BridgeError("the camera gave no picture within 15 s")
            val bytes = picture.get() ?: throw BridgeError(o.error.get() ?: "the camera gave no picture")
            val decoded = BitmapFactory.decodeByteArray(bytes, 0, bytes.size)
                ?: throw BridgeError("the camera's picture could not be read")
            return encode(turn(decoded, rotate), a.optInt("max_width", 1280), a.optInt("quality", 70),
                a.optInt("max_bytes", 180_000))
        } finally {
            o?.close()
            reader.close()
        }
    }

    private fun turn(b: Bitmap, degrees: Int): Bitmap {
        if (degrees % 360 == 0) return b
        val m = Matrix().apply { postRotate(degrees.toFloat()) }
        return Bitmap.createBitmap(b, 0, 0, b.width, b.height, m, true)
    }

    /** A JPEG no wider than [maxWidth] and under [maxBytes] (quality first, then width), as screen.capture. */
    fun encode(source: Bitmap, maxWidth: Int, startQuality: Int, maxBytes: Int): JSONObject {
        var quality = startQuality.coerceIn(10, 95)
        var width = minOf(source.width, maxWidth.coerceAtLeast(160))
        var jpeg: ByteArray
        var scaled: Bitmap
        while (true) {
            val height = (source.height.toLong() * width / source.width).toInt().coerceAtLeast(1)
            scaled = if (width == source.width) source else Bitmap.createScaledBitmap(source, width, height, true)
            val buf = ByteArrayOutputStream()
            scaled.compress(Bitmap.CompressFormat.JPEG, quality, buf)
            jpeg = buf.toByteArray()
            if (jpeg.size <= maxBytes || (width <= 320 && quality <= 30)) break
            if (quality > 40) quality -= 15 else width = (width * 0.8).toInt().coerceAtLeast(320)
        }
        return JSONObject().put("format", "jpeg").put("bytes", jpeg.size)
            .put("width", scaled.width).put("height", scaled.height)
            .put("scale", scaled.width.toDouble() / source.width).put("quality", quality)
            .put("source_width", source.width).put("source_height", source.height)
            .put("data_b64", Base64.encodeToString(jpeg, Base64.NO_WRAP))
    }

    @Suppress("DEPRECATION")
    private fun recorder(c: Context): MediaRecorder =
        if (Build.VERSION.SDK_INT >= 31) MediaRecorder(c) else MediaRecorder()

    private fun preferMic(c: Context, r: MediaRecorder, id: String?) {
        if (id == null || id == "default" || Build.VERSION.SDK_INT < 28) return
        val audio = c.getSystemService(Context.AUDIO_SERVICE) as AudioManager
        audio.getDevices(AudioManager.GET_DEVICES_INPUTS).firstOrNull { it.id.toString() == id }
            ?.let { r.setPreferredDevice(it) }
    }

    private fun waitFor(seconds: Int, lost: CountDownLatch) {
        lost.await(seconds * 1000L, TimeUnit.MILLISECONDS)
    }

    fun recordVideo(c: Context, a: JSONObject): JSONObject {
        need(c, Manifest.permission.CAMERA, "camera")
        val audio = a.optBoolean("audio", false)
        if (audio) need(c, Manifest.permission.RECORD_AUDIO, "microphone")
        val id = a.getString("camera")
        val seconds = a.optInt("seconds", 10).coerceIn(1, 600)
        val path = a.getString("path")
        val ch = cameras(c).getCameraCharacteristics(id)
        val map = ch.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP)
            ?: throw BridgeError("camera $id gives no video")
        val size = pick(map.getOutputSizes(MediaRecorder::class.java), a.optInt("max_width", 1280))
        File(path).parentFile?.mkdirs()
        val r = recorder(c)
        var o: Opened? = null
        var started = false
        val lost = CountDownLatch(1)
        try {
            if (audio) r.setAudioSource(MediaRecorder.AudioSource.CAMCORDER)
            r.setVideoSource(MediaRecorder.VideoSource.SURFACE)
            r.setOutputFormat(MediaRecorder.OutputFormat.MPEG_4)
            r.setOutputFile(path)
            r.setVideoEncodingBitRate(4_000_000)
            r.setVideoFrameRate(30)
            r.setVideoSize(size.width, size.height)
            r.setVideoEncoder(MediaRecorder.VideoEncoder.H264)
            if (audio) {
                r.setAudioEncoder(MediaRecorder.AudioEncoder.AAC)
                r.setAudioEncodingBitRate(128_000)
                r.setAudioSamplingRate(44_100)
                preferMic(c, r, a.optString("microphone", "default"))
            }
            r.setOrientationHint(rotation(c, ch))
            r.prepare()
            o = open(c, id, listOf(r.surface)) { lost.countDown() }
            val request = o.device!!.createCaptureRequest(CameraDevice.TEMPLATE_RECORD).apply {
                addTarget(r.surface)
                set(CaptureRequest.CONTROL_MODE, CaptureRequest.CONTROL_MODE_AUTO)
            }
            o.session!!.setRepeatingRequest(request.build(), null, o.handler)
            r.start()
            started = true
            waitFor(seconds, lost)
            try { o.session?.stopRepeating() } catch (e: Exception) {}
            try { r.stop() } catch (e: RuntimeException) {
                started = false
                throw BridgeError("the recording got no frames" + (o.error.get()?.let { ": $it" } ?: ""))
            }
            started = false
            o.error.get()?.let { throw BridgeError("the recording stopped early: $it") }
            return JSONObject().put("saved", path)
        } catch (e: SecurityException) {
            throw BridgeError("the system refused the camera or microphone: ${e.message}")
        } catch (e: java.io.IOException) {
            throw BridgeError("the recorder could not start: ${e.message}")
        } finally {
            if (started) try { r.stop() } catch (e: Exception) {}
            r.release()
            o?.close()
        }
    }

    fun recordAudio(c: Context, a: JSONObject): JSONObject {
        need(c, Manifest.permission.RECORD_AUDIO, "microphone")
        val seconds = a.optInt("seconds", 10).coerceIn(1, 3600)
        val path = a.getString("path")
        File(path).parentFile?.mkdirs()
        val r = recorder(c)
        var started = false
        try {
            r.setAudioSource(MediaRecorder.AudioSource.MIC)
            r.setOutputFormat(MediaRecorder.OutputFormat.MPEG_4)
            r.setAudioEncoder(MediaRecorder.AudioEncoder.AAC)
            r.setAudioEncodingBitRate(128_000)
            r.setAudioSamplingRate(44_100)
            r.setOutputFile(path)
            preferMic(c, r, a.optString("microphone", "default"))
            r.prepare()
            r.start()
            started = true
            Thread.sleep(seconds * 1000L)
            try { r.stop() } catch (e: RuntimeException) {
                started = false
                throw BridgeError("the recording got no sound (the microphone may be blocked while the app is in the background)")
            }
            started = false
            return JSONObject().put("saved", path)
        } catch (e: SecurityException) {
            throw BridgeError("the system refused the microphone: ${e.message}")
        } catch (e: java.io.IOException) {
            throw BridgeError("the recorder could not start: ${e.message}")
        } finally {
            if (started) try { r.stop() } catch (e: Exception) {}
            r.release()
        }
    }

    fun info(a: JSONObject): JSONObject {
        val m = MediaMetadataRetriever()
        try {
            m.setDataSource(a.getString("path"))
            val out = JSONObject()
            m.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION)?.toLongOrNull()?.let {
                out.put("seconds", Math.round(it / 10.0) / 100.0)
            }
            val w = m.extractMetadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_WIDTH)?.toIntOrNull()
            val h = m.extractMetadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_HEIGHT)?.toIntOrNull()
            val turned = (m.extractMetadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_ROTATION)?.toIntOrNull() ?: 0) % 180 != 0
            if (w != null && h != null) out.put("width", if (turned) h else w).put("height", if (turned) w else h)
            out.put("audio", m.extractMetadata(MediaMetadataRetriever.METADATA_KEY_HAS_AUDIO) == "yes")
            return out
        } finally {
            try { m.release() } catch (e: Exception) {}
        }
    }

    fun frames(a: JSONObject): JSONObject {
        val m = MediaMetadataRetriever()
        val out = JSONArray()
        try {
            m.setDataSource(a.getString("path"))
            val times = a.optJSONArray("times") ?: JSONArray()
            for (i in 0 until times.length()) {
                val t = times.getDouble(i)
                val frame = m.getFrameAtTime((t * 1_000_000).toLong(), MediaMetadataRetriever.OPTION_CLOSEST_SYNC) ?: continue
                out.put(encode(frame, a.optInt("max_width", 640), a.optInt("quality", 70),
                    a.optInt("max_bytes", 180_000)).put("t_s", t))
            }
        } finally {
            try { m.release() } catch (e: Exception) {}
        }
        return JSONObject().put("frames", out)
    }
}
