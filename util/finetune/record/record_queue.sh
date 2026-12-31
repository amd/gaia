#!/usr/bin/env bash
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
#
# Record teacher trajectories on held-out train_* scenarios: GAIA (gaiacpp) runs as the
# student on a fake small PC, record_proxy.py answers its chat calls with FT_TEACHER, and
# the eval judge scores each turn. One proxy and one calls file per round; aborts if any
# local model other than the embedder loads, since the student must never touch the GPU.
# With FT_HANDOFF set (e.g. 1,2,4,7,999,999) the untuned student loads and answers each
# turn's first k replies before the teacher takes over, so the student may load too.
# Windows (Git Bash) only: it reads free RAM and stops the proxy through PowerShell.
# usage: bash record_queue.sh ROUND [CATEGORY ...]
#   output: $FT_WORK/traj/rROUND.calls.jsonl and rROUND.scorecards.txt
set -u
. "$(dirname "$0")/../env.sh"
ft_require FT_TEACHER FT_GAIACPP FT_CLAUDE_EXE
ft_require_lemond
[ $# -ge 1 ] || { echo "usage: bash record_queue.sh ROUND [CATEGORY ...]" >&2; exit 2; }
R=$1; shift
CATS="${*:-train_git train_memory train_files train_behavior}"
T=$FT_WORK/traj
mkdir -p "$T"
LOG=$(ft_lemond_log)

kill_proxy() {
  powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { \$_.CommandLine -match 'record_proxy.py' } | ForEach-Object { Stop-Process -Id \$_.ProcessId -Force }"
  sleep 2
}
free_gb() { powershell -NoProfile -Command "[math]::Round((Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory/1MB,1)"; }
# A cloud teacher (provider.accounts/...) also logs loads under its provider name.
CLOUD=$FT_TEACHER
case "$FT_TEACHER" in *.*/*) CLOUD=${FT_TEACHER%%.*} ;; esac
ALLOWED=(-e embeddinggemma -e "$FT_TEACHER" -e "$CLOUD")
if [ -n "$FT_HANDOFF" ]; then
  ALLOWED+=(-e "$FT_STUDENT")
  ft_load_condition base > /dev/null || exit 3
fi
local_loads() {
  tail -n +$((MARK + 1)) "$LOG" | grep "Ensuring model loaded\|Loading model" \
    | grep -v -F "${ALLOWED[@]}"
}

kill_proxy
"$FT_PYTHON" -u "$FT_HOME/record/record_proxy.py" --listen "$FT_RECORD_PORT" --upstream "$FT_LEMONADE_URL" \
  --record "$T/r$R.calls.jsonl" --tag "r$R" --student "$FT_STUDENT" --teacher "$FT_TEACHER" \
  ${FT_TEACHER_URL:+--teacher-url "$FT_TEACHER_URL"} ${FT_HANDOFF:+--handoff "$FT_HANDOFF"} --ctx "$FT_CTX" --ram "$FT_FAKE_RAM_GB" --carve-out "$FT_FAKE_CARVE_OUT_GB" > "$T/r$R.proxy.log" 2>&1 &
sleep 4
MARK=$(wc -l < "$LOG")
for cat in $CATS; do
  while [ "$(free_gb | cut -d. -f1)" -lt "$FT_MIN_FREE_GB" ]; do
    echo "PAUSED: free RAM $(free_gb) GB < $FT_MIN_FREE_GB GB $(date)"; sleep 120
  done
  echo "r$R $cat START $(date) free RAM $(free_gb) GB"
  (cd "$FT_GAIA_CHECKOUT" && LEMONADE_BASE_URL="http://127.0.0.1:$FT_RECORD_PORT" "$FT_PYTHON" -u util/run_eval_lane.py \
     --category "$cat" --agent-model "$FT_STUDENT" --harness gaiacpp --harness-binary "$(ft_path "$FT_GAIACPP")" \
     --port "$FT_RECORD_UI_PORT" --out "$(ft_path "$T/r$R-$cat")") > "$T/r$R-$cat.log" 2>&1
  echo "r$R $cat EXIT $? $(date) $(grep -o 'Results: [^ ]* passed' "$T/r$R-$cat.log" | tail -1)"
  grep -o 'Output: .*eval-[0-9-]*' "$T/r$R-$cat.log" | tail -1 | sed 's/Output: //' >> "$T/r$R.scorecards.txt"
  if [ -n "$(local_loads)" ]; then echo "ABORT: a local model loaded: $(local_loads | head -2)"; kill_proxy; exit 3; fi
done
kill_proxy
echo "ROUND_${R}_DONE $(date)"
