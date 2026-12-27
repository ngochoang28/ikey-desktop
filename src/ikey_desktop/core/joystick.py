"""Virtual WASD joystick math: 8-way unit vectors, diagonal normalization, and sprint boost."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional, Set, Tuple

from .profile import JoystickNode


@dataclass(frozen=True)
class JoystickVector:
    """Active normalized stick output in screen space."""

    active: bool
    center_x: float
    center_y: float
    target_x: float
    target_y: float
    dx: float
    dy: float


class VirtualJoystick:
    """Computes live analog joystick touch targets from currently pressed directional keys."""

    def compute(
        self,
        node: Optional[JoystickNode],
        pressed_keys: Set[str],
        aspect_ratio: float = 844.0 / 390.0,
    ) -> JoystickVector:
        """Compute normalized center and target touch positions.

        ``aspect_ratio`` (width / height) compensates for non-square screens so a
        circular joystick ring in screen pixels stays visually and physically circular.
        """
        if node is None:
            return JoystickVector(False, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

        vx = 0.0
        vy = 0.0
        if node.right_key in pressed_keys:
            vx += 1.0
        if node.left_key in pressed_keys:
            vx -= 1.0
        if node.down_key in pressed_keys:
            vy += 1.0
        if node.up_key in pressed_keys:
            vy -= 1.0

        if vx == 0.0 and vy == 0.0:
            return JoystickVector(False, node.x, node.y, node.x, node.y, 0.0, 0.0)

        # Normalize diagonal vectors so W+D moves at unit length (1/sqrt(2), -1/sqrt(2))
        length = math.hypot(vx, vy)
        ux = vx / length
        uy = vy / length

        mult = (
            node.sprint_multiplier
            if (node.sprint_key and node.sprint_key in pressed_keys)
            else 1.0
        )

        # node.radius is relative to the shorter side (height in landscape, width in portrait)
        safe_aspect = max(0.25, min(4.0, float(aspect_ratio)))
        if safe_aspect >= 1.0:
            rx = (node.radius * mult) / safe_aspect
            ry = node.radius * mult
        else:
            rx = node.radius * mult
            ry = (node.radius * mult) * safe_aspect

        tx = max(0.01, min(0.99, node.x + ux * rx))
        ty = max(0.01, min(0.99, node.y + uy * ry))
        return JoystickVector(
            active=True,
            center_x=node.x,
            center_y=node.y,
            target_x=tx,
            target_y=ty,
            dx=ux,
            dy=uy,
        )
