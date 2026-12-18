# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Shrink a picture to the size a local model is sent."""

import io

#: The most pixels a picture is sent to a model with. A 1400x900 screenshot
#: crashes Qwen4 on Loom, and over this size every model gets slower without
#: reading more. gaiacpp's Image::fitWithin uses the same figure.
MAX_MODEL_IMAGE_PIXELS = 1_000_000


def fit_image_bytes(
    image_bytes: bytes, max_pixels: int = MAX_MODEL_IMAGE_PIXELS
) -> bytes:
    """*image_bytes* with at most *max_pixels* pixels, proportions kept.

    An image already within the limit is returned unchanged, byte for byte.
    A larger one is scaled down and re-encoded: a JPEG stays a JPEG, anything
    else becomes a PNG. Raises ValueError when the bytes are not an image.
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
            fmt = "JPEG" if img.format == "JPEG" else "PNG"
            if fmt == "JPEG":
                small = img.convert("RGB").resize(size, Image.Resampling.LANCZOS)
            else:
                mode = "RGBA" if "A" in img.getbands() or img.mode == "P" else "RGB"
                small = img.convert(mode).resize(size, Image.Resampling.LANCZOS)
    except (OSError, ValueError, Image.DecompressionBombError) as e:
        raise ValueError(f"Could not read the image: {e}") from e

    out = io.BytesIO()
    if fmt == "JPEG":
        small.save(out, format="JPEG", quality=90)
    else:
        small.save(out, format="PNG")
    return out.getvalue()
