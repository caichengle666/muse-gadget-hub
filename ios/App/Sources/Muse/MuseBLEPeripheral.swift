// Portions adapted from the Muse Gadget SDK (linux/src/musegadget/ble_setup.py, commit 6a1630e),
// Copyright (c) Meta Platforms, Inc. and affiliates. Licensed under the Apache License, Version 2.0.
// Modified for MuseDive for iPhone (Copyright 2026 notef, Apache-2.0); copied into muse-gadget-hub
// ios/ with the user agent renamed (MuseLink) and the LAB_PAD guard removed. See ios/NOTICE.

import CoreBluetooth
import Foundation

/// Built-in iOS BLE GATT peripheral (`MG-ios` + setup service UUID `7fdd3d1c-...`)
/// so users with a second phone (another iPhone or Android running the official Muse app)
/// can pair MuseDive directly without a Mac or PC.
@MainActor
final class MuseBLEPeripheral: NSObject, ObservableObject {
    static let advertisedName = "MG-ios"

    enum Phase: Equatable {
        case idle
        case starting
        case advertising
        case connected
        case paired(nodeId: String)
        case failed(String)
    }

    @Published private(set) var phase: Phase = .idle
    @Published private(set) var showRecoveryHint = false

    var onPaired: ((MusePairingRecord) -> String?)?

    private let serviceUUID = CBUUID(string: MuseBLEConstants.serviceUUID)
    private let rxUUID = CBUUID(string: MuseBLEConstants.rxUUID)
    private let txUUID = CBUUID(string: MuseBLEConstants.txUUID)
    private static let plaintextStatuses: Set<String> = [
        "error_encryption_required",
        "error_pairing_invalid_hello",
        "error_pairing_unavailable",
        "error_pairing_decrypt",
    ]

    private var manager: CBPeripheralManager?
    private var txChar: CBMutableCharacteristic?
    private var subscribedCentral: CBCentral?
    private let assembler = MuseBLEChunkAssembler()
    private var session: MusePairingSession?
    private var sdkToken = ""
    private var plaintextBlocked = false
    private var txQueue = [Data]()
    private var txTimerScheduled = false
    private var lastTXValue = Data()
    private var didEverSubscribe = false
    private var connectionGeneration: UInt64 = 0
    private var advertisingGeneration: UInt64 = 0
    private var activeVerifyTask: URLSessionDataTask?
    private let chunkStaggerSeconds: TimeInterval = 0.05

    var isRunning: Bool {
        switch phase {
        case .starting, .advertising, .connected: return true
        case .idle, .paired, .failed: return false
        }
    }

    func start(sdkToken raw: String) {
        let token = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard token.hasPrefix("mgst_"), token.count >= 12 else {
            phase = .failed(String(localized: "Enter a Muse SDK token starting with mgst_."))
            return
        }
        stop()
        sdkToken = token
        showRecoveryHint = false
        didEverSubscribe = false
        let hex6 = String(format: "%06x", UInt32.random(in: 0...0xFFFFFF))
        let b1 = hex6.prefix(2), b2 = hex6.dropFirst(2).prefix(2), b3 = hex6.suffix(2)
        let mac = "02:ad:70:\(b1):\(b2):\(b3)"
        session = MusePairingSession(
            nodeId: "gadget-\(hex6)",
            deviceId: "hatch-link:\(mac)",
            mac: mac,
            firmwareVersion: MuseBLEAdvertisement.defaultFirmwareVersion,
            sdkToken: token
        )
        phase = .starting
        advertisingGeneration &+= 1
        manager = CBPeripheralManager(delegate: self, queue: .main)
    }

    func stop() {
        advertisingGeneration &+= 1
        connectionGeneration &+= 1
        activeVerifyTask?.cancel()
        activeVerifyTask = nil
        if let manager, manager.state == .poweredOn {
            manager.stopAdvertising()
            manager.removeAllServices()
        }
        manager?.delegate = nil
        manager = nil
        txChar = nil
        subscribedCentral = nil
        txQueue.removeAll()
        txTimerScheduled = false
        lastTXValue = Data()
        assembler.reset()
        plaintextBlocked = false
        session = nil
        showRecoveryHint = false
        if case .paired = phase {
            // preserve paired status
        } else {
            phase = .idle
        }
    }

    // MARK: - Protocol handling

    private func handleMessage(_ raw: Data, decrypted: Bool) {
        guard let session else { return }
        guard let obj = (try? JSONSerialization.jsonObject(with: raw)) as? [String: Any] else {
            sendStatus("error_invalid_command")
            return
        }
        let action = (obj["action"] as? String) ?? ""
        let sensitive: Set<String> = ["provision", "provision_v2", "wifi_scan", "ota", "device.ota", "unpair", "set_wifi", "set_auth"]

        if !decrypted && action == "pairing_client_hello" {
            do {
                let ready = try session.handleHello(obj)
                plaintextBlocked = true
                sendJSON(ready)
            } catch MusePairingError.status(let st) {
                sendStatus(st)
            } catch {
                sendStatus("error_pairing_invalid_hello")
            }
        } else if !decrypted && action == "pairing_encrypted" {
            do {
                let plain = try session.decrypt(obj)
                handleMessage(Data(plain.utf8), decrypted: true)
            } catch MusePairingError.status(let st) {
                sendStatus(st)
            } catch {
                sendStatus("error_pairing_decrypt")
            }
        } else if action == "get_device_info" {
            sendJSON(session.deviceInfo(networkReady: true))
        } else if !decrypted && plaintextBlocked {
            // ignore plaintext after pairing started
        } else if !decrypted && sensitive.contains(action) {
            sendStatus("error_encryption_required")
        } else if decrypted && action == "pairing_client_finished" {
            if session.handleClientFinished(obj) {
                sendStatus("pairing_confirmed")
            } else {
                sendStatus("error_pairing_decrypt")
            }
        } else if decrypted && sensitive.contains(action) && !session.isConfirmed {
            sendStatus("error_pairing_confirm_required")
        } else if decrypted && action == "wifi_scan" {
            sendEncryptedJSON([
                "type": "wifi_scan_result",
                "networks": [["ssid": "Use current connection", "rssi": -40, "secure": false]],
            ])
        } else if decrypted && action == "provision_v2" {
            handleProvision(obj)
        } else {
            sendStatus("error_unknown_action")
        }
    }

    private func handleProvision(_ cmd: [String: Any]) {
        guard let session else { return }
        func str(_ k: String) -> String { (cmd[k] as? String) ?? "" }
        guard cmd["ssid"] is String, cmd["password"] is String,
              !str("access_token").isEmpty, !str("refresh_token").isEmpty,
              str("token_type") == "device" else {
            sendStatus("error_missing_credentials")
            return
        }
        let apiURL = str("api_url")
        let apiURLv2 = str("api_url_v2")
        let noiseHost = str("noise_host")
        guard MuseServerHosts.apiAllowed(apiURL),
              MuseServerHosts.apiAllowed(apiURLv2),
              MuseServerHosts.noiseAllowed(noiseHost) else {
            sendStatus("error_invalid_host")
            return
        }
        guard activeVerifyTask == nil else {
            sendStatus("error_operation_in_progress")
            return
        }
        guard session.markProvisioning() else {
            sendStatus("error_pairing_confirm_required")
            return
        }

        let record = MusePairingRecord(
            node_id: session.nodeId,
            access_token: str("access_token"),
            refresh_token: str("refresh_token"),
            username: str("username"),
            api_url: apiURL,
            api_url_v2: apiURLv2.isEmpty ? MuseBLEConstants.defaultAPIBase : apiURLv2,
            noise_host: noiseHost.isEmpty ? MuseBLEConstants.defaultNoiseHost : noiseHost,
            preferred_vm_id: MuseVMSelector.sanitizePreferredVM(cmd["preferred_vm_id"]),
            sdk_token: sdkToken
        )

        sendStatus("wifi_connecting")
        sendStatus("wifi_connected")

        let root = MuseServerHosts.apiConnectRoot(MuseServerHosts.apiRoot(record.api_url_v2))
        guard let url = URL(string: root + "/fetch_vms") else {
            sendStatus("error_invalid_host")
            return
        }
        var req = URLRequest(url: url)
        req.httpMethod = "GET"
        req.setValue("Bearer \(record.access_token)", forHTTPHeaderField: "Authorization")
        req.setValue("1.0.0", forHTTPHeaderField: "X-API-Version")
        req.setValue(MuseLink.userAgent, forHTTPHeaderField: "User-Agent")

        let gen = connectionGeneration
        let task = MuseProxy.session().dataTask(with: req) { [weak self] data, resp, err in
            Task { @MainActor [weak self] in
                guard let self, self.connectionGeneration == gen, self.session?.currentState == .provisioning else { return }
                self.activeVerifyTask = nil
                let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
                guard err == nil, code == 200, let data,
                      let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                      json["vm_list"] is [Any] else {
                    self.sendStatus("error_auth_failed")
                    return
                }
                if let saveErr = self.onPaired?(record) {
                    self.sendStatus("error_storage")
                    self.phase = .failed(saveErr)
                    return
                }
                self.sendStatus("auth_ok")
                self.phase = .paired(nodeId: record.node_id)
                let stopGen = self.advertisingGeneration
                DispatchQueue.main.asyncAfter(deadline: .now() + 1.2) { [weak self] in
                    guard let self, self.advertisingGeneration == stopGen else { return }
                    self.stop()
                }
            }
        }
        activeVerifyTask = task
        task.resume()
    }

    // MARK: - TX helpers

    private func sendJSON(_ obj: [String: Any]) {
        guard let data = try? JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys, .withoutEscapingSlashes]) else { return }
        enqueueChunked(data)
    }

    private func sendEncryptedJSON(_ obj: [String: Any]) {
        guard let data = try? JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys, .withoutEscapingSlashes]),
              let text = String(data: data, encoding: .utf8),
              let env = session?.encryptJSON(text) else { return }
        sendJSON(env)
    }

    private func sendStatus(_ status: String) {
        if let env = session?.encryptStatus(status) {
            sendJSON(env)
        } else if !plaintextBlocked, Self.plaintextStatuses.contains(status) {
            enqueueRaw([Data(status.utf8)])
        }
    }

    private func enqueueChunked(_ data: Data) {
        let maxPayload = subscribedCentral?.maximumUpdateValueLength ?? 157
        let mtu = max(23, min(maxPayload, 160) + 3)
        guard let chunks = try? MuseBLEFraming.encodeChunks(data, mtu: mtu) else { return }
        enqueueRaw(chunks)
    }

    private func enqueueRaw(_ packets: [Data]) {
        txQueue.append(contentsOf: packets)
        drainTX()
    }

    private func drainTX() {
        guard !txTimerScheduled, !txQueue.isEmpty,
              let manager, let txChar, let central = subscribedCentral else { return }
        let next = txQueue[0]
        lastTXValue = next
        if manager.updateValue(next, for: txChar, onSubscribedCentrals: [central]) {
            txQueue.removeFirst()
            let gen = connectionGeneration
            txTimerScheduled = true
            DispatchQueue.main.asyncAfter(deadline: .now() + chunkStaggerSeconds) { [weak self] in
                guard let self, self.connectionGeneration == gen else { return }
                self.txTimerScheduled = false
                self.drainTX()
            }
        }
    }
}

extension MuseBLEPeripheral: CBPeripheralManagerDelegate {
    nonisolated func peripheralManagerDidUpdateState(_ peripheral: CBPeripheralManager) {
        let state = peripheral.state
        Task { @MainActor [weak self] in
            guard let self, self.manager === peripheral else { return }
            switch state {
            case .poweredOn:
                peripheral.removeAllServices()
                let rx = CBMutableCharacteristic(
                    type: self.rxUUID,
                    properties: [.write, .writeWithoutResponse],
                    value: nil,
                    permissions: [.writeable]
                )
                let tx = CBMutableCharacteristic(
                    type: self.txUUID,
                    properties: [.read, .notify],
                    value: nil,
                    permissions: [.readable]
                )
                self.txChar = tx
                let service = CBMutableService(type: self.serviceUUID, primary: true)
                service.characteristics = [rx, tx]
                peripheral.add(service)
            case .poweredOff:
                self.phase = .failed(String(localized: "Turn Bluetooth on in Settings and try again."))
            case .unauthorized:
                self.phase = .failed(String(localized: "Allow Bluetooth access for MuseDive in Settings."))
            case .unsupported:
                self.phase = .failed(String(localized: "This device cannot advertise over Bluetooth LE."))
            default:
                break
            }
        }
    }

    nonisolated func peripheralManager(_ peripheral: CBPeripheralManager, didAdd service: CBService, error: Error?) {
        let errText = error?.localizedDescription
        Task { @MainActor [weak self] in
            guard let self, self.manager === peripheral else { return }
            if let errText {
                self.phase = .failed(errText)
                return
            }
            peripheral.startAdvertising([
                CBAdvertisementDataLocalNameKey: Self.advertisedName,
                CBAdvertisementDataServiceUUIDsKey: [self.serviceUUID],
            ])
        }
    }

    nonisolated func peripheralManagerDidStartAdvertising(_ peripheral: CBPeripheralManager, error: Error?) {
        let errText = error?.localizedDescription
        Task { @MainActor [weak self] in
            guard let self, self.manager === peripheral else { return }
            if let errText {
                self.phase = .failed(errText)
                return
            }
            self.phase = .advertising
            let advGen = self.advertisingGeneration
            DispatchQueue.main.asyncAfter(deadline: .now() + 20) { [weak self] in
                guard let self, self.advertisingGeneration == advGen, !self.didEverSubscribe else { return }
                self.showRecoveryHint = true
            }
        }
    }

    nonisolated func peripheralManager(_ peripheral: CBPeripheralManager, central: CBCentral, didSubscribeTo characteristic: CBCharacteristic) {
        Task { @MainActor [weak self] in
            guard let self, self.manager === peripheral else { return }
            if let existing = self.subscribedCentral, existing.identifier != central.identifier { return }
            self.didEverSubscribe = true
            self.showRecoveryHint = false
            self.subscribedCentral = central
            self.connectionGeneration &+= 1
            self.phase = .connected
            self.drainTX()
        }
    }

    nonisolated func peripheralManager(_ peripheral: CBPeripheralManager, central: CBCentral, didUnsubscribeFrom characteristic: CBCharacteristic) {
        Task { @MainActor [weak self] in
            guard let self, self.manager === peripheral else { return }
            guard self.subscribedCentral?.identifier == central.identifier else { return }
            self.connectionGeneration &+= 1
            self.subscribedCentral = nil
            self.txQueue.removeAll()
            self.txTimerScheduled = false
            self.lastTXValue = Data()
            self.activeVerifyTask?.cancel()
            self.activeVerifyTask = nil
            self.assembler.reset()
            self.plaintextBlocked = false
            self.session?.reset()
            if case .paired = self.phase { return }
            self.phase = .advertising
        }
    }

    nonisolated func peripheralManager(_ peripheral: CBPeripheralManager, didReceiveRead request: CBATTRequest) {
        Task { @MainActor [weak self] in
            guard let self, self.manager === peripheral else { return }
            guard request.characteristic.uuid == self.txUUID else {
                peripheral.respond(to: request, withResult: .readNotPermitted)
                return
            }
            if let sub = self.subscribedCentral, request.central.identifier != sub.identifier {
                peripheral.respond(to: request, withResult: .insufficientAuthorization)
                return
            }
            if request.offset > self.lastTXValue.count {
                peripheral.respond(to: request, withResult: .invalidOffset)
                return
            }
            request.value = self.lastTXValue.subdata(in: request.offset..<self.lastTXValue.count)
            peripheral.respond(to: request, withResult: .success)
        }
    }

    nonisolated func peripheralManager(_ peripheral: CBPeripheralManager, didReceiveWrite requests: [CBATTRequest]) {
        Task { @MainActor [weak self] in
            guard let self, self.manager === peripheral, !requests.isEmpty else { return }
            guard let sub = self.subscribedCentral else {
                peripheral.respond(to: requests[0], withResult: .insufficientAuthorization)
                return
            }
            var writes: [Data] = []
            for req in requests {
                let value = req.value ?? Data()
                if req.central.identifier != sub.identifier || req.characteristic.uuid != self.rxUUID {
                    peripheral.respond(to: requests[0], withResult: .writeNotPermitted)
                    return
                } else if req.offset == 0 {
                    writes.append(value)
                } else if req.offset == writes.last?.count {
                    writes[writes.count - 1].append(value)
                } else {
                    peripheral.respond(to: requests[0], withResult: .invalidOffset)
                    return
                }
            }
            peripheral.respond(to: requests[0], withResult: .success)
            let gen = self.connectionGeneration
            for value in writes {
                if let message = self.assembler.feed(value) {
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.02) { [weak self] in
                        guard let self, self.connectionGeneration == gen else { return }
                        self.handleMessage(message, decrypted: false)
                    }
                }
            }
        }
    }

    nonisolated func peripheralManagerIsReady(toUpdateSubscribers peripheral: CBPeripheralManager) {
        Task { @MainActor [weak self] in
            guard let self, self.manager === peripheral else { return }
            self.drainTX()
        }
    }
}
