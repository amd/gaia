# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A picture over a million pixels is shrunk before a model sees it."""

import io

import pytest
from PIL import Image

from gaia.utils.image_fit import MAX_MODEL_IMAGE_PIXELS, fit_image_bytes


def _png(width, height, colour=(220, 20, 20), mode="RGB"):
    out = io.BytesIO()
    Image.new(mode, (width, height), colour).save(out, format="PNG")
    return out.getvalue()


def _jpeg(width, height):
    out = io.BytesIO()
    Image.new("RGB", (width, height), (20, 120, 220)).save(out, format="JPEG")
    return out.getvalue()


def _size(data):
    with Image.open(io.BytesIO(data)) as img:
        return img.size, img.format


def test_a_small_image_comes_back_byte_for_byte():
    data = _png(800, 600)
    assert fit_image_bytes(data) is data


def test_a_screenshot_sized_image_is_shrunk_to_the_cap_keeping_its_shape():
    (width, height), fmt = _size(fit_image_bytes(_png(1400, 900)))
    assert fmt == "PNG"
    assert 0.97 * MAX_MODEL_IMAGE_PIXELS <= width * height <= MAX_MODEL_IMAGE_PIXELS
    assert abs(width / height - 1400 / 900) < 0.01


def test_a_large_jpeg_stays_a_jpeg():
    (width, height), fmt = _size(fit_image_bytes(_jpeg(4000, 3000)))
    assert fmt == "JPEG"
    assert width * height <= MAX_MODEL_IMAGE_PIXELS
    assert abs(width / height - 4 / 3) < 0.01


def test_transparency_survives_the_shrink():
    data = fit_image_bytes(_png(2000, 1000, (0, 0, 0, 0), "RGBA"))
    with Image.open(io.BytesIO(data)) as img:
        assert img.mode == "RGBA"
        assert img.getpixel((0, 0))[3] == 0


def test_the_cap_can_be_set_and_is_honoured():
    (width, height), _ = _size(fit_image_bytes(_png(1000, 1000), max_pixels=10_000))
    assert width * height <= 10_000


def test_a_16_bit_picture_is_scaled_not_clipped_to_white():
    deep = io.BytesIO()
    Image.new("I;16", (1400, 900), 30000).save(deep, format="PNG")
    out = fit_image_bytes(deep.getvalue())
    with Image.open(io.BytesIO(out)) as img:
        assert img.size[0] * img.size[1] <= MAX_MODEL_IMAGE_PIXELS
        grey = img.convert("L").getpixel((10, 10))
    assert 110 <= grey <= 124  # 30000 / 256, not 255


def test_floating_point_pixels_are_refused_with_a_re_export_hint():
    deep = io.BytesIO()
    Image.new("F", (1400, 900), 0.5).save(deep, format="TIFF")
    with pytest.raises(ValueError, match="8-bit PNG or JPEG"):
        fit_image_bytes(deep.getvalue())


def test_bytes_that_are_not_an_image_are_refused():
    with pytest.raises(ValueError, match="Could not read the image"):
        fit_image_bytes(b"not an image at all")
