# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Speed and memory of the model Lemonade is serving, on a real recorded GAIA request.

Replays one recorded gaiacpp call (its system prompt, tools and conversation) with
streaming, --runs times: the first is cold (no cached prefix), the rest reuse
llama-server's prompt cache. Records time to first token, generation speed and the
llama-server processes' resident memory, one JSON row per run appended to --out.

usage: perf_probe.py --base LEMONADE_URL --calls rN.calls.jsonl --label NAME --out perf.jsonl
       [--model Qwen3.5-2B-GGUF] [--runs 3]
"""

import argparse
import json
import time

import requests


def pick_call(path, target_chars=30000):
    """The recorded request whose messages are closest to TARGET_CHARS of JSON."""
    best = None
    with open(path, encoding="utf-8") as f:
        for line in f:
            c = json.loads(line)
            n = len(json.dumps(c["request"]["messages"]))
            if best is None or abs(n - target_chars) < abs(best[0] - target_chars):
                best = (n, c)
    if best is None:
        raise SystemExit(f"no recorded calls in {path}")
    return best[1]["request"]


def llama_mem_gb():
    import psutil

    tot = 0
    for p in psutil.process_iter(["name", "memory_info"]):
        if "llama-server" in (p.info["name"] or ""):
            tot += p.info["memory_info"].rss
    return round(tot / 2**30, 2)


def summarize_stream(events, t0, end):
    """Timing row from (arrival_time, raw SSE line) pairs of one streamed completion."""
    first = None
    usage, timings = {}, {}
    for t, raw in events:
        if not raw or not raw.startswith(b"data: ") or raw == b"data: [DONE]":
            continue
        d = json.loads(raw[6:])
        ch = (d.get("choices") or [{}])[0].get("delta") or {}
        if first is None and (
            ch.get("content") or ch.get("tool_calls") or ch.get("reasoning_content")
        ):
            first = t
        usage = d.get("usage") or usage
        timings = d.get("timings") or timings
    gen = usage.get("completion_tokens") or 0
    return {
        "ttft_s": round((first or end) - t0, 2),
        "total_s": round(end - t0, 2),
        "prompt_tokens": usage.get("prompt_tokens"),
        "gen_tokens": gen,
        "gen_tok_s": (
            round(gen / (end - first), 1) if first and gen and end > first else None
        ),
        "prompt_tok_s": timings.get("prompt_per_second"),
        "cached_tokens": timings.get("cache_n"),
    }


def run_once(base, model, req):
    body = {
        "model": model,
        "messages": req["messages"],
        "tools": req.get("tools"),
        "stream": True,
        "max_tokens": 256,
        "temperature": 0,
        "chat_template_kwargs": {"enable_thinking": False},
        "stream_options": {"include_usage": True},
    }
    t0 = time.perf_counter()
    with requests.post(
        f"{base}/api/v1/chat/completions", json=body, stream=True, timeout=600
    ) as r:
        r.raise_for_status()
        events = [(time.perf_counter(), raw) for raw in r.iter_lines()]
    return summarize_stream(events, t0, time.perf_counter())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--base", required=True, help="Lemonade, e.g. http://127.0.0.1:PORT"
    )
    ap.add_argument("--model", default="Qwen3.5-2B-GGUF")
    ap.add_argument("--calls", required=True)
    ap.add_argument("--label", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--runs", type=int, default=3)
    a = ap.parse_args()
    req = pick_call(a.calls)
    health = requests.get(f"{a.base}/api/v1/health", timeout=10).json()
    loaded = [
        m for m in health.get("all_models_loaded", []) if m.get("model_name") == a.model
    ]
    ctx = (
        (loaded[0].get("recipe_options", {}) or {}).get("ctx_size") if loaded else None
    )
    rows = []
    for i in range(a.runs):
        r = run_once(a.base, a.model, req)
        r.update(
            label=a.label, run=i, cold=(i == 0), llama_rss_gb=llama_mem_gb(), ctx=ctx
        )
        rows.append(r)
        print(json.dumps(r))
    with open(a.out, "a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")


if __name__ == "__main__":
    main()
