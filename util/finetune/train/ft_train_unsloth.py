# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""LoRA on the shipped Qwen3.5-2B GGUF with Unsloth's GGUF training; loss on each row's reply only.

Trains on the exact file Lemonade serves (Qwen3.5-2B-Q4_K_M.gguf), which stays packed
and frozen, and writes a GGUF LoRA that llama-server loads with --lora next to it.
Runs on the pod (run_pod.sh). Needs: unsloth, unsloth_zoo, gguf>=0.17.0,
transformers>=5.18, trl, datasets.

DATA is traj_to_sft.py output: {"messages", "tools", "enable_thinking"} per row.
usage: ft_train_unsloth.py DATA.jsonl GGUF OUT_DIR [--epochs 2] [--lr 1e-4] [--rank 16]
       [--max-len 32768]
"""

import argparse
import json

TARGETS = [
    "q_proj",
    "k_proj",
    "v_proj",
    "o_proj",
    "gate_proj",
    "up_proj",
    "down_proj",
    "in_proj_qkv",  # Qwen3.5 gated delta-net layers
    "in_proj_z",
    "out_proj",
]


def rows(path, tok, max_len):
    """Prompt = history rendered as GAIA rendered it for that call; completion = the reply."""
    with open(path, encoding="utf-8") as f:
        for line in f:
            row = json.loads(line)
            kw = dict(
                tools=row["tools"] or None,
                tokenize=False,
                enable_thinking=bool(row.get("enable_thinking")),
            )
            prompt = tok.apply_chat_template(
                row["messages"][:-1], add_generation_prompt=True, **kw
            )
            full = tok.apply_chat_template(row["messages"], **kw)
            if not full.startswith(prompt):
                raise ValueError(
                    "template renders the history differently inside the full turn "
                    f"({row.get('scenario')})"
                )
            n = len(tok(full, add_special_tokens=False)["input_ids"])
            if n > max_len:
                raise ValueError(
                    f"example of {n} tokens exceeds --max-len {max_len} ({row.get('scenario')})"
                )
            yield {"prompt": prompt, "completion": full[len(prompt) :]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("data")
    ap.add_argument(
        "gguf", help="path to Qwen3.5-2B-Q4_K_M.gguf, the file Lemonade serves"
    )
    ap.add_argument("out")
    ap.add_argument("--epochs", type=int, default=2)
    ap.add_argument("--lr", type=float, default=1e-4)
    ap.add_argument("--rank", type=int, default=16)
    ap.add_argument("--max-len", type=int, default=32768)
    a = ap.parse_args()

    # isort: off
    from unsloth import FastLanguageModel  # must import before trl/transformers
    from datasets import Dataset
    from trl import SFTConfig, SFTTrainer

    # isort: on

    model, tok = FastLanguageModel.from_pretrained(
        model_name="unsloth/Qwen3.5-2B-GGUF",
        gguf_file=a.gguf,
        gguf_packed=True,
        revision="f6d5376be1edb4d416d56da11e5397a961aca8ae",
        offload_layers="auto",
        max_seq_length=a.max_len,
    )
    model = FastLanguageModel.get_peft_model(
        model,
        r=a.rank,
        lora_alpha=2 * a.rank,
        lora_dropout=0,
        bias="none",
        target_modules=TARGETS,
        use_gradient_checkpointing="unsloth",
        random_state=3407,
    )
    ds = Dataset.from_list(list(rows(a.data, tok, a.max_len)))
    print(f"{len(ds)} training rows", flush=True)
    trainer = SFTTrainer(
        model=model,
        tokenizer=tok,
        train_dataset=ds,
        args=SFTConfig(
            max_seq_length=a.max_len,
            packing=False,
            completion_only_loss=True,
            per_device_train_batch_size=1,
            gradient_accumulation_steps=8,
            num_train_epochs=a.epochs,
            learning_rate=a.lr,
            lr_scheduler_type="cosine",
            warmup_ratio=0.05,
            logging_steps=5,
            save_strategy="no",
            output_dir=a.out,
            report_to="none",
            seed=3407,
        ),
    )
    trainer.train()
    model.save_pretrained(a.out + "/adapter")
    model.save_pretrained_gguf(
        a.out + "/lora_gguf", tok, save_method="lora", quantization_method="q8_0"
    )


if __name__ == "__main__":
    main()
