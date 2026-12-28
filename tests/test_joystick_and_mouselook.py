"""Tests for WASD 8-way virtual joystick and FPS mouse-look camera engine."""

from __future__ import annotations

import math
import unittest

from ikey_desktop.core.joystick import VirtualJoystick
from ikey_desktop.core.mouselook import MouseLookEngine
from ikey_desktop.core.profile import AimNode, JoystickNode


class TestJoystickAndMouseLook(unittest.TestCase):
    def test_wasd_idle_cardinal_diagonal_and_sprint(self) -> None:
        joy = VirtualJoystick()
        node = JoystickNode(x=0.15, y=0.75, radius=0.10, sprint_multiplier=1.4)

        idle = joy.compute(node, set(), aspect_ratio=2.0)
        self.assertFalse(idle.active)

        # Opposing keys cancel out
        cancel = joy.compute(node, {"W", "S"}, aspect_ratio=2.0)
        self.assertFalse(cancel.active)

        # Pure Up (W)
        up = joy.compute(node, {"W"}, aspect_ratio=2.0)
        self.assertTrue(up.active)
        self.assertAlmostEqual(up.dx, 0.0)
        self.assertAlmostEqual(up.dy, -1.0)
        self.assertAlmostEqual(up.target_y, 0.65, places=4)

        # Diagonal W+D has unit vector length 1.0
        diag = joy.compute(node, {"W", "D"}, aspect_ratio=2.0)
        self.assertTrue(diag.active)
        self.assertAlmostEqual(math.hypot(diag.dx, diag.dy), 1.0, places=5)
        self.assertGreater(diag.target_x, node.x)
        self.assertLess(diag.target_y, node.y)

        # Sprint pushes stick farther than normal walk
        sprint = joy.compute(node, {"W", "Shift"}, aspect_ratio=2.0)
        self.assertLess(sprint.target_y, up.target_y)

    def test_mouselook_independent_xy_sensitivity_and_invert(self) -> None:
        ml = MouseLookEngine()
        aim = AimNode(x=0.65, y=0.50, sens_x=2.0, sens_y=0.5, invert_y=False)

        ml.add_delta(10.0, 10.0)
        swipe = ml.consume_swipe(aim)
        self.assertIsNotNone(swipe)
        dx_norm = swipe.end_x - swipe.start_x
        dy_norm = swipe.end_y - swipe.start_y
        # Sens X is 4x Sens Y, so horizontal travel must be 4x vertical travel
        self.assertAlmostEqual(dx_norm / dy_norm, 4.0, places=4)

        # Invert Y flips vertical swipe direction
        aim.invert_y = True
        ml.reset()
        ml.add_delta(0.0, 20.0)
        swipe_inv = ml.consume_swipe(aim)
        self.assertIsNotNone(swipe_inv)
        self.assertLess(swipe_inv.end_y, swipe_inv.start_y)

    def test_mouselook_resets_safely_for_continuous_360_turn(self) -> None:
        ml = MouseLookEngine()
        aim = AimNode(x=0.65, y=0.50, zone_radius_x=0.15, zone_radius_y=0.20, sens_x=2.0)

        # Sweep right repeatedly beyond zone boundary — must never escape [0.50, 0.80]
        for _ in range(25):
            ml.add_delta(40.0, 0.0)
            swipe = ml.consume_swipe(aim)
            self.assertIsNotNone(swipe)
            self.assertGreaterEqual(swipe.end_x, aim.x - aim.zone_radius_x - 1e-6)
            self.assertLessEqual(swipe.end_x, aim.x + aim.zone_radius_x + 1e-6)
            self.assertGreater(swipe.end_x, swipe.start_x)

    def test_mouselook_anchor_only_always_starts_at_safe_anchor(self) -> None:
        ml = MouseLookEngine()
        aim = AimNode(x=0.62, y=0.45, zone_radius_x=0.18, zone_radius_y=0.22, sens_x=1.5)
        for _ in range(10):
            ml.add_delta(60.0, -20.0)
            swipe = ml.consume_swipe(aim, anchor_only=True)
            self.assertIsNotNone(swipe)
            self.assertAlmostEqual(swipe.start_x, aim.x, places=5)
            self.assertAlmostEqual(swipe.start_y, aim.y, places=5)
            self.assertGreater(swipe.end_x, aim.x)
            self.assertLess(swipe.end_y, aim.y)


if __name__ == "__main__":
    unittest.main()
