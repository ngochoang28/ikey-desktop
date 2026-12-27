"""Tests for iOS 26.5.2 pymobiledevice3 output parsing & command construction."""

from __future__ import annotations

import json
import unittest

from ikey_desktop.core.ios_bridge import (
    build_xcuitest_command,
    parse_usbmux_list_output,
    parse_wda_bundle_ids,
)


class TestIosBridgeParsing(unittest.TestCase):
    def test_parse_usbmux_list_with_warning_prefix(self) -> None:
        sample = (
            "WARNING: some notice\n"
            + json.dumps(
                [
                    {
                        "ConnectionType": "USB",
                        "DeviceName": "iPhone 14 cua Hoang",
                        "ProductType": "iPhone14,7",
                        "ProductVersion": "26.5.2",
                        "UniqueDeviceID": "00008110-001234567890001E",
                    }
                ]
            )
        )
        devices = parse_usbmux_list_output(sample)
        self.assertEqual(len(devices), 1)
        self.assertEqual(devices[0].name, "iPhone 14 cua Hoang")
        self.assertEqual(devices[0].product_version, "26.5.2")
        self.assertIn("iOS 26.5.2", devices[0].display_label)

    def test_parse_sideloadly_wda_bundle_id_priority(self) -> None:
        apps_json = json.dumps(
            {
                "com.dts.freefireth": {"CFBundleName": "Free Fire"},
                "com.apple.mobilesafari": {"CFBundleName": "Safari"},
                "com.facebook.WebDriverAgentRunner.xctrunner.ABC123XYZ": {
                    "CFBundleName": "WebDriverAgentRunner-Runner"
                },
                "com.example.wdahelper": {"CFBundleName": "Helper"},
            }
        )
        bundles = parse_wda_bundle_ids(apps_json)
        self.assertGreaterEqual(len(bundles), 1)
        self.assertEqual(bundles[0], "com.facebook.WebDriverAgentRunner.xctrunner.ABC123XYZ")

    def test_build_xcuitest_commands_for_ios26(self) -> None:
        base = ["python", "-m", "pymobiledevice3"]
        cmd_rsd = build_xcuitest_command(
            base,
            "com.facebook.WebDriverAgentRunner.xctrunner.TEAM1",
            udid="00008110-ABC",
            rsd_host="fd12:3456::1",
            rsd_port=52341,
        )
        self.assertEqual(
            cmd_rsd,
            [
                "python",
                "-m",
                "pymobiledevice3",
                "developer",
                "dvt",
                "xcuitest",
                "--rsd",
                "fd12:3456::1",
                "52341",
                "com.facebook.WebDriverAgentRunner.xctrunner.TEAM1",
            ],
        )

        cmd_tunnel = build_xcuitest_command(
            base,
            "com.facebook.WebDriverAgentRunner.xctrunner",
            udid="00008110-ABC",
            use_tunnel=True,
        )
        self.assertIn("--tunnel", cmd_tunnel)
        self.assertIn("00008110-ABC", cmd_tunnel)


if __name__ == "__main__":
    unittest.main()
