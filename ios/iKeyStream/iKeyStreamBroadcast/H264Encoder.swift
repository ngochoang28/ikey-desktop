import CoreMedia
import CoreVideo
import Foundation
import VideoToolbox

/// Hardware VideoToolbox H.264 encoder outputting Annex-B NALUs with zero B-frame delay.
final class H264HardwareEncoder {
    typealias FrameCallback = (UInt16, UInt16, UInt8, Bool, Data) -> Void

    private var session: VTCompressionSession?
    private var encodedWidth: Int32 = 0
    private var encodedHeight: Int32 = 0
    private let maxLongEdge: Int32
    private let targetFps: Int32
    private let bitrate: Int32
    private let onFrame: FrameCallback

    private let stateLock = NSLock()
    private var pendingForceKeyframe = true
    private var lastOrientation: UInt8 = 1

    init(
        maxLongEdge: Int32 = 1280,
        targetFps: Int32 = 60,
        bitrate: Int32 = 4_500_000,
        onFrame: @escaping FrameCallback
    ) {
        self.maxLongEdge = maxLongEdge
        self.targetFps = targetFps
        self.bitrate = bitrate
        self.onFrame = onFrame
    }

    func requestKeyframe() {
        stateLock.lock()
        pendingForceKeyframe = true
        stateLock.unlock()
    }

    func encode(sampleBuffer: CMSampleBuffer, orientation: UInt8) {
        guard let pixelBuffer = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }
        let srcW = Int32(CVPixelBufferGetWidth(pixelBuffer))
        let srcH = Int32(CVPixelBufferGetHeight(pixelBuffer))
        guard srcW > 0, srcH > 0 else { return }

        // Scale down on hardware scaler to stay well under ReplayKit 50MB memory limit
        let longEdge = max(srcW, srcH)
        let scale = longEdge > maxLongEdge ? Double(maxLongEdge) / Double(longEdge) : 1.0
        let dstW = max(16, Int32(Double(srcW) * scale) & ~1)
        let dstH = max(16, Int32(Double(srcH) * scale) & ~1)

        if session == nil || dstW != encodedWidth || dstH != encodedHeight {
            recreateSession(width: dstW, height: dstH)
        }
        guard let activeSession = session else { return }

        stateLock.lock()
        lastOrientation = orientation
        let forceKey = pendingForceKeyframe
        pendingForceKeyframe = false
        stateLock.unlock()

        let pts = CMSampleBufferGetPresentationTimeStamp(sampleBuffer)
        let duration = CMSampleBufferGetDuration(sampleBuffer)
        var frameProps: CFDictionary? = nil
        if forceKey {
            frameProps = [kVTEncodeFrameOptionKey_ForceKeyFrame as String: true] as CFDictionary
        }

        VTCompressionSessionEncodeFrame(
            activeSession,
            imageBuffer: pixelBuffer,
            presentationTimeStamp: pts,
            duration: duration,
            frameProperties: frameProps,
            sourceFrameRefcon: nil,
            infoFlagsOut: nil
        )
    }

    func invalidate() {
        if let active = session {
            VTCompressionSessionInvalidate(active)
            session = nil
        }
        encodedWidth = 0
        encodedHeight = 0
    }

    private func recreateSession(width: Int32, height: Int32) {
        invalidate()
        var newSession: VTCompressionSession?
        let status = VTCompressionSessionCreate(
            allocator: kCFAllocatorDefault,
            width: width,
            height: height,
            codecType: kCMVideoCodecType_H264,
            encoderSpecification: nil,
            imageBufferAttributes: nil,
            compressedDataAllocator: nil,
            outputCallback: h264OutputCallback,
            refcon: Unmanaged.passUnretained(self).toOpaque(),
            compressionSessionOut: &newSession
        )
        guard status == noErr, let active = newSession else { return }

        VTSessionSetProperty(active, key: kVTCompressionPropertyKey_RealTime, value: kCFBooleanTrue)
        VTSessionSetProperty(active, key: kVTCompressionPropertyKey_AllowFrameReordering, value: kCFBooleanFalse)
        VTSessionSetProperty(
            active,
            key: kVTCompressionPropertyKey_ProfileLevel,
            value: kVTProfileLevel_H264_Baseline_AutoLevel
        )
        VTSessionSetProperty(
            active,
            key: kVTCompressionPropertyKey_ExpectedFrameRate,
            value: NSNumber(value: targetFps)
        )
        VTSessionSetProperty(
            active,
            key: kVTCompressionPropertyKey_MaxKeyFrameInterval,
            value: NSNumber(value: targetFps)
        )
        VTSessionSetProperty(
            active,
            key: kVTCompressionPropertyKey_MaxKeyFrameIntervalDuration,
            value: NSNumber(value: 1.0)
        )
        VTSessionSetProperty(
            active,
            key: kVTCompressionPropertyKey_AverageBitRate,
            value: NSNumber(value: bitrate)
        )
        VTSessionSetProperty(
            active,
            key: kVTCompressionPropertyKey_DataRateLimits,
            value: [NSNumber(value: bitrate / 4), NSNumber(value: 1)] as CFArray
        )
        VTCompressionSessionPrepareToEncodeFrames(active)

        session = active
        encodedWidth = width
        encodedHeight = height
        requestKeyframe()
    }

    fileprivate func handleEncodedSample(_ sampleBuffer: CMSampleBuffer, status: OSStatus) {
        guard status == noErr, CMSampleBufferDataIsReady(sampleBuffer) else { return }

        // Detect IDR keyframe cleanly via bridged NSDictionary (avoids CFString Hashable error)
        var isKeyframe = true
        if let attachments = CMSampleBufferGetSampleAttachmentsArray(
            sampleBuffer,
            createIfNecessary: false
        ) as? [NSDictionary],
           let first = attachments.first,
           let notSync = first[kCMSampleBufferAttachmentKey_NotSync as NSString] as? Bool {
            isKeyframe = !notSync
        }

        let startCode: [UInt8] = [0x00, 0x00, 0x00, 0x01]
        var annexB = Data()

        // Prepend SPS + PPS parameter sets before keyframes so PC decoder syncs instantly
        if isKeyframe, let formatDesc = CMSampleBufferGetFormatDescription(sampleBuffer) {
            for idx in 0..<2 {
                var paramPtr: UnsafePointer<UInt8>?
                var paramLen: Int = 0
                let st = CMVideoFormatDescriptionGetH264ParameterSetAtIndex(
                    formatDesc,
                    parameterSetIndex: idx,
                    parameterSetPointerOut: &paramPtr,
                    parameterSetSizeOut: &paramLen,
                    parameterSetCountOut: nil,
                    nalUnitHeaderLengthOut: nil
                )
                if st == noErr, let ptr = paramPtr, paramLen > 0 {
                    annexB.append(contentsOf: startCode)
                    annexB.append(ptr, count: paramLen)
                }
            }
        }

        // Convert AVCC length-prefixed NALUs to Annex-B without mutating CMBlockBuffer memory
        guard let blockBuffer = CMSampleBufferGetDataBuffer(sampleBuffer) else { return }
        var totalLength: Int = 0
        var dataPtr: UnsafeMutablePointer<Int8>?
        guard CMBlockBufferGetDataPointer(
            blockBuffer,
            atOffset: 0,
            lengthAtOffsetOut: nil,
            totalLengthOut: &totalLength,
            dataPointerOut: &dataPtr
        ) == noErr, let ptr = dataPtr else { return }

        var offset = 0
        while offset + 4 <= totalLength {
            var naluLenBE: UInt32 = 0
            memcpy(&naluLenBE, ptr.advanced(by: offset), 4)
            let naluLen = Int(UInt32(bigEndian: naluLenBE))
            offset += 4
            guard naluLen > 0, offset + naluLen <= totalLength else { break }
            annexB.append(contentsOf: startCode)
            ptr.advanced(by: offset).withMemoryRebound(to: UInt8.self, capacity: naluLen) { u8 in
                annexB.append(u8, count: naluLen)
            }
            offset += naluLen
        }

        guard !annexB.isEmpty else { return }
        stateLock.lock()
        let ori = lastOrientation
        stateLock.unlock()

        onFrame(UInt16(encodedWidth), UInt16(encodedHeight), ori, isKeyframe, annexB)
    }
}

private let h264OutputCallback: VTCompressionOutputCallback = {
    (outputCallbackRefCon, _, status, infoFlags, sampleBuffer) in
    guard status == noErr,
          !infoFlags.contains(.frameDropped),
          let refCon = outputCallbackRefCon,
          let sb = sampleBuffer else { return }
    let encoder = Unmanaged<H264HardwareEncoder>.fromOpaque(refCon).takeUnretainedValue()
    encoder.handleEncodedSample(sb, status: status)
}
