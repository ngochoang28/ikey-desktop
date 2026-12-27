"""CLI & Desktop entry point for iKeyDesktop."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from typing import Optional


def resolve_profiles_dir() -> Path:
    """Locate bundled or user-writable profiles directory (source checkout or PyInstaller exe)."""
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        target = exe_dir / "profiles"
        if not target.exists():
            bundled = Path(getattr(sys, "_MEIPASS", exe_dir)) / "profiles"
            target.mkdir(parents=True, exist_ok=True)
            if bundled.exists():
                for cfg in bundled.glob("*.cfg"):
                    dest = target / cfg.name
                    if not dest.exists():
                        dest.write_bytes(cfg.read_bytes())
        return target
    return Path(__file__).resolve().parents[2] / "profiles"


def main(argv: Optional[list[str]] = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)

    # Hidden self-delegation mode for PyInstaller standalone Windows .exe builds
    if raw_argv and raw_argv[0] == "--run-pmd3":
        from pymobiledevice3.__main__ import main as pmd3_main

        sys.argv = ["pymobiledevice3"] + raw_argv[1:]
        pmd3_main()
        return 0

    parser = argparse.ArgumentParser(
        prog="ikey-desktop",
        description="iKeyDesktop - Mirror iPhone screen to Windows over USB & HUD Keymapper",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Khởi chạy ngay ở Chế độ Demo (không cần cắm iPhone)",
    )
    parser.add_argument(
        "--profile",
        type=str,
        default=None,
        help="Đường dẫn tệp hồ sơ .cfg muốn nạp lúc khởi động",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Mức độ log console",
    )
    args = parser.parse_args(raw_argv)

    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    try:
        from PySide6.QtWidgets import QApplication
        from .ui.main_window import MainWindow

        app = QApplication(sys.argv)
        profiles_dir = resolve_profiles_dir()
        initial_profile = Path(args.profile) if args.profile else None

        window = MainWindow(
            profiles_dir=profiles_dir,
            initial_profile_path=initial_profile,
            start_demo=args.demo,
        )
        window.show()
        return app.exec()
    except Exception:
        import traceback

        err_text = traceback.format_exc()
        print(err_text, file=sys.stderr)
        try:
            Path("ikey_crash.log").write_text(err_text, encoding="utf-8")
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
