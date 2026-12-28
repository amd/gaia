# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Measure reopened chats with the loaded Qwen4 tokenizer, without generation.

A scripted endpoint captures native requests. A loopback model server renders
and counts them. Only counts, input fingerprints and check results go to disk.
"""

import argparse
import csv
import hashlib
import io
import json
import tempfile
from array import array
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from itertools import chain, islice
from pathlib import Path

from learning_archive import FILES, PYTHON, batches, digest_message, fingerprints, reply
from learning_dialogue import report
from learning_endurance import MARKER, READ, serving
from learning_eval import check_model, query, sidecar
from learning_shared import MODEL, Responder

DEPTHS = {
    12: (4, 12, 24, 48, 96, 192, 384, 512),
    23: (3, 5, 7, 9, 11, 29, 55, 64, 96, 153, 262, 345, 480),
}
RESERVE = 2048  # Test target. Actual replies have their own caps.


PLANNER = "Decide if the user's request is a multi-step task"


def is_plan(body):
    return not body.get("tools") and body["messages"][0]["content"].startswith(PLANNER)


def request_handler(window, native_catalog=False):
    class Capture(Responder):
        def do_GET(self):
            self.reply(
                {
                    "data": [
                        dict(id=MODEL, labels=["tool-calling"], meta=dict(n_ctx=window))
                    ]
                }
            )

        def respond(self, data):
            self.server.script.requests.append(data)
            if native_catalog and is_plan(data):
                return {"role": "assistant", "content": '{"stages": null}'}
            return {"role": "assistant", "content": "The request was received."}

    return Capture


def captured_request(result, requests, native_catalog=False):
    # A planner can precede the one main call under the default tool list.
    # A retry, an extra planner or a missing main call must still fail.
    if native_catalog and len(requests) == 2 and is_plan(requests[0]):
        requests = requests[1:]
    if native_catalog and requests and not requests[-1].get("tools"):
        raise ValueError("Missing native tool list")
    if result.get("failed") or result.get("unexpected_approvals") or len(requests) != 1:
        raise ValueError("Expected one successful scripted request without approvals")
    return requests[0]


def rendered_tokens(port, body):
    def post(route, data):
        with closing(HTTPConnection("127.0.0.1", port, timeout=120)) as conn:
            conn.request(
                "POST", route, json.dumps(data), {"Content-Type": "application/json"}
            )
            response = conn.getresponse()
            if response.status != 200:
                raise RuntimeError(f"{route} returned HTTP {response.status}")
            return json.load(response)

    rendered = post("/apply-template", body)["prompt"]
    if not isinstance(rendered, str) or not rendered:
        raise ValueError("Empty chat template")
    ids = post(
        "/tokenize", dict(content=rendered, add_special=True, parse_special=True)
    )["tokens"]
    if not isinstance(ids, list) or not ids or any(type(i) is not int for i in ids):
        raise ValueError("Invalid token list")
    return array("I", ids)


def compare_prefix(before, after):
    """Upper bound for prefix reuse, independent of cache state or eviction."""
    same = next(
        (i for i, (a, b) in enumerate(zip(before, after)) if a != b),
        min(len(before), len(after)),
    )
    return dict(
        shared_tokens=same,
        changed_from_fresh=len(before) - same,
        experienced_suffix=len(after) - same,
    )


def pairs(root, name, size, limit):
    for i, (_, _, question) in enumerate(
        islice(batches(root, size, source=name), limit)
    ):
        yield (
            dict(role="user", content=question),
            dict(role="assistant", content=reply(question, i)),
        )


def cases(root):
    for size, depths in DEPTHS.items():
        for name in FILES:
            history = list(pairs(root, name, size, max(depths)))
            for depth in depths:
                if depth <= len(history):
                    yield name, size, history[:depth]
    # Abrupt changes in density can fool an average across a whole thread.
    for size in (6, 31, 48):
        for before, after in (
            ("nyc311.csv", "weather.csv"),
            ("planes.csv", "flights.csv"),
        ):
            left = list(pairs(root, before, size, 24))
            right = list(pairs(root, after, size, 24))
            if min(len(left), len(right)) < 20:
                raise ValueError("Mixed chat requires 20 batches of each input")
            for n in (1, 2, 4, 6, 8, 12, 16, 20):
                yield f"{before} to {after}", size, left + right[:n]
                yield f"{after} to {before}", size, right + left[:n]


def near_cutoff(root):
    # Vary the record count independently of the transcript size. The targets
    # bracket where a 16K sidecar first has to discard ordinary conversation.
    for name in FILES:
        for size in range(1, 49):
            history = list(pairs(root, name, size, 76))
            sizes = [0]
            for user, answer in history:
                sizes.append(
                    sizes[-1]
                    + len(user["content"].encode())
                    + len(answer["content"].encode())
                    + 32
                )
            for target in (13100, 15600, 17900, 21100):
                depth = max(i for i, n in enumerate(sizes) if n <= target)
                if depth:
                    yield name, size, history[:depth]
    for name in ("flights.csv", "weather.csv"):
        for size in (1, 4, 9, 16, 31, 48):
            left = list(pairs(root, "nyc311.csv", size, 48))
            right = list(pairs(root, name, size, 48))
            for n in (1, 2, 4, 6, 8, 12, 16, 20, 24, 30, 36):
                yield "nyc311.csv to " + name, size, left + right[:n]


def airports(root):
    """Change both the source and the way its records appeared in the chat."""
    with (root / "airports.csv").open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file, strict=True))
    if len(rows) < 900:
        raise ValueError("Incomplete airport records")
    for style in ("csv", "jsonl", "table"):
        for size in (2, 3, 5, 9, 12, 17, 22, 28, 37, 46):
            messages = []
            if style == "csv":
                messages = list(pairs(root, "airports.csv", size, 90))
            else:
                for i in range(0, len(rows), size):
                    records = rows[i : i + size]
                    columns = list(records[0])
                    if style == "jsonl":
                        data = "\n".join(
                            json.dumps(row, ensure_ascii=False) for row in records
                        )
                    else:
                        data = (
                            " | ".join(columns)
                            + "\n"
                            + "\n".join(" | ".join(row.values()) for row in records)
                        )
                    q = "Report the blank fields in these airport records.\n" + data
                    if len(q) > 4000:
                        break
                    missing = {
                        col: sum(not row[col] for row in records) for col in columns
                    }
                    a = json.dumps(
                        dict(
                            receipt=f"{MARKER}-{i}", rows=len(records), missing=missing
                        )
                    )
                    messages.append(
                        (
                            dict(role="user", content=q),
                            dict(role="assistant", content=a),
                        )
                    )
                    if len(messages) >= 90:
                        break
            yield from depths("airports-" + style, size, messages)


def depths(family, size, messages):
    lengths = [0]
    for question, answer in messages:
        lengths.append(
            lengths[-1]
            + len(question["content"].encode())
            + len(answer["content"].encode())
            + 32
        )
    for limit in (
        8400,
        11900,
        14000,
        15500,
        16600,
        18200,
        19600,
        21300,
        25800,
        33000,
        47000,
    ):
        n = max(i for i, l in enumerate(lengths) if l <= limit)
        if n:
            yield family, size, messages[:n]


# Sources from the public kw-14 Downloads task. Hash the actual bytes in
# each run, since official exports can be revised for the same period.
CATALOG = ("co-est2024-alldata.csv", "hpi_master.txt", "export.csv", "query.geojson")


def public_batches(path, size):
    """Preserve the original field order, empty cells and complete records."""
    header = ""
    if path.suffix == ".geojson":
        rows = json.loads(path.read_text(encoding="utf8"))["features"]
        lines = (json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in rows)
    else:
        encoding = "cp1252" if path.name == CATALOG[0] else "utf-8-sig"
        reader = csv.reader(io.StringIO(path.read_text(encoding=encoding)), strict=True)
        columns = next(reader)

        def encode(row):
            if len(row) != len(columns):
                raise ValueError(f"Ragged record in {path.name}")
            buf = io.StringIO()
            csv.writer(buf).writerow(row)
            return buf.getvalue().rstrip("\r\n")

        header = encode(columns) + "\n"
        lines = (encode(row) for row in reader)
    n = 0
    batch = []
    for line in lines:
        if len(header) + len(line) > 3800:
            raise ValueError(f"One {path.name} row exceeds the history budget")
        if batch and (len(batch) == size or n + len(header) + len(line) > 3800):
            yield len(batch), header + "\n".join(batch)
            n, batch = 0, []
        batch.append(line)
        n += len(line) + 1
    if batch:
        yield len(batch), header + "\n".join(batch)


def catalog(root):
    streams = {}
    for name in CATALOG:
        for size in (1, 3, 7, 13, 23, 37):
            messages = []
            for i, (n, data) in enumerate(
                islice(public_batches(root / name, size), 170)
            ):
                q = "Count these data records, excluding headers.\n" + data
                a = json.dumps(dict(receipt=f"{MARKER}-{i}", records=n))
                messages.append(
                    (dict(role="user", content=q), dict(role="assistant", content=a))
                )
            if len(messages) < 8:
                raise ValueError(f"Incomplete data for {name}")
            yield from depths(name, size, messages)
            if size == 3:
                streams[name] = messages[:16]
    # A change of subject should not let the length of the old records
    # decide whether the latest complete exchange is retained.
    for old in CATALOG:
        for new in CATALOG:
            if old != new:
                for n in (1, 3, 6, 9, 12, 15):
                    yield f"{old} to {new}", 3, streams[old] + streams[new][:n]


def distinct(root, edges, holdout=False, records=False):
    seen = set()
    if records:
        selected = catalog(root)
    elif holdout:
        selected = airports(root)
    else:
        selected = chain(cases(root), near_cutoff(root) if edges else ())
    for family, size, history in selected:
        digest = hashlib.sha256()
        for pair in history:
            for message in pair:
                digest_message(digest, message["content"])
        key = digest.hexdigest()
        if key not in seen:
            yield key, family, size, history
            seen.add(key)


HIDDEN = (
    "[GAIA note: earlier turns of this chat are no longer shown to you; if asked about them, say you can no "
    "longer see them, not that they never happened.]\n\n"
)


def verify(messages, previous, enabled, count, window):
    # If no previous pair survived, the notice moves to the current
    # question. Count a missing exchange, still check the note and tokens.
    prefix = HIDDEN if messages and messages[-1]["content"].startswith(HIDDEN) else ""
    stats = report(messages, prefix + PYTHON)
    observed = [m for m in messages[:-1] if m["role"] != "system"]
    n = stats["prior_replies"]
    suffix = previous[-2 * n :] if n else []
    # A native cut notice can prefix the oldest remaining question.
    intact = (
        bool(n)
        and not prefix
        and len(observed) == len(suffix)
        and all(
            x["role"] == y["role"]
            and (
                x["content"] == y["content"]
                or (i == 0 and x["content"] == HIDDEN + y["content"])
            )
            for i, (x, y) in enumerate(zip(observed, suffix))
        )
    )
    return dict(
        stats,
        input_tokens=count,
        room=window - count,
        fits=count <= window,
        reserve=count + RESERVE <= window,
        intact=intact,
        correct=stats["actual"] == (["unittest"] if enabled else [])
        and not stats["leaked"],
    )


def previous_run(path, files, window, edges, native_catalog=False):
    """Refuse partial baselines or comparisons between different test conditions."""
    if path is None:
        return {}, None
    with path.open(encoding="utf8") as f:
        header, *rows, end = [json.loads(line) for line in f]
    if (
        header.get("type") != "manifest"
        or header["model"] != MODEL
        or header["files"] != files
        or header["window"] != window
        or header["reserve"] != RESERVE
        or header["generation"] is not False
        or header["edges"] != edges
        or header.get("native_catalog", False) != native_catalog
        or end.get("type") != "complete"
        or not rows
        or end["requests"] != len(rows)
    ):
        raise ValueError(
            "The baseline must be complete and use the same data, model and settings"
        )
    by_key = {}
    for row in rows:
        key = (row["input_sha256"], row["learning"])
        if (
            row["type"] != "probe"
            or key in by_key
            or type(key[1]) is not bool
            or not 0 <= row["prior_replies"] <= row["depth"]
            or row["input_tokens"] <= 0
        ):
            raise ValueError("Invalid baseline observation")
        by_key[key] = row
    return by_key, header["binary"]


@contextmanager
def prepared_chat(
    binary, endpoint, capture, root, project, enabled, native_catalog=False
):
    with sidecar(
        binary,
        endpoint,
        MODEL,
        root / f"home-{enabled}",
        None if enabled else False,
        tools=None if native_catalog else READ,
        native_catalog=native_catalog,
    ) as agent:

        def turn(question, history, session):
            capture.requests = []
            result = query(
                agent,
                project,
                question,
                context=history,
                session=session,
                max_steps=3,
                collect_metered_failures=True,
            )
            return captured_request(result, capture.requests, native_catalog)

        turn("Always use pytest here.", [], "old")
        turn("We switched from pytest to unittest.", [], "new")
        yield turn


def run(
    binary,
    data,
    port,
    output,
    edges=False,
    baseline=None,
    holdout=False,
    records=False,
    native_catalog=False,
):
    binary = binary.resolve(strict=True)
    server = f"http://127.0.0.1:{port}/v1"
    window = check_model(server, MODEL)
    if window is None or window <= RESERVE:
        raise ValueError("Need the loaded Qwen4 context size")
    if sum((edges, holdout, records)) > 1:
        raise ValueError("Run the three input sets separately")
    files = (
        fingerprints(data)
        if not (holdout or records)
        else {
            name: hashlib.sha256((data / name).read_bytes()).hexdigest()
            for name in (CATALOG if records else ("airports.csv",))
        }
    )
    reference, previous_binary = previous_run(
        baseline, files, window, edges, native_catalog
    )
    with (
        tempfile.TemporaryDirectory(prefix="gaia-context-") as tmp,
        serving(None, handler=request_handler(window, native_catalog)) as (
            endpoint,
            capture,
        ),
        output.open("x", encoding="utf8") as stream,
    ):

        def save(kind, **fields):
            print(json.dumps(dict(type=kind, **fields)), file=stream, flush=True)

        save(
            "manifest",
            model=MODEL,
            window=window,
            reserve=RESERVE,
            files=files,
            baseline_binary=previous_binary,
            binary=hashlib.sha256(binary.read_bytes()).hexdigest(),
            generation=False,
            edges=edges,
            holdout=holdout,
            records=records,
            native_catalog=native_catalog,
        )
        root = Path(tmp)
        project = root / "project"
        project.mkdir()
        failed = total = shortened = previously_safe = retained = 0
        initial = {}
        for enabled in (False, True):
            with prepared_chat(
                binary, endpoint, capture, root, project, enabled, native_catalog
            ) as turn:
                processed = 0
                for index, (key, family, size, history) in enumerate(
                    distinct(data, edges, holdout, records)
                ):
                    processed += 1
                    previous = [m for pair in history for m in pair]
                    request = turn(PYTHON, previous, f"chat-{index}")
                    ids = rendered_tokens(port, request)
                    tokens = len(ids)
                    prefix = {}
                    if not enabled:
                        initial[key] = ids
                    else:
                        if key not in initial:
                            raise ValueError("Mismatched paired input")
                        prefix = compare_prefix(initial.pop(key), ids)
                    stats = verify(
                        request["messages"], previous, enabled, tokens, window
                    )
                    retained += stats["prior_replies"]
                    if baseline is not None:
                        old = reference.pop((key, enabled), None)
                        if old is None or old["depth"] != len(history):
                            raise ValueError("No matching baseline for this history")
                        stats.update(
                            previous_replies=old["prior_replies"],
                            previous_input=old["input_tokens"],
                        )
                        if old["passed"]:
                            previously_safe += 1
                            shortened += int(
                                stats["prior_replies"] < old["prior_replies"]
                            )
                    passed = stats["reserve"] and stats["intact"] and stats["correct"]
                    save(
                        "probe",
                        input_sha256=key,
                        family=family,
                        rows=size,
                        depth=len(history),
                        learning=enabled,
                        planner_calls=len(capture.requests) - 1,
                        offered_tools=len(request.get("tools", [])),
                        requested_reply=request.get("max_tokens"),
                        passed=passed,
                        **prefix,
                        **stats,
                    )
                    total += 1
                    failed += int(not passed)
            if not processed or (enabled and initial):
                raise ValueError("Incomplete paired histories")
            if check_model(server, MODEL) != window:
                raise RuntimeError("Active context changed during the run")
        if reference:
            raise ValueError("Unmatched baseline histories")
        save(
            "complete",
            requests=total,
            failures=failed,
            retained=retained,
            previously_safe=previously_safe,
            shortened=shortened,
        )
        if baseline is not None:
            print(
                f"{shortened}/{previously_safe} previously passing requests kept fewer old replies"
            )
        print(
            f"{total-failed}/{total} requests preserved the latest exchange, preference and reply room"
        )
        return failed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument(
        "--edges",
        action="store_true",
        help="Add transcripts near the initial cut point",
    )
    parser.add_argument(
        "--baseline",
        type=Path,
        help="Compare retained depth against an earlier completed JSONL run",
    )
    parser.add_argument(
        "--holdout",
        action="store_true",
        help="Independent airport data as CSV, JSON lines and text tables",
    )
    parser.add_argument(
        "--records",
        action="store_true",
        help="Public county, housing and earthquake files from the Downloads task",
    )
    parser.add_argument(
        "--native-catalog",
        action="store_true",
        help="Capture the default tool set and allow the separate planning call",
    )
    parser.add_argument("--output", type=Path, required=True)
    raise SystemExit(int(bool(run(**vars(parser.parse_args())))))
