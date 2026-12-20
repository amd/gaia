# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Human-readable byte sizes."""


def format_size(size_bytes: int, gb_decimals: int = 1) -> str:
    """Format a byte count as ``"512 B"``, ``"1.5 KB"``, ``"3.0 MB"``, ``"1.0 GB"`` or ``"1.0 TB"``.

    Args:
        size_bytes: The size in bytes.
        gb_decimals: Decimal places shown for gigabytes and terabytes; KB and MB
            always show one.
    """
    if size_bytes < 1024:
        return f"{size_bytes} B"
    value = float(size_bytes)
    for unit, decimals in (("KB", 1), ("MB", 1), ("GB", gb_decimals)):
        value /= 1024
        text = f"{value:.{decimals}f}"
        # Promote on the rounded value, so 1048575 B reads 1.0 MB, not 1024.0 KB.
        if float(text) < 1024:
            return f"{text} {unit}"
    return f"{value / 1024:.{gb_decimals}f} TB"
