# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Total each numeric column of a CSV file."""

import csv
import sys
from pathlib import Path

source, target = Path(sys.argv[1]), Path(sys.argv[2])
totals: dict[str, float] = {}
with source.open(newline="", encoding="utf-8") as handle:
    for row in csv.DictReader(handle):
        for column, value in row.items():
            try:
                totals[column] = totals.get(column, 0.0) + float(value)
            except ValueError:
                continue
target.write_text(
    "\n".join(f"{column}: {total:g}" for column, total in totals.items()) + "\n",
    encoding="utf-8",
)
print(target.read_text(encoding="utf-8"))
