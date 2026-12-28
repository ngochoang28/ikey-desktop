"""Low-latency binary TCP touch backend communicating with IKTouchSocketServer (port 8200).

Supports true stateful multi-touch (DOWN / MOVE / UP per independent finger ID so holding
WASD or LMB never lifts/flickers!), with automatic fallback to fast binary batch strokes
if iOS rejects open paths, while keeping WDA HTTP (port 8100) only for metadata/orientation.
"""

from __future__ import annotations

import logging
import socket
import struct
import threading
import time
from dataclasses import dataclass
from typing import List, Optional, Tuple

from .touch_backend import TouchBackend, TouchStroke, WdaTouchBackend

logger = logging.getLogger(__name__)

# Binary protocol constants matching IKTouchSocketServer.inc.m
IK_MAGIC = b"IK"
CMD_STATEFUL = 1
CMD_BATCH = 2
CMD_RELEASE_ALL = 3
CMD_PING = 4
CMD_SET_ORIENTATION = 5

PHASE_DOWN = 0
PHASE_MOVE = 1
PHASE_UP = 2


@dataclass(frozen=True)
class FingerEvent:
    """Atomic stateful touch transition for one finger slot (0..9)."""

    finger_id: int
    phase: int  # PHASE_DOWN (0), PHASE_MOVE (1), PHASE_UP (2)
    x: float
    y: float
    duration_ms: int = 0


def encode_stateful_packet(events: List[FingerEvent]) -> bytes:
    """Encode CMD_STATEFUL packet: 4B header + N * 12B entries."""
    clipped = events[:10]
    buf = bytearray(struct.pack(">2sBB", IK_MAGIC, CMD_STATEFUL, len(clipped)))
    for ev in clipped:
        buf.extend(
            struct.pack(
                ">BBffH",
                int(ev.finger_id) & 0xFF,
                int(ev.phase) & 0xFF,
                float(ev.x),
                float(ev.y),
                max(0, min(65535, int(ev.duration_ms))),
            )
        )
    return bytes(buf)


def encode_batch_packet(strokes: List[TouchStroke]) -> bytes:
    """Encode CMD_BATCH packet: 4B header + N * 20B entries."""
    clipped = strokes[:10]
    buf = bytearray(struct.pack(">2sBB", IK_MAGIC, CMD_BATCH, len(clipped)))
    for idx, s in enumerate(clipped):
        fid = (idx + 1) & 0xFF
        flags = 1 if s.snap_hold else 0
        buf.extend(
            struct.pack(
                ">BBffffH",
                fid,
                flags,
                float(s.start_x),
                float(s.start_y),
                float(s.end_x),
                float(s.end_y),
                max(6, min(65535, int(s.duration_ms))),
            )
        )
    return bytes(buf)


def orientation_str_to_ui_enum(orientation: str, width: float, height: float) -> int:
    """Map orientation string to UIInterfaceOrientation.

    Note iOS convention:
      - Standard Landscape (notch on LEFT, raw framebuffer rotated 270 deg) = UIInterfaceOrientationLandscapeRight (3)
      - Flipped Landscape (notch on RIGHT, raw framebuffer rotated 90 deg)  = UIInterfaceOrientationLandscapeLeft (4)
      - Portrait = 1, PortraitUpsideDown = 2
    """
    ori = (orientation or "").upper()
    if "LANDSCAPERIGHT" in ori or "LANDSCAPE_RIGHT" in ori:
        return 4
    if "LANDSCAPE" in ori:
        return 3
    if "UPSIDEDOWN" in ori:
        return 2
    if "PORTRAIT" in ori:
        return 1
    return 3 if width >= height else 1


def rotation_deg_to_ui_orientation(rot_deg: int) -> int:
    """Map canvas video CW rotation degrees (0, 90, 180, 270) to iOS UIInterfaceOrientation."""
    deg = int(rot_deg) % 360
    if deg == 270:
        return 3  # Notch on left (standard Free Fire landscape)
    if deg == 90:
        return 4  # Notch on right
    if deg == 180:
        return 2
    return 1


def _recv_exact(sock: socket.socket, n: int) -> Optional[bytes]:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


class SocketTouchBackend(TouchBackend):
    """Binary TCP touch backend (port 8200) paired with WDA HTTP (port 8100) for session metadata."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        socket_port: int = 8200,
        wda_url: str = "http://127.0.0.1:8100",
        timeout: float = 2.5,
    ) -> None:
        self.host = host
        self.socket_port = int(socket_port)
        self.timeout = timeout
        self._wda = WdaTouchBackend(wda_url, timeout=timeout)

        self._lock = threading.Lock()
        self._sock: Optional[socket.socket] = None
        self._stateful_supported: bool = True
        self._force_batch: bool = False
        self._ui_orientation: int = 3
        self._last_server_error: str = ""
        self._last_synth_us: int = 0
        self._logical_size: Tuple[float, float] = (844.0, 390.0)

    @property
    def is_connected(self) -> bool:
        return self._sock is not None

    @property
    def supports_stateful(self) -> bool:
        return self._stateful_supported and not self._force_batch

    def set_force_batch(self, force_batch: bool) -> None:
        self._force_batch = bool(force_batch)

    @property
    def ui_orientation(self) -> int:
        return self._ui_orientation

    @property
    def wda_backend(self) -> WdaTouchBackend:
        return self._wda

    @property
    def last_server_error(self) -> str:
        return self._last_server_error

    @property
    def last_synth_us(self) -> int:
        return self._last_synth_us

    def _open_socket(self) -> socket.socket:
        sock = socket.create_connection((self.host, self.socket_port), timeout=self.timeout)
        sock.settimeout(self.timeout)
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        return sock

    def _exchange(self, packet: bytes) -> Tuple[bool, int, int, str]:
        """Send one binary request and read 8-byte ACK + optional error message."""
        with self._lock:
            if self._sock is None:
                self._sock = self._open_socket()
            for attempt in range(2):
                try:
                    self._sock.sendall(packet)
                    ack = _recv_exact(self._sock, 8)
                    if ack is None:
                        raise ConnectionError("IKTouchSocketServer closed connection")
                    ok = ack[0:2] == b"OK"
                    mode = ack[2]
                    err_len = ack[3]
                    synth_us = struct.unpack(">I", ack[4:8])[0]
                    err_msg = ""
                    if err_len > 0:
                        raw_err = _recv_exact(self._sock, err_len)
                        if raw_err:
                            err_msg = raw_err.decode("utf-8", errors="replace")
                    self._stateful_supported = mode == 1
                    self._last_synth_us = synth_us
                    self._last_server_error = err_msg
                    return ok, mode, synth_us, err_msg
                except OSError:
                    try:
                        if self._sock:
                            self._sock.close()
                    except Exception:
                        pass
                    self._sock = None
                    if attempt == 0:
                        self._sock = self._open_socket()
                        continue
                    raise
        raise ConnectionError("IKTouchSocketServer exchange failed")

    def connect(self) -> Tuple[float, float]:
        # 1. Open binary socket and ping
        with self._lock:
            self._sock = self._open_socket()
        ok, mode, _us, err = self._exchange(struct.pack(">2sBB", IK_MAGIC, CMD_PING, 0))
        if not ok:
            raise RuntimeError(f"IKTouchSocketServer PING thất bại: {err}")
        self._stateful_supported = mode == 1

        # 2. Query logical size & orientation from WDA HTTP (optional fallback to iPhone 14 landscape)
        try:
            w, h = self._wda.connect()
            self._logical_size = (w, h)
            ori = self._wda.get_orientation()
            self.set_orientation(ori, w, h)
        except Exception as exc:
            logger.warning("WDA HTTP metadata không khả dụng (dùng mặc định 844x390): %s", exc)
            self._logical_size = (844.0, 390.0)
            self.set_orientation("LANDSCAPE", 844.0, 390.0)

        return self._logical_size

    def set_logical_size(self, width: float, height: float) -> None:
        if width > 0 and height > 0:
            self._logical_size = (float(width), float(height))

    def to_device_point(self, x: float, y: float) -> Tuple[float, float]:
        """Map logical UI points (e.g. 844x390 landscape) to iOS physical portrait points (390x844).

        iOS XCTest's ``XCPointerEventPath initForTouchAtPoint:`` operates in physical portrait
        glass coordinates (0..390 x 0..844) when ``XCSynthesizedEventRecord`` uses
        ``UIInterfaceOrientationPortrait`` (1). Passing untransformed landscape X > 390 lands
        completely off-screen!
        """
        w, h = self._logical_size
        long_s = max(w, h)
        short_s = min(w, h)
        ori = self._ui_orientation
        if ori == 3:
            # LandscapeRight: Notch on LEFT, Cable on RIGHT -> (short - y, x)
            px = max(1.0, min(short_s - 1.0, short_s - float(y)))
            py = max(1.0, min(long_s - 1.0, float(x)))
            return px, py
        if ori == 4:
            # LandscapeLeft: Notch on RIGHT, Cable on LEFT -> (y, long - x)
            px = max(1.0, min(short_s - 1.0, float(y)))
            py = max(1.0, min(long_s - 1.0, long_s - float(x)))
            return px, py
        if ori == 2:
            # PortraitUpsideDown
            px = max(1.0, min(short_s - 1.0, short_s - float(x)))
            py = max(1.0, min(long_s - 1.0, long_s - float(y)))
            return px, py
        # Portrait (1)
        return (
            max(1.0, min(short_s - 1.0, float(x))),
            max(1.0, min(long_s - 1.0, float(y))),
        )

    def set_ui_orientation(self, ui_ori: int) -> None:
        if 1 <= int(ui_ori) <= 4:
            self._ui_orientation = int(ui_ori)
            if self._sock is not None:
                try:
                    # Keep IKTouchSocketServer in Portrait (1) so iOS applies zero hidden rotation
                    # while Python transforms coordinates via to_device_point() into exact glass space.
                    self._exchange(struct.pack(">2sBB", IK_MAGIC, CMD_SET_ORIENTATION, 1))
                except Exception:
                    pass

    def set_orientation(self, orientation: str, width: float, height: float) -> None:
        ui_ori = orientation_str_to_ui_enum(orientation, width, height)
        self.set_ui_orientation(ui_ori)

    def capture_screenshot(self) -> Optional[bytes]:
        return self._wda.capture_screenshot()

    def disconnect(self) -> None:
        try:
            if self._sock is not None:
                self.release_all_fingers()
        except Exception:
            pass
        with self._lock:
            if self._sock is not None:
                try:
                    self._sock.close()
                except Exception:
                    pass
                self._sock = None
        self._wda.disconnect()

    def apply_stream_settings(self, fps: int, quality: int, scale: int) -> None:
        if self._wda.is_connected:
            self._wda.apply_stream_settings(fps, quality, scale)

    def get_window_size(self) -> Tuple[float, float]:
        if self._wda.is_connected:
            w, h = self._wda.get_window_size()
            self._logical_size = (w, h)
            ori = self._wda.get_orientation()
            self.set_orientation(ori, w, h)
        return self._logical_size

    def get_orientation(self) -> str:
        if self._wda.is_connected:
            return self._wda.get_orientation()
        w, h = self._logical_size
        return "LANDSCAPE" if w >= h else "PORTRAIT"

    def dispatch_stateful_events(self, events: List[FingerEvent]) -> Tuple[float, bool, str]:
        """Send atomic DOWN/MOVE/UP finger transitions.

        Returns (round_trip_ms, ok, server_error_msg).
        """
        if not events:
            return 0.0, True, ""
        mapped = []
        for ev in events:
            px, py = self.to_device_point(ev.x, ev.y)
            mapped.append(
                FingerEvent(
                    finger_id=ev.finger_id,
                    phase=ev.phase,
                    x=px,
                    y=py,
                    duration_ms=ev.duration_ms,
                )
            )
        pkt = encode_stateful_packet(mapped)
        t0 = time.perf_counter()
        ok, _mode, _us, err = self._exchange(pkt)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return elapsed_ms, ok, err

    def release_all_fingers(self) -> float:
        if self._sock is None:
            return 0.0
        t0 = time.perf_counter()
        self._exchange(struct.pack(">2sBB", IK_MAGIC, CMD_RELEASE_ALL, 0))
        return (time.perf_counter() - t0) * 1000.0

    def dispatch_strokes(self, strokes: List[TouchStroke]) -> float:
        if not strokes:
            return 0.0
        mapped = []
        for s in strokes:
            psx, psy = self.to_device_point(s.start_x, s.start_y)
            pex, pey = self.to_device_point(s.end_x, s.end_y)
            mapped.append(
                TouchStroke(
                    finger_id=s.finger_id,
                    start_x=psx,
                    start_y=psy,
                    end_x=pex,
                    end_y=pey,
                    duration_ms=s.duration_ms,
                    snap_hold=s.snap_hold,
                )
            )
        pkt = encode_batch_packet(mapped)
        t0 = time.perf_counter()
        ok, _mode, _us, err = self._exchange(pkt)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if not ok and err:
            logger.warning("IKTouchSocketServer batch error: %s", err)
        return elapsed_ms
