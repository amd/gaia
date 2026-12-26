#!/usr/bin/env bash
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
#
# Held-out stuck-state tasks with no teacher: does the student get itself out? Runs each
# condition (base, or an adapter .gguf) on every task in HELD_DIR with gaiacpp -p, then
# aborts if an adapter was lost mid-run. Score with evaluate/stuck_score.py.
# Uses the local GPU: run it under hold_lock.py. A task with a result is skipped.
# usage: bash stuck_test.sh ROUND HELD_DIR base|ADAPTER.gguf [...]
#   output: $FT_WORK/stuck/testROUND-NAME/TASK.{out.json,prompt.md,err}
set -u
. "$(dirname "$0")/../env.sh"
ft_require FT_GAIACPP
ft_require_lemond
[ $# -ge 3 ] || { echo "usage: bash stuck_test.sh ROUND HELD_DIR base|ADAPTER.gguf [...]" >&2; exit 2; }
R=$1; HELD=$2; shift 2
[ -d "$HELD" ] || { echo "ERROR: no held-out tasks dir $HELD" >&2; exit 2; }
for cond in "$@"; do
  if [ "$cond" = base ]; then name=base; else name=$(basename "$(dirname "$cond")"); fi
  ft_load_condition "$cond" >/dev/null || exit 3
  OUT=$FT_WORK/stuck/test$R-$name
  mkdir -p "$OUT"
  OUT=$(cd "$OUT" && pwd)
  for t in $(ls "$HELD"); do
    [ -s "$OUT/$t.out.json" ] && continue
    W=$OUT/$t.work; rm -rf "$W"; cp -r "$HELD/$t/work" "$W"
    WD=$(ft_path "$W")
    sed "s#{workdir}#$WD#" "$HELD/$t/prompt.md" > "$OUT/$t.prompt.md"
    # gaiacpp moves into --cwd before it reads --prompt-file, so pass it absolute.
    "$FT_GAIACPP" -p --prompt-file "$(ft_path "$OUT/$t.prompt.md")" --model "$FT_STUDENT" --cwd "$WD" \
      --output-format json --dangerously-skip-permissions --no-web --no-memory --no-skills \
      --base-url "$FT_LEMONADE_URL/api/v1" --max-minutes "$FT_STUCK_MINUTES" \
      > "$OUT/$t.out.json" 2> "$OUT/$t.err"
    echo "$name $t EXIT $? $(date +%H:%M:%S)"
  done
  state=$(ft_adapter_state)
  echo "$name: adapter at end of run = $state"
  if [ "$cond" != base ] && [ "$state" != on ]; then
    echo "ABORT: $name finished without its adapter loaded; part of this run scored the base model" >&2
    exit 3
  fi
done
"$FT_PYTHON" "$FT_HOME/evaluate/lora_toggle.py" off >/dev/null
