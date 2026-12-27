"""Tests for .cfg keymap profiles, presets, and iPhone 14 coordinate mapping."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from ikey_desktop.core.coords import CoordinateMapper, compute_fitted_rect
from ikey_desktop.core.profile import (
    AimNode,
    JoystickNode,
    KeyNode,
    KeymapProfile,
    create_free_fire_preset,
)


class TestProfileAndCoords(unittest.TestCase):
    def test_profile_cfg_roundtrip(self) -> None:
        preset = create_free_fire_preset()
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "test_ff.cfg"
            preset.save(cfg_path)
            loaded = KeymapProfile.load(cfg_path)

            self.assertEqual(loaded.name, preset.name)
            self.assertEqual(loaded.orientation, "landscape")
            self.assertEqual(len(loaded.keys), len(preset.keys))
            self.assertIsNotNone(loaded.joystick)
            self.assertIsNotNone(loaded.aim)
            self.assertAlmostEqual(loaded.aim.sens_x, preset.aim.sens_x)
            self.assertAlmostEqual(loaded.aim.sens_y, preset.aim.sens_y)

    def test_bundled_cfg_files_load_cleanly(self) -> None:
        profiles_dir = Path(__file__).resolve().parents[1] / "profiles"
        cfg_files = list(profiles_dir.glob("*.cfg"))
        self.assertGreaterEqual(len(cfg_files), 2)
        for cfg in cfg_files:
            prof = KeymapProfile.load(cfg)
            self.assertTrue(prof.name)
            self.assertGreater(len(prof.keys), 0)

    def test_node_clamping_and_removal(self) -> None:
        node = KeyNode(key="Space", x=1.5, y=-0.2, mode="invalid", radius=0.9)
        self.assertEqual(node.x, 1.0)
        self.assertEqual(node.y, 0.0)
        self.assertEqual(node.mode, "hold")
        self.assertLessEqual(node.radius, 0.12)

        prof = KeymapProfile(keys=[node], joystick=JoystickNode(), aim=AimNode())
        self.assertTrue(prof.remove_node(node.id))
        self.assertEqual(len(prof.keys), 0)
        self.assertTrue(prof.remove_node("wasd_main"))
        self.assertIsNone(prof.joystick)
        self.assertTrue(prof.remove_node("aim_main"))
        self.assertIsNone(prof.aim)

    def test_iphone14_landscape_and_portrait_mapping(self) -> None:
        mapper = CoordinateMapper(390.0, 844.0)  # Started in portrait
        self.assertFalse(mapper.is_landscape)
        self.assertEqual(mapper.logical_size, (390.0, 844.0))

        # Game rotates iPhone 14 into landscape -> MJPEG frame is wider than tall
        changed = mapper.sync_orientation_from_frame(1266, 585)
        self.assertTrue(changed)
        self.assertTrue(mapper.is_landscape)
        self.assertEqual(mapper.logical_size, (844.0, 390.0))

        ix, iy = mapper.norm_to_ios(0.5, 0.5)
        self.assertEqual((ix, iy), (422.0, 195.0))

        # Edge safety clamp (keeps >= 1pt away from iOS Home Bar / edges)
        ex, ey = mapper.norm_to_ios(0.0, 1.0)
        self.assertEqual((ex, ey), (1.0, 389.0))

    def test_fitted_rect_preserves_aspect_ratio(self) -> None:
        rect = compute_fitted_rect(1000.0, 600.0, 844.0, 390.0)
        self.assertAlmostEqual(rect.width / rect.height, 844.0 / 390.0, places=3)
        self.assertAlmostEqual(rect.width, 1000.0, places=2)
        self.assertGreater(rect.y, 0.0)

        nx, ny = rect.pixel_to_norm(rect.x + rect.width * 0.25, rect.y + rect.height * 0.75)
        self.assertAlmostEqual(nx, 0.25, places=4)
        self.assertAlmostEqual(ny, 0.75, places=4)


if __name__ == "__main__":
    unittest.main()
