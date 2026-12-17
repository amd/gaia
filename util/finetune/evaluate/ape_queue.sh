#!/usr/bin/env bash
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
#
# ai-pc-evals on gaiacpp for several adapter conditions, one after another. Aborts if an
# adapter fails to load. Uses the local GPU: run it under hold_lock.py.
# usage: bash ape_queue.sh ROUND "SUITE [SUITE ...]" base|ADAPTER.gguf [...]
#   output: $FT_WORK/ape/apeROUND-NAME/
set -u
. "$(dirname "$0")/../env.sh"
ft_require_lemond
[ $# -ge 3 ] || { echo "usage: bash ape_queue.sh ROUND \"SUITES\" base|ADAPTER.gguf [...]" >&2; exit 2; }
R=$1; SUITES=$2; shift 2
for cond in "$@"; do
  if [ "$cond" = base ]; then name=base; else name=$(basename "$(dirname "$cond")"); fi
  mark=$(wc -l < "$(ft_lemond_log)")
  ft_load_condition "$cond" >/dev/null || exit 3
  # shellcheck disable=SC2086  # SUITES is a word list
  bash "$FT_HOME/evaluate/run_ape.sh" "ape$R-$name" $SUITES
  n=$(tail -n +$((mark + 1)) "$(ft_lemond_log)" | grep -c "Loading model: $FT_STUDENT")
  echo "$name: $FT_STUDENT loads during run = $n (1 expected)"
  state=$(ft_adapter_state)
  echo "$name: adapter at end of run = $state"
  if [ "$cond" != base ] && [ "$state" != on ]; then
    echo "ABORT: $name finished without its adapter loaded; part of this run scored the base model" >&2
    exit 3
  fi
done
"$FT_PYTHON" "$FT_HOME/evaluate/lora_toggle.py" off >/dev/null
