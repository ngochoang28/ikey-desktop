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
    BASE_NORM_PER_PX = 0.00085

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
            self._pending_dx += float(dx)
            self._pending_dy += float(dy)

    def reset(self) -> None:
        """Clear accumulated deltas and reset virtual aim finger to anchor center."""
        with self._lock:
            self._pending_dx = 0.0
            self._pending_dy = 0.0
            self._cursor_x = None
            self._cursor_y = None

    def consume_swipe(self, node: Optional[AimNode]) -> Optional[CameraSwipe]:
        """Consume pending mouse deltas and produce a safe bounded swipe stroke."""
        if node is None:
            self.reset()
            return None

        with self._lock:
            raw_dx = self._pending_dx
            raw_dy = self._pending_dy
            self._pending_dx = 0.0
            self._pending_dy = 0.0

        if abs(raw_dx) < 0.25 and abs(raw_dy) < 0.25:
            return None

        delta_nx = raw_dx * self.BASE_NORM_PER_PX * node.sens_x
        delta_ny = raw_dy * self.BASE_NORM_PER_PX * node.sens_y
        if node.invert_y:
            delta_ny = -delta_ny

        min_x = max(0.05, node.x - node.zone_radius_x)
        max_x = min(0.95, node.x + node.zone_radius_x)
        min_y = max(0.05, node.y - node.zone_radius_y)
        max_y = min(0.95, node.y + node.zone_radius_y)

        # Always start from anchor center or current virtual finger; if target exceeds
        # the safe camera zone, re-center start so 360-degree turning never clips on an edge.
        sx = self._cursor_x if self._cursor_x is not None else node.x
        sy = self._cursor_y if self._cursor_y is not None else node.y

        ex = sx + delta_nx
        ey = sy + delta_ny

        if ex < min_x or ex > max_x or ey < min_y or ey > max_y:
            sx, sy = node.x, node.y
            # Clamp single-tick jump to the zone boundary
            ex = max(min_x, min(max_x, sx + delta_nx))
            ey = max(min_y, min(max_y, sy + delta_ny))

        self._cursor_x = ex
        self._cursor_y = ey
        return CameraSwipe(start_x=sx, start_y=sy, end_x=ex, end_y=ey)
