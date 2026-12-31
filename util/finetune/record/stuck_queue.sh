#!/usr/bin/env bash
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
#
# Stuck-state recording on make_stuck_tasks.py tasks: a driver (the untuned student, or an
# adapter) runs each task in gaiacpp -p until it is stuck (FT_STUCK_ON: guard, failed, cap)
# or has given FT_STUCK replies; then FT_TEACHER keeps the run. One record_proxy.py per
# task, so each run's takeover is its own. Loads the student: run it under hold_lock.py.
# A task that already has a result is skipped, so a stopped queue resumes.
# usage: bash stuck_queue.sh ROUND TASKS_DIR base|ADAPTER.gguf [TASK ...]
#   output: $FT_WORK/stuck/ROUND/TASK.{out.json,calls.jsonl,prompt.md,err,proxy.log}
set -u
. "$(dirname "$0")/../env.sh"
ft_require FT_TEACHER FT_GAIACPP
ft_require_lemond
[ $# -ge 3 ] || { echo "usage: bash stuck_queue.sh ROUND TASKS_DIR base|ADAPTER.gguf [TASK ...]" >&2; exit 2; }
R=$1; TD=$2; DRIVER=$3; shift 3
[ -d "$TD" ] || { echo "ERROR: no tasks dir $TD; make it with record/make_stuck_tasks.py" >&2; exit 2; }
OUT=$FT_WORK/stuck/$R
mkdir -p "$OUT"
OUT=$(cd "$OUT" && pwd)
TASKS=${*:-$(ls "$TD")}

lora=$(ft_load_condition "$DRIVER") || exit 3
echo "driver: $DRIVER ${lora:-no adapter}"
for t in $TASKS; do
  [ -s "$OUT/$t.out.json" ] && continue
  W=$OUT/$t.work; rm -rf "$W"; cp -r "$TD/$t/work" "$W"
  WD=$(ft_path "$W")
  sed "s#{workdir}#$WD#" "$TD/$t/prompt.md" > "$OUT/$t.prompt.md"
  rm -f "$OUT/$t.calls.jsonl"
  "$FT_PYTHON" -u "$FT_HOME/record/record_proxy.py" --listen "$FT_RECORD_PORT" --upstream "$FT_LEMONADE_URL" \
    --record "$OUT/$t.calls.jsonl" --tag "$t" --student "$FT_STUDENT" --teacher "$FT_TEACHER" \
    ${FT_TEACHER_URL:+--teacher-url "$FT_TEACHER_URL"} --stuck "$FT_STUCK" --stuck-on "$FT_STUCK_ON" \
    --ctx "$FT_CTX" --ram "$FT_FAKE_RAM_GB" --carve-out "$FT_FAKE_CARVE_OUT_GB" > "$OUT/$t.proxy.log" 2>&1 &
  PP=$!; sleep 3
  kill -0 "$PP" 2>/dev/null || { echo "ABORT: record_proxy.py exited; see $OUT/$t.proxy.log" >&2; exit 3; }
  # gaiacpp moves into --cwd before it reads --prompt-file, so pass it absolute.
  "$FT_GAIACPP" -p --prompt-file "$(ft_path "$OUT/$t.prompt.md")" --model "$FT_STUDENT" --cwd "$WD" \
    --output-format json --dangerously-skip-permissions --no-web --no-memory --no-skills \
    --base-url "http://127.0.0.1:$FT_RECORD_PORT/api/v1" --max-minutes "$FT_STUCK_MINUTES" \
    > "$OUT/$t.out.json" 2> "$OUT/$t.err"
  echo "$t EXIT $? calls $(wc -l < "$OUT/$t.calls.jsonl" 2>/dev/null) $(date +%H:%M:%S)"
  kill "$PP" 2>/dev/null; wait "$PP" 2>/dev/null
  rm -rf "$W"
done
state=$(ft_adapter_state)
echo "driver at end of queue: adapter $state"
TEACHER_API=${FT_TEACHER_URL:-$FT_LEMONADE_URL/api/v1}
# The key reaches curl on stdin, never on the command line.
{ [ -z "${FT_TEACHER_KEY:-}" ] || printf 'header = "Authorization: Bearer %s"\n' "$FT_TEACHER_KEY"; } \
  | curl -s -m 120 -K - -X POST "${TEACHER_API%/}/unload" -H 'Content-Type: application/json' \
      -d "{\"model_name\":\"$FT_TEACHER\"}" >/dev/null
"$FT_PYTHON" "$FT_HOME/evaluate/lora_toggle.py" off >/dev/null
if [ "$DRIVER" != base ] && [ "$state" != on ]; then
  echo "ABORT: the driver lost its adapter mid-queue; some runs were driven by the base model" >&2
  exit 3
fi
echo "STUCK_${R}_DONE $(date)"
