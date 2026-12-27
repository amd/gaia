# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Average Linux memory growth across independent runs of the C++ benchmark."""

import argparse
import json
import math
import statistics
import subprocess
import tempfile
from pathlib import Path

# Twenty steps per conversation. Reusing one process would also reuse its heap.
SAMPLES = 9


def growth(results):
    """Reject incomplete samples instead of silently averaging the survivors."""
    matches = [
        metric
        for metric in results["results"]
        if metric["name"] == "memory_per_step_growth_kb"
    ]
    if len(matches) != 1 or matches[0]["unit"] != "KB":
        raise ValueError("Expected one memory_per_step_growth_kb measurement in KB")
    value = matches[0]["value"]
    if (
        isinstance(value, bool)
        or not isinstance(value, (float, int))
        or not math.isfinite(value)
    ):
        raise ValueError("Expected a finite memory_per_step_growth_kb measurement")
    return matches[0]


def measure(command, output):
    """Keep the first run's size, timing, baseline and peak checks unchanged."""
    samples = []
    first = None
    with tempfile.TemporaryDirectory() as tmp:
        for sample in range(SAMPLES):
            path = Path(tmp) / f"sample-{sample}.json"
            subprocess.run([*command, "--output", str(path)], check=True, timeout=60)
            try:
                result = json.loads(path.read_text(encoding="utf-8"))
                samples.append(growth(result)["value"])
            except (KeyError, TypeError, ValueError, OSError) as error:
                raise ValueError(
                    f"Invalid memory sample {sample + 1}: {error}"
                ) from error
            if first is None:
                first = result

    mean = statistics.fmean(samples)
    print(f"Memory growth (KB/step): {samples}, mean {mean:.2f}", flush=True)
    growth(first)["value"] = mean
    first["memory_per_step_samples_kb"] = samples
    output.write_text(
        json.dumps(first, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("benchmark")
    parser.add_argument("--output", required=True, type=Path)
    args, sizes = parser.parse_known_args()
    measure([args.benchmark, "--compare-rss", *sizes], args.output)
