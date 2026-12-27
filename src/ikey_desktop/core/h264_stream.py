"""Low-latency USB H.264 Annex-B screen stream receiver & zero-delay PyAV decoder (port 9200)."""

from __future__ import annotations

import logging
import socket
import struct
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional, Tuple

logger = logging.getLogger(__name__)

IKH4_MAGIC = b"IKH4"
IKH4_HEADER_FMT = ">4sHHBBI"  # magic(4), width(2), height(2), cg_ori(1), flags(1), payload_len(4)
IKH4_HEADER_SIZE = struct.calcsize(IKH4_HEADER_FMT)  # 14 bytes


@dataclass(frozen=True)
class H264Packet:
    """Single framed Annex-B H.264 access unit received from iKeyStream ReplayKit extension."""

    width: int
    height: int
    cg_orientation: int
    is_keyframe: bool
    payload: bytes


def pack_ikh4_packet(
    width: int,
    height: int,
    cg_orientation: int,
    is_keyframe: bool,
    payload: bytes,
) -> bytes:
    """Serialize an IKH4 frame (used by tests and loopback tooling)."""
    header = struct.pack(
        IKH4_HEADER_FMT,
        IKH4_MAGIC,
        int(width),
        int(height),
        int(cg_orientation) & 0xFF,
        1 if is_keyframe else 0,
        len(payload),
    )
    return header + payload


def cg_orientation_to_rotation_deg(cg_orientation: int, width: int, height: int) -> int:
    """Map ReplayKit RPVideoSampleOrientationKey (CGImagePropertyOrientation) to CW degrees.

    ReplayKit on iOS reports CGImagePropertyOrientation:
      1 (up / portrait), 3 (down / 180), 6 (right / landscape), 8 (left / landscape).
    If the encoded H.264 frame itself is already landscape (width > height), rotation is 0.
    """
    if width > height:
        return 180 if cg_orientation == 3 else 0
    mapping = {
        1: 0,
        3: 180,
        6: 270,
        8: 90,
    }
    return mapping.get(int(cg_orientation), 0)


def _recv_exact(sock: socket.socket, n: int) -> Optional[bytes]:
    buf = bytearray()
    while len(buf) < n:
        try:
            chunk = sock.recv(n - len(buf))
        except socket.timeout:
            return None
        except OSError:
            return None
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


def has_pyav() -> bool:
    try:
        import av  # noqa: F401
        return True
    except ImportError:
        return False


class H264StreamReader:
    """Streams 60 FPS hardware-encoded H.264 from iKeyStream ReplayKit over USB port 9200.

    Decodes each Annex-B access unit immediately with PyAV (`thread_type="SLICE"` for
    zero multi-frame reorder lag!) directly from `frame.planes[0]` (zero numpy dependency!)
    and emits `(rgb_bytes, width, height, stride, rotation_deg, fps)`.
    """

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 9200,
        on_rgb_frame: Optional[Callable[[bytes, int, int, int, int, float], None]] = None,
        on_raw_packet: Optional[Callable[[H264Packet, float], None]] = None,
        on_status: Optional[Callable[[bool, str], None]] = None,
        reconnect_delay: float = 1.5,
    ) -> None:
        self.host = host
        self.port = int(port)
        self._on_rgb_frame = on_rgb_frame
        self._on_raw_packet = on_raw_packet
        self._on_status = on_status
        self.reconnect_delay = reconnect_delay

        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._active_sock: Optional[socket.socket] = None
        self._connected: bool = False
        self._fps: float = 0.0

    @property
    def is_connected(self) -> bool:
        return self._connected

    @property
    def fps(self) -> float:
        return self._fps

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop, daemon=True, name="h264-stream-reader"
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        sock = self._active_sock
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None
        self._connected = False
        self._fps = 0.0

    def _emit_status(self, connected: bool, message: str) -> None:
        self._connected = connected
        if self._on_status:
            try:
                self._on_status(connected, message)
            except Exception:
                pass

    def _create_decoder(self):
        import av

        codec = av.CodecContext.create("h264", "r")
        # CRITICAL: SLICE threading avoids 4-6 frame (60-100ms) multi-frame buffering delay!
        try:
            codec.thread_type = "SLICE"
            codec.thread_count = 2
        except Exception:
            codec.thread_count = 1
        return codec

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            sock: Optional[socket.socket] = None
            decoder = None
            try:
                sock = socket.create_connection((self.host, self.port), timeout=2.5)
                sock.settimeout(4.0)
                try:
                    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                except OSError:
                    pass
                self._active_sock = sock

                if self._on_rgb_frame is not None:
                    decoder = self._create_decoder()

                # IMPORTANT: Wait until the FIRST valid IKH4 frame arrives before emitting
                # connected=True! (pymobiledevice3 usbmux forward accepts localhost TCP even
                # when iKeyStream isn't broadcasting yet, then immediately closes.)
                announced_live = False
                got_keyframe = False
                frame_count = 0
                fps_t0 = time.monotonic()

                while not self._stop_event.is_set():
                    hdr = _recv_exact(sock, IKH4_HEADER_SIZE)
                    if hdr is None:
                        break
                    magic, width, height, cg_ori, flags, payload_len = struct.unpack(
                        IKH4_HEADER_FMT, hdr
                    )
                    if magic != IKH4_MAGIC or payload_len == 0 or payload_len > 8 * 1024 * 1024:
                        logger.warning("Gói IKH4 không hợp lệ (magic=%r, len=%d)", magic, payload_len)
                        break

                    payload = _recv_exact(sock, payload_len)
                    if payload is None:
                        break

                    if not announced_live:
                        announced_live = True
                        self._emit_status(
                            True, f"Đang nhận H.264 60FPS từ iKeyStream ({self.host}:{self.port})"
                        )

                    is_keyframe = bool(flags & 1)
                    pkt = H264Packet(
                        width=width,
                        height=height,
                        cg_orientation=cg_ori,
                        is_keyframe=is_keyframe,
                        payload=payload,
                    )

                    if self._on_raw_packet is not None:
                        frame_count += 1
                        now = time.monotonic()
                        if now - fps_t0 >= 0.5:
                            self._fps = frame_count / (now - fps_t0)
                            frame_count = 0
                            fps_t0 = now
                        self._on_raw_packet(pkt, self._fps)

                    if decoder is not None and self._on_rgb_frame is not None:
                        if not got_keyframe:
                            if not is_keyframe:
                                continue
                            got_keyframe = True
                        import av

                        av_pkt = av.Packet(payload)
                        try:
                            frames = decoder.decode(av_pkt)
                        except Exception as dec_exc:
                            logger.debug("Bỏ qua gói H.264 lỗi: %s", dec_exc)
                            continue
                        for frame in frames:
                            rgb_frame = frame.reformat(format="rgb24")
                            plane = rgb_frame.planes[0]
                            rgb_bytes = bytes(plane)
                            stride = int(plane.line_size)
                            fw, fh = rgb_frame.width, rgb_frame.height
                            rot = cg_orientation_to_rotation_deg(cg_ori, fw, fh)
                            frame_count += 1
                            now = time.monotonic()
                            if now - fps_t0 >= 0.5:
                                self._fps = frame_count / (now - fps_t0)
                                frame_count = 0
                                fps_t0 = now
                            self._on_rgb_frame(rgb_bytes, fw, fh, stride, rot, self._fps)

                if not self._stop_event.is_set():
                    self._fps = 0.0
                    if announced_live:
                        self._emit_status(False, "iKeyStream đã dừng phát sóng (cổng 9200).")
                    self._stop_event.wait(self.reconnect_delay)

            except ImportError as exc:
                self._emit_status(
                    False,
                    f"Thiếu thư viện giải mã H.264 ({exc}) — hãy chạy setup_windows.bat lại!",
                )
                return
            except Exception:
                if not self._stop_event.is_set():
                    self._fps = 0.0
                    self._stop_event.wait(self.reconnect_delay)
            finally:
                self._active_sock = None
                if sock is not None:
                    try:
                        sock.close()
                    except Exception:
                        pass
