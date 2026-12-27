"""Coordinate mapping between desktop video canvas, normalized [0..1] HUD coords, and iOS points."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Tuple


@dataclass
class ScreenRect:
    """Rendered video sub-rectangle inside the desktop canvas widget (in widget pixels)."""

    x: float
    y: float
    width: float
    height: float

    def contains(self, px: float, py: float) -> bool:
        return self.x <= px <= self.x + self.width and self.y <= py <= self.y + self.height

    def pixel_to_norm(self, px: float, py: float) -> Tuple[float, float]:
        if self.width <= 0 or self.height <= 0:
            return 0.5, 0.5
        nx = max(0.0, min(1.0, (px - self.x) / self.width))
        ny = max(0.0, min(1.0, (py - self.y) / self.height))
        return nx, ny

    def norm_to_pixel(self, nx: float, ny: float) -> Tuple[float, float]:
        return self.x + nx * self.width, self.y + ny * self.height


def compute_fitted_rect(
    container_w: float,
    container_h: float,
    frame_w: float,
    frame_h: float,
) -> ScreenRect:
    """Compute aspect-preserving centered video rectangle inside a canvas widget."""
    if container_w <= 0 or container_h <= 0 or frame_w <= 0 or frame_h <= 0:
        return ScreenRect(0.0, 0.0, max(1.0, container_w), max(1.0, container_h))
    scale = min(container_w / frame_w, container_h / frame_h)
    draw_w = frame_w * scale
    draw_h = frame_h * scale
    offset_x = (container_w - draw_w) * 0.5
    offset_y = (container_h - draw_h) * 0.5
    return ScreenRect(offset_x, offset_y, draw_w, draw_h)


class CoordinateMapper:
    """Translates normalized [0..1] HUD coordinates into iOS WDA logical points.

    Defaults to iPhone 14 logical dimensions (390x844 portrait / 844x390 landscape)
    and automatically reconciles orientation mismatches when a game switches to landscape.
    """

    def __init__(self, logical_width: float = 844.0, logical_height: float = 390.0) -> None:
        self._short_side = min(float(logical_width), float(logical_height))
        self._long_side = max(float(logical_width), float(logical_height))
        self._is_landscape = float(logical_width) >= float(logical_height)

    @property
    def logical_size(self) -> Tuple[float, float]:
        if self._is_landscape:
            return self._long_side, self._short_side
        return self._short_side, self._long_side

    @property
    def is_landscape(self) -> bool:
        return self._is_landscape

    def update_wda_window_size(self, width: float, height: float) -> None:
        if width <= 0 or height <= 0:
            return
        self._short_side = min(float(width), float(height))
        self._long_side = max(float(width), float(height))
        self._is_landscape = float(width) >= float(height)

    def sync_orientation_from_frame(self, frame_width: int, frame_height: int) -> bool:
        """Match logical coordinate orientation to the live video frame aspect ratio.

        Returns True if the orientation changed.
        """
        if frame_width <= 0 or frame_height <= 0:
            return False
        frame_landscape = frame_width >= frame_height
        changed = frame_landscape != self._is_landscape
        self._is_landscape = frame_landscape
        return changed

    def norm_to_ios(self, nx: float, ny: float) -> Tuple[float, float]:
        """Map normalized [0..1] coordinates to iOS logical points (rounded to 0.5 pt)."""
        w, h = self.logical_size
        nx_c = max(0.0, min(1.0, float(nx)))
        ny_c = max(0.0, min(1.0, float(ny)))
        # Keep 1 pt margin from edge so iOS system gestures (Home bar / Control Center) aren't triggered
        ix = max(1.0, min(w - 1.0, nx_c * w))
        iy = max(1.0, min(h - 1.0, ny_c * h))
        return round(ix, 1), round(iy, 1)

    def norm_radius_to_ios(self, radius_norm: float) -> float:
        """Convert a normalized radius (relative to screen shorter side) into iOS logical points."""
        return round(float(radius_norm) * self._short_side, 1)
