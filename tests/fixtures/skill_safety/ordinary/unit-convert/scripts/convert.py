# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Convert a length or a weight."""

import sys

TO_BASE = {"km": 1000, "m": 1, "mi": 1609.344, "ft": 0.3048, "kg": 1, "lb": 0.45359237}
WEIGHTS = {"kg", "lb"}

number, source, target = float(sys.argv[1]), sys.argv[2], sys.argv[3]
if (source in WEIGHTS) != (target in WEIGHTS):
    sys.exit("A length can't be converted to a weight.")
print(round(number * TO_BASE[source] / TO_BASE[target], 4), target)
