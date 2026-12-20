package com.musegadget.hub

import android.annotation.SuppressLint
import android.bluetooth.BluetoothAdapter
import android.bluetooth.BluetoothDevice
import android.bluetooth.BluetoothGatt
import android.bluetooth.BluetoothGattCharacteristic
import android.bluetooth.BluetoothGattDescriptor
import android.bluetooth.BluetoothGattServer
import android.bluetooth.BluetoothGattServerCallback
import android.bluetooth.BluetoothGattService
import android.bluetooth.BluetoothManager
import android.bluetooth.BluetoothProfile
import android.bluetooth.le.AdvertiseCallback
import android.bluetooth.le.AdvertiseData
import android.bluetooth.le.AdvertiseSettings
import android.content.Context
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.ParcelUuid
import android.util.Base64
import android.util.Log
import org.json.JSONArray
import org.json.JSONObject
import java.util.UUID
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * Pairing over Bluetooth: the phone advertises as a Muse gadget and serves
 * the same GATT services the PC version does (gatt.py, ESP32 order), so the
 * Muse app on another phone provisions it. The setup protocol itself runs
 * in Python (droidapp); this class only moves bytes.
 */
@SuppressLint("MissingPermission")
object GadgetBle {
    private const val TAG = "GadgetBle"
    private fun u(s: String): UUID = UUID.fromString(s)
    private fun u16(v: Int): UUID = u(String.format("0000%04x-0000-1000-8000-00805f9b34fb", v))

    val SETUP_SERVICE = u("7fdd3d1c-38ea-46cf-8b46-314ecf5f240c")
    private val SETUP_RX = u("4d593029-28a2-4a6e-a1f0-3c2d5e8f9b01")
    private val SETUP_TX = u("d75dc4ca-7b2b-4e9c-8f0a-1d2e3f4a5b6c")
    val MG_SERVICE = u("65e6635d-174a-4af0-805e-d1eded7c2a63")
    private val MG_CONTROL = u("732ce4ab-9f36-4f11-9147-0bac4fce97c4")
    private val MG_DATA = u("5b84afdf-3b31-4fef-89e6-514a4a97abb3")
    private val NUS_SERVICE = u("6e400001-b5a3-f393-e0a9-e50e24dcca9e")
    private val NUS_RX = u("6e400002-b5a3-f393-e0a9-e50e24dcca9e")
    private val NUS_TX = u("6e400003-b5a3-f393-e0a9-e50e24dcca9e")
    private val SMP_SERVICE = u("8d53dc1d-1db7-4cd3-868b-8a527460aa84")
    private val SMP_CHAR = u("da2e7828-fbce-4e01-ae9e-261174997c48")
    private val FACTORY_SERVICE = u("9fc8783a-cabc-412c-b3c9-eac8e168cc9e")
    private val FACTORY_DEVINFO = u("132fbe4a-3de5-423e-96ea-1dcd09170c4c")
    private val FACTORY_BUTTON = u("26b985c8-8074-4111-8401-1e74702ad718")
    private val MUSE_SERVICE = u("4d475342-0001-4000-8000-6c696e6b6267")
    private val MUSE_STATUS = u("4d475342-0002-4000-8000-6c696e6b6267")
    private val CCCD = u16(0x2902)
    /** Same caps as gatt.py MAX_PREPARE_QUEUE / MAX_PREPARE_BYTES. */
    private const val MAX_PREPARE_QUEUE = 64
    private const val MAX_PREPARE_BYTES = 4096
    /** ATT "Prepare Queue Full"; BluetoothGatt has no constant for it. */
    private const val GATT_PREPARE_QUEUE_FULL = 0x09

    /** One queued prepared write: characteristic, offset and value. */
    private class Prepared(val uuid: UUID, val offset: Int, val value: ByteArray)

    private val main = Handler(Looper.getMainLooper())
    @Volatile private var server: BluetoothGattServer? = null
    @Volatile private var adapter: BluetoothAdapter? = null
    @Volatile private var device: BluetoothDevice? = null
    private var setupTx: BluetoothGattCharacteristic? = null
    private var mgControl: BluetoothGattCharacteristic? = null
    /** Guarded by itself: binder callbacks and stop() touch it from different threads. */
    private val prepared = ArrayList<Prepared>()
    @Volatile private var sent: CountDownLatch? = null
    @Volatile private var addedService: CountDownLatch? = null
    @Volatile private var addedStatus = BluetoothGatt.GATT_SUCCESS
    private var rotateTurn = 0
    @Volatile private var advertising = false
    /** Guards advertising, the rotate timer and [session]: start/stop run on the pairing
     *  thread, the rotate timer on the main thread. Never held while waiting for anything. */
    private val advLock = Any()
    /** Bumped by every start and stop: a rotate tick from an older session does nothing. */
    private var session = 0
    private var rotating: Runnable? = null
    @Volatile var lastError: String = ""
        private set

    /**
     * Start serving and advertising under ``name``; false with lastError when it cannot.
     * Blocks up to 3 s per service: call it off the main thread (the add callback may be
     * delivered on the main looper's binder path).
     */
    @Synchronized
    fun start(c: Context, name: String, nodeId: String, firmware: String): Boolean {
        stop(c)
        val manager = c.getSystemService(Context.BLUETOOTH_SERVICE) as BluetoothManager
        val bt = manager.adapter ?: return fail("this phone has no Bluetooth")
        if (!bt.isEnabled) return fail("Bluetooth is off")
        if (!bt.isMultipleAdvertisementSupported || bt.bluetoothLeAdvertiser == null)
            return fail("this phone cannot advertise over Bluetooth LE")
        adapter = bt
        // The name the Muse app looks for travels as the phone's Bluetooth name.
        if (Prefs.savedBtName(c) == null) Prefs.setSavedBtName(c, bt.name ?: "")
        bt.name = name
        val gatt = manager.openGattServer(c, callback) ?: return fail("could not open a GATT server")
        server = gatt
        for (service in services(name, nodeId, firmware)) {
            val latch = CountDownLatch(1)
            addedStatus = BluetoothGatt.GATT_SUCCESS
            addedService = latch
            if (!gatt.addService(service) || !latch.await(3, TimeUnit.SECONDS)) {
                stop(c)
                return fail("could not add GATT service ${service.uuid}")
            }
            if (addedStatus != BluetoothGatt.GATT_SUCCESS) {
                val status = addedStatus
                stop(c)
                return fail("could not add GATT service ${service.uuid} (status $status)")
            }
        }
        synchronized(advLock) {
            val mine = ++session
            advertise(true)
            val tick = object : Runnable {
                override fun run() {
                    synchronized(advLock) {
                        // stop() (or a newer start) since: leave advertising as that left it.
                        if (mine != session || server == null) return
                        if (device == null) advertise(++rotateTurn % 2 == 0)
                        main.postDelayed(this, 2000)
                    }
                }
            }
            rotating = tick
            main.postDelayed(tick, 2000)
        }
        return true
    }

    @Synchronized
    fun stop(c: Context) {
        synchronized(advLock) {
            session++
            rotating?.let { main.removeCallbacks(it) }
            rotating = null
            stopAdvertising()
        }
        device?.let { server?.cancelConnection(it) }
        device = null
        server?.close()
        server = null
        synchronized(prepared) { prepared.clear() }
        val saved = Prefs.savedBtName(c)
        val bt = adapter ?: (c.getSystemService(Context.BLUETOOTH_SERVICE) as BluetoothManager).adapter
        if (saved != null && bt != null) {
            try { bt.name = saved } catch (e: Exception) { Log.w(TAG, "restore name: $e") }
            Prefs.setSavedBtName(c, null)
        }
    }

    private fun fail(why: String): Boolean {
        lastError = why
        return false
    }

    // -- the GATT database (gatt.py build_database, profile esp32) ----------------

    private fun char(uuid: UUID, props: Int, value: ByteArray? = null, notify: Boolean = false): BluetoothGattCharacteristic {
        var perms = 0
        if (props and BluetoothGattCharacteristic.PROPERTY_READ != 0) perms = perms or BluetoothGattCharacteristic.PERMISSION_READ
        if (props and (BluetoothGattCharacteristic.PROPERTY_WRITE or BluetoothGattCharacteristic.PROPERTY_WRITE_NO_RESPONSE) != 0)
            perms = perms or BluetoothGattCharacteristic.PERMISSION_WRITE
        val ch = BluetoothGattCharacteristic(uuid, props, perms)
        if (value != null) ch.value = value
        if (notify) ch.addDescriptor(BluetoothGattDescriptor(CCCD,
            BluetoothGattDescriptor.PERMISSION_READ or BluetoothGattDescriptor.PERMISSION_WRITE))
        return ch
    }

    private fun service(uuid: UUID, vararg chars: BluetoothGattCharacteristic) =
        BluetoothGattService(uuid, BluetoothGattService.SERVICE_TYPE_PRIMARY).apply { chars.forEach { addCharacteristic(it) } }

    private fun services(name: String, nodeId: String, firmware: String): List<BluetoothGattService> {
        val R = BluetoothGattCharacteristic.PROPERTY_READ
        val W = BluetoothGattCharacteristic.PROPERTY_WRITE
        val WNR = BluetoothGattCharacteristic.PROPERTY_WRITE_NO_RESPONSE
        val N = BluetoothGattCharacteristic.PROPERTY_NOTIFY
        val tx = char(SETUP_TX, R or N, ByteArray(0), notify = true)
        setupTx = tx
        val control = char(MG_CONTROL, WNR or N, notify = true)
        mgControl = control
        val info = JSONObject().put("node", nodeId).put("version", firmware).put("serial", "(none)")
            .put("colour", "(none)").put("region", "(none)").put("verify", "").toString()
        Log.i(TAG, "serving GATT as $name")
        return listOf(
            service(SETUP_SERVICE, char(SETUP_RX, W or WNR), tx),
            service(FACTORY_SERVICE, char(FACTORY_DEVINFO, R, info.toByteArray()),
                char(FACTORY_BUTTON, R or N, byteArrayOf(0), notify = true)),
            service(MUSE_SERVICE, char(MUSE_STATUS, R or N, "{}".toByteArray(), notify = true)),
            service(MG_SERVICE, control, char(MG_DATA, WNR or N, notify = true)),
            service(u16(0x180F), char(u16(0x2A19), R or N, byteArrayOf(100), notify = true)),
            service(u16(0x180A),
                char(u16(0x2A29), R, "Waveshare".toByteArray()),
                char(u16(0x2A24), R, "Waveshare ESP32-S3-Touch-AMOLED-1.75C".toByteArray()),
                char(u16(0x2A26), R, firmware.toByteArray()),
                char(u16(0x2A28), R, "mg1".toByteArray())),
            service(NUS_SERVICE, char(NUS_RX, W or WNR), char(NUS_TX, N, notify = true)),
            service(SMP_SERVICE, char(SMP_CHAR, W or WNR or N, notify = true)),
        )
    }

    // -- advertising: the setup and musegadgets UUIDs in turn, as ESP32 gadgets do --

    private val advertiseCallback = object : AdvertiseCallback() {
        override fun onStartFailure(errorCode: Int) { lastError = "advertising failed ($errorCode)" }
    }

    /** Called with advLock held. */
    private fun advertise(setupTurn: Boolean) {
        val le = adapter?.bluetoothLeAdvertiser ?: return
        stopAdvertising()
        val settings = AdvertiseSettings.Builder()
            .setAdvertiseMode(AdvertiseSettings.ADVERTISE_MODE_LOW_LATENCY)
            .setTxPowerLevel(AdvertiseSettings.ADVERTISE_TX_POWER_HIGH)
            .setConnectable(true).setTimeout(0).build()
        val data = AdvertiseData.Builder().setIncludeDeviceName(false)
            .addServiceUuid(ParcelUuid(if (setupTurn) SETUP_SERVICE else MG_SERVICE))
        if (setupTurn) data.addManufacturerData(0xFFFF, byteArrayOf(0x02))
        val response = AdvertiseData.Builder().setIncludeDeviceName(true).build()
        le.startAdvertising(settings, data.build(), response, advertiseCallback)
        advertising = true
    }

    /** Called with advLock held. */
    private fun stopAdvertising() {
        if (advertising) {
            try { adapter?.bluetoothLeAdvertiser?.stopAdvertising(advertiseCallback) } catch (e: Exception) {}
            advertising = false
        }
    }

    // -- traffic -------------------------------------------------------------------

    private val callback = object : BluetoothGattServerCallback() {
        override fun onServiceAdded(status: Int, service: BluetoothGattService?) {
            addedStatus = status
            addedService?.countDown()
        }

        override fun onConnectionStateChange(d: BluetoothDevice, status: Int, newState: Int) {
            if (newState == BluetoothProfile.STATE_CONNECTED) {
                device = d
                Log.i(TAG, "connected ${d.address}")
                main.post { synchronized(advLock) { stopAdvertising() } }
            } else if (newState == BluetoothProfile.STATE_DISCONNECTED && d == device) {
                device = null
                synchronized(prepared) { prepared.clear() }
                Log.i(TAG, "disconnected")
                Py.raw("pair_disconnect")
            }
        }

        override fun onMtuChanged(d: BluetoothDevice, mtu: Int) {
            Py.raw("pair_mtu", mtu)
        }

        override fun onCharacteristicReadRequest(d: BluetoothDevice, requestId: Int, offset: Int,
                                                 ch: BluetoothGattCharacteristic) {
            val value = ch.value ?: ByteArray(0)
            if (offset > value.size) {
                server?.sendResponse(d, requestId, BluetoothGatt.GATT_INVALID_OFFSET, offset, null)
                return
            }
            server?.sendResponse(d, requestId, BluetoothGatt.GATT_SUCCESS, offset, value.copyOfRange(offset, value.size))
        }

        override fun onCharacteristicWriteRequest(d: BluetoothDevice, requestId: Int, ch: BluetoothGattCharacteristic,
                                                  preparedWrite: Boolean, responseNeeded: Boolean, offset: Int,
                                                  value: ByteArray?) {
            val bytes = value ?: ByteArray(0)
            if (preparedWrite) {
                // Capped like gatt.py: a peer cannot grow the queue without bound.
                val status = synchronized(prepared) {
                    when {
                        offset < 0 || offset > MAX_PREPARE_BYTES -> BluetoothGatt.GATT_INVALID_OFFSET
                        prepared.size >= MAX_PREPARE_QUEUE ||
                            prepared.sumOf { it.value.size } + bytes.size > MAX_PREPARE_BYTES ||
                            offset + bytes.size > MAX_PREPARE_BYTES -> GATT_PREPARE_QUEUE_FULL
                        else -> {
                            prepared.add(Prepared(ch.uuid, offset, bytes))
                            BluetoothGatt.GATT_SUCCESS
                        }
                    }
                }
                if (responseNeeded) server?.sendResponse(d, requestId, status, offset,
                    if (status == BluetoothGatt.GATT_SUCCESS) bytes else null)
                return
            }
            deliver(ch.uuid, bytes)
            if (responseNeeded) server?.sendResponse(d, requestId, BluetoothGatt.GATT_SUCCESS, offset, bytes)
        }

        override fun onExecuteWrite(d: BluetoothDevice, requestId: Int, execute: Boolean) {
            val held = synchronized(prepared) { ArrayList(prepared).also { prepared.clear() } }
            if (execute) {
                // Assemble per characteristic in offset order (gatt.py _execute_write), then deliver once each.
                val assembled = LinkedHashMap<UUID, ByteArray>()
                for (p in held) {
                    val buf = assembled[p.uuid] ?: ByteArray(0)
                    val end = maxOf(buf.size, p.offset + p.value.size)
                    val grown = if (end > buf.size) buf.copyOf(end) else buf
                    System.arraycopy(p.value, 0, grown, p.offset, p.value.size)
                    assembled[p.uuid] = grown
                }
                assembled.forEach { (uuid, buf) -> deliver(uuid, buf) }
            }
            server?.sendResponse(d, requestId, BluetoothGatt.GATT_SUCCESS, 0, null)
        }

        override fun onDescriptorReadRequest(d: BluetoothDevice, requestId: Int, offset: Int, desc: BluetoothGattDescriptor) {
            server?.sendResponse(d, requestId, BluetoothGatt.GATT_SUCCESS, 0, desc.value ?: byteArrayOf(0, 0))
        }

        override fun onDescriptorWriteRequest(d: BluetoothDevice, requestId: Int, desc: BluetoothGattDescriptor,
                                              preparedWrite: Boolean, responseNeeded: Boolean, offset: Int,
                                              value: ByteArray?) {
            desc.value = value
            if (responseNeeded) server?.sendResponse(d, requestId, BluetoothGatt.GATT_SUCCESS, offset, value)
        }

        override fun onNotificationSent(d: BluetoothDevice, status: Int) {
            sent?.countDown()
        }
    }

    private fun deliver(uuid: UUID, bytes: ByteArray) {
        when (uuid) {
            SETUP_RX -> Py.raw("pair_write", bytes)
            MG_CONTROL -> {
                val answers = Py.list("pair_mg_control", bytes)
                val ch = mgControl ?: return
                Thread {
                    for (i in 0 until answers.length()) send(ch, Base64.decode(answers.getString(i), Base64.NO_WRAP))
                }.start()
            }
        }
    }

    /** One notification, waiting until the stack has sent it (Android allows one at a time). */
    @Synchronized
    private fun send(ch: BluetoothGattCharacteristic, bytes: ByteArray): Boolean {
        val d = device ?: return false
        val s = server ?: return false
        val latch = CountDownLatch(1)
        sent = latch
        val queued = if (Build.VERSION.SDK_INT >= 33) {
            s.notifyCharacteristicChanged(d, ch, false, bytes) == BluetoothGatt.GATT_SUCCESS
        } else {
            @Suppress("DEPRECATION")
            ch.value = bytes
            @Suppress("DEPRECATION")
            s.notifyCharacteristicChanged(d, ch, false)
        }
        return queued && latch.await(2, TimeUnit.SECONDS)
    }

    /** Python's setup protocol sends its framed packets on the setup TX characteristic. */
    fun notify(packets: JSONArray): JSONObject {
        val ch = setupTx ?: throw BridgeError("pairing is not running")
        var count = 0
        for (i in 0 until packets.length()) {
            val bytes = Base64.decode(packets.getString(i), Base64.NO_WRAP)
            @Suppress("DEPRECATION")
            ch.value = bytes        // a read after the notification sees the same value
            if (!send(ch, bytes)) throw BridgeError("the phone pairing with us did not take a notification")
            count++
        }
        return JSONObject().put("sent", count)
    }

    fun disconnect(delayMs: Long): JSONObject {
        main.postDelayed({ device?.let { server?.cancelConnection(it) } }, delayMs)
        return JSONObject().put("disconnecting", true)
    }
}
