# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Measure one-token Qwen4 replies after warming the same chat without its reminder.

The two builds each get their own immediately preceding warmup. We replay
native first requests, including tool definitions, without executing tools.
This diagnoses prompt processing. It cannot grade the eventual answer.
"""

import argparse
import hashlib
import json
import tempfile
import time
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path

from learning_archive import PYTHON, fingerprints
from learning_context import (
    distinct,
    prepared_chat,
    previous_run,
    rendered_tokens,
    request_handler,
    verify,
)
from learning_endurance import serving
from learning_eval import check_model
from learning_shared import MODEL


def sample(reference):
    """Match every safe changed cut with one unchanged cut from the same source."""
    pairs = {}
    for key, enabled in reference:
        if (key, not enabled) not in reference:
            raise ValueError("Need both settings for every input")
        if not enabled:
            a, b = reference[key, False], reference[key, True]
            if a["family"] != b["family"] or a["depth"] != b["depth"]:
                raise ValueError("Unpaired histories")
            if a["passed"] and b["passed"]:
                pairs[key] = a, b

    changed = sorted(
        k for k, (a, b) in pairs.items() if a["prior_replies"] != b["prior_replies"]
    )
    if not changed:
        raise ValueError("No safe changes to compare")
    other = set(pairs).difference(changed)
    selected = []
    for i, k in enumerate(changed):
        a = pairs[k][0]
        matches = [j for j in other if pairs[j][0]["family"] == a["family"]]
        if not matches:
            raise ValueError("No remaining same-source control")
        control = min(
            matches,
            key=lambda j: (abs(pairs[j][0]["input_tokens"] - a["input_tokens"]), j),
        )
        other.remove(control)
        # Alternate both the order of the groups and the first build in each.
        pair = [(k, True, i % 2 == 0), (control, False, i % 2 != 0)]
        selected.extend(pair[::-1] if (i // 2) % 2 else pair)
    return selected


def collect(binary, port, window, data, reference, selected, original):
    keep = {k for k, _, _ in selected}
    results = {}
    with (
        tempfile.TemporaryDirectory(prefix="gaia-prefill-") as tmp,
        serving(None, handler=request_handler(window)) as (endpoint, capture),
    ):
        root = Path(tmp)
        project = root / "project"
        project.mkdir()
        for enabled in (False, True):
            with prepared_chat(
                binary, endpoint, capture, root, project, enabled
            ) as turn:
                for index, (key, family, _, history) in enumerate(
                    distinct(data, True, False)
                ):
                    if key not in keep:
                        continue
                    prior = [m for pair in history for m in pair]
                    body = turn(PYTHON, prior, f"chat-{index}")
                    n = len(rendered_tokens(port, body))
                    checked = verify(body["messages"], prior, enabled, n, window)
                    old = reference[key, enabled]
                    if (
                        family != old["family"]
                        or len(history) != old["depth"]
                        or not all(
                            checked[field] for field in ("correct", "reserve", "intact")
                        )
                    ):
                        raise ValueError("Invalid or oversized replay")
                    if original and checked["prior_replies"] != old["prior_replies"]:
                        raise ValueError(
                            "Original build no longer reproduces its history cut"
                        )
                    results[key, enabled] = (body, n, checked["prior_replies"])
    if len(results) != 2 * len(keep):
        raise ValueError("Incomplete native captures")
    return results


def read_stream(response, started):
    first = None
    usage = {}
    timing = {}
    for chunk in response:
        if not chunk.startswith(b"data:"):
            continue
        data = chunk[5:].strip()
        if data == b"[DONE]":
            break
        packet = json.loads(data)
        if "error" in packet:
            raise ValueError("Generation failed")
        for choice in packet.get("choices", []):
            delta = choice.get("delta") or {}
            if first is None and any(
                delta.get(k)
                for k in ("content", "reasoning_content", "reasoning", "tool_calls")
            ):
                first = time.perf_counter() - started
        usage.update(packet.get("usage") or {})
        timing.update(packet.get("timings") or {})
    else:
        raise ValueError("Interrupted generation")
    if usage.get("completion_tokens") != 1 or not usage.get("prompt_tokens"):
        raise ValueError("Expected usage for one generated token")
    cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
    if cached is None:
        cached = timing.get("cache_n")
    return dict(
        seconds=time.perf_counter() - started,
        first_delta_s=first,
        input_tokens=usage["prompt_tokens"],
        cached_tokens=cached,
        processed=timing.get("prompt_n"),
        prefill_ms=timing.get("prompt_ms"),
    )


def require_one_slot(port):
    """Two adjacent requests on different slots would confound this comparison."""
    with closing(HTTPConnection("127.0.0.1", port, timeout=20)) as conn:
        conn.request("GET", "/props")
        response = conn.getresponse()
        if response.status != 200 or json.load(response).get("total_slots") != 1:
            raise ValueError("Use a dedicated single-slot server for paired calls")


def timed_reply(port, capture):
    body, expected, depth = capture
    if body["model"] != MODEL or not body.get("stream"):
        raise ValueError("Expected the native Qwen4 streaming request")
    payload = json.dumps(dict(body, max_tokens=1, id_slot=0)).encode()
    with closing(HTTPConnection("127.0.0.1", port, timeout=120)) as conn:
        start = time.perf_counter()
        conn.request(
            "POST",
            "/v1/chat/completions",
            payload,
            {"Content-Type": "application/json"},
        )
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f"Local model returned HTTP {response.status}")
        result = read_stream(response, start)
    if abs(result["input_tokens"] - expected) > 2:
        raise ValueError("Measured input does not match the captured request")
    return dict(result, prior_replies=depth, estimated=expected)


def run(original, candidate, baseline, data, port, output, generate):
    server = f"http://127.0.0.1:{port}/v1"
    window = check_model(server, MODEL)
    if generate:
        require_one_slot(port)
    files = fingerprints(data)
    reference, old_id = previous_run(baseline, files, window, True)
    builds = {
        "original": original.resolve(strict=True),
        "candidate": candidate.resolve(strict=True),
    }
    hashes = {k: hashlib.sha256(p.read_bytes()).hexdigest() for k, p in builds.items()}
    if hashes["original"] != old_id or hashes["candidate"] == old_id:
        raise ValueError("Need the original binary and a separate candidate")
    selected = sample(reference)
    captures = {
        k: collect(p, port, window, data, reference, selected, k == "original")
        for k, p in builds.items()
    }
    with output.open("x", encoding="utf8") as stream:

        def save(kind, **info):
            print(json.dumps(dict(type=kind, **info)), file=stream, flush=True)

        save(
            "manifest",
            model=MODEL,
            window=window,
            files=files,
            builds=hashes,
            inputs=len(selected),
            generation=generate,
            slot=0 if generate else None,
        )
        for key, changed, old_first in selected:
            order = list(builds) if old_first else list(reversed(builds))
            for pos, build in enumerate(order):
                for enabled in (False, True):
                    record = captures[build][key, enabled]
                    timing = (
                        timed_reply(port, record)
                        if generate
                        else dict(estimated=record[1], prior_replies=record[2])
                    )
                    save(
                        "probe",
                        input_sha256=key,
                        changed=changed,
                        build=build,
                        order=pos,
                        warmup=not enabled,
                        **timing,
                    )
        if generate:
            require_one_slot(port)
        if check_model(server, MODEL) != window:
            raise ValueError("Loaded model window changed")
        save("complete", requests=4 * len(selected))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--generate",
        action="store_true",
        help="Send each prepared pair to the local model",
    )
    run(**vars(parser.parse_args()))
