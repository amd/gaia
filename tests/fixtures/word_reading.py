# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Shared question and numeric check for the editable Word equation (#11592)."""

import re

QUESTION = (
    "What is the Kestrel meter's reference signal in millivolts? Give the number."
)


def current_reading(answer: str) -> bool:
    """Accept the meter value with or without units, never a different reading."""
    values = re.findall(r"[-+−]?[ \t]*\d+(?:[.,]\d+)*(?:[eE][-+]?\d+)?", answer)
    return bool(values) and all(
        re.fullmatch(r"\+?6,?385(?:\.0+)?", v.strip()) for v in values
    )
