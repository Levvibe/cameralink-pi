from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Literal

from PIL import Image, ImageChops, ImageOps

from .gphoto import GPhotoError

BlendMode = Literal["screen", "average", "lighten", "darken", "additive"]
SUPPORTED_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".tif", ".tiff"}


def choose_processable_image(paths: list[str]) -> Path:
    """Choose a downloaded JPEG/TIFF/PNG copy without touching camera files."""
    for raw in reversed(paths):
        path = Path(raw).expanduser().resolve()
        if path.suffix.lower() in SUPPORTED_IMAGE_SUFFIXES and path.is_file():
            return path
    raise GPhotoError(
        "The camera did not download a processable JPEG/TIFF copy. Set Image Format to JPEG or RAW+JPEG, "
        "then retry. RAW originals can remain on the SD card."
    )



def create_overlay_preview(source: Path, output_dir: Path, max_edge: int = 1400) -> Path:
    """Create a bandwidth-friendly JPEG used only as an alignment overlay."""
    try:
        with Image.open(source) as image:
            preview = ImageOps.exif_transpose(image).convert("RGB")
            preview.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
            output_dir.mkdir(parents=True, exist_ok=True)
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            output = output_dir / f".CameraLink_DoubleOverlay_{timestamp}.jpg"
            preview.save(output, format="JPEG", quality=86, optimize=True)
            return output
    except Exception as exc:
        raise GPhotoError(f"Could not create the double-exposure alignment overlay: {exc}") from exc

def create_double_exposure(first: Path, second: Path, output_dir: Path, mode: BlendMode) -> Path:
    """Create a new composite on the Pi; source files and SD-card originals remain unchanged."""
    if mode not in {"screen", "average", "lighten", "darken", "additive"}:
        raise GPhotoError(f"Unsupported double-exposure blend mode: {mode}")

    try:
        with Image.open(first) as first_image, Image.open(second) as second_image:
            base = ImageOps.exif_transpose(first_image).convert("RGB")
            overlay = ImageOps.exif_transpose(second_image).convert("RGB")
            if overlay.size != base.size:
                overlay = ImageOps.fit(overlay, base.size, method=Image.Resampling.LANCZOS)

            if mode == "screen":
                result = ImageChops.screen(base, overlay)
            elif mode == "average":
                result = Image.blend(base, overlay, 0.5)
            elif mode == "lighten":
                result = ImageChops.lighter(base, overlay)
            elif mode == "darken":
                result = ImageChops.darker(base, overlay)
            else:  # additive: traditional film-like exposure addition with controlled scaling.
                result = ImageChops.add(base, overlay, scale=2.0, offset=0)

            output_dir.mkdir(parents=True, exist_ok=True)
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            output = output_dir / f"DoubleExposure_{timestamp}_{mode}.jpg"
            result.save(output, format="JPEG", quality=94, optimize=True)
            return output
    except GPhotoError:
        raise
    except Exception as exc:
        raise GPhotoError(f"Could not create the double-exposure composite: {exc}") from exc
