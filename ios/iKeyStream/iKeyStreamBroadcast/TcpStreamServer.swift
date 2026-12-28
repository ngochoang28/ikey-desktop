import Darwin
import Foundation

/// Ultra-lightweight POSIX TCP server designed for ReplayKit's strict 50 MB RAM budget.
/// Listens on port 9200 (tunneled over USB via `pymobiledevice3 usbmux forward 9200 9200`).
final class TcpStreamServer {
    private let port: UInt16
    private let queue = DispatchQueue(label: "com.ikeydesktop.tcp9200", qos: .userInteractive)
    private let lock = NSLock()

    private var serverFd: Int32 = -1
    private var clientFd: Int32 = -1
    private var running = false
    private var onClientConnected: (() -> Void)?

    init(port: UInt16 = 9200, onClientConnected: (() -> Void)? = nil) {
        self.port = port
        self.onClientConnected = onClientConnected
    }

    func start() {
        queue.async { [weak self] in
            self?.runAcceptLoop()
        }
    }

    func stop() {
        lock.lock()
        running = false
        let cfd = clientFd
        clientFd = -1
        let sfd = serverFd
        serverFd = -1
        lock.unlock()

        if cfd >= 0 { Darwin.close(cfd) }
        if sfd >= 0 { Darwin.close(sfd) }
    }

    var hasClient: Bool {
        lock.lock()
        let active = clientFd >= 0
        lock.unlock()
        return active
    }

    /// Send an IKH4 framed H.264 Annex-B packet to the connected USB host.
    /// Header (14 bytes big-endian):
    ///   [4B "IKH4"][2B width][2B height][1B cgOrientation][1B flags][4B payloadLen][payload]
    func sendFrame(
        width: UInt16,
        height: UInt16,
        orientation: UInt8,
        isKeyframe: Bool,
        payload: Data
    ) {
        lock.lock()
        let fd = clientFd
        lock.unlock()
        guard fd >= 0, !payload.isEmpty else { return }

        var header = Data(capacity: 14)
        header.append(contentsOf: [0x49, 0x4B, 0x48, 0x34]) // "IKH4"
        var wBE = width.bigEndian
        var hBE = height.bigEndian
        var lenBE = UInt32(payload.count).bigEndian
        withUnsafeBytes(of: &wBE) { header.append(contentsOf: $0) }
        withUnsafeBytes(of: &hBE) { header.append(contentsOf: $0) }
        header.append(orientation)
        header.append(isKeyframe ? 1 : 0)
        withUnsafeBytes(of: &lenBE) { header.append(contentsOf: $0) }

        if !writeAll(fd: fd, data: header) || !writeAll(fd: fd, data: payload) {
            dropClient(fd: fd)
        }
    }

    /// Send an IKAU framed uncompressed Int16 LE PCM audio packet to the connected USB host.
    /// Header (12 bytes big-endian):
    ///   [4B "IKAU"][4B sampleRate][1B channels][1B bitsPerSample][2B payloadLen][payload]
    func sendAudio(
        sampleRate: UInt32,
        channels: UInt8,
        bitsPerSample: UInt8 = 16,
        payload: Data
    ) {
        lock.lock()
        let fd = clientFd
        lock.unlock()
        guard fd >= 0, !payload.isEmpty else { return }

        // Split oversized chunks cleanly to fit UInt16 length (and keep per-packet latency tiny)
        let maxChunk = 16384
        var offset = 0
        while offset < payload.count {
            let end = min(offset + maxChunk, payload.count)
            let slice = payload.subdata(in: offset..<end)
            offset = end

            var header = Data(capacity: 12)
            header.append(contentsOf: [0x49, 0x4B, 0x41, 0x55]) // "IKAU"
            var srBE = sampleRate.bigEndian
            var lenBE = UInt16(slice.count).bigEndian
            withUnsafeBytes(of: &srBE) { header.append(contentsOf: $0) }
            header.append(channels)
            header.append(bitsPerSample)
            withUnsafeBytes(of: &lenBE) { header.append(contentsOf: $0) }

            if !writeAll(fd: fd, data: header) || !writeAll(fd: fd, data: slice) {
                dropClient(fd: fd)
                return
            }
        }
    }

    private func runAcceptLoop() {
        let fd = Darwin.socket(AF_INET, SOCK_STREAM, 0)
        guard fd >= 0 else { return }

        var yes: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &yes, socklen_t(MemoryLayout<Int32>.size))
        setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &yes, socklen_t(MemoryLayout<Int32>.size))

        var addr = sockaddr_in()
        addr.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_port = port.bigEndian
        addr.sin_addr = in_addr(s_addr: UInt32(0))

        let bindRes = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                Darwin.bind(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
        }
        guard bindRes == 0, Darwin.listen(fd, 4) == 0 else {
            Darwin.close(fd)
            return
        }

        lock.lock()
        serverFd = fd
        running = true
        lock.unlock()

        while true {
            lock.lock()
            let stillRunning = running
            lock.unlock()
            if !stillRunning { break }

            var clientAddr = sockaddr_in()
            var clientLen = socklen_t(MemoryLayout<sockaddr_in>.size)
            let cfd = withUnsafeMutablePointer(to: &clientAddr) {
                $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                    Darwin.accept(fd, $0, &clientLen)
                }
            }
            if cfd < 0 {
                if errno == EINTR { continue }
                break
            }

            var noDelay: Int32 = 1
            setsockopt(cfd, IPPROTO_TCP, TCP_NODELAY, &noDelay, socklen_t(MemoryLayout<Int32>.size))
            setsockopt(cfd, SOL_SOCKET, SO_NOSIGPIPE, &noDelay, socklen_t(MemoryLayout<Int32>.size))
            var sndTimeout = timeval(tv_sec: 1, tv_usec: 0)
            setsockopt(cfd, SOL_SOCKET, SO_SNDTIMEO, &sndTimeout, socklen_t(MemoryLayout<timeval>.size))

            lock.lock()
            let oldFd = clientFd
            clientFd = cfd
            lock.unlock()

            if oldFd >= 0 { Darwin.close(oldFd) }
            onClientConnected?()
        }
    }

    private func dropClient(fd: Int32) {
        lock.lock()
        if clientFd == fd {
            clientFd = -1
        }
        lock.unlock()
        Darwin.close(fd)
    }

    private func writeAll(fd: Int32, data: Data) -> Bool {
        return data.withUnsafeBytes { rawBuf -> Bool in
            guard let base = rawBuf.baseAddress else { return true }
            var totalSent = 0
            while totalSent < rawBuf.count {
                let n = Darwin.send(fd, base.advanced(by: totalSent), rawBuf.count - totalSent, 0)
                if n <= 0 {
                    if n < 0 && errno == EINTR { continue }
                    return false
                }
                totalSent += n
            }
            return true
        }
    }
}
