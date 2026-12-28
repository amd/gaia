# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Execute all six arms with the native agent and a deterministic model fixture."""

import argparse
import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from learning_suite import FAMILIES


def run(binary, output, family):
    result = output / f"{family}.jsonl"
    env = {
        k: v for k, v in os.environ.items() if not k.startswith(("GAIA", "LEMONADE_"))
    }
    env.update(GAIA_MATRIX_FAMILY=family, GAIA_MATRIX_OUTPUT=str(result))
    with (output / f"{family}.log").open("w") as log:
        subprocess.run(
            [binary, "--gtest_filter=LearningMatrix.NativeAgent"],
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=True,
        )
    with result.open(encoding="utf8") as stream:
        rows = [json.loads(line) for line in stream]
    if len(rows) != 30 * 5 * 6 * 6:
        raise ValueError(f"Incomplete matrix for {family}: {len(rows)}")
    print(f"{family} completed {len(rows)} trials", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument(
        "--families", nargs="+", choices=FAMILIES, default=list(FAMILIES)
    )
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        futures = [
            pool.submit(run, args.binary.resolve(), args.output.resolve(), family)
            for family in args.families
        ]
        for future in futures:
            future.result()


if __name__ == "__main__":
    main()
