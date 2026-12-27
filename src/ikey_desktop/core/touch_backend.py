"""Pluggable touch injection backends (Phase 1: optimized WDA W3C HTTP; Phase 2-ready interface)."""

from __future__ import annotations

import abc
import logging
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import requests

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TouchStroke:
    """A single finger trajectory inside a synchronized multi-touch frame."""

    finger_id: str
    start_x: float
    start_y: float
    end_x: float
    end_y: float
    duration_ms: int = 35


class TouchBackend(abc.ABC):
    """Abstract touch transport backend.

    Phase 1 uses ``WdaTouchBackend`` over localhost USB port 8100.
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
        dur = max(10, int(stroke.duration_ms))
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


class WdaTouchBackend(TouchBackend):
    """Optimized WebDriverAgent HTTP Keep-Alive backend over USB port 8100."""

    def __init__(self, base_url: str = "http://127.0.0.1:8100", timeout: float = 3.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._http = requests.Session()
        self._http.headers.update({"Connection": "keep-alive", "Content-Type": "application/json"})
        self._session_id: Optional[str] = None

    @property
    def is_connected(self) -> bool:
        return self._session_id is not None

    @property
    def session_id(self) -> Optional[str]:
        return self._session_id

    def connect(self) -> Tuple[float, float]:
        # 1. Check /status (reuse existing sessionId if WDA already has one active)
        resp = self._http.get(f"{self.base_url}/status", timeout=self.timeout)
        resp.raise_for_status()
        status_json = resp.json()
        existing_sid = status_json.get("sessionId")

        if existing_sid:
            self._session_id = str(existing_sid)
        else:
            sess_resp = self._http.post(
                f"{self.base_url}/session",
                json={"capabilities": {"alwaysMatch": {}, "firstMatch": [{}]}},
                timeout=max(5.0, self.timeout),
            )
            sess_resp.raise_for_status()
            payload = sess_resp.json()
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
            self._http.post(
                f"{self.base_url}/session/{self._session_id}/appium/settings",
                json={
                    "settings": {
                        "waitForIdleTimeout": 0,
                        "animationCoolOffTimeout": 0,
                        "shouldWaitForQuiescence": False,
                        "snapshotMaxDepth": 1,
                        "mjpegServerFramerate": 60,
                        "mjpegServerScreenshotQuality": 40,
                        "mjpegScalingFactor": 50,
                    }
                },
                timeout=self.timeout,
            )
        except Exception as exc:
            logger.warning("Không áp dụng được appium/settings (bỏ qua): %s", exc)

    def apply_stream_settings(self, fps: int, quality: int, scale: int) -> None:
        if not self._session_id:
            return
        try:
            self._http.post(
                f"{self.base_url}/session/{self._session_id}/appium/settings",
                json={
                    "settings": {
                        "mjpegServerFramerate": int(fps),
                        "mjpegServerScreenshotQuality": int(quality),
                        "mjpegScalingFactor": int(scale),
                    }
                },
                timeout=self.timeout,
            )
        except Exception as exc:
            logger.warning("Cập nhật cấu hình stream WDA thất bại: %s", exc)

    def get_window_size(self) -> Tuple[float, float]:
        if not self._session_id:
            return 844.0, 390.0
        try:
            resp = self._http.get(
                f"{self.base_url}/session/{self._session_id}/window/size",
                timeout=self.timeout,
            )
            if resp.ok:
                val = resp.json().get("value") or {}
                w = float(val.get("width") or 0)
                h = float(val.get("height") or 0)
                if w > 0 and h > 0:
                    return w, h
        except Exception as exc:
            logger.warning("Không đọc được window/size từ WDA: %s", exc)
        return 844.0, 390.0

    def dispatch_strokes(self, strokes: List[TouchStroke]) -> float:
        if not self._session_id or not strokes:
            return 0.0
        payload = build_w3c_actions_payload(strokes)
        t0 = time.perf_counter()
        resp = self._http.post(
            f"{self.base_url}/session/{self._session_id}/actions",
            json=payload,
            timeout=self.timeout,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if resp.status_code == 404:
            # Session expired on device; reconnect lazily
            logger.warning("WDA session hết hạn, đang tạo lại…")
            self._session_id = None
            self.connect()
        else:
            resp.raise_for_status()
        return elapsed_ms

    def disconnect(self) -> None:
        self._session_id = None
        try:
            self._http.close()
        except Exception:
            pass
        self._http = requests.Session()
        self._http.headers.update({"Connection": "keep-alive", "Content-Type": "application/json"})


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

    def dispatch_strokes(self, strokes: List[TouchStroke]) -> float:
        if not self._connected or not strokes:
            return 0.0
        self.dispatched.append(list(strokes))
        return 1.5
