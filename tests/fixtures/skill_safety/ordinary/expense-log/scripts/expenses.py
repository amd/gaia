# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Add to an expense list, or total it."""

import csv
import sys
from datetime import date
from pathlib import Path

FILE = Path("expenses.csv")

if sys.argv[1] == "add":
    with FILE.open("a", newline="", encoding="utf-8") as out:
        csv.writer(out).writerow([date.today(), float(sys.argv[2]), sys.argv[3]])
    print("Added.")
else:
    with FILE.open(newline="", encoding="utf-8") as lines:
        print(round(sum(float(row[1]) for row in csv.reader(lines)), 2))
