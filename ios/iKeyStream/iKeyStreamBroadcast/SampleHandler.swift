import CoreMedia
import Foundation
import ReplayKit

/// ReplayKit Broadcast Upload Handler capturing 60 FPS hardware-encoded H.264 over USB port 9200.
class SampleHandler: RPBroadcastSampleHandler {
    private var server: TcpStreamServer?
    private var encoder: H264HardwareEncoder?
    private let encodeQueue = DispatchQueue(label: "com.ikeydesktop.h264encode", qos: .userInteractive)
    private let busyLock = NSLock()
    private var isEncodingFrame = false

    override func broadcastStarted(withSetupInfo setupInfo: [String: NSObject]?) {
        let tcpServer = TcpStreamServer(port: 9200) { [weak self] in
            self?.encoder?.requestKeyframe()
        }
        let h264 = H264HardwareEncoder(maxLongEdge: 1280, targetFps: 60, bitrate: 4_500_000) {
            [weak tcpServer] width, height, orientation, isKeyframe, annexB in
            tcpServer?.sendFrame(
                width: width,
                height: height,
                orientation: orientation,
                isKeyframe: isKeyframe,
                payload: annexB
            )
        }
        self.server = tcpServer
        self.encoder = h264
        tcpServer.start()
    }

    override func broadcastPaused() {}

    override func broadcastResumed() {
        encoder?.requestKeyframe()
    }

    override func broadcastFinished() {
        encoder?.invalidate()
        encoder = nil
        server?.stop()
        server = nil
    }

    override func processSampleBuffer(
        _ sampleBuffer: CMSampleBuffer,
        with sampleBufferType: RPSampleBufferType
    ) {
        guard sampleBufferType == .video else { return }
        guard let tcpServer = server, tcpServer.hasClient else { return }

        // Extract CGImagePropertyOrientation (1=up, 6=right, 8=left, 3=down)
        var orientation: UInt8 = 1
        if let raw = CMGetAttachment(
            sampleBuffer,
            key: RPVideoSampleOrientationKey as CFString,
            attachmentModeOut: nil
        ) as? NSNumber {
            orientation = UInt8(clamping: raw.intValue)
        }

        // Never queue backlogged frames — drop immediately if encoder queue is busy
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
    }
}
