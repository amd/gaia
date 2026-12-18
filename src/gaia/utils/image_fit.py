# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Shrink a picture to the size a local model is sent."""

import io

from gaia.utils.image_alpha import _HIGH_DEPTH_MODES, UnreadableImageError

#: The most pixels a picture is sent to a model with. A 1400x900 screenshot
#: crashes Qwen4 on Loom, and over this size every model gets slower without
#: reading more. gaiacpp's Image::fitWithin uses the same figure.
MAX_MODEL_IMAGE_PIXELS = 1_000_000


def fit_image_bytes(
    image_bytes: bytes, max_pixels: int = MAX_MODEL_IMAGE_PIXELS
) -> bytes:
    """*image_bytes* with at most *max_pixels* pixels, proportions kept.

    An image already within the limit is returned unchanged, byte for byte.
    A larger one is scaled down and re-encoded: a JPEG (an MPO phone photo
    included) stays a JPEG, anything else becomes a PNG, and 16-bit pixels are
    scaled to 8-bit rather than clipped. Raises ValueError when the bytes are
    not an image, or hold 32-bit or floating-point pixels no model takes.
    """
    if max_pixels <= 0:
        raise ValueError("max_pixels must be positive")
    from PIL import Image  # pylint: disable=import-outside-toplevel

    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            width, height = img.size
            if width * height <= max_pixels:
                return image_bytes
            scale = (max_pixels / (width * height)) ** 0.5
            size = (max(1, int(width * scale)), max(1, int(height * scale)))
            fmt = "JPEG" if img.format in ("JPEG", "MPO") else "PNG"
            if img.mode in _HIGH_DEPTH_MODES:
                if not img.mode.startswith("I;16"):
                    raise UnreadableImageError(
                        f"Could not read the image: it is a {img.format} with "
                        "32-bit or floating-point pixels, which a vision model "
                        "can't take. Re-export it as an 8-bit PNG or JPEG and try again."
                    )
                # Pillow clips 16-bit to 8-bit on convert; scale it instead.
                img = img.convert("I").point(lambda v: v * (1 / 256)).convert("L")
            if fmt == "JPEG":
                small = img.convert("RGB").resize(size, Image.Resampling.LANCZOS)
            else:
                mode = "RGBA" if "A" in img.getbands() or img.mode == "P" else "RGB"
                small = img.convert(mode).resize(size, Image.Resampling.LANCZOS)
    except UnreadableImageError:
        raise
    except (OSError, ValueError, Image.DecompressionBombError) as e:
        raise ValueError(f"Could not read the image: {e}") from e

    out = io.BytesIO()
    if fmt == "JPEG":
        small.save(out, format="JPEG", quality=90)
    else:
        small.save(out, format="PNG")
    return out.getvalue()
