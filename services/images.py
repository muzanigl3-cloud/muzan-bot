"""Image validation, normalisation and perceptual hashing (Pillow only)."""
from __future__ import annotations

import asyncio
import hashlib
import io
from dataclasses import dataclass
from typing import Protocol

from PIL import Image, ImageOps, UnidentifiedImageError

ALLOWED_FORMATS = {"PNG", "JPEG", "WEBP"}
MIN_SIDE = 300  # anything smaller can't contain a readable scoreboard


class ImageError(ValueError):
    """The upload can't be used; the message is safe to show to the user."""


@dataclass(frozen=True)
class PreparedImage:
    data: bytes          # normalised JPEG bytes (sent to Gemini, archived, re-posted for review)
    mime: str
    sha256: str          # hash of the ORIGINAL upload bytes
    dhash: str           # 64-bit perceptual hash, hex
    width: int
    height: int


class _Attachment(Protocol):
    size: int
    filename: str

    async def read(self) -> bytes: ...


def dhash(img: Image.Image, size: int = 8) -> str:
    """Difference hash: robust to re-compression, resizing and slight colour shifts."""
    g = img.convert("L").resize((size + 1, size), Image.Resampling.LANCZOS)
    px = g.tobytes()
    bits = 0
    for row in range(size):
        for col in range(size):
            left = px[row * (size + 1) + col]
            right = px[row * (size + 1) + col + 1]
            bits = (bits << 1) | (1 if left > right else 0)
    return f"{bits:0{size * size // 4}x}"


def process_image_bytes(raw: bytes, max_side: int = 2048) -> PreparedImage:
    try:
        with Image.open(io.BytesIO(raw)) as im:
            fmt = im.format
            im.load()
            img = ImageOps.exif_transpose(im)
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ImageError("That file isn't a readable image. Upload a PNG, JPG or WEBP screenshot.") from exc

    if fmt not in ALLOWED_FORMATS:
        raise ImageError("Only PNG, JPG and WEBP screenshots are supported.")
    if min(img.size) < MIN_SIDE:
        raise ImageError("The image is too small to read. Upload the full-resolution screenshot.")

    img = img.convert("RGB")
    if max(img.size) > max_side:
        img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=92, optimize=True)
    return PreparedImage(
        data=buf.getvalue(), mime="image/jpeg", sha256=hashlib.sha256(raw).hexdigest(),
        dhash=dhash(img), width=img.width, height=img.height,
    )


async def prepare_attachment(attachment: _Attachment, *, max_mb: int, max_side: int) -> PreparedImage:
    if attachment.size > max_mb * 1024 * 1024:
        raise ImageError(f"Image is larger than {max_mb} MB. Please upload a smaller screenshot.")
    raw = await attachment.read()
    return await asyncio.to_thread(process_image_bytes, raw, max_side)
