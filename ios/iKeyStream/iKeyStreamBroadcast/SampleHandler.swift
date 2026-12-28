import CoreMedia
import Foundation
import ReplayKit

/// ReplayKit Broadcast Upload Handler streaming:
/// - Port 9200: 60 FPS hardware H.264 video (ONLY encoded when a video client is connected!)
/// - Port 9201: Low-latency uncompressed Stereo PCM audio (ONLY extracted when an audio client is connected!)
class SampleHandler: RPBroadcastSampleHandler {
    private var videoServer: TcpStreamServer?
    private var audioServer: TcpStreamServer?
    private var encoder: H264HardwareEncoder?
    private let encodeQueue = DispatchQueue(label: "com.ikeydesktop.h264encode", qos: .userInteractive)
    private let audioQueue = DispatchQueue(label: "com.ikeydesktop.audio9201", qos: .userInteractive)
    private let busyLock = NSLock()
    private var isEncodingFrame = false
    private var pendingAudioChunks = 0

    override func broadcastStarted(withSetupInfo setupInfo: [String: NSObject]?) {
        let vServer = TcpStreamServer(port: 9200) { [weak self] in
            self?.encoder?.requestKeyframe()
        }
        let aServer = TcpStreamServer(port: 9201)

        let h264 = H264HardwareEncoder(maxLongEdge: 1280, targetFps: 60, bitrate: 4_500_000) {
            [weak vServer] width, height, orientation, isKeyframe, annexB in
            vServer?.sendFrame(
                width: width,
                height: height,
                orientation: orientation,
                isKeyframe: isKeyframe,
                payload: annexB
            )
        }
        self.videoServer = vServer
        self.audioServer = aServer
        self.encoder = h264
        vServer.start()
        aServer.start()
    }

    override func broadcastPaused() {}

    override func broadcastResumed() {
        encoder?.requestKeyframe()
    }

    override func broadcastFinished() {
        encoder?.invalidate()
        encoder = nil
        videoServer?.stop()
        videoServer = nil
        audioServer?.stop()
        audioServer = nil
    }

    override func processSampleBuffer(
        _ sampleBuffer: CMSampleBuffer,
        with sampleBufferType: RPSampleBufferType
    ) {
        switch sampleBufferType {
        case .audioApp:
            guard let aServer = audioServer, aServer.hasClient else { return }
            // Cap pending audio queue to 4 chunks (~40-80ms) so ReplayKit RAM never grows
            busyLock.lock()
            if pendingAudioChunks >= 4 {
                busyLock.unlock()
                return
            }
            pendingAudioChunks += 1
            busyLock.unlock()

            guard let chunk = AudioExtractor.extractInt16LE(from: sampleBuffer) else {
                busyLock.lock()
                pendingAudioChunks = max(0, pendingAudioChunks - 1)
                busyLock.unlock()
                return
            }
            audioQueue.async { [weak self, weak aServer] in
                defer {
                    self?.busyLock.lock()
                    if let s = self {
                        s.pendingAudioChunks = max(0, s.pendingAudioChunks - 1)
                    }
                    self?.busyLock.unlock()
                }
                aServer?.sendAudio(
                    sampleRate: chunk.sampleRate,
                    channels: chunk.channels,
                    bitsPerSample: 16,
                    payload: chunk.data
                )
            }

        case .video:
            // Zero GPU/CPU video overhead when only USB audio (port 9201) is connected!
            guard let vServer = videoServer, vServer.hasClient else { return }

            var orientation: UInt8 = 1
            if let raw = CMGetAttachment(
                sampleBuffer,
                key: RPVideoSampleOrientationKey as CFString,
                attachmentModeOut: nil
            ) as? NSNumber {
                orientation = UInt8(clamping: raw.intValue)
            }

            busyLock.lock()
            if isEncodingFrame {
                busyLock.unlock()
                return
            }
            isEncodingFrame = true
            busyLock.unlock()

            encodeQueue.async { [weak self] in
                defer {
                    self?.busyLock.lock()
                    self?.isEncodingFrame = false
                    self?.busyLock.unlock()
                }
                self?.encoder?.encode(sampleBuffer: sampleBuffer, orientation: orientation)
            }

        default:
            return
        }
    }
}
