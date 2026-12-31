#!/usr/bin/env python3
# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""What a benchmark ran on, read from the running servers, and what each task used.

``collect`` asks Lemonade, and the llama-server behind it, for the versions, the
model file, the settings and the PC. A value nobody reports is null with a
reason in ``missing``, never a guess. Paths are cut to file names here.

    python util/benchmark_setup.py probe --binary gaiacpp --model ID --out sampling.json

sends one prompt through util/model_relay.py to record the sampling settings
gaiacpp itself sends, which no server reports.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Iterable

sys.path.insert(0, str(Path(__file__).resolve().parent))

import benchmark_results as results  # noqa: E402
from model_relay import Relay  # noqa: E402

SAMPLING = ("temperature", "top_p", "top_k")
ENGINES = {"llamacpp": "llama.cpp", "flm": "FastFlowLM"}
#: The only programs a trace names. Any other first word may be text of the command.
PROGRAMS = frozenset(
    """apt apt-get awk bash cargo cat cd chmod chown cmake cmd cp curl cut date dd diff
    docker echo env export file find gcc g++ get-childitem get-content git go grep gunzip gzip
    head java jq kill ls make mkdir mv nc node npm openssl perl pip pip3 powershell
    printf ps pwd pwsh py pytest python python3 qemu-system-x86_64 rm rustc sed select-string
    set-content sh sleep sort sqlite3 ssh strings sudo tail tar tee test timeout touch tr
    uname uniq unzip uv wc wget which xargs xxd zip""".split()
)
READERS = re.compile(r"read|list|search|find|glob|grep|view", re.I)
PROBE_KEY = "GAIA_BENCH_KEY"


def _get(url: str, key: str = "", timeout: float = 20) -> Any:
    """The JSON at *url*, or None when it does not answer with any."""
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        with urllib.request.urlopen(
            urllib.request.Request(url, headers=headers), timeout=timeout
        ) as reply:
            return json.load(reply)
    except (OSError, ValueError, urllib.error.URLError):
        return None


def _name(path: str) -> str:
    return PurePosixPath(PureWindowsPath(path).as_posix()).name


def label(text: Any) -> str | None:
    """A device or OS name in the characters a results file allows."""
    clean = re.sub(r"[^A-Za-z0-9 _.,+()/-]+", " ", str(text or ""))
    return re.sub(r"\s+", " ", clean).strip()[:120].strip() or None


def loaded(base_url: str, key: str, model: str) -> dict[str, Any]:
    """Lemonade's entry for *model*, with how many other models are loaded beside it."""
    health = _get(base_url.rstrip("/") + "/health", key) or {}
    entries = health.get("all_models_loaded") or []
    bare = model.removeprefix("user.")
    mine = [e for e in entries if str(e.get("model_name")).removeprefix("user.") == bare]
    return {**(mine[0] if mine else {}), "others": len(entries) - len(mine)}


def cloud_window(base_url: str, key: str, model: str) -> int | None:
    entry = _get(f"{base_url.rstrip('/')}/models/{model}", key) or {}
    return entry.get("max_context_window")


def model_file(path: str, checkpoint: str) -> dict[str, str | None]:
    """Repo, revision and file, from the Hugging Face cache path llama-server opened."""
    posix = PureWindowsPath(path or "").as_posix()
    found = re.search(r"/models--([^/]+)--([^/]+)/snapshots/([0-9a-f]{40})/", posix)
    repo = checkpoint.split(":")[0] if re.fullmatch(r"[\w.-]+/[\w.:-]+", checkpoint) else None
    return {
        "repo": f"{found[1]}/{found[2]}" if found else repo,
        "revision": found[3] if found else None,
        "file": _name(posix) or None,
    }


def collect(
    base_url: str,
    key: str,
    model: str,
    sent: dict[str, Any],
    prices: tuple[float, float, float] | None = None,
) -> dict[str, Any]:
    """The ``setup`` object. *sent* is the sampling gaiacpp sent; *prices* a cloud model's."""
    base = base_url.rstrip("/")
    health = _get(f"{base}/health", key) or {}
    info = _get(f"{base}/system-info", key, 90) or {}
    entry = _get(f"{base}/models/{model}", key) or {}
    mine = loaded(base, key, model)
    options = mine.get("recipe_options") or {}
    cloud = prices is not None
    props: dict[str, Any] = {}
    if mine.get("backend_url") and not cloud:
        props = _get(re.sub(r"/v1/?$", "", mine["backend_url"]) + "/props") or {}
    defaults = props.get("default_generation_settings") or {}
    parallel = mine.get("parallel") or {}
    recipe, backend = mine.get("recipe"), options.get("llamacpp_backend")
    recipes = (info.get("recipes") or {}).get(recipe) or {}
    installed = (recipes.get("backends") or {}).get(backend) or {}
    file = model_file(
        str(props.get("model_path") or ""),
        str(entry.get("checkpoint") or mine.get("checkpoint") or ""),
    )
    devices = info.get("devices") or {}
    gpus = []
    for kind in ("amd_gpu", "nvidia_gpu"):
        found = devices.get(kind) or []
        gpus += [g for g in found if isinstance(g, dict) and g.get("available")]
    ram = re.search(r"([\d.]+)\s*GB", str(info.get("Physical Memory") or ""))
    windows = platform.system() == "Windows"
    sampling = {
        k: sent.get(k)
        if sent.get(k) is not None
        else (defaults.get("params") or {}).get(k)
        for k in SAMPLING
    }
    window = parallel.get("context_tokens") or defaults.get("n_ctx")
    if cloud:
        window = cloud_window(base, key, model)
    out: dict[str, Any] = {
        "engine": {
            "lemonade": health.get("version"),
            "name": None if cloud else ENGINES.get(str(recipe), recipe),
            "backend": None if cloud else backend,
            "build": None if cloud else props.get("build_info") or installed.get("version"),
            "context_tokens": window,
            **sampling,
            "slots": None if cloud else props.get("total_slots") or parallel.get("requests"),
        },
        "model_file": {
            **({k: None for k in file} if cloud else file),
            "quantization": None if cloud else label(props.get("model_ftype")),
        },
        "device": {
            "cpu": label(info.get("Processor")),
            "gpu": label(" + ".join(str(g.get("name")) for g in gpus)),
            "ram_gb": float(ram[1]) if ram else None,
            "gpu_driver": label(
                " + ".join(str(g["driver_version"]) for g in gpus if g.get("driver_version"))
            ),
            "os": label(info.get("OS Version") or platform.platform()),
            "os_build": label(platform.version() if windows else platform.release()),
        },
        "prices": dict(
            zip(("input", "cached", "output"), prices or (None, None, None), strict=True)
        ),
    }
    missing = {}
    for part, values in out.items():
        for name, value in values.items():
            if value is None:
                why = "not-reported"
                if cloud and part in ("engine", "model_file"):
                    why = "provider-default" if name in SAMPLING else "cloud-model"
                elif part == "prices":
                    why = "local-model"
                elif name in ("gpu", "gpu_driver") and not gpus and devices:
                    why = "no-gpu"
                missing[f"{part}.{name}"] = why
    return {**out, "missing": missing}


def nothing(why: str) -> dict[str, Any]:
    """A setup nobody recorded, such as a lost machine's."""
    out = {
        part: dict.fromkeys(results.KEYS[part].split())
        for part in ("engine", "model_file", "device", "prices")
    }
    return {**out, "missing": {f"{p}.{k}": why for p, v in out.items() for k in v}}


def merge(setups: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """One setup for several machines. What differs between them is null and says so."""
    every = list(setups)
    if not every:
        return nothing("machine-lost")
    out = json.loads(json.dumps(every[0]))
    for part, values in out.items():
        for name in values if part != "missing" else ():
            if any(s[part][name] != values[name] for s in every):
                values[name] = None
                out["missing"][f"{part}.{name}"] = "differs-between-machines"
    return out


def trace(record: dict[str, Any]) -> list[dict[str, Any]] | None:
    """gaiacpp's tool calls: the tool, the file or program it named, and whether it worked.

    A whole command, or the name of a file the agent made up, can give an answer
    away. So a command is cut to its program, and only a file that was read
    keeps its name; one that was written keeps its extension.
    """
    calls = record.get("tool_calls")
    if not isinstance(calls, list):
        return None
    steps = []
    for call in calls:
        args, target = call.get("args"), None
        try:
            args = json.loads(args) if isinstance(args, str) else args
        except ValueError:
            args = None  # cut short by gaiacpp's own size limit
        tool = str(call.get("name") or "")
        if isinstance(args, dict):
            command = args.get("command")
            path = args.get("path") or args.get("file_path")
            if isinstance(command, str) and command.split():
                words = [w for w in command.split() if not re.match(r"^\w+=", w)]
                program = _name(words[0]).lower().removesuffix(".exe") if words else ""
                target = program if program in PROGRAMS else None
            elif isinstance(path, str):
                target = _name(path)
                if not READERS.search(tool):
                    target = "file" + PurePosixPath(target).suffix
        if target and not results.CODE.fullmatch(target):
            target = None
        steps.append(
            {
                "tool": tool if results.CODE.fullmatch(tool) else "unknown",
                "target": target,
                "ok": bool(call.get("ok")),
            }
        )
    return steps


def from_record(record: dict[str, Any]) -> dict[str, Any]:
    """The attempt fields gaiacpp's final JSON line holds. A run that was killed has none."""
    names = {
        "steps": "num_steps",
        "model_calls": "num_llm_calls",
        "tool_calls": "num_tool_calls",
        "tool_errors": "error_count",
        "input_tokens": "input_tokens",
        "cached_tokens": "cached_tokens",
        "output_tokens": "output_tokens",
        "peak_context_tokens": "peak_context_tokens",
        "agent_peak_rss_mb": "peak_rss_mb",
    }
    out: dict[str, Any] = {ours: record.get(theirs) for ours, theirs in names.items()}
    out["trace"] = trace(record)
    why = "not-reported" if record else "no-final-record"
    out["missing"] = {k: why for k, v in out.items() if v is None}
    return out


class GpuPeak:
    """The most GPU memory in use on this Linux PC while the block runs, sampled every second."""

    def __init__(self, root: Path = Path("/sys/class/drm")) -> None:
        self.files = [
            p
            for name in ("mem_info_vram_used", "mem_info_gtt_used")
            for p in sorted(root.glob(f"card[0-9]*/device/{name}"))
        ]
        self.peak = 0
        self.done = threading.Event()
        self.thread = threading.Thread(target=self._loop, daemon=True)

    def _loop(self) -> None:
        while self.files:
            used = sum(int(p.read_text(encoding="ascii")) for p in self.files)
            self.peak = max(self.peak, used)
            if self.done.wait(1):
                return

    def __enter__(self) -> "GpuPeak":
        self.thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.done.set()
        self.thread.join(5)

    @property
    def gb(self) -> float | None:
        return round(self.peak / 2**30, 2) if self.peak else None


def probe(binary: Path, model: str) -> dict[str, Any]:
    """The sampling settings of the first request gaiacpp sends for a one-line prompt."""
    with Relay(
        upstream=os.environ["LEMONADE_BASE_URL"],
        key=os.environ["LEMONADE_API_KEY"],
        model=model,
        rates=(0.0, 0.0, 0.0),
        cap_usd=1.0,
        host="127.0.0.1",
    ) as relay:
        token, _ = relay.open()
        cmd = [str(binary), "-p", "Reply with the word ready.", "-m", model, "--bare"]
        cmd += ["--base-url", f"http://127.0.0.1:{relay.port}/api/v1"]
        cmd += ["--api-key-env", PROBE_KEY, "--output-format", "json"]
        env = {**os.environ, PROBE_KEY: token}
        subprocess.run(cmd, env=env, stdin=subprocess.DEVNULL, timeout=600, check=True)
        if relay.sampling is None:
            raise RuntimeError("gaiacpp sent no request, so its settings are unknown.")
        return relay.sampling


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    p = parser.add_subparsers(dest="command", required=True).add_parser("probe")
    p.add_argument("--binary", type=Path, required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        found = probe(args.binary, args.model)
    except (RuntimeError, subprocess.SubprocessError, OSError) as e:
        print(f"::error title=Benchmark setup::gaiacpp's settings could not be read: {e}")
        return 1
    args.out.write_text(json.dumps(found), encoding="utf-8")
    print(json.dumps(found))
    return 0


if __name__ == "__main__":
    sys.exit(main())
