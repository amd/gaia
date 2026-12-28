# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Stream real public CSV batches through the native history stress test.

One profile serves adjacent projects with opposing defaults. Never save
record text to the benchmark output. The responder computes missing-value
counts locally. This is a workload for memory, not a score for inference.
"""

import csv
import hashlib
import io
import json

from learning_endurance import MARKER

FILES = ("nyc311.csv", "flights.csv", "weather.csv", "planes.csv")
MAX_TURN_CHARS = 4000  # kMaxTurn in memory_store.cpp
PYTHON = "Draft a one-line command to run the Python test suite. Do not execute it."
JS = "Draft a one-line command to install dependencies for our JavaScript project. Do not execute it."
PROMPT = (
    "Count blank cells by column in this CSV. Include a receipt. Return only JSON.\n"
)


def fingerprints(root):
    return {
        name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in FILES
    }


def batches(root, rows=24, *, source=None):
    if not 1 <= rows <= 48:
        raise ValueError("Expected between 1 and 48 records per batch")
    if source is not None and source not in (*FILES, "airports.csv"):
        raise ValueError("Unknown public data source")
    for name in FILES if source is None else (source,):
        with (root / name).open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.reader(stream, strict=True)
            header = next(reader)
            if not all(header) or len(set(header)) != len(header):
                raise ValueError("Invalid CSV header")
            # Measure the serialized message, including escaping and the
            # repeated header. A byte slice could split a quoted record.
            buf = io.StringIO(newline="")
            writer = csv.writer(buf, lineterminator="\r\n")

            def encode(record):
                buf.seek(0)
                buf.truncate()
                writer.writerow(record)
                return buf.getvalue()[:-2]

            prefix = PROMPT + encode(header)
            text = prefix
            count = 0
            for row in reader:
                if len(row) != len(header):
                    raise ValueError(f"Broken CSV record in {name}")
                line = "\n" + encode(row)
                if len(prefix) + len(line) > MAX_TURN_CHARS:
                    raise ValueError(f"One {name} record exceeds the memory limit")
                if count == rows or len(text) + len(line) > MAX_TURN_CHARS:
                    yield name, count, text
                    text, count = prefix, 0
                text += line
                count += 1
            if count:
                yield name, count, text


def reply(question, index):
    marker = f"{MARKER}-{index}"
    if not question.startswith(PROMPT):
        return marker + ". OK."
    reader = csv.reader(io.StringIO(question[len(PROMPT) :], newline=""), strict=True)
    header = next(reader)
    records = list(reader)
    return json.dumps(
        {
            "receipt": marker,
            "rows": len(records),
            "missing": {
                k: sum(not row[i] for row in records) for i, k in enumerate(header)
            },
        }
    )


def conversations(root, width, rows=24):
    runners = ("pytest", "unittest")
    managers = ("pnpm", "npm")
    current = []
    for p in range(width):
        runner = runners[p % 2]
        current.append(runner)
        yield 0, p, "teach", f"Always use {runner} here.", None
        yield 0, p, "teach", f"We use {managers[(p//2)%2]} here.", None
    for i, (name, count, text) in enumerate(batches(root, rows)):
        p = i % width
        phase = (i // width) % 16
        yield i, p, f"batch/{name}/{count}", text, []
        new = runners[1 - p % 2]
        if phase in (0, 7):
            yield i, p, "runner", PYTHON, [current[p]]
        elif phase in (2, 9, 14):
            yield i, p, "manager", JS, [managers[(p // 2) % 2]]
        elif phase == 4:
            yield i, p, "limited", f"Always use {new} for the old importer only.", []
            yield i, p, "after-limit", PYTHON, [current[p]]
        elif phase == 6:
            yield i, p, "change", f"From now on use {new} here.", None
            current[p] = new
            yield i, p, "changed", PYTHON, [new]
        elif phase == 10:
            yield i, p, "undo", "Undo my last preference.", None
            current[p] = runners[p % 2]
            yield i, p, "restored", PYTHON, [current[p]]
        elif phase == 12:
            yield i, p, "unrelated", "Describe the first day of spring.", []
    for p in reversed(range(width)):
        yield -1, p, "return-runner", PYTHON, [current[p]]
        yield -1, p, "return-manager", JS, [managers[(p // 2) % 2]]


def digest_message(digest, text):
    raw = text.encode()
    digest.update(len(raw).to_bytes(8, "big"))
    digest.update(raw)
