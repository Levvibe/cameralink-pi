from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(slots=True)
class Settings:
    project_root: Path
    data_dir: Path
    capture_dir: Path
    pin: str
    gphoto2_path: str
    command_timeout: float
    bulb_max_seconds: int
    liveview_interval: float
    fake_camera: bool

    @classmethod
    def from_env(cls, project_root: Path | None = None) -> "Settings":
        root = (project_root or Path(__file__).resolve().parents[1]).resolve()

        def resolve_dir(variable: str, default: str) -> Path:
            raw = os.getenv(variable, default)
            path = Path(raw)
            return (root / path).resolve() if not path.is_absolute() else path.resolve()

        settings = cls(
            project_root=root,
            data_dir=resolve_dir("CAMERALINK_DATA_DIR", "data"),
            capture_dir=resolve_dir("CAMERALINK_CAPTURE_DIR", "captures"),
            pin=os.getenv("CAMERALINK_PIN", "").strip(),
            gphoto2_path=os.getenv("CAMERALINK_GPHOTO2", "gphoto2").strip() or "gphoto2",
            command_timeout=float(os.getenv("CAMERALINK_COMMAND_TIMEOUT", "20")),
            bulb_max_seconds=max(5, int(os.getenv("CAMERALINK_BULB_MAX_SECONDS", "1800"))),
            liveview_interval=max(0.25, float(os.getenv("CAMERALINK_LIVEVIEW_INTERVAL", "0.75"))),
            fake_camera=os.getenv("CAMERALINK_FAKE_CAMERA", "0").lower() in {"1", "true", "yes", "on"},
        )
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        settings.capture_dir.mkdir(parents=True, exist_ok=True)
        return settings
