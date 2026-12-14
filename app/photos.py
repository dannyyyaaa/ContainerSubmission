import hashlib
import io
import os
import re
import uuid
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_BYTES = 5 * 1024 * 1024
MAX_PIXELS = 16_000_000
ALLOWED_FORMATS = ("JPEG", "PNG")
ALLOWED_MIME = ("image/jpeg", "image/png")
KEY_RE = re.compile(r"^[0-9a-f]{32}\.jpg$")


class PhotoError(Exception):
    """Отклонение фото: тип, лимит, содержимое."""


def _is_heic(data: bytes, filename: str | None) -> bool:
    name = (filename or "").lower()
    if name.endswith((".heic", ".heif")):
        return True
    return len(data) >= 12 and data[4:8] == b"ftyp" and data[8:12] in (
        b"heic",
        b"heix",
        b"hevc",
        b"hevf",
        b"mif1",
    )


def check_declared_type(content_type: str | None, filename: str | None) -> None:
    """Проверка заявленного MIME до чтения тела."""
    if _is_heic(b"", filename) or (content_type or "").lower() in (
        "image/heic",
        "image/heif",
    ):
        raise PhotoError(
            "Формат HEIC не поддерживается: сохраните фото как JPEG и повторите"
        )
    if (content_type or "").lower() not in ALLOWED_MIME:
        raise PhotoError("неверный тип файла: допускаются только JPEG или PNG")


def store_photo(
    data: bytes, photos_dir: Path, filename: str | None = None
) -> tuple[str, str]:
    """Проверить содержимое, повернуть по EXIF и перекодировать без метаданных.

    Возвращает (photo_key, sha256). Временный файл очищается при сбое.
    """
    if _is_heic(data, filename):
        raise PhotoError(
            "Формат HEIC не поддерживается: сохраните фото как JPEG и повторите"
        )
    if len(data) > MAX_BYTES:
        raise PhotoError("фото больше 5 МБ")
    try:
        img = Image.open(io.BytesIO(data))
        if img.format not in ALLOWED_FORMATS:
            raise PhotoError("допускаются только JPEG или PNG")
        if img.width * img.height > MAX_PIXELS:
            raise PhotoError("фото больше 16 Мп")
        img.load()
    except PhotoError:
        raise
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise PhotoError(
            "содержимое файла не является изображением JPEG/PNG"
        ) from exc
    img = ImageOps.exif_transpose(img)
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    photos_dir.mkdir(parents=True, exist_ok=True)
    key = f"{uuid.uuid4().hex}.jpg"
    tmp = photos_dir / f".tmp-{key}"
    try:
        img.save(tmp, format="JPEG")
        os.replace(tmp, photos_dir / key)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    digest = hashlib.sha256((photos_dir / key).read_bytes()).hexdigest()
    return key, digest


def drop_photo(photos_dir: Path, key: str | None) -> None:
    """Удалить собственный сохранённый файл после сбоя операции."""
    if key and KEY_RE.match(key):
        (photos_dir / key).unlink(missing_ok=True)
