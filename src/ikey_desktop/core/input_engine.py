"""Real-time multi-touch input scheduler combining WASD, Mouse Camera Look, and HUD keys."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable, List, Optional, Set, Tuple

from .coords import CoordinateMapper
from .joystick import JoystickVector, VirtualJoystick
from .mouselook import MouseLookEngine
from .profile import KeyNode, KeymapProfile
from .touch_backend import TouchBackend, TouchStroke

logger = logging.getLogger(__name__)


@dataclass
class EngineTelemetry:
    """Live telemetry snapshot for the desktop UI status bar."""

    latency_ms: float = 0.0
    active_fingers: int = 0
    total_dispatches: int = 0
    last_error: str = ""


class MultiTouchEngine:
    """Coalesces keyboard & mouse states into synchronized multi-pointer frames on a worker thread.

    Keeping all network I/O on a dedicated background thread guarantees the PySide6 UI
    never freezes even if WDA experiences a latency spike on USB.
    """

    def __init__(
        self,
        profile: KeymapProfile,
        mapper: CoordinateMapper,
        backend: Optional[TouchBackend] = None,
        on_telemetry: Optional[Callable[[EngineTelemetry], None]] = None,
    ) -> None:
        self._profile = profile
        self._mapper = mapper
        self._backend = backend
        self._on_telemetry = on_telemetry

        self._joystick = VirtualJoystick()
        self._mouselook = MouseLookEngine()

        self._lock = threading.Lock()
        self._pressed_keys: Set[str] = set()
        self._pending_taps: List[KeyNode] = []
        self._play_enabled: bool = False
        self._mouse_locked: bool = False
        self._last_joystick_vec = JoystickVector(False, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

        self._telemetry = EngineTelemetry()
        self._stop_event = threading.Event()
        self._wakeup_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    @property
    def profile(self) -> KeymapProfile:
        return self._profile

    @property
    def telemetry(self) -> EngineTelemetry:
        return self._telemetry

    @property
    def last_joystick_vector(self) -> JoystickVector:
        return self._last_joystick_vec

    def set_profile(self, profile: KeymapProfile) -> None:
        with self._lock:
            self._profile = profile
            self._pressed_keys.clear()
            self._pending_taps.clear()
            self._mouselook.reset()

    def set_backend(self, backend: Optional[TouchBackend]) -> None:
        with self._lock:
            self._backend = backend

    def set_play_enabled(self, enabled: bool) -> None:
        with self._lock:
            self._play_enabled = enabled
            if not enabled:
                self._pressed_keys.clear()
                self._pending_taps.clear()
                self._mouse_locked = False
                self._mouselook.reset()
                self._last_joystick_vec = JoystickVector(False, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

    def set_mouse_locked(self, locked: bool) -> None:
        with self._lock:
            self._mouse_locked = locked
            self._mouselook.reset()

    def get_pressed_keys_snapshot(self) -> Set[str]:
        with self._lock:
            return set(self._pressed_keys)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._worker_loop, daemon=True, name="multi-touch-engine"
        )
        self._thread.start()

    def stop(self) -> None:
        self.release_all()
        self._stop_event.set()
        self._wakeup_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None

    def release_all(self) -> None:
        """Immediately release all held keys and clear queued camera movement."""
        with self._lock:
            self._pressed_keys.clear()
            self._pending_taps.clear()
            self._mouselook.reset()
            self._last_joystick_vec = JoystickVector(False, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

    def on_key_down(self, key_name: str) -> bool:
        """Handle canonical key or mouse button press. Returns True if consumed by profile."""
        with self._lock:
            if not self._play_enabled:
                return False
            is_new = key_name not in self._pressed_keys
            matched = False

            # Check WASD / sprint binding
            if self._profile.joystick and key_name in self._profile.joystick.bound_keys():
                self._pressed_keys.add(key_name)
                matched = True

            # Check individual HUD button bindings
            for node in self._profile.keys:
                if node.key == key_name:
                    self._pressed_keys.add(key_name)
                    if node.mode == "tap" and is_new:
                        self._pending_taps.append(node)
                    matched = True

            if matched:
                self._wakeup_event.set()
            return matched

    def on_key_up(self, key_name: str) -> bool:
        """Handle canonical key or mouse button release."""
        with self._lock:
            was_pressed = key_name in self._pressed_keys
            self._pressed_keys.discard(key_name)
            if was_pressed:
                self._wakeup_event.set()
            return was_pressed

    def on_mouse_delta(self, dx: float, dy: float) -> None:
        """Feed raw desktop mouse delta (pixels) when Mouse Aim Lock is active."""
        with self._lock:
            if not (self._play_enabled and self._mouse_locked):
                return
        self._mouselook.add_delta(dx, dy)
        self._wakeup_event.set()

    def build_tick_strokes(self) -> Tuple[List[TouchStroke], int]:
        """Collect all currently active pointers into one synchronized TouchStroke batch."""
        with self._lock:
            if not self._play_enabled:
                self._last_joystick_vec = JoystickVector(False, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
                return [], 45
            profile = self._profile
            pressed = set(self._pressed_keys)
            taps = list(self._pending_taps)
            self._pending_taps.clear()
            mouse_locked = self._mouse_locked

        tick_ms = profile.tuning.tick_ms
        tap_ms = profile.tuning.tap_duration_ms
        logical_w, logical_h = self._mapper.logical_size
        aspect = logical_w / max(1.0, logical_h)

        strokes: List[TouchStroke] = []

        # 1. Virtual WASD Joystick
        jvec = self._joystick.compute(profile.joystick, pressed, aspect_ratio=aspect)
        self._last_joystick_vec = jvec
        if jvec.active:
            sx, sy = self._mapper.norm_to_ios(jvec.center_x, jvec.center_y)
            ex, ey = self._mapper.norm_to_ios(jvec.target_x, jvec.target_y)
            strokes.append(
                TouchStroke(
                    finger_id="wasd_stick",
                    start_x=sx,
                    start_y=sy,
                    end_x=ex,
                    end_y=ey,
                    duration_ms=tick_ms,
                )
            )

        # 2. Mouse Camera Look (Aim Anchor)
        if mouse_locked and profile.aim:
            swipe = self._mouselook.consume_swipe(profile.aim)
            if swipe is not None:
                sx, sy = self._mapper.norm_to_ios(swipe.start_x, swipe.start_y)
                ex, ey = self._mapper.norm_to_ios(swipe.end_x, swipe.end_y)
                strokes.append(
                    TouchStroke(
                        finger_id="camera_aim",
                        start_x=sx,
                        start_y=sy,
                        end_x=ex,
                        end_y=ey,
                        duration_ms=max(20, tick_ms),
                    )
                )

        # 3. One-shot Tap keys
        emitted_ids: Set[str] = set()
        for node in taps:
            ix, iy = self._mapper.norm_to_ios(node.x, node.y)
            strokes.append(
                TouchStroke(
                    finger_id=f"tap_{node.id}",
                    start_x=ix,
                    start_y=iy,
                    end_x=ix,
                    end_y=iy,
                    duration_ms=tap_ms,
                )
            )
            emitted_ids.add(node.id)

        # 4. Held buttons (e.g., Fire button LMB held continuously)
        for node in profile.keys:
            if node.mode == "hold" and node.key in pressed and node.id not in emitted_ids:
                ix, iy = self._mapper.norm_to_ios(node.x, node.y)
                strokes.append(
                    TouchStroke(
                        finger_id=f"hold_{node.id}",
                        start_x=ix,
                        start_y=iy,
                        end_x=ix,
                        end_y=iy,
                        duration_ms=tick_ms,
                    )
                )

        return strokes, tick_ms

    def step_once(self) -> int:
        """Execute a single scheduler tick synchronously (also useful for deterministic testing)."""
        strokes, _ = self.build_tick_strokes()
        backend = self._backend
        if not strokes:
            self._telemetry.active_fingers = 0
            return 0
        if backend is None or not backend.is_connected:
            self._telemetry.active_fingers = len(strokes)
            return len(strokes)

        try:
            latency = backend.dispatch_strokes(strokes)
            self._telemetry.latency_ms = latency
            self._telemetry.active_fingers = len(strokes)
            self._telemetry.total_dispatches += 1
            self._telemetry.last_error = ""
        except Exception as exc:
            self._telemetry.last_error = str(exc)
            logger.warning("Lỗi gửi cảm ứng tới iPhone: %s", exc)

        if self._on_telemetry:
            try:
                self._on_telemetry(self._telemetry)
            except Exception:
                pass
        return len(strokes)

    def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            tick_sec = max(0.015, self._profile.tuning.tick_ms / 1000.0)
            t0 = time.monotonic()
            active = self.step_once()
            elapsed = time.monotonic() - t0
            if active > 0:
                remain = max(0.002, tick_sec - elapsed)
                self._stop_event.wait(remain)
            else:
                self._wakeup_event.wait(timeout=0.04)
                self._wakeup_event.clear()
