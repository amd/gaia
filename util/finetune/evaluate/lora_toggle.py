# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Add or remove a GGUF LoRA on a Lemonade built-in model, or print its /load body.

Edits Lemonade's recipe_options.json, whose llamacpp_args Lemonade passes to
llama-server on the next load; unload the model afterwards so the change takes effect.
The file is --config, else $FT_LEMOND_DIR/config/recipe_options.json; the model is
--model, else $FT_STUDENT.

usage: lora_toggle.py [--config PATH] [--model ID] on ADAPTER.gguf | off | show
       lora_toggle.py [--config PATH] [--model ID] load-body [--ctx 65536]
"""

import argparse
import json
import os
from pathlib import Path


def strip_lora(args):
    out, skip = [], False
    for tok in args.split():
        if skip:
            skip = False
            continue
        if tok == "--lora":
            skip = True
            continue
        out.append(tok)
    return " ".join(out)


def _entry(opts, model):
    key = f"builtin.{model}"
    if key not in opts:
        raise SystemExit(
            f"{key} is not in recipe_options.json; load {model} once in Lemonade first"
        )
    return opts[key]


def set_lora(config: Path, model: str, adapter):
    """Point the model's llamacpp_args at ADAPTER (a path), or at no LoRA (None)."""
    opts = json.loads(config.read_text(encoding="utf-8"))
    entry = _entry(opts, model)
    base = strip_lora(entry["llamacpp_args"])
    if adapter is None:
        entry["llamacpp_args"] = base
    else:
        adapter = Path(adapter).resolve()
        if not adapter.is_file():
            raise SystemExit(f"adapter not found: {adapter}")
        entry["llamacpp_args"] = f"{base} --lora {adapter.as_posix()}"
    config.write_text(json.dumps(opts, indent=2) + "\n", encoding="utf-8")
    return entry["llamacpp_args"]


def load_body(config: Path, model: str, ctx: int):
    """The /api/v1/load body that loads MODEL with its current llamacpp_args."""
    opts = json.loads(config.read_text(encoding="utf-8"))
    return {
        "model_name": model,
        "ctx_size": ctx,
        "llamacpp_args": _entry(opts, model)["llamacpp_args"],
    }


def resolve_config(config):
    if config:
        return Path(config)
    lemond = os.environ.get("FT_LEMOND_DIR")
    if not lemond:
        raise SystemExit(
            "pass --config, or set FT_LEMOND_DIR to the Lemonade dir holding config/"
        )
    return Path(lemond) / "config" / "recipe_options.json"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--config")
    ap.add_argument("--model", default=os.environ.get("FT_STUDENT"))
    ap.add_argument("--ctx", type=int, default=65536)
    ap.add_argument("cmd", choices=["on", "off", "show", "load-body"])
    ap.add_argument("adapter", nargs="?")
    a = ap.parse_args(argv)
    if not a.model:
        raise SystemExit("pass --model, or set FT_STUDENT")
    config = resolve_config(a.config)
    if not config.is_file():
        raise SystemExit(f"no recipe_options.json at {config}")
    if a.cmd == "on":
        if not a.adapter:
            raise SystemExit("on needs the adapter .gguf")
        print(set_lora(config, a.model, a.adapter))
    elif a.cmd == "off":
        print(set_lora(config, a.model, None))
    elif a.cmd == "load-body":
        print(json.dumps(load_body(config, a.model, a.ctx)))
    else:
        opts = json.loads(config.read_text(encoding="utf-8"))
        print(_entry(opts, a.model)["llamacpp_args"])


if __name__ == "__main__":
    main()
