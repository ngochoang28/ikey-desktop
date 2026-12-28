import AudioToolbox
import CoreMedia
import Foundation

/// Converts ReplayKit `.audioApp` CMSampleBuffer into standardized Little-Endian 16-bit
/// interleaved PCM so Windows can play it directly with ~15-25 ms latency and zero static.
enum AudioExtractor {
    struct PcmChunk {
        let sampleRate: UInt32
        let channels: UInt8
        let data: Data
    }

    static func extractInt16LE(from sampleBuffer: CMSampleBuffer) -> PcmChunk? {
        guard CMSampleBufferDataIsReady(sampleBuffer),
              let formatDesc = CMSampleBufferGetFormatDescription(sampleBuffer),
              let asbdPtr = CMAudioFormatDescriptionGetStreamBasicDescription(formatDesc) else {
            return nil
        }

        let asbd = asbdPtr.pointee
        guard asbd.mFormatID == kAudioFormatLinearPCM else { return nil }

        let rawRate = asbd.mSampleRate.isFinite ? Int(asbd.mSampleRate.rounded()) : 44100
        let sampleRate = UInt32(max(8000, min(96000, rawRate)))
        let rawChannels = Int(asbd.mChannelsPerFrame)
        guard rawChannels >= 1 else { return nil }
        let outChannels = min(2, rawChannels)

        let bits = Int(asbd.mBitsPerChannel)
        let flags = asbd.mFormatFlags
        let isFloat = (flags & kAudioFormatFlagIsFloat) != 0
        let isBigEndian = (flags & kAudioFormatFlagIsBigEndian) != 0
        let isNonInterleaved = (flags & kAudioFormatFlagIsNonInterleaved) != 0

        var bufferListSizeNeeded: Int = 0
        CMSampleBufferGetAudioBufferListWithRetainedBlockBuffer(
            sampleBuffer,
            bufferListSizeNeededOut: &bufferListSizeNeeded,
            bufferListOut: nil,
            bufferListSize: 0,
            blockBufferAllocator: nil,
            blockBufferMemoryAllocator: nil,
            flags: kCMSampleBufferFlag_AudioBufferList_Assure16ByteAlignment,
            blockBufferOut: nil
        )
        guard bufferListSizeNeeded > 0 else { return nil }

        let rawAbl = UnsafeMutableRawPointer.allocate(byteCount: bufferListSizeNeeded, alignment: 16)
        defer { rawAbl.deallocate() }
        let ablPtr = rawAbl.bindMemory(to: AudioBufferList.self, capacity: 1)

        var blockBuffer: CMBlockBuffer?
        let status = CMSampleBufferGetAudioBufferListWithRetainedBlockBuffer(
            sampleBuffer,
            bufferListSizeNeededOut: nil,
            bufferListOut: ablPtr,
            bufferListSize: bufferListSizeNeeded,
            blockBufferAllocator: nil,
            blockBufferMemoryAllocator: nil,
            flags: kCMSampleBufferFlag_AudioBufferList_Assure16ByteAlignment,
            blockBufferOut: &blockBuffer
        )
        guard status == noErr else { return nil }

        // Keep retained blockBuffer alive across the entire PCM copy in Release (-O) builds!
        return withExtendedLifetime(blockBuffer) { () -> PcmChunk? in
            let buffers = UnsafeMutableAudioBufferListPointer(ablPtr)
            guard !buffers.isEmpty else { return nil }

            // Fast path: 16-bit integer interleaved PCM (most common ReplayKit format — usually Big-Endian!)
            if !isFloat && bits == 16 && !isNonInterleaved && rawChannels <= 2 {
                let ab = buffers[0]
                guard let mData = ab.mData, ab.mDataByteSize >= 2 else { return nil }
                let byteCount = Int(ab.mDataByteSize)
                if !isBigEndian {
                    return PcmChunk(
                        sampleRate: sampleRate,
                        channels: UInt8(outChannels),
                        data: Data(bytes: mData, count: byteCount)
                    )
                }
                let sampleCount = byteCount / 2
                var out = Data(count: sampleCount * 2)
                let src = mData.assumingMemoryBound(to: UInt8.self)
                out.withUnsafeMutableBytes { dstRaw in
                    guard let dst = dstRaw.baseAddress?.assumingMemoryBound(to: UInt8.self) else { return }
                    for i in 0..<sampleCount {
                        let o = i * 2
                        dst[o] = src[o + 1]
                        dst[o + 1] = src[o]
                    }
                }
                return PcmChunk(sampleRate: sampleRate, channels: UInt8(outChannels), data: out)
            }

            // General path: Float32, Int32, Non-Interleaved, or >2 channel down-selection to Stereo/Mono Int16 LE
            if isNonInterleaved {
                guard buffers.count >= outChannels else { return nil }
                let bytesPerSample = max(1, bits / 8)
                let frameCount = Int(buffers[0].mDataByteSize) / bytesPerSample
                guard frameCount > 0 else { return nil }

                var out = Data(count: frameCount * outChannels * 2)
                out.withUnsafeMutableBytes { dstRaw in
                    guard let dst = dstRaw.baseAddress?.assumingMemoryBound(to: UInt8.self) else { return }
                    for ch in 0..<outChannels {
                        guard let mData = buffers[ch].mData else { continue }
                        let srcBytes = mData.assumingMemoryBound(to: UInt8.self)
                        let chFrames = min(frameCount, Int(buffers[ch].mDataByteSize) / bytesPerSample)
                        for f in 0..<chFrames {
                            let sample = readSampleAsInt16(
                                bytes: srcBytes,
                                index: f,
                                bits: bits,
                                isFloat: isFloat,
                                isBigEndian: isBigEndian
                            )
                            let u = UInt16(bitPattern: sample)
                            let dstOff = (f * outChannels + ch) * 2
                            dst[dstOff] = UInt8(u & 0xFF)
                            dst[dstOff + 1] = UInt8((u >> 8) & 0xFF)
                        }
                    }
                }
                return PcmChunk(sampleRate: sampleRate, channels: UInt8(outChannels), data: out)
            } else {
                let ab = buffers[0]
                guard let mData = ab.mData else { return nil }
                let srcBytes = mData.assumingMemoryBound(to: UInt8.self)
                let bytesPerSample = max(1, bits / 8)
                let frameCount = Int(ab.mDataByteSize) / (bytesPerSample * rawChannels)
                guard frameCount > 0 else { return nil }

                var out = Data(count: frameCount * outChannels * 2)
                out.withUnsafeMutableBytes { dstRaw in
                    guard let dst = dstRaw.baseAddress?.assumingMemoryBound(to: UInt8.self) else { return }
                    for f in 0..<frameCount {
                        for ch in 0..<outChannels {
                            let sample = readSampleAsInt16(
                                bytes: srcBytes,
                                index: f * rawChannels + ch,
                                bits: bits,
                                isFloat: isFloat,
                                isBigEndian: isBigEndian
                            )
                            let u = UInt16(bitPattern: sample)
                            let dstOff = (f * outChannels + ch) * 2
                            dst[dstOff] = UInt8(u & 0xFF)
                            dst[dstOff + 1] = UInt8((u >> 8) & 0xFF)
                        }
                    }
                }
                return PcmChunk(sampleRate: sampleRate, channels: UInt8(outChannels), data: out)
            }
        }
    }

    @inline(__always)
    private static func readSampleAsInt16(
        bytes: UnsafePointer<UInt8>,
        index: Int,
        bits: Int,
        isFloat: Bool,
        isBigEndian: Bool
    ) -> Int16 {
        if isFloat && bits == 32 {
            let o = index * 4
            let b0 = UInt32(bytes[o])
            let b1 = UInt32(bytes[o + 1])
            let b2 = UInt32(bytes[o + 2])
            let b3 = UInt32(bytes[o + 3])
            let rawBits: UInt32 = isBigEndian
                ? ((b0 << 24) | (b1 << 16) | (b2 << 8) | b3)
                : (b0 | (b1 << 8) | (b2 << 16) | (b3 << 24))
            let f = Float32(bitPattern: rawBits)
            if !f.isFinite { return 0 }
            let clamped = max(Float32(-1.0), min(Float32(1.0), f))
            return Int16(clamped * Float32(32767.0))
        }
        if bits == 16 {
            let o = index * 2
            let b0 = UInt16(bytes[o])
            let b1 = UInt16(bytes[o + 1])
            let u: UInt16 = isBigEndian ? ((b0 << 8) | b1) : (b0 | (b1 << 8))
            return Int16(bitPattern: u)
        }
        if bits == 32 {
            let o = index * 4
            let b0 = UInt32(bytes[o])
            let b1 = UInt32(bytes[o + 1])
            let b2 = UInt32(bytes[o + 2])
            let b3 = UInt32(bytes[o + 3])
            let rawBits: UInt32 = isBigEndian
                ? ((b0 << 24) | (b1 << 16) | (b2 << 8) | b3)
                : (b0 | (b1 << 8) | (b2 << 16) | (b3 << 24))
            return Int16(truncatingIfNeeded: Int32(bitPattern: rawBits) >> 16)
        }
        return 0
    }
}
