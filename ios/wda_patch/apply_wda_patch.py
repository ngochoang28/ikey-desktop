"""Injects IKTouchSocketServer.inc.m cleanly into appium/WebDriverAgent before xcodebuild."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path


def patch_wda_source(wda_dir: Path, patch_dir: Path) -> None:
    runner_dir = wda_dir / "WebDriverAgentRunner"
    uitests_file = runner_dir / "UITestingUITests.m"
    inc_src = patch_dir / "IKTouchSocketServer.inc.m"
    inc_dst = runner_dir / "IKTouchSocketServer.inc.m"

    if not uitests_file.exists():
        raise FileNotFoundError(f"Could not find {uitests_file}")
    if not inc_src.exists():
        raise FileNotFoundError(f"Could not find {inc_src}")

    shutil.copy2(inc_src, inc_dst)
    text = uitests_file.read_text(encoding="utf-8")

    import_line = '#import "IKTouchSocketServer.inc.m"'
    start_line = "  [IKTouchSocketServer startSharedServerOnPort:8200];"

    if import_line not in text:
        anchor = "@implementation UITestingUITests"
        if anchor not in text:
            raise RuntimeError(f"Anchor '{anchor}' not found in {uitests_file}")
        text = text.replace(anchor, f"{import_line}\n\n{anchor}", 1)

    if start_line not in text:
        serve_anchor = "[webServer startServing];"
        if serve_anchor not in text:
            raise RuntimeError(f"Anchor '{serve_anchor}' not found in {uitests_file}")
        text = text.replace(serve_anchor, f"{start_line}\n  {serve_anchor}", 1)

    uitests_file.write_text(text, encoding="utf-8")
    print(f"Successfully patched {uitests_file} with IKTouchSocketServer (port 8200).")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print("Usage: python apply_wda_patch.py <wda_dir> <patch_dir>")
        raise SystemExit(2)
    patch_wda_source(Path(sys.argv[1]), Path(sys.argv[2]))
