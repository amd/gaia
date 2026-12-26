#!/usr/bin/env bash
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
#
# Base vs tuned student on gaiacpp, on the fake small PC: speed/memory probe, then the
# 30-scenario smoke tier, for each condition in turn. Aborts if an adapter fails to load.
# Uses the local GPU: run it under hold_lock.py. Windows (Git Bash): frees the eval UI
# port with netstat/taskkill.
# usage: bash eval_queue.sh ROUND base|ADAPTER.gguf [base|ADAPTER.gguf ...]
#   output: $FT_WORK/eval/qROUND/ (perf.jsonl, logs) and $FT_WORK/eval/smoke/qROUND-NAME/
set -u
. "$(dirname "$0")/../env.sh"
ft_require FT_GAIACPP FT_CLAUDE_EXE FT_PERF_CALLS
ft_require_lemond
[ $# -ge 2 ] || { echo "usage: bash eval_queue.sh ROUND base|ADAPTER.gguf [...]" >&2; exit 2; }
R=$1; shift
Q=$FT_WORK/eval/q$R
mkdir -p "$Q"
ft_fake_pc_proxy "$Q/proxy.log"
for cond in "$@"; do
  if [ "$cond" = base ]; then name=base; else name=$(basename "$(dirname "$cond")"); fi
  lora=$(ft_load_condition "$cond" "$Q/$name.load.json") || exit 3
  echo "$lora" > "$Q/$name.lora.txt"
  echo "$name START $(date) lora=[$lora]"
  PYTHONIOENCODING=utf-8 "$FT_PYTHON" "$FT_HOME/evaluate/perf_probe.py" --base "$FT_LEMONADE_URL" \
    --model "$FT_STUDENT" --calls "$FT_PERF_CALLS" --label "$name" --out "$Q/perf.jsonl" > "$Q/$name.perf.log" 2>&1
  for p in $(netstat -ano | awk -v port=":$FT_EVAL_UI_PORT" '$2 ~ port"$" && $4 == "LISTENING" {print $5}' | sort -u); do
    taskkill //F //T //PID "$p" >/dev/null 2>&1
  done
  LEMONADE_BASE_URL="http://127.0.0.1:$FT_FAKE_PC_PORT" \
    EXTRA_ARGS="--harness gaiacpp --harness-binary $(ft_path "$FT_GAIACPP")" \
    bash "$FT_HOME/evaluate/smoke_tier.sh" "$FT_STUDENT" "q$R-$name" > "$Q/$name.smoke.log" 2>&1
  echo "$name EXIT $(date) $(grep -o 'Results: [^ ]* passed' "$Q/$name.smoke.log" | tr '\n' ' ')"
done
"$FT_PYTHON" "$FT_HOME/evaluate/lora_toggle.py" off >/dev/null
echo "QUEUE_${R}_DONE $(date)"
