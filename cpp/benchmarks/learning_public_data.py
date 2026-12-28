# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Prepare the public CSVs for learning_projects.py. Requires pyreadr and pandas.

Skip previously downloaded files. Re-run in a new directory for a fresh NYC
snapshot. The city updates its records, so preserve the actual hashes per run.
"""

import argparse
import csv
import hashlib
from pathlib import Path
from urllib.request import urlopen

FLIGHT_REVISION = "df98ef215aa8216fe0838a0b8ac5bada646d814c"
FLIGHT_DATA = (
    "https://raw.githubusercontent.com/tidyverse/nycflights13/"
    + FLIGHT_REVISION
    + "/data/"
)
CHECKSUMS = {
    "flights": "30252b3d787e832c1f7c9cb5adf270ea595f54e5dcb1d96778463a58ff79e714",
    "planes": "64851bb6f3b84d104841687ba55b0da3d4aa446d8839fd35584f8521b2001966",
    "weather": "898f2fe9d78cf22dfb16e8275d5fdb59468a4a5b5ec3917fc47e52054c29397b",
}

CITY_URL = (
    "https://data.cityofnewyork.us/resource/erm2-nwe9.csv?"
    "$select=unique_key,created_date,closed_date,agency,complaint_type,descriptor,borough,status,resolution_description,due_date"
    "&$where=created_date%20between%20%272025-02-01T00:00:00%27%20and%20%272025-02-02T00:00:00%27"
    "&$order=unique_key&$limit=4000"
)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def get(url, path, expected=None):
    if path.exists():
        raw = path.read_bytes()
    else:
        with urlopen(url, timeout=120) as response:
            raw = response.read((32 << 20) + 1)
    if not raw or len(raw) > 32 << 20:
        raise ValueError(f"Unexpected size at {url}")
    if expected and digest(raw) != expected:
        raise ValueError(f"Unexpected input data from {path.name}")
    if not path.exists():
        with path.open("xb") as f:
            f.write(raw)


def export(base):
    import pyreadr

    base.mkdir(exist_ok=True, parents=True)
    for name, expected in CHECKSUMS.items():
        source = base / (name + ".rda")
        get(FLIGHT_DATA + source.name, source, expected)
        data = pyreadr.read_r(str(source))[name]
        dest = source.with_suffix(".csv")
        if not dest.exists():
            data.to_csv(
                dest, index=False, float_format="%.8g", lineterminator="\n", mode="x"
            )
        print(dest.name, len(data), digest(dest.read_bytes()))
    dest = base / "nyc311.csv"
    get(CITY_URL, dest)
    with dest.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    if len(rows) != 4000 or not set(
        ("agency", "unique_key", "created_date", "closed_date")
    ).issubset(rows[0]):
        raise ValueError("Expected 4,000 NYC service requests")
    print(dest.name, len(rows), digest(dest.read_bytes()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    export(parser.parse_args().directory)
