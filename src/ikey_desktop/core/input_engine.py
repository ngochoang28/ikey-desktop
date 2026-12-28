"""Real-time multi-touch input scheduler combining WASD, Mouse Camera Look, and HUD keys.

Supports TWO execution modes automatically:
1. **Stateful Persistent Multi-Touch** (when connected to ``SocketTouchBackend`` port 8200
   with stateful support): sends atomic DOWN / MOVE / UP per independent finger slot so
   holding W/A/S/D or LMB stays continuously pressed with ZERO flicker ("nhấp nhả") while
   camera aim and tap buttons execute concurrently!
2. **Batch Stroke Fallback** (for standard WDA HTTP port 8100 or if iOS rejects open paths):
   coalesces simultaneous fingers into synchronized multi-pointer strokes.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Set, Tuple

from .coords import CoordinateMapper
from .joystick import JoystickVector, VirtualJoystick
from .mouselook import MouseLookEngine
from .profile import KeyNode, KeymapProfile
from .socket_touch_backend import (
    PHASE_DOWN,
    PHASE_MOVE,
    PHASE_UP,
    FingerEvent,
    SocketTouchBackend,
)
from .touch_backend import TouchBackend, TouchStroke

logger = logging.getLogger(__name__)

FINGER_JOYSTICK = 1
FINGER_AIM = 2
FINGER_HOLD_BASE = 3  # slots 3..8 for simultaneous held HUD buttons
FINGER_TAP = 9
AIM_IDLE_RELEASE_SEC = 0.25


@dataclass
class EngineTelemetry:
    """Live telemetry snapshot for the desktop UI status bar."""

    latency_ms: float = 0.0
    active_fingers: int = 0
    total_dispatches: int = 0
    mode_label: str = "Chưa kết nối"
    last_error: str = ""


class MultiTouchEngine:
    """Coalesces keyboard & mouse states into real-time multi-touch commands on a worker thread."""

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

        # Stateful finger tracking (finger_id -> (ios_x, ios_y))
        self._joy_down_pos: Optional[Tuple[float, float]] = None
        self._aim_down_pos: Optional[Tuple[float, float]] = None
        self._aim_last_move_ts: float = 0.0
        self._hold_node_slots: Dict[str, Tuple[int, float, float]] = {}  # node_id -> (fid, x, y)
        self._needs_remote_release_all: bool = False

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

    def _use_stateful_mode(self) -> bool:
        return isinstance(self._backend, SocketTouchBackend) and self._backend.supports_stateful

    def _clear_local_stateful_tracking(self) -> None:
        self._joy_down_pos = None
        self._aim_down_pos = None
        self._aim_last_move_ts = 0.0
        self._hold_node_slots.clear()

    def set_profile(self, profile: KeymapProfile) -> None:
        with self._lock:
            self._profile = profile
            self._pressed_keys.clear()
            self._pending_taps.clear()
            self._mouselook.reset()
            self._clear_local_stateful_tracking()
            self._needs_remote_release_all = True
            self._wakeup_event.set()

    def set_backend(self, backend: Optional[TouchBackend]) -> None:
        with self._lock:
            self._backend = backend
            self._clear_local_stateful_tracking()
            if backend is None:
                self._telemetry.mode_label = "Chưa kết nối"
            elif isinstance(backend, SocketTouchBackend):
                self._telemetry.mode_label = (
                    "Socket 8200 (Giữ liên tục)"
                    if backend.supports_stateful
                    else "Socket 8200 (Batch)"
                )
            else:
                self._telemetry.mode_label = "WDA HTTP 8100"

    def set_play_enabled(self, enabled: bool) -> None:
        with self._lock:
            self._play_enabled = enabled
            if not enabled:
                self._pressed_keys.clear()
                self._pending_taps.clear()
                self._mouse_locked = False
                self._mouselook.reset()
                self._last_joystick_vec = JoystickVector(False, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
                self._clear_local_stateful_tracking()
                self._needs_remote_release_all = True
                self._wakeup_event.set()

    def set_mouse_locked(self, locked: bool) -> None:
        with self._lock:
            self._mouse_locked = locked
            self._mouselook.reset()
            self._wakeup_event.set()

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
            self._clear_local_stateful_tracking()
            self._needs_remote_release_all = True
            self._wakeup_event.set()

    def on_key_down(self, key_name: str) -> bool:
        """Handle canonical key or mouse button press. Returns True if consumed by profile."""
        with self._lock:
            if not self._play_enabled:
                return False
            is_new = key_name not in self._pressed_keys
            matched = False

            if self._profile.joystick and key_name in self._profile.joystick.bound_keys():
                self._pressed_keys.add(key_name)
                matched = True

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

    # ------------------------------------------------------------------
    # Mode 1: Stateful Persistent Multi-Touch (Zero "nhấp nhả"!)
    # ------------------------------------------------------------------
    def _allocate_hold_slot(self) -> int:
        used = {slot for slot, _, _ in self._hold_node_slots.values()}
        for fid in range(FINGER_HOLD_BASE, FINGER_TAP):
            if fid not in used:
                return fid
        return FINGER_HOLD_BASE

    def build_stateful_batches(self) -> Tuple[List[List[FingerEvent]], int]:
        """Compute minimal ordered DOWN/MOVE/UP packets needed to reconcile touch state.

        Returns ``(packets, active_finger_count)``. When holding W steadily with no changes,
        ``packets`` is empty ``[]`` while ``active_finger_count == 1`` (finger stays held!).
        """
        with self._lock:
            if not self._play_enabled:
                self._last_joystick_vec = JoystickVector(False, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
                return [], 0
            profile = self._profile
            pressed = set(self._pressed_keys)
            taps = list(self._pending_taps)
            self._pending_taps.clear()
            mouse_locked = self._mouse_locked

        logical_w, logical_h = self._mapper.logical_size
        aspect = logical_w / max(1.0, logical_h)
        now = time.monotonic()

        phase_a: List[FingerEvent] = []  # Primary transitions (DOWN / UP / MOVE)
        phase_b: List[FingerEvent] = []  # Follow-up MOVE after fresh DOWN, or TAP UP

        # 1. WASD Virtual Joystick (Finger 1)
        jvec = self._joystick.compute(profile.joystick, pressed, aspect_ratio=aspect)
        self._last_joystick_vec = jvec
        if jvec.active:
            cx, cy = self._mapper.norm_to_ios(jvec.center_x, jvec.center_y)
            tx, ty = self._mapper.norm_to_ios(jvec.target_x, jvec.target_y)
            if self._joy_down_pos is None:
                # Fresh press: touch DOWN at center, then immediately MOVE to directional rim
                phase_a.append(FingerEvent(FINGER_JOYSTICK, PHASE_DOWN, cx, cy))
                phase_b.append(FingerEvent(FINGER_JOYSTICK, PHASE_MOVE, tx, ty))
                self._joy_down_pos = (tx, ty)
            else:
                lx, ly = self._joy_down_pos
                if math.hypot(tx - lx, ty - ly) >= 1.0:
                    phase_a.append(FingerEvent(FINGER_JOYSTICK, PHASE_MOVE, tx, ty))
                    self._joy_down_pos = (tx, ty)
        elif self._joy_down_pos is not None:
            lx, ly = self._joy_down_pos
            phase_a.append(FingerEvent(FINGER_JOYSTICK, PHASE_UP, lx, ly))
            self._joy_down_pos = None

        # 2. Mouse Camera Look (Finger 2)
        if mouse_locked and profile.aim:
            swipe = self._mouselook.consume_swipe(profile.aim)
            if swipe is not None:
                sx, sy = self._mapper.norm_to_ios(swipe.start_x, swipe.start_y)
                ex, ey = self._mapper.norm_to_ios(swipe.end_x, swipe.end_y)
                if self._aim_down_pos is None:
                    phase_a.append(FingerEvent(FINGER_AIM, PHASE_DOWN, sx, sy))
                    phase_b.append(FingerEvent(FINGER_AIM, PHASE_MOVE, ex, ey))
                else:
                    lx, ly = self._aim_down_pos
                    # If MouseLookEngine re-centered at anchor for 360-degree wrap, lift & re-press
                    if math.hypot(sx - lx, sy - ly) > 12.0:
                        phase_a.append(FingerEvent(FINGER_AIM, PHASE_UP, lx, ly))
                        phase_b.append(FingerEvent(FINGER_AIM, PHASE_DOWN, sx, sy))
                        phase_b.append(FingerEvent(FINGER_AIM, PHASE_MOVE, ex, ey))
                    else:
                        phase_a.append(FingerEvent(FINGER_AIM, PHASE_MOVE, ex, ey))
                self._aim_down_pos = (ex, ey)
                self._aim_last_move_ts = now
            elif self._aim_down_pos is not None and (now - self._aim_last_move_ts) >= AIM_IDLE_RELEASE_SEC:
                lx, ly = self._aim_down_pos
                phase_a.append(FingerEvent(FINGER_AIM, PHASE_UP, lx, ly))
                self._aim_down_pos = None
                self._mouselook.reset()
        elif self._aim_down_pos is not None:
            lx, ly = self._aim_down_pos
            phase_a.append(FingerEvent(FINGER_AIM, PHASE_UP, lx, ly))
            self._aim_down_pos = None

        # 3. Held HUD Buttons (Fingers 3..8 — e.g. LMB Fire held continuously!)
        desired_hold_nodes: Dict[str, KeyNode] = {
            n.id: n for n in profile.keys if n.mode == "hold" and n.key in pressed
        }
        # Release any button no longer held
        for nid in list(self._hold_node_slots.keys()):
            if nid not in desired_hold_nodes:
                fid, lx, ly = self._hold_node_slots.pop(nid)
                phase_a.append(FingerEvent(fid, PHASE_UP, lx, ly))
        # Press newly held buttons
        for nid, node in desired_hold_nodes.items():
            if nid not in self._hold_node_slots:
                fid = self._allocate_hold_slot()
                ix, iy = self._mapper.norm_to_ios(node.x, node.y)
                phase_a.append(FingerEvent(fid, PHASE_DOWN, ix, iy))
                self._hold_node_slots[nid] = (fid, ix, iy)

        # 4. One-shot Tap Buttons (Finger 9)
        for node in taps:
            ix, iy = self._mapper.norm_to_ios(node.x, node.y)
            phase_a.append(FingerEvent(FINGER_TAP, PHASE_DOWN, ix, iy))
            phase_b.append(FingerEvent(FINGER_TAP, PHASE_UP, ix, iy))

        batches: List[List[FingerEvent]] = []
        if phase_a:
            batches.append(phase_a)
        if phase_b:
            # Split phase_b if same finger appears twice (e.g., Aim UP->DOWN->MOVE wrap)
            seen_fids: Set[int] = set()
            b1: List[FingerEvent] = []
            b2: List[FingerEvent] = []
            for ev in phase_b:
                if ev.finger_id in seen_fids:
                    b2.append(ev)
                else:
                    seen_fids.add(ev.finger_id)
                    b1.append(ev)
            if b1:
                batches.append(b1)
            if b2:
                batches.append(b2)

        active_count = (
            (1 if self._joy_down_pos is not None else 0)
            + (1 if self._aim_down_pos is not None else 0)
            + len(self._hold_node_slots)
        )
        return batches, active_count

    # ------------------------------------------------------------------
    # Mode 2: Batch Stroke Fallback (Standard WDA HTTP or Socket CMD_BATCH)
    # ------------------------------------------------------------------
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
        joy_hold_ms = profile.tuning.joy_hold_ms
        joy_direct_rim = profile.tuning.joy_direct_rim
        logical_w, logical_h = self._mapper.logical_size
        aspect = logical_w / max(1.0, logical_h)

        # Peek camera swipe first so we know whether to use a snappy aim slice or smooth long WASD hold
        swipe = None
        if mouse_locked and profile.aim:
            swipe = self._mouselook.consume_swipe(profile.aim, anchor_only=True)

        has_fast_event = (swipe is not None) or bool(taps)
        active_hold_ms = max(45, min(90, tick_ms * 2)) if has_fast_event else joy_hold_ms

        strokes: List[TouchStroke] = []

        # 1. Virtual WASD Joystick
        jvec = self._joystick.compute(profile.joystick, pressed, aspect_ratio=aspect)
        self._last_joystick_vec = jvec
        if jvec.active:
            sx, sy = self._mapper.norm_to_ios(jvec.center_x, jvec.center_y)
            ex, ey = self._mapper.norm_to_ios(jvec.target_x, jvec.target_y)
            if joy_direct_rim:
                # Direct-rim press: immediately holds full-speed at rim (ideal for Fixed Joystick in Free Fire!)
                strokes.append(
                    TouchStroke(
                        finger_id="wasd_stick",
                        start_x=ex,
                        start_y=ey,
                        end_x=ex,
                        end_y=ey,
                        duration_ms=active_hold_ms,
                        snap_hold=False,
                    )
                )
            else:
                strokes.append(
                    TouchStroke(
                        finger_id="wasd_stick",
                        start_x=sx,
                        start_y=sy,
                        end_x=ex,
                        end_y=ey,
                        duration_ms=active_hold_ms,
                        snap_hold=True,
                    )
                )

        # 2. Mouse Camera Look (Aim Anchor)
        if swipe is not None:
            sx, sy = self._mapper.norm_to_ios(swipe.start_x, swipe.start_y)
            ex, ey = self._mapper.norm_to_ios(swipe.end_x, swipe.end_y)
            dist_pt = math.hypot(ex - sx, ey - sy)
            # Smooth velocity-controlled duration avoids wild touch-acceleration spikes in Free Fire
            aim_dur_ms = int(max(36, min(95, 28.0 + dist_pt * 0.45)))
            strokes.append(
                TouchStroke(
                    finger_id="camera_aim",
                    start_x=sx,
                    start_y=sy,
                    end_x=ex,
                    end_y=ey,
                    duration_ms=aim_dur_ms,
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

        # 4. Held buttons (e.g., Fire LMB)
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
                        duration_ms=active_hold_ms,
                    )
                )

        return strokes, tick_ms

    def _emit_telemetry(self) -> None:
        if self._on_telemetry:
            try:
                self._on_telemetry(self._telemetry)
            except Exception:
                pass

    def step_once(self) -> int:
        """Execute a single scheduler tick synchronously (also used by deterministic tests)."""
        backend = self._backend

        # Flush pending remote release-all cleanly
        with self._lock:
            do_release = self._needs_remote_release_all
            self._needs_remote_release_all = False
        if do_release and isinstance(backend, SocketTouchBackend) and backend.is_connected:
            try:
                backend.release_all_fingers()
            except Exception as exc:
                logger.debug("release_all_fingers warning: %s", exc)

        if backend is None or not backend.is_connected:
            if self._use_stateful_mode():
                _, active = self.build_stateful_batches()
            else:
                strokes, _ = self.build_tick_strokes()
                active = len(strokes)
            self._telemetry.active_fingers = active
            return active

        # Path 1: True Stateful Persistent Multi-Touch over binary port 8200
        if isinstance(backend, SocketTouchBackend) and backend.supports_stateful:
            batches, active_count = self.build_stateful_batches()
            self._telemetry.active_fingers = active_count
            self._telemetry.mode_label = "Socket 8200 (Giữ liên tục)"
            if not batches:
                return active_count

            total_ms = 0.0
            for idx, batch in enumerate(batches):
                try:
                    lat, ok, err_msg = backend.dispatch_stateful_events(batch)
                    total_ms += lat
                    self._telemetry.total_dispatches += 1
                    if not ok:
                        # Server rejected open path (e.g. iOS testmanagerd requires liftUp) -> auto fallback!
                        self._clear_local_stateful_tracking()
                        self._telemetry.mode_label = "Socket 8200 (Batch)"
                        self._telemetry.last_error = (
                            f"iOS chuyển sang chế độ Batch (chi tiết: {err_msg or 'stateful rejected'})"
                        )
                        self._emit_telemetry()
                        return active_count
                    self._telemetry.last_error = ""
                    # Tiny 4ms breath between DOWN and MOVE/UP inside same burst
                    if idx + 1 < len(batches):
                        time.sleep(0.004)
                except Exception as exc:
                    self._telemetry.last_error = str(exc)
                    logger.warning("Lỗi gửi Socket Touch: %s", exc)
                    break

            self._telemetry.latency_ms = total_ms / max(1, len(batches))
            self._emit_telemetry()
            return active_count

        # Path 2: Batch strokes (Socket CMD_BATCH or WDA HTTP 8100)
        strokes, _ = self.build_tick_strokes()
        if not strokes:
            self._telemetry.active_fingers = 0
            return 0
        try:
            latency = backend.dispatch_strokes(strokes)
            self._telemetry.latency_ms = latency
            self._telemetry.active_fingers = len(strokes)
            self._telemetry.total_dispatches += 1
            srv_err = (
                backend.last_server_error
                if isinstance(backend, SocketTouchBackend)
                else ""
            )
            self._telemetry.last_error = srv_err
            self._telemetry.mode_label = (
                "Socket 8200 (Batch)"
                if isinstance(backend, SocketTouchBackend)
                else "WDA HTTP 8100"
            )
        except Exception as exc:
            self._telemetry.last_error = str(exc)
            logger.warning("Lỗi gửi cảm ứng tới iPhone: %s", exc)

        self._emit_telemetry()
        return len(strokes)

    def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            if self._use_stateful_mode():
                self.step_once()
                # Wake immediately on any key/mouse event; idle timeout handles aim auto-release
                self._wakeup_event.wait(timeout=0.016)
                self._wakeup_event.clear()
            else:
                active = self.step_once()
                if active > 0:
                    delay = 0.05 if self._telemetry.last_error else 0.002
                    self._stop_event.wait(delay)
                else:
                    self._wakeup_event.wait(timeout=0.016)
                    self._wakeup_event.clear()
