"""Pluggable touch injection backends (Phase 1: TCP_NODELAY WDA W3C HTTP; Phase 2-ready interface)."""

from __future__ import annotations

import abc
import base64
import http.client
import json
import logging
import socket
import threading
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TouchStroke:
    """A single finger trajectory inside a synchronized multi-touch frame."""

    finger_id: str
    start_x: float
    start_y: float
    end_x: float
    end_y: float
    duration_ms: int = 25
    snap_hold: bool = False  # True: snap center->rim in 15ms then hold continuously for duration_ms


class TouchBackend(abc.ABC):
    """Abstract touch transport backend.

    Phase 1 uses ``WdaTouchBackend`` over localhost USB port 8100 with TCP_NODELAY.
    Phase 2 can plug in a custom low-latency binary TCP/WebSocket backend here
    without modifying any UI, HUD editor, WASD, or mouse-look code.
    """

    @abc.abstractmethod
    def connect(self) -> Tuple[float, float]:
        """Establish connection and return iOS logical screen size (width, height)."""

    @abc.abstractmethod
    def disconnect(self) -> None:
        """Close backend cleanly."""

    @abc.abstractmethod
    def apply_stream_settings(self, fps: int, quality: int, scale: int) -> None:
        """Tune remote screen capture parameters."""

    @abc.abstractmethod
    def get_window_size(self) -> Tuple[float, float]:
        """Query current logical window size from device."""

    def get_orientation(self) -> str:
        """Return device orientation string ('PORTRAIT', 'LANDSCAPE', etc.)."""
        return "LANDSCAPE"

    def capture_screenshot(self) -> Optional[bytes]:
        """Capture a single static PNG screenshot for HUD alignment in No-Video mode."""
        return None

    @abc.abstractmethod
    def dispatch_strokes(self, strokes: List[TouchStroke]) -> float:
        """Execute one or more simultaneous finger strokes. Returns round-trip latency in ms."""

    @property
    @abc.abstractmethod
    def is_connected(self) -> bool:
        """Whether backend session is live."""


def build_w3c_actions_payload(strokes: List[TouchStroke]) -> Dict:
    """Convert TouchStroke list into a W3C WebDriver multi-pointer payload for WDA."""
    actions = []
    for stroke in strokes:
        dur = max(8, int(stroke.duration_ms))
        sx = int(round(stroke.start_x))
        sy = int(round(stroke.start_y))
        ex = int(round(stroke.end_x))
        ey = int(round(stroke.end_y))

        steps = [
            {"type": "pointerMove", "duration": 0, "x": sx, "y": sy},
            {"type": "pointerDown", "button": 0},
        ]
        if ex != sx or ey != sy:
            steps.append({"type": "pointerMove", "duration": dur, "x": ex, "y": ey})
        else:
            steps.append({"type": "pause", "duration": dur})
        steps.append({"type": "pointerUp", "button": 0})

        actions.append(
            {
                "type": "pointer",
                "id": stroke.finger_id,
                "parameters": {"pointerType": "touch"},
                "actions": steps,
            }
        )
    return {"actions": actions}


def orientation_to_rotation_deg(orientation: str, width: float, height: float) -> int:
    """Map WDA orientation + logical window size to CW video rotation degrees (0, 90, 180, 270).

    WDA MJPEG always streams the raw iOS hardware framebuffer in portrait orientation.
    - Landscape-Left ('LANDSCAPE'): top of game is on the right edge -> rotate 270 deg (-90).
    - Landscape-Right ('UIA_DEVICE_ORIENTATION_LANDSCAPERIGHT'): rotate 90 deg (+90).
    """
    ori = (orientation or "").upper()
    if "LANDSCAPERIGHT" in ori or "LANDSCAPE_RIGHT" in ori:
        return 90
    if "LANDSCAPE" in ori:
        return 270
    if "UPSIDEDOWN" in ori:
        return 180
    if "PORTRAIT" in ori:
        return 0
    # Fallback to logical window dimensions
    if width > height:
        return 270
    return 0


class WdaTouchBackend(TouchBackend):
    """Low-latency WebDriverAgent persistent HTTP/1.1 Keep-Alive backend with TCP_NODELAY."""

    def __init__(self, base_url: str = "http://127.0.0.1:8100", timeout: float = 3.0) -> None:
        self.base_url = base_url.rstrip("/")
        parsed = urlsplit(self.base_url)
        self._host = parsed.hostname or "127.0.0.1"
        self._port = parsed.port or 8100
        self.timeout = timeout

        self._io_lock = threading.Lock()
        self._conn: Optional[http.client.HTTPConnection] = None
        self._session_id: Optional[str] = None

    @property
    def is_connected(self) -> bool:
        return self._session_id is not None

    @property
    def session_id(self) -> Optional[str]:
        return self._session_id

    def _ensure_conn(self) -> http.client.HTTPConnection:
        if self._conn is None:
            conn = http.client.HTTPConnection(self._host, self._port, timeout=self.timeout)
            conn.connect()
            if conn.sock is not None:
                try:
                    # Disable Nagle's algorithm to avoid Windows 15-40ms Delayed-ACK stalls!
                    conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                except OSError:
                    pass
            self._conn = conn
        return self._conn

    def _reset_conn(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None

    def _request_json(
        self,
        method: str,
        path: str,
        body: Optional[Dict] = None,
        retry: bool = True,
    ) -> Tuple[int, Dict]:
        payload_bytes = (
            json.dumps(body, separators=(",", ":")).encode("utf-8")
            if body is not None
            else None
        )
        headers = {"Connection": "keep-alive"}
        if payload_bytes is not None:
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(payload_bytes))

        with self._io_lock:
            for attempt in range(2 if retry else 1):
                try:
                    conn = self._ensure_conn()
                    conn.request(method, path, body=payload_bytes, headers=headers)
                    resp = conn.getresponse()
                    raw = resp.read()
                    status = resp.status
                    data = json.loads(raw.decode("utf-8")) if raw else {}
                    return status, data if isinstance(data, dict) else {"value": data}
                except (http.client.HTTPException, OSError):
                    self._reset_conn()
                    if attempt == 0 and retry:
                        continue
                    raise
        raise RuntimeError("WDA HTTP request failed")

    def connect(self) -> Tuple[float, float]:
        # 1. Check /status (reuse existing sessionId if WDA already has one active)
        status, status_json = self._request_json("GET", "/status")
        if status >= 400:
            raise RuntimeError(f"WDA /status HTTP {status}")
        existing_sid = status_json.get("sessionId")

        if existing_sid:
            self._session_id = str(existing_sid)
        else:
            st, payload = self._request_json(
                "POST",
                "/session",
                {"capabilities": {"alwaysMatch": {}, "firstMatch": [{}]}},
            )
            if st >= 400:
                raise RuntimeError(f"WDA /session HTTP {st}: {payload}")
            sid = payload.get("sessionId") or (payload.get("value") or {}).get("sessionId")
            if not sid:
                raise RuntimeError(f"WDA không trả về sessionId: {payload}")
            self._session_id = str(sid)

        # 2. Strip all XCTest quiescence & idle waits for minimum gaming latency
        self._apply_low_latency_settings()
        return self.get_window_size()

    def _apply_low_latency_settings(self) -> None:
        if not self._session_id:
            return
        try:
            self._request_json(
                "POST",
                f"/session/{self._session_id}/appium/settings",
                {
                    "settings": {
                        "waitForIdleTimeout": 0,
                        "animationCoolOffTimeout": 0,
                        "shouldWaitForQuiescence": False,
                        "snapshotMaxDepth": 1,
                        "mjpegFixScreenshotOrientation": False,
                        "mjpegServerFramerate": 60,
                        "mjpegServerScreenshotQuality": 28,
                        "mjpegScalingFactor": 38,
                    }
                },
            )
        except Exception as exc:
            logger.warning("Không áp dụng được appium/settings (bỏ qua): %s", exc)

    def apply_stream_settings(self, fps: int, quality: int, scale: int) -> None:
        if not self._session_id:
            return
        try:
            self._request_json(
                "POST",
                f"/session/{self._session_id}/appium/settings",
                {
                    "settings": {
                        "mjpegFixScreenshotOrientation": False,
                        "mjpegServerFramerate": int(fps),
                        "mjpegServerScreenshotQuality": int(quality),
                        "mjpegScalingFactor": int(scale),
                    }
                },
            )
        except Exception as exc:
            logger.warning("Cập nhật cấu hình stream WDA thất bại: %s", exc)

    def get_window_size(self) -> Tuple[float, float]:
        if not self._session_id:
            return 844.0, 390.0
        try:
            st, data = self._request_json("GET", f"/session/{self._session_id}/window/size")
            if st < 400:
                val = data.get("value") or {}
                w = float(val.get("width") or 0)
                h = float(val.get("height") or 0)
                if w > 0 and h > 0:
                    return w, h
        except Exception as exc:
            logger.warning("Không đọc được window/size từ WDA: %s", exc)
        return 844.0, 390.0

    def get_orientation(self) -> str:
        if not self._session_id:
            return "LANDSCAPE"
        try:
            st, data = self._request_json("GET", f"/session/{self._session_id}/orientation")
            if st < 400 and isinstance(data.get("value"), str):
                return str(data["value"])
        except Exception as exc:
            logger.warning("Không đọc được orientation từ WDA: %s", exc)
        w, h = self.get_window_size()
        return "LANDSCAPE" if w >= h else "PORTRAIT"

    def capture_screenshot(self) -> Optional[bytes]:
        try:
            path = f"/session/{self._session_id}/screenshot" if self._session_id else "/screenshot"
            st, data = self._request_json("GET", path)
            if st < 400 and isinstance(data.get("value"), str):
                return base64.b64decode(data["value"])
        except Exception as exc:
            logger.warning("Không chụp được ảnh màn hình từ WDA: %s", exc)
        return None

    def dispatch_strokes(self, strokes: List[TouchStroke]) -> float:
        if not self._session_id or not strokes:
            return 0.0
        payload = build_w3c_actions_payload(strokes)
        t0 = time.perf_counter()
        st, _ = self._request_json("POST", f"/session/{self._session_id}/actions", payload)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if st == 404:
            logger.warning("WDA session hết hạn, đang tạo lại…")
            self._session_id = None
            self.connect()
        elif st >= 400:
            raise RuntimeError(f"WDA /actions HTTP {st}")
        return elapsed_ms

    def disconnect(self) -> None:
        self._session_id = None
        with self._io_lock:
            self._reset_conn()


class MockTouchBackend(TouchBackend):
    """In-memory touch backend for Demo Mode & automated tests (iPhone 14 landscape)."""

    def __init__(self, width: float = 844.0, height: float = 390.0) -> None:
        self._size = (width, height)
        self._connected = False
        self.dispatched: List[List[TouchStroke]] = []
        self.stream_settings: Dict[str, int] = {}

    @property
    def is_connected(self) -> bool:
        return self._connected

    def connect(self) -> Tuple[float, float]:
        self._connected = True
        return self._size

    def disconnect(self) -> None:
        self._connected = False

    def apply_stream_settings(self, fps: int, quality: int, scale: int) -> None:
        self.stream_settings = {"fps": fps, "quality": quality, "scale": scale}

    def get_window_size(self) -> Tuple[float, float]:
        return self._size

    def get_orientation(self) -> str:
        return "LANDSCAPE" if self._size[0] >= self._size[1] else "PORTRAIT"

    def dispatch_strokes(self, strokes: List[TouchStroke]) -> float:
        if not self._connected or not strokes:
            return 0.0
        self.dispatched.append(list(strokes))
        return 1.5
