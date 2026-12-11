"""Generate image previews atomically, without modifying the original upload."""
from __future__ import annotations

import uuid
import warnings
from pathlib import Path

from PIL import Image, ImageOps

PREVIEW_ERRORS = (OSError, SyntaxError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning)


def can_preview(source: Path) -> bool:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(source) as image:
                image.verify()
        return True
    except PREVIEW_ERRORS:
        return False


def jpeg_preview(source: Path, target: Path, size: tuple[int, int]) -> Path | None:
    if target.is_file():
        return target
    temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(source) as original:
                image = ImageOps.exif_transpose(original)
                image.thumbnail(size)
                if image.mode not in {"RGB", "L"}:
                    image = image.convert("RGB")
                image.save(temporary, format="JPEG", quality=82, optimize=True)
        temporary.replace(target)
        return target
    except PREVIEW_ERRORS:
        temporary.unlink(missing_ok=True)
        return None
