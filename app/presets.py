from __future__ import annotations

import json
import os
import threading
import uuid
from pathlib import Path
from typing import Any


# These are exposure starting points, not guarantees. The camera meter/histogram and scene always win.
BUILTIN_PRESETS: list[dict[str, Any]] = [
    {
        "id": "builtin-stars",
        "builtin": True,
        "name": "Stars",
        "icon": "✦",
        "category": "Night",
        "description": "Tripod starting point for a static night sky before star trails become obvious.",
        "required_mode": "M",
        "values": {"iso": "640", "aperture": "4", "shutterspeed": "20", "whitebalance": "Daylight"},
        "notes": ["Use a tripod.", "Switch the lens to manual focus and focus near infinity.", "Review stars at 100% and shorten exposure if they trail."],
        "source": "Canon night-sky guidance: about 20 seconds or less, f/4 and ISO 640 as a starting point.",
    },
    {
        "id": "builtin-light-painting",
        "builtin": True,
        "name": "Light Painting",
        "icon": "✧",
        "category": "Long exposure",
        "description": "Low-noise long exposure for drawing with a flashlight or phone light.",
        "required_mode": "M",
        "values": {"iso": "100", "aperture": "11", "shutterspeed": "20", "whitebalance": "Daylight"},
        "notes": ["Use a tripod.", "Manual focus before the room goes dark.", "Canon recommends experimenting within roughly 10–30 seconds."],
        "source": "Canon light-painting guidance: ISO 100–200, around f/11, 10–30 seconds.",
    },
    {
        "id": "builtin-moon",
        "builtin": True,
        "name": "Moon",
        "icon": "◐",
        "category": "Night",
        "description": "The classic Looney 11 starting point for the bright Moon.",
        "required_mode": "M",
        "values": {"iso": "100", "aperture": "11", "shutterspeed": "1/100", "whitebalance": "Daylight"},
        "notes": ["The Moon is sunlit and much brighter than the surrounding sky.", "Use spot/partial metering if available.", "Adjust after checking highlight detail."],
        "source": "Canon Moon guidance: f/11 and shutter speed approximately the reciprocal of ISO.",
    },
    {
        "id": "builtin-fireworks",
        "builtin": True,
        "name": "Fireworks",
        "icon": "✺",
        "category": "Long exposure",
        "description": "Tripod starting point that captures the shape and trails of a burst.",
        "required_mode": "M",
        "values": {"iso": "100", "aperture": "8", "shutterspeed": "2", "whitebalance": "Daylight"},
        "notes": ["Use a tripod and manual focus.", "Start around one or two seconds, then adjust for brightness and burst density."],
        "source": "Canon fireworks guidance: low ISO such as 100/125 and one or two seconds on a tripod as a starting point.",
    },
    {
        "id": "builtin-sunset",
        "builtin": True,
        "name": "Sunset / Golden Hour",
        "icon": "◒",
        "category": "Landscape",
        "description": "Low-ISO, mid-aperture setup that lets Av mode meter changing sunset light.",
        "required_mode": "Av",
        "values": {"iso": "100", "aperture": "8", "whitebalance": "Daylight"},
        "notes": ["Set the physical dial to Av.", "Use a tripod if shutter speed drops.", "Protect bright sky detail with the histogram; exposure varies too much for one fixed shutter speed."],
        "source": "Conservative starting point derived from Canon exposure guidance; sunset exposure must be metered for the actual scene.",
    },
    {
        "id": "builtin-daylight",
        "builtin": True,
        "name": "General Daylight",
        "icon": "☀",
        "category": "Everyday",
        "description": "Balanced daylight starting point with moderate depth of field.",
        "required_mode": "M",
        "values": {"iso": "Auto", "aperture": "8", "shutterspeed": "1/200", "whitebalance": "Daylight"},
        "notes": ["Good as a starting point, not a universal exposure.", "Watch shutter speed and ISO if lighting changes."],
        "source": "Canon natural-light guidance: 1/200 sec, f/8 and Auto ISO as a general daylight setting.",
    },
    {
        "id": "builtin-portrait",
        "builtin": True,
        "name": "Portrait",
        "icon": "◎",
        "category": "People",
        "description": "Wide aperture and hand-holdable shutter speed for subject separation.",
        "required_mode": "M",
        "values": {"iso": "Auto", "aperture": "2.8", "shutterspeed": "1/200", "whitebalance": "Auto", "focusmode": "One Shot"},
        "notes": ["Your lens may not offer f/2.8; CameraLink uses the nearest exact supported value only.", "Focus on the nearest eye."],
        "source": "Canon depth-of-field and bokeh guidance recommends wide apertures for portraits and around 1/200 sec when hand-held.",
    },
    {
        "id": "builtin-indoor-soft",
        "builtin": True,
        "name": "Indoor Soft Lighting",
        "icon": "◌",
        "category": "People",
        "description": "Soft window-light or diffused-room-light starting point with a wide aperture and moderate ISO.",
        "required_mode": "Av",
        "values": {"iso": "800", "aperture": "4", "whitebalance": "Auto", "focusmode": "One Shot"},
        "notes": [
            "Set the physical dial to Av so the camera meters the actual indoor light.",
            "Keep the subject near a window or another broad diffused light source.",
            "If shutter speed falls below roughly 1/125 sec for people, raise ISO or steady the camera."
        ],
        "source": "Canon low-light guidance recommends a wide aperture and raising ISO; Canon portrait guidance uses about f/4 as a practical starting point.",
    },
    {
        "id": "builtin-group",
        "builtin": True,
        "name": "Group Portrait",
        "icon": "◉",
        "category": "People",
        "description": "More depth of field to keep multiple rows of people sharp.",
        "required_mode": "M",
        "values": {"iso": "Auto", "aperture": "8", "shutterspeed": "1/200", "whitebalance": "Auto", "focusmode": "One Shot"},
        "notes": ["Place the focus point roughly one-third into the group.", "Raise ISO if the camera cannot maintain 1/200 sec."],
        "source": "Canon group-portrait guidance recommends around f/5.6 or f/8 for depth of field.",
    },
    {
        "id": "builtin-action",
        "builtin": True,
        "name": "Action Freeze",
        "icon": "➤",
        "category": "Action",
        "description": "Fast shutter starting point for sports, pets, and quick movement.",
        "required_mode": "M or Tv",
        "values": {"iso": "Auto", "aperture": "4", "shutterspeed": "1/1000", "focusmode": "AI Servo", "drivemode": "Continuous"},
        "notes": ["Use Tv if you want the camera to choose aperture.", "Increase ISO if the image is underexposed."],
        "source": "Canon action guidance commonly recommends 1/1000 sec or faster for freezing fast motion.",
    },
]


class PresetStore:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        if not self.path.exists():
            self._write([])

    def list_all(self) -> list[dict[str, Any]]:
        return [*BUILTIN_PRESETS, *self.list_custom()]

    def list_custom(self) -> list[dict[str, Any]]:
        with self._lock:
            return self._read()

    def get(self, preset_id: str) -> dict[str, Any] | None:
        return next((preset for preset in self.list_all() if preset["id"] == preset_id), None)

    def create(self, payload: dict[str, Any]) -> dict[str, Any]:
        preset = {
            "id": f"custom-{uuid.uuid4().hex[:12]}",
            "builtin": False,
            "icon": "◇",
            "category": "Custom",
            **payload,
            "source": "User-created preset stored locally on the Raspberry Pi.",
        }
        with self._lock:
            items = self._read()
            items.append(preset)
            self._write(items)
        return preset

    def delete(self, preset_id: str) -> bool:
        if preset_id.startswith("builtin-"):
            return False
        with self._lock:
            items = self._read()
            filtered = [item for item in items if item.get("id") != preset_id]
            if len(filtered) == len(items):
                return False
            self._write(filtered)
            return True

    def _read(self) -> list[dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (OSError, json.JSONDecodeError):
            return []

    def _write(self, items: list[dict[str, Any]]) -> None:
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, self.path)
