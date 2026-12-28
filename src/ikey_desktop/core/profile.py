"""Keymap profile (.cfg) data models, serialization, validation, and presets."""

from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional


def _clamp01(v: float) -> float:
    return max(0.0, min(1.0, float(v)))


@dataclass
class KeyNode:
    """A single keyboard or mouse button mapped to a normalized touch coordinate."""

    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    key: str = "Space"
    label: str = ""
    x: float = 0.5
    y: float = 0.5
    mode: str = "hold"  # "tap" or "hold"
    radius: float = 0.032

    def __post_init__(self) -> None:
        self.x = _clamp01(self.x)
        self.y = _clamp01(self.y)
        self.radius = max(0.015, min(0.12, float(self.radius)))
        if self.mode not in ("tap", "hold"):
            self.mode = "hold"
        if not self.label:
            self.label = self.key


@dataclass
class JoystickNode:
    """WASD virtual joystick mapped onto an on-screen analog stick."""

    id: str = "wasd_main"
    x: float = 0.145
    y: float = 0.745
    radius: float = 0.115
    up_key: str = "W"
    down_key: str = "S"
    left_key: str = "A"
    right_key: str = "D"
    sprint_key: str = "Shift"
    sprint_multiplier: float = 1.35

    def __post_init__(self) -> None:
        self.x = _clamp01(self.x)
        self.y = _clamp01(self.y)
        self.radius = max(0.03, min(0.30, float(self.radius)))
        self.sprint_multiplier = max(1.0, min(2.0, float(self.sprint_multiplier)))

    def bound_keys(self) -> set[str]:
        keys = {self.up_key, self.down_key, self.left_key, self.right_key}
        if self.sprint_key:
            keys.add(self.sprint_key)
        return {k for k in keys if k}


@dataclass
class AimNode:
    """Mouse-look camera anchor zone with independent X/Y sensitivity."""

    id: str = "aim_main"
    x: float = 0.68
    y: float = 0.45
    zone_radius_x: float = 0.22
    zone_radius_y: float = 0.30
    sens_x: float = 1.20
    sens_y: float = 0.90
    invert_y: bool = False
    toggle_key: str = "`"

    def __post_init__(self) -> None:
        self.x = _clamp01(self.x)
        self.y = _clamp01(self.y)
        self.zone_radius_x = max(0.06, min(0.45, float(self.zone_radius_x)))
        self.zone_radius_y = max(0.06, min(0.45, float(self.zone_radius_y)))
        self.sens_x = max(0.05, min(10.0, float(self.sens_x)))
        self.sens_y = max(0.05, min(10.0, float(self.sens_y)))


@dataclass
class EngineTuning:
    """Stream & touch engine tuning parameters saved alongside the profile."""

    mjpeg_fps: int = 60
    mjpeg_quality: int = 28
    mjpeg_scale: int = 38
    tick_ms: int = 30
    tap_duration_ms: int = 12
    joy_hold_ms: int = 260
    joy_direct_rim: bool = False
    overlay_opacity: float = 0.72

    def __post_init__(self) -> None:
        self.mjpeg_fps = max(10, min(60, int(self.mjpeg_fps)))
        self.mjpeg_quality = max(10, min(95, int(self.mjpeg_quality)))
        self.mjpeg_scale = max(20, min(100, int(self.mjpeg_scale)))
        self.tick_ms = max(15, min(200, int(self.tick_ms)))
        self.tap_duration_ms = max(8, min(120, int(self.tap_duration_ms)))
        self.joy_hold_ms = max(60, min(1200, int(self.joy_hold_ms)))
        self.joy_direct_rim = bool(self.joy_direct_rim)
        self.overlay_opacity = max(0.0, min(1.0, float(self.overlay_opacity)))


@dataclass
class KeymapProfile:
    """Complete .cfg profile storing HUD nodes, WASD joystick, mouse camera aim, and tuning."""

    name: str = "Free Fire - iPhone 14"
    version: int = 1
    orientation: str = "landscape"  # "landscape" or "portrait"
    keys: List[KeyNode] = field(default_factory=list)
    joystick: Optional[JoystickNode] = field(default_factory=JoystickNode)
    aim: Optional[AimNode] = field(default_factory=AimNode)
    tuning: EngineTuning = field(default_factory=EngineTuning)

    def to_dict(self) -> Dict:
        return {
            "version": self.version,
            "name": self.name,
            "orientation": self.orientation,
            "keys": [asdict(k) for k in self.keys],
            "joystick": asdict(self.joystick) if self.joystick else None,
            "aim": asdict(self.aim) if self.aim else None,
            "tuning": asdict(self.tuning),
        }

    @classmethod
    def from_dict(cls, data: Dict) -> "KeymapProfile":
        raw_keys = data.get("keys") or []
        keys = [KeyNode(**k) for k in raw_keys if isinstance(k, dict)]
        raw_joy = data.get("joystick")
        joystick = JoystickNode(**raw_joy) if isinstance(raw_joy, dict) else None
        raw_aim = data.get("aim")
        aim = AimNode(**raw_aim) if isinstance(raw_aim, dict) else None
        raw_tuning = data.get("tuning")
        tuning = EngineTuning(**raw_tuning) if isinstance(raw_tuning, dict) else EngineTuning()
        return cls(
            name=str(data.get("name") or "Custom Profile"),
            version=int(data.get("version") or 1),
            orientation=str(data.get("orientation") or "landscape"),
            keys=keys,
            joystick=joystick,
            aim=aim,
            tuning=tuning,
        )

    def save(self, path: str | Path) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        return target

    @classmethod
    def load(cls, path: str | Path) -> "KeymapProfile":
        source = Path(path)
        data = json.loads(source.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Tệp .cfg không đúng định dạng JSON object.")
        return cls.from_dict(data)

    def find_key_node(self, node_id: str) -> Optional[KeyNode]:
        for k in self.keys:
            if k.id == node_id:
                return k
        return None

    def remove_node(self, node_id: str) -> bool:
        if self.joystick and self.joystick.id == node_id:
            self.joystick = None
            return True
        if self.aim and self.aim.id == node_id:
            self.aim = None
            return True
        before = len(self.keys)
        self.keys = [k for k in self.keys if k.id != node_id]
        return len(self.keys) < before


def create_free_fire_preset() -> KeymapProfile:
    """Create a ready-to-use Free Fire Landscape HUD layout tuned for iPhone 14 (19.5:9)."""
    return KeymapProfile(
        name="Free Fire - iPhone 14 Mặc định",
        orientation="landscape",
        joystick=JoystickNode(
            id="wasd_main",
            x=0.145,
            y=0.73,
            radius=0.115,
            up_key="W",
            down_key="S",
            left_key="A",
            right_key="D",
            sprint_key="Shift",
            sprint_multiplier=1.35,
        ),
        aim=AimNode(
            id="aim_main",
            x=0.58,
            y=0.42,
            zone_radius_x=0.15,
            zone_radius_y=0.16,
            sens_x=1.0,
            sens_y=0.80,
            invert_y=False,
            toggle_key="`",
        ),
        keys=[
            KeyNode(id="fire", key="LMB", label="Bắn", x=0.875, y=0.74, mode="hold", radius=0.048),
            KeyNode(id="scope", key="RMB", label="Ngắm", x=0.935, y=0.47, mode="tap", radius=0.036),
            KeyNode(id="jump", key="Space", label="Nhảy", x=0.935, y=0.63, mode="tap", radius=0.036),
            KeyNode(id="crouch", key="C", label="Ngồi", x=0.86, y=0.89, mode="tap", radius=0.034),
            KeyNode(id="prone", key="Z", label="Nằm", x=0.77, y=0.89, mode="tap", radius=0.032),
            KeyNode(id="reload", key="R", label="Nạp", x=0.79, y=0.72, mode="tap", radius=0.032),
            KeyNode(id="gloo", key="G", label="Keo", x=0.27, y=0.88, mode="tap", radius=0.035),
            KeyNode(id="medkit", key="4", label="Máu", x=0.34, y=0.88, mode="tap", radius=0.033),
            KeyNode(id="sprint_btn", key="F", label="Chạy", x=0.105, y=0.44, mode="tap", radius=0.033),
            KeyNode(id="bag", key="Tab", label="Balo", x=0.08, y=0.76, mode="tap", radius=0.030),
            KeyNode(id="wep1", key="1", label="Súng 1", x=0.84, y=0.15, mode="tap", radius=0.032),
            KeyNode(id="wep2", key="2", label="Súng 2", x=0.91, y=0.15, mode="tap", radius=0.032),
            KeyNode(id="wep3", key="3", label="Cận chiến", x=0.875, y=0.26, mode="tap", radius=0.030),
            KeyNode(id="loot", key="E", label="Nhặt", x=0.66, y=0.66, mode="tap", radius=0.032),
            KeyNode(id="skill", key="Q", label="Kỹ năng", x=0.72, y=0.83, mode="tap", radius=0.032),
            KeyNode(id="map", key="M", label="Bản đồ", x=0.09, y=0.16, mode="tap", radius=0.030),
        ],
        tuning=EngineTuning(
            mjpeg_fps=60,
            mjpeg_quality=28,
            mjpeg_scale=38,
            tick_ms=30,
            tap_duration_ms=12,
            joy_hold_ms=420,
            joy_direct_rim=False,
            overlay_opacity=0.72,
        ),
    )
