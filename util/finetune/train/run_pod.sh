#!/usr/bin/env bash
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
#
# Runs on the RunPod pod (1 GPU with 48 GB+, CUDA 13), from /workspace/ft; pod_train.sh
# uploads it with harness/ft_train_unsloth.py and train.jsonl (traj_to_sft.py output).
# The Qwen3.5-2B GGUF is fetched at the revision Lemonade serves and hash-checked.
# usage: bash run_pod.sh [extra ft_train_unsloth.py args]
#   output: /workspace/ft/out/run1/lora_gguf
set -euo pipefail
cd /workspace/ft
mkdir -p out logs
[ -d venv ] || python3 -m venv --system-site-packages venv
. venv/bin/activate
if [ ! -s Qwen3.5-2B-Q4_K_M.gguf ]; then
  pip install -q -U huggingface_hub
  hf download unsloth/Qwen3.5-2B-GGUF Qwen3.5-2B-Q4_K_M.gguf \
    --revision f6d5376be1edb4d416d56da11e5397a961aca8ae --local-dir .
fi
echo "aaf42c8b7c3cab2bf3d69c355048d4a0ee9973d48f16c731c0520ee914699223  Qwen3.5-2B-Q4_K_M.gguf" | sha256sum -c -
pip install -q --upgrade unsloth unsloth_zoo "gguf>=0.17.0" "transformers>=5.18"
nvidia-smi --query-gpu=name,memory.total --format=csv
python -u harness/ft_train_unsloth.py train.jsonl Qwen3.5-2B-Q4_K_M.gguf out/run1 "$@" 2>&1 | tee logs/train.log
ls -la out/run1/lora_gguf
echo "DONE: adapter in /workspace/ft/out/run1/lora_gguf"
