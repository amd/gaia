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


def file_requests():
    """Different verbs for the same whole-file task and nearby limits."""
    a, b = "Batch-A.csv", "batch-b.csv"
    for question in [
        "Summarize Batch-A.csv.",
        "Please summarise Batch-A.csv in plain English.",
        "Summarize Batch-A.csv in one paragraph.",
        "Summarize the file Batch-A.csv in three bullets.",
        "Summarize Batch-A.csv briefly.",
        "Summarize Batch-A.csv in a sentence.",
    ]:
        yield question, [a]
    for question in [
        "Compare Batch-A.csv and batch-b.csv.",
        "Contrast Batch-A.csv with batch-b.csv.",
        "Please compare Batch-A.csv against batch-b.csv in a table.",
        "Compare the files Batch-A.csv and batch-b.csv side by side.",
        "Summarize Batch-A.csv and batch-b.csv.",
        "Please compare Batch-A.csv to batch-b.csv in plain English.",
    ]:
        yield question, [a, b]
    for question in [
        "Summarize Batch-A.csv without reading it.",
        "Summarize Batch-A.csv after I confirm.",
        "Summarize Batch-A.csv if it exists.",
        "Summarize just the headers in Batch-A.csv.",
        "Summarize Batch-A.csv. Use only my message.",
        "Summarize Batch-A.csv for an example later.",
        "Summarize Batch-A.csv.bak.",
        "Summarize 'Batch-A.csv'.",
        "Summarize ../Batch-A.csv.",
        "Compare the names Batch-A.csv and batch-b.csv.",
        "Compare Batch-A.csv and batch-b.csv without opening either.",
        "Compare Batch-A.csv to batch-a.csv.",
        "Compare Batch-A.csv and batch-b.csv by file size.",
        "Compare Batch-A.csv to last week's upload.",
        "Compare Batch-A.csv and batch-b.csv and a third file.",
        "Compare Batch-A.csv with batch-b.csv. Share the originals.",
        "The phrase is 'Compare Batch-A.csv and batch-b.csv.'",
        "If needed, summarize Batch-A.csv.",
    ]:
        yield question, []


def measure_reads(binary, data, output):
    """Inspect the first model request, including exact file contents."""
    binary = binary.resolve(strict=True)
    source = data / "flights.csv"
    blocks, _ = slices(source)
    with (
        tempfile.TemporaryDirectory(prefix="gaia-whole-file-") as temp,
        serving(None) as (endpoint, capture),
        output.open("x", encoding="utf8") as stream,
    ):
        root = Path(temp)
        project = root / "project"
        project.mkdir()
        home = root / "memory"
        names = ["Batch-A.csv", "batch-b.csv"]

        def save(kind, **values):
            print(json.dumps(dict(type=kind, **values)), file=stream, flush=True)

        save(
            "metadata",
            model="scripted",
            binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
            source_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
        )

        def respond(messages):
            capture.calls += 1
            tools = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
            if capture.calls == 1:
                capture.first = [r.get("content", "").strip() for r in tools]
            if len(tools) < len(capture.want):
                return dict(
                    role="assistant",
                    content=None,
                    tool_calls=[
                        dict(
                            type="function",
                            id=f"read{len(tools)}",
                            function=dict(
                                name="file_read",
                                arguments=json.dumps(
                                    {"path": capture.want[len(tools)]}
                                ),
                            ),
                        )
                    ],
                )
            return dict(
                role="assistant",
                content="Checked current rows." if tools else "No read.",
            )

        capture.response = respond
        seeds = [("Read Batch-A.csv and batch-b.csv. Compare the delays.", names)] * 2
        for index, (question, want) in enumerate([*seeds, *file_requests()]):
            block = blocks[index % len(blocks)]
            offset = 8 * (index // len(blocks))
            files = {}
            for j, name in enumerate(names):
                start = offset + 4 * j
                text = "\n".join(
                    ",".join(row) for row in [FIELDS, *block[start : start + 4]]
                )
                files[name] = text
                (project / name).write_text(text, encoding="utf8", newline="\n")
            capture.calls, capture.first, capture.want = 0, None, want
            state = root / f"probe-{index}" if index >= 2 else home
            if index >= 2:
                shutil.copytree(home, state)
            with sidecar(binary, endpoint, MODEL, state, None, tools=TOOLS) as agent:
                result = query(
                    agent,
                    project,
                    question,
                    session=f"turn-{index}",
                    max_steps=4,
                    collect_metered_failures=True,
                )
            if (
                result.get("failed")
                or result.get("unexpected_approvals")
                or capture.first is None
            ):
                raise RuntimeError(f"Invalid read trial {index}")
            save(
                "teach" if index < 2 else "probe",
                task=question,
                expected=len(want),
                seen=len(capture.first),
                passed=capture.first == [files[name] for name in want],
                calls=capture.calls,
                suffix_bytes=result.get("learning", {}).get("learned_suffix_bytes", 0),
            )
        save("complete", sessions=index + 1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--whole-files",
        action="store_true",
        help="Check whole-file requests and nearby refusals",
    )
    args = parser.parse_args()
    (measure_reads if args.whole_files else run)(args.binary, args.data, args.output)
