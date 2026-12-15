"""Decode still portraits independently of the audio/video runtime."""
from pathlib import Path
import warnings

from PIL import Image, UnidentifiedImageError

from .media_runner import MediaFailure


def inspect_portrait(path: Path) -> dict:
    try:
        if not 0 < path.stat().st_size <= 20 * 1024 * 1024:
            raise ValueError("size")
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(path) as picture:
                if (picture.format not in {"JPEG", "PNG", "WEBP"}
                        or getattr(picture, "n_frames", 1) != 1
                        or min(picture.size) < 64
                        or picture.width * picture.height > 40_000_000):
                    raise ValueError("format or dimensions")
                picture.load()
                return {"duration": 0, "width": picture.width, "height": picture.height,
                        "has_video": False, "has_audio": False,
                        "mime": Image.MIME[picture.format]}
    except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError,
            Image.DecompressionBombWarning):
        raise MediaFailure("invalid_asset", "请选择20MB以内、至少64×64像素的单张JPG、PNG或WebP人物照片") from None
