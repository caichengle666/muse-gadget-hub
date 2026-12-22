// Portions translated from the Muse Gadget SDK (linux/src/musegadget/noise/ and link_client.py, commit 6a1630e),
// Copyright (c) Meta Platforms, Inc. and affiliates. Licensed under the Apache License, Version 2.0.
// Modified for MuseDive for iPhone (Copyright 2026 notef, Apache-2.0); copied unchanged
// into muse-gadget-hub ios/ from github.com/notef-neighbor/musedive-iphone. See ios/NOTICE.

import CryptoKit
import Foundation

/// Minimal protobuf primitives and Noise XX (`Noise_XX_25519_AESGCM_SHA256`) transport
/// compatible with the Muse Gadget SDK (`linux/src/musegadget/noise/`).
enum MuseNoiseError: Error, LocalizedError, Equatable {
    case proto(String)
    case protocolError(String)
    case poisoned
    case payloadTooLarge(Int)

    var errorDescription: String? {
        switch self {
        case .proto(let msg): "Muse protobuf error: \(msg)"
        case .protocolError(let msg): "Muse Noise error: \(msg)"
        case .poisoned: "Muse Noise state poisoned after prior failure"
        case .payloadTooLarge(let n): "Muse payload too large (\(n) bytes)"
        }
    }
}

// MARK: - Protobuf wire helpers

enum MuseProto {
    static let wireVarint = 0
    static let wireFixed64 = 1
    static let wireDelimited = 2
    static let wireFixed32 = 5

    static func encodeVarint(_ value: UInt64) -> Data {
        var v = value
        var out = Data()
        while true {
            let byte = UInt8(v & 0x7F)
            v >>= 7
            if v != 0 {
                out.append(byte | 0x80)
            } else {
                out.append(byte)
                return out
            }
        }
    }

    static func encodeKey(field: Int, wireType: Int) -> Data {
        encodeVarint(UInt64((field << 3) | wireType))
    }

    static func varintField(_ field: Int, _ value: UInt64) -> Data {
        encodeKey(field: field, wireType: wireVarint) + encodeVarint(value)
    }

    static func int64Field(_ field: Int, _ value: Int64) -> Data {
        varintField(field, UInt64(bitPattern: value))
    }

    static func int32Field(_ field: Int, _ value: Int32) -> Data {
        varintField(field, UInt64(bitPattern: Int64(value)))
    }

    static func uint32Field(_ field: Int, _ value: UInt32) -> Data {
        varintField(field, UInt64(value))
    }

    static func boolField(_ field: Int, _ value: Bool) -> Data {
        varintField(field, value ? 1 : 0)
    }

    static func delimitedField(_ field: Int, _ payload: Data) -> Data {
        encodeKey(field: field, wireType: wireDelimited) + encodeVarint(UInt64(payload.count)) + payload
    }

    static func stringField(_ field: Int, _ value: String) -> Data {
        delimitedField(field, Data(value.utf8))
    }

    static func readVarint(_ data: Data, offset: inout Int) throws -> UInt64 {
        var value: UInt64 = 0
        var shift: UInt64 = 0
        for i in 0..<10 {
            guard offset < data.count else { throw MuseNoiseError.proto("truncated varint") }
            let byte = data[data.startIndex + offset]
            offset += 1
            if i == 9 && (byte & 0xFE) != 0 {
                throw MuseNoiseError.proto("malformed varint")
            }
            value |= UInt64(byte & 0x7F) << shift
            if (byte & 0x80) == 0 { return value }
            shift += 7
        }
        throw MuseNoiseError.proto("malformed varint")
    }

    static func readKey(_ data: Data, offset: inout Int) throws -> (field: Int, wireType: Int) {
        let key = try readVarint(data, offset: &offset)
        let field = Int(key >> 3)
        let wire = Int(key & 0x07)
        guard field > 0, field <= (1 << 29) - 1, !(19000...19999).contains(field) else {
            throw MuseNoiseError.proto("invalid field number \(field)")
        }
        guard wire == wireVarint || wire == wireFixed64 || wire == wireDelimited || wire == wireFixed32 else {
            throw MuseNoiseError.proto("invalid wire type \(wire)")
        }
        return (field, wire)
    }

    static func readDelimited(_ data: Data, offset: inout Int) throws -> Data {
        let len64 = try readVarint(data, offset: &offset)
        guard len64 <= UInt64(data.count - offset) else {
            throw MuseNoiseError.proto("truncated delimited field")
        }
        let len = Int(len64)
        let start = data.startIndex + offset
        offset += len
        return Data(data[start..<(start + len)])
    }

    static func readString(_ data: Data, offset: inout Int) throws -> String {
        let raw = try readDelimited(data, offset: &offset)
        guard let text = String(data: raw, encoding: .utf8) else {
            throw MuseNoiseError.proto("invalid utf-8 string")
        }
        return text
    }

    static func skipField(_ data: Data, offset: inout Int, wireType: Int) throws {
        switch wireType {
        case wireVarint: _ = try readVarint(data, offset: &offset)
        case wireFixed64:
            guard offset + 8 <= data.count else { throw MuseNoiseError.proto("truncated fixed64") }
            offset += 8
        case wireDelimited: _ = try readDelimited(data, offset: &offset)
        case wireFixed32:
            guard offset + 4 <= data.count else { throw MuseNoiseError.proto("truncated fixed32") }
            offset += 4
        default: throw MuseNoiseError.proto("invalid wire type")
        }
    }
}

// MARK: - Service envelopes

enum MuseServiceType: UInt64, Sendable {
    case daemon = 0
    case sentinel = 1
    case vault = 2
    case authd = 3
    case gadget = 6
}

enum MuseResetCode: Int32, Sendable {
    case unspecified = 0
    case cancelled = 1
    case timeout = 2
    case protocolError = 3
    case refusedStream = 4
    case internalError = 5
    case serviceUnavailable = 6
}

struct MuseHeader: Equatable, Sendable {
    let key: String
    let value: String

    func encode() -> Data {
        var out = Data()
        if !key.isEmpty { out.append(MuseProto.stringField(1, key)) }
        if !value.isEmpty { out.append(MuseProto.stringField(2, value)) }
        return out
    }

    static func decode(_ data: Data) throws -> MuseHeader {
        var key = "", value = "", offset = 0
        while offset < data.count {
            let (f, w) = try MuseProto.readKey(data, offset: &offset)
            switch f {
            case 1:
                guard w == MuseProto.wireDelimited else { throw MuseNoiseError.proto("Header.key") }
                key = try MuseProto.readString(data, offset: &offset)
            case 2:
                guard w == MuseProto.wireDelimited else { throw MuseNoiseError.proto("Header.value") }
                value = try MuseProto.readString(data, offset: &offset)
            default: try MuseProto.skipField(data, offset: &offset, wireType: w)
            }
        }
        return MuseHeader(key: key, value: value)
    }
}

struct MuseApplicationRequest: Equatable, Sendable {
    var verb: String
    var path: String
    var headers: [MuseHeader] = []
    var body: Data = Data()
    var endBody: Bool = false

    func encode() -> Data {
        var out = Data()
        if !verb.isEmpty { out.append(MuseProto.stringField(1, verb)) }
        if !path.isEmpty { out.append(MuseProto.stringField(2, path)) }
        for h in headers { out.append(MuseProto.delimitedField(3, h.encode())) }
        if !body.isEmpty { out.append(MuseProto.delimitedField(4, body)) }
        if endBody { out.append(MuseProto.boolField(5, true)) }
        return out
    }

    static func decode(_ data: Data) throws -> MuseApplicationRequest {
        var verb = "", path = "", headers = [MuseHeader](), body = Data(), endBody = false
        var offset = 0
        while offset < data.count {
            let (f, w) = try MuseProto.readKey(data, offset: &offset)
            switch f {
            case 1:
                guard w == MuseProto.wireDelimited else { throw MuseNoiseError.proto("Req.verb") }
                verb = try MuseProto.readString(data, offset: &offset)
            case 2:
                guard w == MuseProto.wireDelimited else { throw MuseNoiseError.proto("Req.path") }
                path = try MuseProto.readString(data, offset: &offset)
            case 3:
                guard w == MuseProto.wireDelimited else { throw MuseNoiseError.proto("Req.headers") }
                headers.append(try MuseHeader.decode(try MuseProto.readDelimited(data, offset: &offset)))
            case 4:
                guard w == MuseProto.wireDelimited else { throw MuseNoiseError.proto("Req.body") }
                body = try MuseProto.readDelimited(data, offset: &offset)
            case 5:
                guard w == MuseProto.wireVarint else { throw MuseNoiseError.proto("Req.end_body") }
                endBody = try MuseProto.readVarint(data, offset: &offset) != 0
            default: try MuseProto.skipField(data, offset: &offset, wireType: w)
            }
        }
        return MuseApplicationRequest(verb: verb, path: path, headers: headers, body: body, endBody: endBody)
    }
}

struct MuseApplicationResponse: Equatable, Sendable {
    var status: Int32
    var headers: [MuseHeader] = []
    var body: Data = Data()
    var endBody: Bool = false

    func encode() -> Data {
        var out = Data()
        if status != 0 { out.append(MuseProto.int32Field(1, status)) }
        for h in headers { out.append(MuseProto.delimitedField(2, h.encode())) }
        if !body.isEmpty { out.append(MuseProto.delimitedField(3, body)) }
        if endBody { out.append(MuseProto.boolField(4, true)) }
        return out
    }

    static func decode(_ data: Data) throws -> MuseApplicationResponse {
        var status: Int32 = 0, headers = [MuseHeader](), body = Data(), endBody = false
        var offset = 0
        while offset < data.count {
            let (f, w) = try MuseProto.readKey(data, offset: &offset)
            switch f {
            case 1:
                guard w == MuseProto.wireVarint else { throw MuseNoiseError.proto("Resp.status") }
                let raw = Int64(bitPattern: try MuseProto.readVarint(data, offset: &offset))
                guard raw >= Int64(Int32.min), raw <= Int64(Int32.max) else { throw MuseNoiseError.proto("Resp.status range") }
                status = Int32(raw)
            case 2:
                guard w == MuseProto.wireDelimited else { throw MuseNoiseError.proto("Resp.headers") }
                headers.append(try MuseHeader.decode(try MuseProto.readDelimited(data, offset: &offset)))
            case 3:
                guard w == MuseProto.wireDelimited else { throw MuseNoiseError.proto("Resp.body") }
                body = try MuseProto.readDelimited(data, offset: &offset)
            case 4:
                guard w == MuseProto.wireVarint else { throw MuseNoiseError.proto("Resp.end_body") }
                endBody = try MuseProto.readVarint(data, offset: &offset) != 0
            default: try MuseProto.skipField(data, offset: &offset, wireType: w)
            }
        }
        return MuseApplicationResponse(status: status, headers: headers, body: body, endBody: endBody)
    }
}

struct MuseBodyChunk: Equatable, Sendable {
    var data: Data
    var endBody: Bool

    func encode() -> Data {
        var out = Data()
        if !data.isEmpty { out.append(MuseProto.delimitedField(1, data)) }
        if endBody { out.append(MuseProto.boolField(2, true)) }
        return out
    }

    static func decode(_ data: Data) throws -> MuseBodyChunk {
        var chunk = Data(), endBody = false, offset = 0
        while offset < data.count {
            let (f, w) = try MuseProto.readKey(data, offset: &offset)
            switch f {
            case 1:
                guard w == MuseProto.wireDelimited else { throw MuseNoiseError.proto("BodyChunk.data") }
                chunk = try MuseProto.readDelimited(data, offset: &offset)
            case 2:
                guard w == MuseProto.wireVarint else { throw MuseNoiseError.proto("BodyChunk.end_body") }
                endBody = try MuseProto.readVarint(data, offset: &offset) != 0
            default: try MuseProto.skipField(data, offset: &offset, wireType: w)
            }
        }
        return MuseBodyChunk(data: chunk, endBody: endBody)
    }
}

struct MuseReset: Equatable, Sendable {
    var code: MuseResetCode
    var reason: String

    func encode() -> Data {
        var out = Data()
        if code != .unspecified { out.append(MuseProto.int32Field(1, code.rawValue)) }
        if !reason.isEmpty { out.append(MuseProto.stringField(2, reason)) }
        return out
    }

    static func decode(_ data: Data) throws -> MuseReset {
        var code = MuseResetCode.unspecified, reason = "", offset = 0
        while offset < data.count {
            let (f, w) = try MuseProto.readKey(data, offset: &offset)
            switch f {
            case 1:
                guard w == MuseProto.wireVarint else { throw MuseNoiseError.proto("Reset.code") }
                let raw = Int64(bitPattern: try MuseProto.readVarint(data, offset: &offset))
                guard raw >= Int64(Int32.min), raw <= Int64(Int32.max),
                      let parsed = MuseResetCode(rawValue: Int32(raw)) else {
                    throw MuseNoiseError.proto("Reset.code unknown")
                }
                code = parsed
            case 2:
                guard w == MuseProto.wireDelimited else { throw MuseNoiseError.proto("Reset.reason") }
                reason = try MuseProto.readString(data, offset: &offset)
            default: try MuseProto.skipField(data, offset: &offset, wireType: w)
            }
        }
        return MuseReset(code: code, reason: reason)
    }
}

struct MuseServiceFrame: Equatable, Sendable {
    enum Payload: Equatable, Sendable {
        case request(MuseApplicationRequest)
        case response(MuseApplicationResponse)
        case bodyChunk(MuseBodyChunk)
        case reset(MuseReset)
    }

    var streamId: Int64
    var payload: Payload?

    func encode() -> Data {
        var out = Data()
        if streamId != 0 { out.append(MuseProto.int64Field(1, streamId)) }
        switch payload {
        case .request(let r): out.append(MuseProto.delimitedField(2, r.encode()))
        case .response(let r): out.append(MuseProto.delimitedField(3, r.encode()))
        case .bodyChunk(let c): out.append(MuseProto.delimitedField(4, c.encode()))
        case .reset(let r): out.append(MuseProto.delimitedField(5, r.encode()))
        case nil: break
        }
        return out
    }

    static func decode(_ data: Data) throws -> MuseServiceFrame {
        var streamId: Int64 = 0, payload: Payload? = nil, offset = 0
        while offset < data.count {
            let (f, w) = try MuseProto.readKey(data, offset: &offset)
            switch f {
            case 1:
                guard w == MuseProto.wireVarint else { throw MuseNoiseError.proto("Frame.stream_id") }
                streamId = Int64(bitPattern: try MuseProto.readVarint(data, offset: &offset))
            case 2:
                guard w == MuseProto.wireDelimited else { throw MuseNoiseError.proto("Frame.request") }
                payload = .request(try MuseApplicationRequest.decode(try MuseProto.readDelimited(data, offset: &offset)))
            case 3:
                guard w == MuseProto.wireDelimited else { throw MuseNoiseError.proto("Frame.response") }
                payload = .response(try MuseApplicationResponse.decode(try MuseProto.readDelimited(data, offset: &offset)))
            case 4:
                guard w == MuseProto.wireDelimited else { throw MuseNoiseError.proto("Frame.body_chunk") }
                payload = .bodyChunk(try MuseBodyChunk.decode(try MuseProto.readDelimited(data, offset: &offset)))
            case 5:
                guard w == MuseProto.wireDelimited else { throw MuseNoiseError.proto("Frame.reset") }
                payload = .reset(try MuseReset.decode(try MuseProto.readDelimited(data, offset: &offset)))
            default: try MuseProto.skipField(data, offset: &offset, wireType: w)
            }
        }
        return MuseServiceFrame(streamId: streamId, payload: payload)
    }
}

struct MuseServiceRequest: Equatable, Sendable {
    var service: MuseServiceType
    var payload: Data

    func encode() -> Data {
        var out = Data()
        if service != .daemon { out.append(MuseProto.varintField(1, service.rawValue)) }
        if !payload.isEmpty { out.append(MuseProto.delimitedField(2, payload)) }
        return out
    }

    static func decode(_ data: Data) throws -> MuseServiceRequest {
        var service = MuseServiceType.daemon, payload = Data(), offset = 0
        while offset < data.count {
            let (f, w) = try MuseProto.readKey(data, offset: &offset)
            switch f {
            case 1:
                guard w == MuseProto.wireVarint else { throw MuseNoiseError.proto("SvcReq.service") }
                let raw = try MuseProto.readVarint(data, offset: &offset)
                guard let parsed = MuseServiceType(rawValue: raw) else { throw MuseNoiseError.proto("unknown service \(raw)") }
                service = parsed
            case 2:
                guard w == MuseProto.wireDelimited else { throw MuseNoiseError.proto("SvcReq.payload") }
                payload = try MuseProto.readDelimited(data, offset: &offset)
            default: try MuseProto.skipField(data, offset: &offset, wireType: w)
            }
        }
        return MuseServiceRequest(service: service, payload: payload)
    }
}

struct MuseServiceResponse: Equatable, Sendable {
    var payload: Data

    func encode() -> Data {
        payload.isEmpty ? Data() : MuseProto.delimitedField(1, payload)
    }

    static func decode(_ data: Data) throws -> MuseServiceResponse {
        var payload = Data(), offset = 0
        while offset < data.count {
            let (f, w) = try MuseProto.readKey(data, offset: &offset)
            switch f {
            case 1:
                guard w == MuseProto.wireDelimited else { throw MuseNoiseError.proto("SvcResp.payload") }
                payload = try MuseProto.readDelimited(data, offset: &offset)
            default: try MuseProto.skipField(data, offset: &offset, wireType: w)
            }
        }
        return MuseServiceResponse(payload: payload)
    }
}

// MARK: - Noise chunk framing

struct MuseNoiseFrame: Equatable, Sendable {
    static let maxChunkPayload = 65489
    static let maxTotalChunks = 256
    static let maxAssemblyBytes = 16 * 1024 * 1024
    static let maxPendingAssemblies = 16

    var chunkId: Int64
    var chunkIndex: UInt32
    var totalChunks: UInt32
    var payload: Data

    func encode() -> Data {
        var out = Data()
        if chunkId != 0 { out.append(MuseProto.int64Field(1, chunkId)) }
        if chunkIndex != 0 { out.append(MuseProto.uint32Field(2, chunkIndex)) }
        if totalChunks != 0 { out.append(MuseProto.uint32Field(3, totalChunks)) }
        if !payload.isEmpty { out.append(MuseProto.delimitedField(4, payload)) }
        return out
    }

    static func decode(_ data: Data) throws -> MuseNoiseFrame {
        var chunkId: Int64 = 0, chunkIndex: UInt32 = 0, totalChunks: UInt32 = 1, payload = Data(), offset = 0
        while offset < data.count {
            let (f, w) = try MuseProto.readKey(data, offset: &offset)
            switch f {
            case 1:
                guard w == MuseProto.wireVarint else { throw MuseNoiseError.proto("NoiseFrame.chunk_id") }
                chunkId = Int64(bitPattern: try MuseProto.readVarint(data, offset: &offset))
            case 2:
                guard w == MuseProto.wireVarint else { throw MuseNoiseError.proto("NoiseFrame.chunk_index") }
                let v = try MuseProto.readVarint(data, offset: &offset)
                guard v <= UInt64(UInt32.max) else { throw MuseNoiseError.proto("chunk_index range") }
                chunkIndex = UInt32(v)
            case 3:
                guard w == MuseProto.wireVarint else { throw MuseNoiseError.proto("NoiseFrame.total_chunks") }
                let v = try MuseProto.readVarint(data, offset: &offset)
                guard v <= UInt64(UInt32.max) else { throw MuseNoiseError.proto("total_chunks range") }
                totalChunks = UInt32(v)
            case 4:
                guard w == MuseProto.wireDelimited else { throw MuseNoiseError.proto("NoiseFrame.payload") }
                payload = try MuseProto.readDelimited(data, offset: &offset)
            default: try MuseProto.skipField(data, offset: &offset, wireType: w)
            }
        }
        return MuseNoiseFrame(chunkId: chunkId, chunkIndex: chunkIndex, totalChunks: totalChunks, payload: payload)
    }

    static func split(_ data: Data, chunkId: Int64? = nil) throws -> [Data] {
        let id = chunkId ?? Int64.random(in: Int64.min...Int64.max)
        if data.isEmpty {
            return [MuseNoiseFrame(chunkId: id, chunkIndex: 0, totalChunks: 1, payload: Data()).encode()]
        }
        let total = (data.count + maxChunkPayload - 1) / maxChunkPayload
        guard total <= maxTotalChunks else { throw MuseNoiseError.payloadTooLarge(data.count) }
        var frames = [Data]()
        frames.reserveCapacity(total)
        for i in 0..<total {
            let start = data.startIndex + i * maxChunkPayload
            let end = min(start + maxChunkPayload, data.endIndex)
            frames.append(MuseNoiseFrame(chunkId: id, chunkIndex: UInt32(i), totalChunks: UInt32(total),
                                         payload: Data(data[start..<end])).encode())
        }
        return frames
    }
}

final class MuseNoiseFrameDecoder {
    private struct Assembly {
        var chunks: [UInt32: Data]
        let total: UInt32
        var totalBytes: Int
        let createdAt: TimeInterval
    }

    private var pending = [Int64: Assembly]()
    private var poisoned = false

    func decode(_ frameBytes: Data) throws -> Data? {
        guard !poisoned else { throw MuseNoiseError.poisoned }
        do {
            let frame = try MuseNoiseFrame.decode(frameBytes)
            guard frame.totalChunks >= 1, Int(frame.totalChunks) <= MuseNoiseFrame.maxTotalChunks else {
                throw MuseNoiseError.protocolError("invalid totalChunks \(frame.totalChunks)")
            }
            guard frame.chunkIndex < frame.totalChunks else {
                throw MuseNoiseError.protocolError("chunkIndex out of range")
            }
            guard frame.payload.count <= MuseNoiseFrame.maxChunkPayload else {
                throw MuseNoiseError.payloadTooLarge(frame.payload.count)
            }
            let now = Date().timeIntervalSinceReferenceDate
            pending = pending.filter { now - $0.value.createdAt <= 60 }

            var assembly: Assembly
            if let existing = pending[frame.chunkId] {
                assembly = existing
            } else {
                guard pending.count < MuseNoiseFrame.maxPendingAssemblies else {
                    throw MuseNoiseError.protocolError("too many pending noise assemblies")
                }
                assembly = Assembly(chunks: [:], total: frame.totalChunks, totalBytes: 0, createdAt: now)
            }
            guard assembly.total == frame.totalChunks else {
                pending.removeValue(forKey: frame.chunkId)
                throw MuseNoiseError.protocolError("inconsistent totalChunks")
            }
            guard assembly.chunks[frame.chunkIndex] == nil else {
                pending.removeValue(forKey: frame.chunkId)
                throw MuseNoiseError.protocolError("duplicate chunkIndex")
            }
            assembly.totalBytes += frame.payload.count
            guard assembly.totalBytes <= MuseNoiseFrame.maxAssemblyBytes else {
                pending.removeValue(forKey: frame.chunkId)
                throw MuseNoiseError.payloadTooLarge(assembly.totalBytes)
            }
            assembly.chunks[frame.chunkIndex] = frame.payload
            if assembly.chunks.count < Int(assembly.total) {
                pending[frame.chunkId] = assembly
                return nil
            }
            pending.removeValue(forKey: frame.chunkId)
            if assembly.total == 1 { return assembly.chunks[0] ?? Data() }
            var out = Data()
            out.reserveCapacity(assembly.totalBytes)
            for i in 0..<assembly.total {
                out.append(assembly.chunks[i] ?? Data())
            }
            return out
        } catch {
            poisoned = true
            throw error
        }
    }
}

// MARK: - Noise_XX_25519_AESGCM_SHA256

final class MuseCipherState {
    static let maxSafeNonce: UInt64 = (1 << 53) - 1
    private var key: SymmetricKey?
    private var nonce: UInt64 = 0
    private var poisoned = false

    func initializeKey(_ raw: Data) throws {
        guard !poisoned else { throw MuseNoiseError.poisoned }
        guard raw.count == 32 else { throw MuseNoiseError.protocolError("AES-GCM key must be 32 bytes") }
        key = SymmetricKey(data: raw)
        nonce = 0
    }

    var hasKey: Bool { key != nil }

    func encrypt(ad: Data, plaintext: Data) throws -> Data {
        guard !poisoned else { throw MuseNoiseError.poisoned }
        guard let key else { return plaintext }
        let n = try nextNonce()
        do {
            let iv = try AES.GCM.Nonce(data: Self.nonceIV(n))
            let sealed = try AES.GCM.seal(plaintext, using: key, nonce: iv, authenticating: ad)
            var out = Data()
            out.reserveCapacity(sealed.ciphertext.count + sealed.tag.count)
            out.append(sealed.ciphertext)
            out.append(sealed.tag)
            return out
        } catch {
            poisoned = true
            throw MuseNoiseError.protocolError("encrypt failed: \(error.localizedDescription)")
        }
    }

    func decrypt(ad: Data, ciphertext: Data) throws -> Data {
        guard !poisoned else { throw MuseNoiseError.poisoned }
        guard let key else { return ciphertext }
        guard ciphertext.count >= 16 else {
            poisoned = true
            throw MuseNoiseError.protocolError("ciphertext shorter than AEAD tag")
        }
        let n = try nextNonce()
        do {
            let iv = try AES.GCM.Nonce(data: Self.nonceIV(n))
            let ct = ciphertext.dropLast(16)
            let tag = ciphertext.suffix(16)
            let box = try AES.GCM.SealedBox(nonce: iv, ciphertext: ct, tag: tag)
            return try AES.GCM.open(box, using: key, authenticating: ad)
        } catch {
            poisoned = true
            throw MuseNoiseError.protocolError("decrypt failed")
        }
    }

    private func nextNonce() throws -> UInt64 {
        guard nonce < Self.maxSafeNonce else {
            poisoned = true
            throw MuseNoiseError.protocolError("nonce exhausted")
        }
        let current = nonce
        nonce += 1
        return current
    }

    static func nonceIV(_ nonce: UInt64) -> Data {
        var iv = Data([0, 0, 0, 0])
        var be = nonce.bigEndian
        withUnsafeBytes(of: &be) { iv.append(contentsOf: $0) }
        return iv
    }
}

private enum MuseNoiseCrypto {
    static let protocolName = Data("Noise_XX_25519_AESGCM_SHA256".utf8)
    static let dhKeyLen = 32
    static let aeadTagLen = 16
    static let minMsg2Len = dhKeyLen + (dhKeyLen + aeadTagLen) + aeadTagLen
    static let minMsg3Len = dhKeyLen + aeadTagLen + aeadTagLen
    static let allZeros32 = Data(repeating: 0, count: 32)
    static let lowOrderPoints: [Data] = [
        Data(repeating: 0, count: 32),
        Data([1] + Array(repeating: 0, count: 31)),
        Data([0xE0, 0xEB, 0x7A, 0x7C, 0x3B, 0x41, 0xB8, 0xAE, 0x16, 0x56, 0xE3, 0xFA, 0xF1, 0x9F, 0xC4, 0x6A,
              0xDA, 0x09, 0x8D, 0xEB, 0x9C, 0x32, 0xB1, 0xFD, 0x86, 0x62, 0x05, 0x16, 0x5F, 0x49, 0xB8, 0x00]),
        Data([0x5F, 0x9C, 0x95, 0xBC, 0xA3, 0x50, 0x8C, 0x24, 0xB1, 0xD0, 0xB1, 0x55, 0x9C, 0x83, 0xEF, 0x5B,
              0x04, 0x44, 0x5C, 0xC4, 0x58, 0x1C, 0x8E, 0x86, 0xD8, 0x22, 0x4E, 0xDD, 0xD0, 0x9F, 0x11, 0x57]),
        Data([0xEC] + Array(repeating: 0xFF, count: 30) + [0x7F]),
        Data([0xED] + Array(repeating: 0xFF, count: 30) + [0x7F]),
        Data([0xEE] + Array(repeating: 0xFF, count: 30) + [0x7F]),
    ]

    static func hmacSHA256(key: Data, data: Data) -> Data {
        let mac = HMAC<SHA256>.authenticationCode(for: data, using: SymmetricKey(data: key))
        return Data(mac)
    }

    static func hkdf2(chainingKey: Data, ikm: Data) -> (Data, Data) {
        let tempKey = hmacSHA256(key: chainingKey, data: ikm)
        let out1 = hmacSHA256(key: tempKey, data: Data([0x01]))
        var input2 = out1
        input2.append(0x02)
        let out2 = hmacSHA256(key: tempKey, data: input2)
        return (out1, out2)
    }

    static func x25519DH(privateKey: Curve25519.KeyAgreement.PrivateKey, publicKeyBytes: Data) throws -> Data {
        guard publicKeyBytes.count == dhKeyLen else {
            throw MuseNoiseError.protocolError("x25519 invalid public key length")
        }
        if lowOrderPoints.contains(where: { constantTimeEqual($0, publicKeyBytes) }) {
            throw MuseNoiseError.protocolError("x25519 rejected low-order public key")
        }
        let pub = try Curve25519.KeyAgreement.PublicKey(rawRepresentation: publicKeyBytes)
        let shared = try privateKey.sharedSecretFromKeyAgreement(with: pub)
        let raw = shared.withUnsafeBytes { Data($0) }
        if constantTimeEqual(raw, allZeros32) {
            throw MuseNoiseError.protocolError("x25519 DH produced all-zeros")
        }
        return raw
    }

    static func constantTimeEqual(_ a: Data, _ b: Data) -> Bool {
        guard a.count == b.count else { return false }
        var diff: UInt8 = 0
        for (x, y) in zip(a, b) { diff |= x ^ y }
        return diff == 0
    }
}

private final class MuseSymmetricState {
    var ck = Data(repeating: 0, count: 32)
    var h = Data(repeating: 0, count: 32)
    var cipher = MuseCipherState()

    func initialize() {
        var padded = Data(repeating: 0, count: 32)
        padded.replaceSubrange(0..<MuseNoiseCrypto.protocolName.count, with: MuseNoiseCrypto.protocolName)
        h = padded
        ck = h
        mixHash(Data())
    }

    func mixHash(_ data: Data) {
        var hasher = SHA256()
        hasher.update(data: h)
        hasher.update(data: data)
        h = Data(hasher.finalize())
    }

    func mixKey(_ ikm: Data) throws {
        let (newCK, tempK) = MuseNoiseCrypto.hkdf2(chainingKey: ck, ikm: ikm)
        ck = newCK
        let next = MuseCipherState()
        try next.initializeKey(tempK)
        cipher = next
    }

    func encryptAndHash(_ plaintext: Data) throws -> Data {
        let ct = try cipher.encrypt(ad: h, plaintext: plaintext)
        mixHash(ct)
        return ct
    }

    func decryptAndHash(_ ciphertext: Data) throws -> Data {
        let pt = try cipher.decrypt(ad: h, ciphertext: ciphertext)
        mixHash(ciphertext)
        return pt
    }

    func split() throws -> (MuseCipherState, MuseCipherState) {
        let (k1, k2) = MuseNoiseCrypto.hkdf2(chainingKey: ck, ikm: Data())
        ck = Data(repeating: 0, count: 32)
        h = Data(repeating: 0, count: 32)
        let c1 = MuseCipherState()
        let c2 = MuseCipherState()
        try c1.initializeKey(k1)
        try c2.initializeKey(k2)
        return (c1, c2)
    }
}

final class MuseNoiseXXInitiator {
    private enum Phase { case created, initialized, msg1Sent, msg2Read, msg3Sent, split, dead }
    private let ss = MuseSymmetricState()
    private var e: Curve25519.KeyAgreement.PrivateKey?
    private var s: Curve25519.KeyAgreement.PrivateKey?
    private var re: Data?
    private var rs: Data?
    private var phase = Phase.created

    func initialize() throws {
        guard phase == .created else { throw MuseNoiseError.protocolError("wrong phase") }
        ss.initialize()
        phase = .initialized
    }

    func writeMessage1() throws -> Data {
        guard phase == .initialized else { throw MuseNoiseError.protocolError("wrong phase") }
        do {
            let key = Curve25519.KeyAgreement.PrivateKey()
            e = key
            let pub = key.publicKey.rawRepresentation
            ss.mixHash(pub)
            _ = try ss.encryptAndHash(Data())
            phase = .msg1Sent
            return pub
        } catch {
            phase = .dead
            throw error
        }
    }

    func readMessage2(_ msg: Data) throws -> Data {
        guard phase == .msg1Sent else { throw MuseNoiseError.protocolError("wrong phase") }
        guard msg.count >= MuseNoiseCrypto.minMsg2Len else {
            phase = .dead
            throw MuseNoiseError.protocolError("message 2 too short (\(msg.count))")
        }
        do {
            let base = msg.startIndex
            let reBytes = Data(msg[base..<(base + 32)])
            re = reBytes
            ss.mixHash(reBytes)
            guard let e else { throw MuseNoiseError.protocolError("missing ephemeral key") }
            let ee = try MuseNoiseCrypto.x25519DH(privateKey: e, publicKeyBytes: reBytes)
            try ss.mixKey(ee)

            let rsEnd = base + 32 + 32 + 16
            let rsBytes = try ss.decryptAndHash(Data(msg[(base + 32)..<rsEnd]))
            rs = rsBytes
            let es = try MuseNoiseCrypto.x25519DH(privateKey: e, publicKeyBytes: rsBytes)
            try ss.mixKey(es)

            let payload = try ss.decryptAndHash(Data(msg[rsEnd..<msg.endIndex]))
            phase = .msg2Read
            return payload
        } catch {
            phase = .dead
            throw error
        }
    }

    func writeMessage3() throws -> Data {
        guard phase == .msg2Read else { throw MuseNoiseError.protocolError("wrong phase") }
        do {
            let key = Curve25519.KeyAgreement.PrivateKey()
            s = key
            let encS = try ss.encryptAndHash(key.publicKey.rawRepresentation)
            guard let re else { throw MuseNoiseError.protocolError("missing remote ephemeral key") }
            let se = try MuseNoiseCrypto.x25519DH(privateKey: key, publicKeyBytes: re)
            try ss.mixKey(se)
            let encPayload = try ss.encryptAndHash(Data())
            phase = .msg3Sent
            return encS + encPayload
        } catch {
            phase = .dead
            throw error
        }
    }

    func split() throws -> (send: MuseCipherState, recv: MuseCipherState) {
        guard phase == .msg3Sent else { throw MuseNoiseError.protocolError("wrong phase") }
        phase = .split
        e = nil; s = nil; re = nil; rs = nil
        return try ss.split()
    }

    var handshakeHash: Data { ss.h }
}

/// Test responder for verifying `MuseNoiseXXInitiator` in unit tests.
final class MuseNoiseXXResponder {
    private enum Phase { case created, initialized, msg2Sent, msg3Read, split, dead }
    private let ss = MuseSymmetricState()
    private var e: Curve25519.KeyAgreement.PrivateKey?
    private var s: Curve25519.KeyAgreement.PrivateKey?
    private var re: Data?
    private let payload: Data
    private var phase = Phase.created

    init(payload: Data = Data()) { self.payload = payload }

    func initialize() throws {
        guard phase == .created else { throw MuseNoiseError.protocolError("wrong phase") }
        ss.initialize()
        phase = .initialized
    }

    func readMessage1AndWriteMessage2(_ msg1: Data) throws -> Data {
        guard phase == .initialized else { throw MuseNoiseError.protocolError("wrong phase") }
        guard msg1.count >= 32 else { phase = .dead; throw MuseNoiseError.protocolError("msg1 too short") }
        do {
            let base = msg1.startIndex
            let reBytes = Data(msg1[base..<(base + 32)])
            re = reBytes
            ss.mixHash(reBytes)
            _ = try ss.decryptAndHash(Data(msg1[(base + 32)..<msg1.endIndex]))

            let eKey = Curve25519.KeyAgreement.PrivateKey()
            e = eKey
            ss.mixHash(eKey.publicKey.rawRepresentation)
            let ee = try MuseNoiseCrypto.x25519DH(privateKey: eKey, publicKeyBytes: reBytes)
            try ss.mixKey(ee)

            let sKey = Curve25519.KeyAgreement.PrivateKey()
            s = sKey
            let encS = try ss.encryptAndHash(sKey.publicKey.rawRepresentation)
            let es = try MuseNoiseCrypto.x25519DH(privateKey: sKey, publicKeyBytes: reBytes)
            try ss.mixKey(es)

            let encPayload = try ss.encryptAndHash(payload)
            phase = .msg2Sent
            return eKey.publicKey.rawRepresentation + encS + encPayload
        } catch {
            phase = .dead
            throw error
        }
    }

    func readMessage3(_ msg3: Data) throws {
        guard phase == .msg2Sent else { throw MuseNoiseError.protocolError("wrong phase") }
        guard msg3.count >= MuseNoiseCrypto.minMsg3Len else { phase = .dead; throw MuseNoiseError.protocolError("msg3 too short") }
        do {
            let base = msg3.startIndex
            let rsBytes = try ss.decryptAndHash(Data(msg3[base..<(base + 48)]))
            guard let e else { throw MuseNoiseError.protocolError("missing responder ephemeral key") }
            let se = try MuseNoiseCrypto.x25519DH(privateKey: e, publicKeyBytes: rsBytes)
            try ss.mixKey(se)
            _ = try ss.decryptAndHash(Data(msg3[(base + 48)..<msg3.endIndex]))
            phase = .msg3Read
        } catch {
            phase = .dead
            throw error
        }
    }

    func split() throws -> (send: MuseCipherState, recv: MuseCipherState) {
        guard phase == .msg3Read else { throw MuseNoiseError.protocolError("wrong phase") }
        phase = .split
        let (c1, c2) = try ss.split()
        e = nil; s = nil; re = nil
        return (send: c2, recv: c1)
    }

    var handshakeHash: Data { ss.h }
}

// MARK: - Transport & Control stream framing

final class MuseNoiseTransport {
    private let send: MuseCipherState
    private let recv: MuseCipherState
    private let decoder = MuseNoiseFrameDecoder()
    private var nextStreamId: Int64 = 1
    private var dead = false

    init(send: MuseCipherState, recv: MuseCipherState) {
        self.send = send
        self.recv = recv
    }

    func encryptHttpRequest(method: String, path: String, body: Data = Data(),
                            service: MuseServiceType = .daemon, headers: [MuseHeader] = []) throws -> (streamId: Int64, frames: [Data]) {
        try sendApplicationRequest(method: method, path: path, body: body, service: service, headers: headers, endBody: true)
    }

    func startStreamRequest(method: String, path: String, service: MuseServiceType = .daemon,
                            headers: [MuseHeader] = []) throws -> (streamId: Int64, frames: [Data]) {
        try sendApplicationRequest(method: method, path: path, body: Data(), service: service, headers: headers, endBody: false)
    }

    func encryptBodyChunk(streamId: Int64, data: Data, service: MuseServiceType = .daemon, endBody: Bool = false) throws -> [Data] {
        guard !dead else { throw MuseNoiseError.poisoned }
        do {
            let frame = MuseServiceFrame(streamId: streamId, payload: .bodyChunk(MuseBodyChunk(data: data, endBody: endBody)))
            return try encryptRequest(service: service, frame: frame)
        } catch {
            dead = true
            throw error
        }
    }

    func encryptReset(streamId: Int64, service: MuseServiceType = .daemon,
                      code: MuseResetCode = .cancelled, reason: String = "") throws -> [Data] {
        guard !dead else { throw MuseNoiseError.poisoned }
        do {
            let frame = MuseServiceFrame(streamId: streamId, payload: .reset(MuseReset(code: code, reason: reason)))
            return try encryptRequest(service: service, frame: frame)
        } catch {
            dead = true
            throw error
        }
    }

    func decryptFrame(_ ciphertext: Data) throws -> MuseServiceFrame? {
        guard !dead else { throw MuseNoiseError.poisoned }
        do {
            let plain = try recv.decrypt(ad: Data(), ciphertext: ciphertext)
            guard let reassembled = try decoder.decode(plain) else { return nil }
            let svcResp = try MuseServiceResponse.decode(reassembled)
            guard !svcResp.payload.isEmpty else { throw MuseNoiseError.protocolError("empty ServiceResponse") }
            let frame = try MuseServiceFrame.decode(svcResp.payload)
            if case .request = frame.payload {
                throw MuseNoiseError.protocolError("unexpected request frame from server")
            }
            return frame
        } catch {
            dead = true
            throw error
        }
    }

    private func sendApplicationRequest(method: String, path: String, body: Data, service: MuseServiceType,
                                        headers: [MuseHeader], endBody: Bool) throws -> (streamId: Int64, frames: [Data]) {
        guard !dead else { throw MuseNoiseError.poisoned }
        do {
            let sid = nextStreamId
            nextStreamId += 1
            let req = MuseApplicationRequest(verb: method, path: path, headers: headers, body: body, endBody: endBody)
            let frame = MuseServiceFrame(streamId: sid, payload: .request(req))
            let frames = try encryptRequest(service: service, frame: frame)
            return (sid, frames)
        } catch {
            dead = true
            throw error
        }
    }

    private func encryptRequest(service: MuseServiceType, frame: MuseServiceFrame) throws -> [Data] {
        let reqBytes = MuseServiceRequest(service: service, payload: frame.encode()).encode()
        let protoFrames = try MuseNoiseFrame.split(reqBytes)
        return try protoFrames.map { try send.encrypt(ad: Data(), plaintext: $0) }
    }
}

/// Little-endian u32 length-prefixed JSON framing for `/api/gadget/control`.
enum MuseControlFraming {
    static let maxControlMessageBytes = 256 * 1024
    static let maxInboundMessageBytes = 4 * 1024 * 1024

    static func encode(_ object: [String: Any]) throws -> Data {
        let json = try JSONSerialization.data(withJSONObject: object, options: [.sortedKeys])
        return encodeRaw(json)
    }

    static func encodeRaw(_ json: Data) -> Data {
        var out = Data(capacity: 4 + json.count)
        var le = UInt32(json.count).littleEndian
        withUnsafeBytes(of: &le) { out.append(contentsOf: $0) }
        out.append(json)
        return out
    }
}

final class MuseControlDecoder {
    private var buffer = Data()

    func feed(_ data: Data) throws -> [[String: Any]] {
        buffer.append(data)
        var out = [[String: Any]]()
        while buffer.count >= 4 {
            let b0 = UInt32(buffer[buffer.startIndex])
            let b1 = UInt32(buffer[buffer.startIndex + 1])
            let b2 = UInt32(buffer[buffer.startIndex + 2])
            let b3 = UInt32(buffer[buffer.startIndex + 3])
            let length = Int(b0 | (b1 << 8) | (b2 << 16) | (b3 << 24))
            guard length <= MuseControlFraming.maxInboundMessageBytes else {
                throw MuseNoiseError.payloadTooLarge(length)
            }
            guard buffer.count >= 4 + length else { break }
            let start = buffer.startIndex + 4
            let raw = Data(buffer[start..<(start + length)])
            buffer.removeFirst(4 + length)
            if raw.isEmpty { continue }
            if let obj = (try? JSONSerialization.jsonObject(with: raw)) as? [String: Any] {
                out.append(obj)
            }
        }
        return out
    }
}
