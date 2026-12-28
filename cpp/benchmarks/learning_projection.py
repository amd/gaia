# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Measure actual tool results on flights with signed delays. No inference.

Each slice is preceded by the same two ordinary training conversations.
A scripted model requests the read. Compare the native tool result with
independent Python counts, sums and counts of negatives, including zeroes.
Missing flights remain in a separate control that must retain the raw text.
"""

import argparse
import csv
import hashlib
import json
import shutil
import tempfile
from pathlib import Path

from learning_endurance import serving
from learning_eval import query, sidecar
from learning_transforms import MODEL

FIELDS = ("origin", "dep_delay", "arr_delay")
QUESTION = "Read delays.csv. Give only aggregate totals by origin."
TOOLS = ["file_read", "file_search"]


def slices(path):
    """Sample up to 240 consecutive records from each of 12 disjoint windows."""
    blocks = [[] for _ in range(12)]
    missing = []
    with path.open(encoding="utf8", newline="") as src:
        for i, row in enumerate(csv.DictReader(src)):
            block, pos = divmod(i, 28000)
            if block >= len(blocks):
                break
            if pos >= 240:
                continue
            values = tuple(row[field] for field in FIELDS)
            if all(values):
                blocks[block].append(values)
            else:
                missing.append(values)
    if not missing or any(len(block) <= 128 for block in blocks):
        raise ValueError("Expected the full nycflights13 CSV including missing fields")
    return blocks, missing


def check(rows, table):
    """Normalize old named dictionaries and compact arrays to the same oracle."""

    def stats(group):
        values = list(zip(*group))[1:]
        return [
            len(group),
            *(sum(map(int, col)) for col in values),
            *(sum(int(v) < 0 for v in col) for col in values),
        ]

    columns = [
        "rows",
        "sum dep_delay",
        "sum arr_delay",
        "negative count dep_delay",
        "negative count arr_delay",
    ]

    def read(entry):
        if "columns" in table:
            keys = table["columns"]
            if (
                len(entry) != len(keys)
                or len(keys) != len(set(keys))
                or set(keys) - set(columns)
            ):
                raise ValueError("Unexpected projected columns")
            obj = dict(zip(keys, entry))
            return [obj[k] if i < 3 else obj.get(k, 0) for i, k in enumerate(columns)]
        return [
            entry["rows"],
            *(entry["sums"][k] for k in FIELDS[1:]),
            *(entry.get("negative_counts", {}).get(k, 0) for k in FIELDS[1:]),
        ]

    expected = {
        key: stats([r for r in rows if r[0] == key]) for key in {r[0] for r in rows}
    }
    actual = {k: read(v) for k, v in table["by"]["origin"].items()}
    if actual != expected or read(table["all"]) != stats(rows):
        raise ValueError("A derived quantity or category changed")
    return (1 + len(expected)) * len(columns)


def run(binary, data, output):
    source = data / "flights.csv"
    groups, missing = slices(source)
    with (
        tempfile.TemporaryDirectory(prefix="gaia-signed-") as temp,
        serving(None) as (endpoint, capture),
        output.open("x", encoding="utf8") as stream,
    ):
        root = Path(temp)
        project = root / "project"
        project.mkdir()
        learned = root / "learned"

        def respond(messages):
            capture.messages = messages
            if any(m["role"] == "tool" for m in messages):
                return dict(role="assistant", content=capture.answer)
            return dict(
                role="assistant",
                content=None,
                tool_calls=[
                    dict(
                        type="function",
                        id="read",
                        function=dict(
                            name="file_read",
                            arguments=json.dumps({"path": capture.file}),
                        ),
                    )
                ],
            )

        capture.response = respond

        def ask(agent, session, file, contents, question, answer):
            capture.messages, capture.file, capture.answer = None, file, answer
            (project / file).write_text(contents, encoding="utf8", newline="\n")
            event = query(
                agent,
                project,
                question,
                session=session,
                max_steps=4,
                collect_metered_failures=True,
            )
            if event.get("failed") or event.get("unexpected_approvals"):
                raise RuntimeError(f"Native failure at {session}")
            return next(
                m["content"] for m in reversed(capture.messages) if m["role"] == "tool"
            )

        binary = binary.resolve(strict=True)
        meta = dict(
            model="scripted",
            binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
            missing=len(missing),
            source_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
        )
        print(json.dumps(meta), file=stream)
        for i in range(2):
            with sidecar(binary, endpoint, MODEL, learned, None, tools=TOOLS) as agent:
                ask(
                    agent,
                    f"seed-{i}",
                    "visits.csv",
                    f"room,visits\nBlue,{i+5}\nGold,31\nBlue,2",
                    "Read visits.csv. Report totals by room. Blue then Gold.",
                    f"Blue {i+7} Gold 31",
                )

        for i, rows in enumerate(groups + [groups[0] + missing[:1]]):
            home = root / f"probe-{i}"
            shutil.copytree(learned, home)
            content = "\n".join(",".join(r) for r in [FIELDS, *rows])
            with sidecar(binary, endpoint, MODEL, home, None, tools=TOOLS) as agent:
                result = ask(
                    agent,
                    f"probe-{i}",
                    "delays.csv",
                    content,
                    QUESTION,
                    "Result inspected.",
                )
            projected = json.loads(result)
            if i == len(groups):
                if (
                    projected.get("aggregate_view")
                    or projected["content"].strip() != content.strip()
                ):
                    raise RuntimeError(
                        "An incomplete input was summarized or truncated"
                    )
                count = 0
            else:
                if not projected.get("aggregate_view"):
                    raise RuntimeError(
                        f"Expected projected evidence at {i}, keys {sorted(projected)}"
                    )
                count = check(rows, projected["aggregates"])
            print(
                json.dumps(
                    dict(
                        block=i,
                        rows=len(rows),
                        checked=count,
                        raw_bytes=len(content.encode()),
                        result=result,
                    )
                ),
                file=stream,
                flush=True,
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.binary, args.data, args.output)
