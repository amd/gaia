#!/usr/bin/env python3
# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Benchmark GAIA's local image, speech and embedding models against a cloud provider's.

Sends the same inputs to the local Lemonade model GAIA uses today and to each
cloud candidate, through the OpenAI-shaped endpoints both expose, and writes
outputs, timings and cost to ``--out``. See docs/plans/cloud-modalities.mdx.

    python util/bench_cloud_modalities.py image --out bench/
    python util/bench_cloud_modalities.py tts   --out bench/
    python util/bench_cloud_modalities.py asr   --out bench/ --manifest clips.json
    python util/bench_cloud_modalities.py embed --out bench/ --datasets technical_docs

``tts`` scores every voice with the local Whisper, so it needs the local
Lemonade even with ``--cloud-only``.

Keys come from the environment only: ``VENICE_API_KEY`` for the cloud side,
``LEMONADE_API_KEY`` when the local Lemonade requires one. Run on a machine with
no other model loads in flight, or the local timings are wrong.
"""

from __future__ import annotations

import argparse
import base64
import html
import json
import os
import random
import re
import statistics
import sys
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

import requests

REPO = Path(__file__).resolve().parent.parent
VENICE_URL = "https://api.venice.ai/api/v1"
LOCAL_URL = os.environ.get("LEMONADE_BASE_URL", "http://localhost:13305/api/v1")

IMAGE_PROMPTS = [
    "A red bicycle leaning against a blue door, morning light",
    "A bakery storefront with a sign that reads 'FRESH BREAD'",
    "Three green apples and two oranges on a wooden table",
    "Portrait of an elderly woman knitting by a window, photorealistic",
    "A lighthouse on a rocky coast during a thunderstorm, oil painting",
    "An isometric illustration of a small home office with a laptop and a plant",
    "A cat wearing a tiny astronaut helmet, studio photo",
    "A hand holding a smartphone showing a weather app, close-up",
]

TTS_PASSAGES = [
    "The meeting moved to Thursday, March 12th, at 3:30 in the afternoon.",
    "Please call Dr. Alvarez at 555-0142 before the end of the day.",
    "GAIA runs language models locally on AMD Ryzen AI processors, using the NPU "
    "and integrated GPU together.",
    "It was a quiet evening. The rain had stopped, the streets shone under the lamps, "
    "and somewhere a dog barked twice before settling down again.",
    "Quarterly revenue rose 14.5 percent to 2.3 billion dollars, while operating "
    "costs fell by 120 million.",
]

LOCAL = {
    "image": "SDXL-Turbo",
    "tts": "kokoro-v1",
    "asr": "Whisper-Large-v3-Turbo",
    "embed": "user.embeddinggemma-300m-GGUF",
}
VENICE_DEFAULTS = {
    "image": [
        "z-image-turbo",
        "chroma",
        "venice-sd35",
        "krea-2-turbo",
        "hunyuan-image-v3",
    ],
    "tts": [
        "tts-kokoro",
        "tts-qwen3-1-7b",
        "tts-chatterbox-hd",
        "tts-orpheus",
        "tts-xai-v1",
    ],
    "asr": ["openai/whisper-large-v3", "nvidia/parakeet-tdt-0.6b-v3", "stt-xai-v1"],
    "embed": [
        "text-embedding-qwen3-0-6b",
        "text-embedding-qwen3-8b",
        "text-embedding-bge-m3",
    ],
}
VENICE_TYPES = {"image": "image", "tts": "tts", "asr": "asr", "embed": "embedding"}
# The transcriber that scores TTS intelligibility: one fixed local model for every voice.
ROUND_TRIP_ASR = LOCAL["asr"]


@dataclass
class Target:
    side: str  # "local" or "venice"
    model: str
    base_url: str
    key: Optional[str]

    @property
    def label(self) -> str:
        return f"{self.side}:{self.model}"

    def headers(self) -> Dict[str, str]:
        return {"Authorization": f"Bearer {self.key}"} if self.key else {}


def venice_key() -> str:
    key = os.environ.get("VENICE_API_KEY")
    if not key:
        sys.exit(
            "VENICE_API_KEY is not set. Export it in this shell (never paste it into a "
            "file or chat), or pass --local-only to measure only the local side."
        )
    return key


def targets(kind: str, args) -> List[Target]:
    out = []
    if not args.cloud_only:
        out.append(
            Target("local", LOCAL[kind], LOCAL_URL, os.environ.get("LEMONADE_API_KEY"))
        )
    if not args.local_only:
        key = venice_key()
        for m in args.models or VENICE_DEFAULTS[kind]:
            out.append(Target("venice", m, VENICE_URL, key))
    return out


def venice_specs(kind: str) -> Dict[str, dict]:
    r = requests.get(
        f"{VENICE_URL}/models", params={"type": VENICE_TYPES[kind]}, timeout=30
    )
    r.raise_for_status()
    return {m["id"]: m["model_spec"] for m in r.json()["data"]}


def check_private(kind: str, ts: List[Target], specs: Dict[str, dict]) -> None:
    for t in ts:
        if t.side != "venice":
            continue
        if t.model not in specs:
            sys.exit(
                f"Venice lists no {kind} model {t.model!r}; see GET /models?type={VENICE_TYPES[kind]}."
            )
        if specs[t.model].get("privacy") != "private":
            print(f"note: {t.model} is {specs[t.model].get('privacy')}, not private")


#: Times a request is resent after HTTP 429; 0 unless --rate-limit-retries asks.
RATE_LIMIT_RETRIES = 0


def post(t: Target, path: str, timeout: float, **kw) -> requests.Response:
    for attempt in range(RATE_LIMIT_RETRIES + 1):
        r = requests.post(
            f"{t.base_url}{path}", headers=t.headers(), timeout=timeout, **kw
        )
        if r.status_code != 429 or attempt == RATE_LIMIT_RETRIES:
            break
        wait = float(r.headers.get("Retry-After") or 15)
        print(
            f"{t.label}: rate limited, waiting {wait:.0f}s ({attempt + 1}/{RATE_LIMIT_RETRIES})"
        )
        time.sleep(wait)
    if r.status_code != 200:
        raise RuntimeError(f"{t.label} {path} -> HTTP {r.status_code}: {r.text[:300]}")
    return r


# ── word error rate ─────────────────────────────────────────────────────────


def words(text: str) -> List[str]:
    return re.sub(r"[^a-z0-9' ]+", " ", text.lower().replace("-", " ")).split()


def wer(ref: str, hyp: str) -> float:
    r, h = words(ref), words(hyp)
    prev = list(range(len(h) + 1))
    for i, rw in enumerate(r, 1):
        cur = [i] + [0] * len(h)
        for j, hw in enumerate(h, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (rw != hw))
        prev = cur
    return prev[-1] / max(len(r), 1)


def transcribe(t: Target, audio: bytes, name: str, mime: str) -> dict:
    fmt = "verbose_json" if t.side == "local" else "json"
    r = post(
        t,
        "/audio/transcriptions",
        600,
        files={"file": (name, audio, mime)},
        data={"model": t.model, "response_format": fmt, "language": "en"},
    )
    return r.json()


# ── image ───────────────────────────────────────────────────────────────────


def image_price(spec: dict) -> Optional[float]:
    p = spec.get("pricing", {})
    if "generation" in p:
        return p["generation"]["usd"]
    if "resolutions" in p:
        return p["resolutions"].get("1K", next(iter(p["resolutions"].values())))["usd"]
    return None


def run_image(args, out: Path) -> List[dict]:
    ts = targets("image", args)
    specs = venice_specs("image") if not args.local_only else {}
    check_private("image", ts, specs)
    rows = []
    for t in ts:
        for i, prompt in enumerate(IMAGE_PROMPTS):
            if t.side == "local":
                body = {
                    "model": t.model,
                    "prompt": prompt,
                    "n": 1,
                    "size": "512x512",
                    "steps": 4,
                    "cfg_scale": 1.0,
                    "seed": 42 + i,
                    "response_format": "b64_json",
                }
            else:
                body = {
                    "model": t.model,
                    "prompt": prompt,
                    "n": 1,
                    "size": "1024x1024",
                    "response_format": "b64_json",
                    "output_format": "png",
                }
            t0 = time.perf_counter()
            r = post(t, "/images/generations", 900, json=body)
            dt = time.perf_counter() - t0
            png = base64.b64decode(r.json()["data"][0]["b64_json"])
            f = out / "image" / f"{t.side}_{t.model.replace('/', '_')}_{i}.png"
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(png)
            blurred = r.headers.get("x-venice-is-blurred")
            rows.append(
                {
                    "target": t.label,
                    "prompt": i,
                    "seconds": round(dt, 2),
                    "bytes": len(png),
                    "blurred": blurred,
                    "file": f.name,
                }
            )
            print(
                f"{t.label:40} #{i} {dt:6.1f}s{' BLURRED' if blurred == 'true' else ''}"
            )
    write_gallery(out / "image")
    summary = []
    for t in ts:
        mine = [r for r in rows if r["target"] == t.label]
        secs = [r["seconds"] for r in mine]
        summary.append(
            {
                "target": t.label,
                "median_s": round(statistics.median(secs), 2),
                "first_s": secs[0],
                "usd_per_image": (
                    0.0 if t.side == "local" else image_price(specs[t.model])
                ),
                "blurred": sum(r["blurred"] == "true" for r in mine),
            }
        )
    return summary


def write_gallery(folder: Path) -> None:
    """A blind gallery of every image in ``folder``, from this run and earlier ones.

    Columns are shuffled per prompt; the labels are in a separate key file.
    """
    rng = random.Random(7)
    key, rows = {}, []
    for i, prompt in enumerate(IMAGE_PROMPTS):
        mine = sorted(
            (i, ":".join(f.stem.rsplit("_", 1)[0].split("_", 1)), f.name)
            for f in folder.glob(f"*_{i}.png")
        )
        rng.shuffle(mine)
        tds = []
        for n, (_, label, name) in enumerate(mine):
            tag = f"{i}{chr(65 + n)}"
            key[tag] = label
            tds.append(f"<td><img src='{name}' width=320><br>{tag}</td>")
        rows.append(
            f"<tr><th colspan=99>{i}: {html.escape(prompt)}</th></tr><tr>{''.join(tds)}</tr>"
        )
    (folder / "gallery.html").write_text(
        f"<table>{''.join(rows)}</table>", encoding="utf-8"
    )
    (folder / "gallery_key.json").write_text(
        json.dumps(key, indent=1), encoding="utf-8"
    )


# ── text-to-speech ──────────────────────────────────────────────────────────


def run_tts(args, out: Path) -> List[dict]:
    ts = targets("tts", args)
    specs = venice_specs("tts")
    check_private("tts", ts, specs)
    judge = Target(
        "local", ROUND_TRIP_ASR, LOCAL_URL, os.environ.get("LEMONADE_API_KEY")
    )
    summary = []
    for t in ts:
        if t.side == "local":
            voice, fmt, price = "af_bella", "mp3", 0.0
        else:
            s = specs[t.model]
            voice = "af_bella" if "af_bella" in s.get("voices", []) else s["voices"][0]
            fmt = (
                "mp3"
                if "mp3" in s.get("supported_formats", ["mp3"])
                else s["default_format"]
            )
            price = s["pricing"]["input"]["usd"] / 1e6
        secs, wers, audio_s, chars = [], [], [], 0
        for i, text in enumerate(TTS_PASSAGES):
            t0 = time.perf_counter()
            r = post(
                t,
                "/audio/speech",
                300,
                json={
                    "model": t.model,
                    "input": text,
                    "voice": voice,
                    "speed": 1.0,
                    "response_format": fmt,
                },
            )
            dt = time.perf_counter() - t0
            f = out / "tts" / f"{t.side}_{t.model.replace('/', '_')}_{i}.{fmt}"
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(r.content)
            heard = transcribe(
                judge, r.content, f.name, f"audio/{'mpeg' if fmt == 'mp3' else fmt}"
            )
            secs.append(dt)
            wers.append(wer(text, heard["text"]))
            audio_s.append(heard.get("duration") or 0)
            chars += len(text)
            print(
                f"{t.label:40} #{i} {dt:6.2f}s WER {wers[-1]:.2f}  “{heard['text'][:60]}”"
            )
        summary.append(
            {
                "target": t.label,
                "voice": voice,
                "median_s": round(statistics.median(secs), 2),
                "rtf": round(sum(secs) / max(sum(audio_s), 1e-6), 3),
                "round_trip_wer": round(statistics.mean(wers), 3),
                "usd_per_1k_chars": round(price * 1000, 5),
                "chars": chars,
            }
        )
    return summary


# ── speech-to-text ──────────────────────────────────────────────────────────


def audio_seconds(path: Path) -> float:
    """Length of a WAV or FLAC file from its header, independent of any transcriber."""
    suffix = path.suffix.lower()
    if suffix == ".wav":
        with wave.open(str(path)) as w:
            return w.getnframes() / w.getframerate()
    if suffix == ".flac":
        head = path.read_bytes()[:42]
        if head[:4] != b"fLaC" or head[4] & 0x7F != 0:
            raise ValueError(f"{path}: no FLAC STREAMINFO block at the start")
        info = int.from_bytes(head[18:26], "big")
        rate, samples = info >> 44, info & ((1 << 36) - 1)
        return samples / rate
    raise ValueError(f"{path}: only .wav and .flac clips are supported")


def run_asr(args, out: Path) -> List[dict]:
    clips = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    base = Path(args.manifest).resolve().parent
    ts = targets("asr", args)
    specs = venice_specs("asr") if not args.local_only else {}
    check_private("asr", ts, specs)
    summary, hyps = [], {}
    for t in ts:
        secs, audio_s, errs, ref_words = [], [], 0.0, 0
        for c in clips:
            p = (base / c["audio"]).resolve()
            data = p.read_bytes()
            mime = {".wav": "audio/wav", ".flac": "audio/flac", ".mp3": "audio/mpeg"}[
                p.suffix.lower()
            ]
            t0 = time.perf_counter()
            res = transcribe(t, data, p.name, mime)
            dt = time.perf_counter() - t0
            n = len(words(c["text"]))
            errs += wer(c["text"], res["text"]) * n
            ref_words += n
            secs.append(dt)
            audio_s.append(audio_seconds(p))
            hyps.setdefault(t.label, []).append(res["text"])
        price = (
            0.0
            if t.side == "local"
            else specs[t.model]["pricing"]["per_audio_second"]["usd"]
        )
        summary.append(
            {
                "target": t.label,
                "clips": len(clips),
                "wer": round(errs / max(ref_words, 1), 4),
                "rtf": round(sum(secs) / max(sum(audio_s), 1e-6), 3),
                "median_s": round(statistics.median(secs), 2),
                "usd_per_audio_hour": round(price * 3600, 3),
            }
        )
        print(summary[-1])
    side = "local" if args.local_only else "cloud" if args.cloud_only else "all"
    (out / f"asr_hypotheses_{side}.json").write_text(
        json.dumps(hyps, indent=1), encoding="utf-8"
    )
    return summary


# ── embeddings ──────────────────────────────────────────────────────────────


class CloudEmbedder:
    """Stands in for LemonadeClient.embeddings, sending the same body to a cloud endpoint."""

    def __init__(self, target: Target):
        self.target = target
        self.calls = 0
        self.tokens = 0

    def health_check(self) -> dict:
        """What the retrieval report records about the embedder."""
        return {
            "all_models_loaded": [
                {
                    "model_name": self.target.model,
                    "checkpoint": f"{self.target.side}:{self.target.model}",
                    "device": "cloud",
                    "recipe": "cloud",
                }
            ]
        }

    def embeddings(self, input_texts, model=None, timeout=None, **_):
        del model  # always the target's model; the keyword matches LemonadeClient
        r = post(
            self.target,
            "/embeddings",
            timeout or 300,
            json={"model": self.target.model, "input": list(input_texts)},
        )
        body = r.json()
        self.calls += 1
        self.tokens += (body.get("usage") or {}).get("prompt_tokens", 0)
        return body


def run_embed(args, out: Path) -> List[dict]:
    for p in (REPO / "src", REPO / "hub" / "agents" / "gaia" / "python"):
        sys.path.insert(0, str(p))
    from gaia.eval.retrieval import runner  # pylint: disable=import-outside-toplevel
    from gaia.rag.sdk import RAGSDK  # pylint: disable=import-outside-toplevel

    ts = targets("embed", args)
    specs = venice_specs("embed") if not args.local_only else {}
    check_private("embed", ts, specs)
    original = RAGSDK._start_embedder  # pylint: disable=protected-access
    summary = []
    for t in ts:
        embedder = None
        if t.side == "venice":
            embedder = CloudEmbedder(t)

            def start(self, _e=embedder):
                self.embedder = _e
                self.llm_client = _e

            RAGSDK._start_embedder = start  # pylint: disable=protected-access
        else:
            RAGSDK._start_embedder = original  # pylint: disable=protected-access
        run_out = (
            out
            / "embed"
            / args.datasets[0]
            / t.label.replace(":", "_").replace("/", "_")
        )
        opts = runner.RunOptions(
            suite=runner.SUITES["pr"],
            out_dir=run_out,
            datasets=args.datasets,
            run_hard_cases=False,
            offline=args.datasets == ["repo_docs"],
            rag_overrides={"embedding_model": t.model},
        )
        t0 = time.perf_counter()
        results = runner.run(opts)
        dt = time.perf_counter() - t0
        if opts.errors:
            raise RuntimeError(
                f"{t.label}: retrieval run reported errors: {opts.errors}"
            )
        (run_out / "report.md").write_text(
            runner.render_markdown(results), encoding="utf-8"
        )
        s = results["datasets"][0]["summary"]  # one dataset per run
        price = 0.0 if t.side == "local" else specs[t.model]["pricing"]["input"]["usd"]
        summary.append(
            {
                "target": t.label,
                "questions": s["questions"],
                "recall@1": s.get("sdk", {}).get("recall@1"),
                "recall@5": s.get("sdk", {}).get("recall@5"),
                "mrr": s.get("sdk", {}).get("mrr"),
                "agent_recall": s.get("agent", {}).get("recall@returned"),
                "query_p95_ms": s.get("sdk_latency", {}).get("p95_ms"),
                "run_s": round(dt, 1),
                "tokens": embedder.tokens if embedder else None,
                "usd": round(embedder.tokens * price / 1e6, 5) if embedder else 0.0,
            }
        )
        print(summary[-1])
    RAGSDK._start_embedder = original  # pylint: disable=protected-access
    return summary


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("kind", choices=["image", "tts", "asr", "embed"])
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument(
        "--models", nargs="+", help="Venice model ids (default: the private candidates)"
    )
    ap.add_argument(
        "--datasets",
        nargs=1,
        default=["repo_docs"],
        help="embed: one `gaia eval retrieval` dataset (repo_docs is offline)",
    )
    ap.add_argument(
        "--rate-limit-retries",
        type=int,
        default=0,
        help="resend a request this many times after HTTP 429, waiting Retry-After",
    )
    ap.add_argument(
        "--manifest", help="asr: JSON list of {audio, text}, paths relative to the file"
    )
    side = ap.add_mutually_exclusive_group()
    side.add_argument("--local-only", action="store_true")
    side.add_argument("--cloud-only", action="store_true")
    args = ap.parse_args()
    if args.kind == "asr" and not args.manifest:
        ap.error("asr needs --manifest")
    global RATE_LIMIT_RETRIES  # pylint: disable=global-statement
    RATE_LIMIT_RETRIES = args.rate_limit_retries
    args.out.mkdir(parents=True, exist_ok=True)
    summary = {"image": run_image, "tts": run_tts, "asr": run_asr, "embed": run_embed}[
        args.kind
    ](args, args.out)
    side = "local" if args.local_only else "cloud" if args.cloud_only else "all"
    tag = f"{args.kind}_{args.datasets[0]}" if args.kind == "embed" else args.kind
    (args.out / f"{tag}_{side}_summary.json").write_text(
        json.dumps(summary, indent=1), encoding="utf-8"
    )
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
