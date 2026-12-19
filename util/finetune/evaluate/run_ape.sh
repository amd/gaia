#!/usr/bin/env bash
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
#
# ai-pc-evals on the student as GAIA ships it on a small PC: gaiacpp, through the fake
# small-PC proxy in front of FT_LEMONADE_URL, with GAIA imported from FT_GAIA_CHECKOUT.
# Runs whatever LoRA lora_toggle.py last set (ape_queue.sh sets it per condition).
# Uses the local GPU: run it under hold_lock.py. One suite at a time. FT_APE_EXTRA adds
# run_eval.py arguments, e.g. --no-grade while the judge's login is down.
# usage: bash run_ape.sh LABEL SUITE [SUITE ...]
#   output: $FT_WORK/ape/LABEL/ (logs) and $FT_WORK/ape/LABEL/runs/SUITE (ai-pc-evals runs)
set -u
. "$(dirname "$0")/../env.sh"
ft_require FT_APE_DIR FT_GAIACPP FT_CLAUDE_EXE
[ $# -ge 2 ] || { echo "usage: bash run_ape.sh LABEL SUITE [SUITE ...]" >&2; exit 2; }
LABEL=$1; shift
if [ -z "${FT_APE_PYTHON:-}" ]; then
  FT_APE_PYTHON=$FT_APE_DIR/venv/Scripts/python.exe
  [ -x "$FT_APE_PYTHON" ] || FT_APE_PYTHON=$FT_APE_DIR/venv/bin/python
fi
[ -x "$FT_APE_PYTHON" ] || { echo "ERROR: no ai-pc-evals venv python; set FT_APE_PYTHON" >&2; exit 2; }
OUT=$FT_WORK/ape/$LABEL
mkdir -p "$OUT"
SEP=:; command -v cygpath >/dev/null 2>&1 && SEP=';'
export PYTHONPATH="$(ft_path "$FT_GAIA_CHECKOUT/src")$SEP$(ft_path "$FT_GAIA_CHECKOUT/hub/agents/gaia/python")"
export KW_LOCAL_BASE_URL=http://127.0.0.1:$FT_FAKE_PC_PORT/api/v1
export GAIACPP_EXE=$(ft_path "$FT_GAIACPP")
export KW_GAIA_PYTHON=$(ft_path "$(command -v "$FT_PYTHON")")
export CLAUDE_EXE=$(ft_path "$FT_CLAUDE_EXE")
ft_fake_pc_proxy "$OUT/proxy.log"
gaia --version > "$OUT/gaia-version.txt" 2>&1
"$FT_PYTHON" -c "import gaia, os, sys
f = os.path.normcase(os.path.abspath(gaia.__file__))
print(gaia.__file__)
sys.exit(0 if f.startswith(os.path.normcase(os.path.abspath(sys.argv[1]))) else 3)" \
  "$(ft_path "$FT_GAIA_CHECKOUT")" >> "$OUT/gaia-version.txt" 2>&1 \
  || { echo "gaia does not import from $FT_GAIA_CHECKOUT; see $OUT/gaia-version.txt"; exit 3; }
"$FT_PYTHON" "$FT_HOME/evaluate/lora_toggle.py" show > "$OUT/llamacpp-args.txt" || exit 3
cd "$FT_APE_DIR" || exit 2
for suite in "$@"; do
  echo "$LABEL $suite START $(date)"
  # shellcheck disable=SC2086  # FT_APE_EXTRA is a word list
  "$FT_APE_PYTHON" tools/run_eval.py --agent gaiacpp --model "$FT_STUDENT" --suite "$suite" \
    --telemetry --no-preflight $FT_APE_EXTRA --out "$(ft_path "$OUT/runs/$suite")" > "$OUT/$suite.log" 2>&1
  echo "$LABEL $suite EXIT $? $(date) $(grep -o '[0-9]*/[0-9]* passed' "$OUT/$suite.log" | tail -1)"
done
