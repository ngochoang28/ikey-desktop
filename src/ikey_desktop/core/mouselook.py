"""Mouse-look camera engine with independent X/Y sensitivity and safe 360-degree swipe bounds."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Optional, Tuple

from .profile import AimNode


@dataclass(frozen=True)
class CameraSwipe:
    """A single normalized touch-swipe stroke representing accumulated camera movement."""

    start_x: float
    start_y: float
    end_x: float
    end_y: float


class MouseLookEngine:
    """Accumulates raw desktop mouse deltas and converts them into bounded iOS touch drags.

    Independent horizontal (``sens_x``) and vertical (``sens_y``) scaling allows players
    to fine-tune FPS aim (e.g. faster horizontal turn, controlled vertical recoil drag).
    """

    # Baseline normalized screen travel per desktop mouse pixel at sensitivity = 1.0
    # Calibrated for 800-1600 DPI PC gaming mice (prevents 360-degree velocity spikes!)
    BASE_NORM_PER_PX = 0.00018
    MAX_BATCH_STEP_X = 0.14
    MAX_BATCH_STEP_Y = 0.14

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending_dx: float = 0.0
        self._pending_dy: float = 0.0
        self._cursor_x: Optional[float] = None
        self._cursor_y: Optional[float] = None

    def add_delta(self, dx: float, dy: float) -> None:
        """Record relative mouse movement in desktop pixels."""
        if dx == 0.0 and dy == 0.0:
            return
        with self._lock:
            # Cap backlog accumulated during a ~290ms iOS touch window so camera never teleports
            self._pending_dx = max(-900.0, min(900.0, self._pending_dx + float(dx)))
            self._pending_dy = max(-900.0, min(900.0, self._pending_dy + float(dy)))

    def reset(self) -> None:
        """Clear accumulated deltas and reset virtual aim finger to anchor center."""
        with self._lock:
            self._pending_dx = 0.0
            self._pending_dy = 0.0
            self._cursor_x = None
            self._cursor_y = None

    def consume_swipe(
        self, node: Optional[AimNode], anchor_only: bool = False
    ) -> Optional[CameraSwipe]:
        """Consume pending mouse deltas and produce a safe bounded swipe stroke.

        When ``anchor_only=True`` (batch touch mode where iOS lifts the finger after each stroke),
        every camera swipe starts cleanly at the safe anchor ``(node.x, node.y)`` so repeated
        rightward/downward turns never drift onto right-edge HUD buttons (Fire / Scope / Jump).
        """
        if node is None:
            self.reset()
            return None

        with self._lock:
            raw_dx = self._pending_dx
            raw_dy = self._pending_dy
            self._pending_dx = 0.0
            self._pending_dy = 0.0

        if abs(raw_dx) < 1.5 and abs(raw_dy) < 1.5:
            return None

        delta_nx = raw_dx * self.BASE_NORM_PER_PX * node.sens_x
        delta_ny = raw_dy * self.BASE_NORM_PER_PX * node.sens_y
        if node.invert_y:
            delta_ny = -delta_ny

        min_x = max(0.05, node.x - node.zone_radius_x)
        max_x = min(0.95, node.x + node.zone_radius_x)
        min_y = max(0.05, node.y - node.zone_radius_y)
        max_y = min(0.95, node.y + node.zone_radius_y)

        if anchor_only:
            sx, sy = node.x, node.y
            step_x = min(node.zone_radius_x, self.MAX_BATCH_STEP_X)
            step_y = min(node.zone_radius_y, self.MAX_BATCH_STEP_Y)
            delta_nx = max(-step_x, min(step_x, delta_nx))
            delta_ny = max(-step_y, min(step_y, delta_ny))
            ex = max(min_x, min(max_x, sx + delta_nx))
            ey = max(min_y, min(max_y, sy + delta_ny))
            self._cursor_x = sx
            self._cursor_y = sy
            return CameraSwipe(start_x=sx, start_y=sy, end_x=ex, end_y=ey)

        # Stateful continuous mode: continue from current virtual finger until hitting zone edge
        sx = self._cursor_x if self._cursor_x is not None else node.x
        sy = self._cursor_y if self._cursor_y is not None else node.y

        ex = sx + delta_nx
        ey = sy + delta_ny

        if ex < min_x or ex > max_x or ey < min_y or ey > max_y:
            sx, sy = node.x, node.y
            ex = max(min_x, min(max_x, sx + delta_nx))
            ey = max(min_y, min(max_y, sy + delta_ny))

        self._cursor_x = ex
        self._cursor_y = ey
        return CameraSwipe(start_x=sx, start_y=sy, end_x=ex, end_y=ey)
