# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Make image bytes readable by a vision model before it sees them.

Vision models drop the alpha channel, so a transparent background reads as
black and dark text on it disappears: transparent images are flattened onto
white. FastFlowLM 1.0.15 answers 400 to GIF, BMP and TIFF, so every format but
PNG, JPEG and WebP is re-encoded as PNG.
"""

import io

_ALPHA_MODES = ("RGBA", "LA", "PA", "RGBa", "La")
# What every local vision backend GAIA runs accepts (llama.cpp and FastFlowLM).
# MPO is a JPEG with a second picture after it (phone HDR photos).
_SENT_AS_IS = ("PNG", "JPEG", "MPO", "WEBP")
# Pillow turns these into a blank image when it converts them to 8-bit.
_HIGH_DEPTH_MODES = ("I", "F", "I;16", "I;16L", "I;16B", "I;16N")


class UnreadableImageError(ValueError):
    """Bytes handed to a vision model that Pillow cannot decode as an image."""


def declares_transparency(img) -> bool:
    """Whether *img* has an alpha channel or a transparent palette entry."""
    return img.mode in _ALPHA_MODES or "transparency" in img.info


def flatten_transparency(img):
    """An opaque RGB copy of *img* with any transparency composited onto white.

    Returns *img* itself when it declares no transparency.
    """
    from PIL import Image  # pylint: disable=import-outside-toplevel

    if not declares_transparency(img):
        return img
    rgba = img.convert("RGBA")
    white = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
    return Image.alpha_composite(white, rgba).convert("RGB")


def flatten_image_bytes(image_bytes: bytes) -> bytes:
    """*image_bytes* as a vision model can read them.

    A PNG, JPEG or WebP with no transparent pixel is returned unchanged, byte
    for byte. Transparent pixels are composited onto white, and any other
    format (GIF, BMP, TIFF) is re-encoded; both come back as PNG. An animated
    image keeps its first frame. Raises :class:`UnreadableImageError` when the
    bytes are not an image.
    """
    from PIL import (  # pylint: disable=import-outside-toplevel
        Image,
        UnidentifiedImageError,
    )

    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            sent_as_is = img.format in _SENT_AS_IS
            if not declares_transparency(img):
                if sent_as_is:
                    return image_bytes
                if img.mode in _HIGH_DEPTH_MODES:
                    raise UnreadableImageError(
                        f"Could not read the image: it is a {img.format} with "
                        "16-bit or floating-point pixels, which a vision model "
                        "can't take. Re-export it as an 8-bit PNG or JPEG and try again."
                    )
                flat = img.convert("RGB")
            else:
                rgba = img.convert("RGBA")
                if rgba.getchannel("A").getextrema()[0] == 255 and sent_as_is:
                    return image_bytes
                flat = flatten_transparency(rgba)
    except UnreadableImageError:
        raise
    except UnidentifiedImageError as e:
        raise UnreadableImageError(
            f"Could not read the image: its {len(image_bytes)} bytes are not an "
            "image format GAIA can decode. Re-export it as PNG or JPEG and try again."
        ) from e
    except (OSError, ValueError, Image.DecompressionBombError) as e:
        raise UnreadableImageError(
            f"Could not read the image: {e}. "
            "Re-export it as PNG or JPEG and try again."
        ) from e

    out = io.BytesIO()
    flat.save(out, format="PNG")
    return out.getvalue()
