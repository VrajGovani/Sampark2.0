"""Validate and normalize alert photos before persistent storage."""
import io
import warnings

from fastapi import HTTPException
from PIL import Image, ImageOps, UnidentifiedImageError

MAX_UPLOAD = 3 * 1024 * 1024
MAX_PIXELS = 20_000_000


def prepare_photo(upload):
    if upload is None or not upload.filename:
        return None
    raw = upload.file.read(MAX_UPLOAD + 1)
    if len(raw) > MAX_UPLOAD:
        raise HTTPException(413, "Choose a photo under 3 MB, or use a smaller image.")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw)) as source:
                if source.format not in {"JPEG", "PNG", "WEBP"}:
                    raise ValueError()
                if source.width * source.height > MAX_PIXELS:
                    raise ValueError()
                image = ImageOps.exif_transpose(source)
                image.thumbnail((1400, 1400))
                # A fresh RGB image removes location, EXIF, and other metadata.
                clean = Image.new("RGB", image.size, "white")
                rgba = image.convert("RGBA")
                clean.paste(rgba, mask=rgba.getchannel("A"))
                output = io.BytesIO()
                clean.save(output, format="JPEG", quality=80, optimize=True)
                if output.tell() > 500_000:
                    clean.thumbnail((1000, 1000))
                    output = io.BytesIO()
                    clean.save(output, format="JPEG", quality=65, optimize=True)
                if output.tell() > 500_000:
                    raise ValueError()
                return output.getvalue()
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombWarning, Image.DecompressionBombError):
        raise HTTPException(400, "We could not use this photo. Choose a JPG, PNG, or WebP image.")
