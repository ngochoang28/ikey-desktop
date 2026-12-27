"""Low-latency USB MJPEG screen stream reader for WebDriverAgent port 9100."""

from __future__ import annotations

import http.client
import logging
import socket
import threading
import time
from typing import Callable, Optional
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

JPEG_SOI = b"\xff\xd8"
JPEG_EOI = b"\xff\xd9"


class MjpegStreamReader:
    """Streams JPEG frames from WDA MJPEG server (http://127.0.0.1:9100) on a worker thread.

    Uses ``http.client.HTTPConnection`` with ``resp.fp.read1()`` so every TCP packet is
    processed the instant it arrives over USB without waiting to fill a fixed read buffer
    or hanging on indefinite ``multipart/x-mixed-replace`` responses.
    """

    def __init__(
        self,
        url: str = "http://127.0.0.1:9100",
        on_frame: Optional[Callable[[bytes, float], None]] = None,
        on_status: Optional[Callable[[bool, str], None]] = None,
        reconnect_delay: float = 1.0,
    ) -> None:
        self.url = url
        self._on_frame = on_frame
        self._on_status = on_status
        self.reconnect_delay = reconnect_delay

        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._active_conn: Optional[http.client.HTTPConnection] = None
        self._fps: float = 0.0
        self._connected: bool = False

    @property
    def fps(self) -> float:
        return self._fps

    @property
    def is_connected(self) -> bool:
        return self._connected

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop, daemon=True, name="mjpeg-stream-reader"
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        conn = self._active_conn
        if conn is not None:
            try:
                conn.close()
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

    def _run_loop(self) -> None:
        parsed = urlsplit(self.url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        while not self._stop_event.is_set():
            conn: Optional[http.client.HTTPConnection] = None
            try:
                conn = http.client.HTTPConnection(host, port, timeout=4.0)
                self._active_conn = conn
                conn.connect()
                if conn.sock is not None:
                    try:
                        conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    except OSError:
                        pass
                conn.request("GET", path, headers={"Connection": "keep-alive"})
                resp = conn.getresponse()
                if resp.status >= 400:
                    raise RuntimeError(f"HTTP {resp.status} {resp.reason}")

                self._emit_status(True, f"Đang nhận hình từ {self.url}")

                buf = bytearray()
                frame_count = 0
                fps_t0 = time.monotonic()

                while not self._stop_event.is_set():
                    # read1() returns immediately after a single socket recv() — zero buffering delay
                    if hasattr(resp.fp, "read1"):
                        chunk = resp.fp.read1(16384)
                    else:
                        chunk = resp.read(4096)
                    if not chunk:
                        break
                    buf.extend(chunk)

                    # Extract complete JPEG frames; if multiple piled up in one recv, take latest
                    latest_jpeg: Optional[bytes] = None
                    while True:
                        soi = buf.find(JPEG_SOI)
                        if soi == -1:
                            if len(buf) > 1:
                                del buf[:-1]
                            break
                        if soi > 0:
                            del buf[:soi]
                        eoi = buf.find(JPEG_EOI, 2)
                        if eoi == -1:
                            if len(buf) > 8 * 1024 * 1024:
                                buf.clear()
                            break
                        latest_jpeg = bytes(buf[: eoi + 2])
                        del buf[: eoi + 2]

                    if latest_jpeg is not None:
                        frame_count += 1
                        now = time.monotonic()
                        dt = now - fps_t0
                        if dt >= 0.5:
                            self._fps = frame_count / dt
                            frame_count = 0
                            fps_t0 = now
                        if self._on_frame:
                            try:
                                self._on_frame(latest_jpeg, self._fps)
                            except Exception:
                                pass

                if not self._stop_event.is_set():
                    self._fps = 0.0
                    self._emit_status(False, "Luồng MJPEG đã đóng, đang kết nối lại…")
                    self._stop_event.wait(self.reconnect_delay)

            except Exception as exc:
                if not self._stop_event.is_set():
                    self._fps = 0.0
                    self._emit_status(False, f"Mất luồng hình ảnh ({exc}), đang kết nối lại…")
                    self._stop_event.wait(self.reconnect_delay)
            finally:
                self._active_conn = None
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
