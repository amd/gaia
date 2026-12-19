# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
#
# Settings for every util/finetune script, plus the few helpers they share.
# Sourced, never run: each script calls `ft_require` for the variables it needs.
# usage: . "$(dirname "$0")/../env.sh"

FT_HOME="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
: "${FT_REPO_ROOT:=$(cd "$FT_HOME/../.." && pwd)}"
: "${FT_WORK:=$HOME/.cache/gaia-finetune}"
: "${FT_PYTHON:=python}"
: "${FT_RUNPOD_PYTHON:=$FT_PYTHON}"
: "${FT_GAIA_CHECKOUT:=$FT_REPO_ROOT}"
: "${FT_LEMONADE_URL:=http://127.0.0.1:13305}"
: "${FT_LEMOND_DIR:=}"
: "${FT_RECORD_PORT:=13397}"
: "${FT_FAKE_PC_PORT:=13398}"
: "${FT_EVAL_UI_PORT:=4211}"
: "${FT_RECORD_UI_PORT:=4212}"
: "${FT_FAKE_RAM_GB:=8}"
: "${FT_FAKE_CARVE_OUT_GB:=2}"
: "${FT_HIDE_MODEL:=Gemma-4-E4B-it-GGUF}"
: "${FT_MIN_FREE_GB:=8}"
: "${FT_STUDENT:=Qwen3.5-2B-GGUF}"
: "${FT_TEACHER:=}"
: "${FT_TEACHER_URL:=}"
: "${FT_HANDOFF:=}"
: "${FT_STUCK:=25}"
: "${FT_STUCK_ON:=guard,cap}"
: "${FT_STUCK_MINUTES:=15}"
: "${FT_CTX:=65536}"
: "${FT_GAIACPP:=$(command -v gaiacpp 2>/dev/null || true)}"
: "${FT_CLAUDE_EXE:=$(command -v claude 2>/dev/null || true)}"
: "${FT_PERF_CALLS:=}"
: "${FT_APE_DIR:=}"
: "${FT_APE_EXTRA:=}"
: "${FT_SSH_KEY:=$HOME/.ssh/runpod_gaia_ft}"
export FT_HOME FT_REPO_ROOT FT_WORK FT_PYTHON FT_RUNPOD_PYTHON FT_GAIA_CHECKOUT \
  FT_LEMONADE_URL FT_LEMOND_DIR FT_RECORD_PORT FT_FAKE_PC_PORT FT_EVAL_UI_PORT \
  FT_RECORD_UI_PORT FT_FAKE_RAM_GB FT_FAKE_CARVE_OUT_GB FT_HIDE_MODEL FT_MIN_FREE_GB \
  FT_STUDENT FT_TEACHER FT_TEACHER_URL FT_HANDOFF FT_STUCK FT_STUCK_ON FT_STUCK_MINUTES FT_CTX \
  FT_GAIACPP FT_CLAUDE_EXE FT_PERF_CALLS FT_APE_DIR FT_APE_EXTRA FT_SSH_KEY

# The eval runner shells out to `gaia` and to the `claude` judge by name.
case "$FT_PYTHON" in */*) PATH="$(dirname "$FT_PYTHON"):$PATH" ;; esac
if [ -n "$FT_CLAUDE_EXE" ]; then PATH="$(dirname "$FT_CLAUDE_EXE"):$PATH"; fi
export PATH

ft_require() {
  local v missing=0
  for v in "$@"; do
    if [ -z "${!v:-}" ]; then
      echo "ERROR: $v is not set. See util/finetune/README.md, section Settings." >&2
      missing=1
    fi
  done
  [ "$missing" = 0 ] || exit 2
}

# A path Windows programs accept (C:/...) under Git Bash, unchanged elsewhere.
ft_path() {
  if command -v cygpath >/dev/null 2>&1; then cygpath -m "$1"; else printf '%s\n' "$1"; fi
}

ft_lemond_log() { echo "$FT_LEMOND_DIR/lemond.log"; }

# FT_LEMOND_DIR must be set and hold Lemonade's log and recipe options.
ft_require_lemond() {
  ft_require FT_LEMOND_DIR
  local f
  for f in "$FT_LEMOND_DIR/lemond.log" "$FT_LEMOND_DIR/config/recipe_options.json"; do
    [ -f "$f" ] || { echo "ERROR: $f not found; is FT_LEMOND_DIR the Lemonade dir?" >&2; exit 2; }
  done
}

# Start fake_pc_proxy.py on FT_FAKE_PC_PORT unless one already answers there.
ft_fake_pc_proxy() {
  local log=$1
  if ! curl -sf -m 5 "http://127.0.0.1:$FT_FAKE_PC_PORT/api/v1/health" >/dev/null; then
    "$FT_PYTHON" -u "$FT_HOME/evaluate/fake_pc_proxy.py" --listen "$FT_FAKE_PC_PORT" \
      --upstream "$FT_LEMONADE_URL" --ram "$FT_FAKE_RAM_GB" --carve-out "$FT_FAKE_CARVE_OUT_GB" \
      --hide "$FT_HIDE_MODEL" > "$log" 2>&1 &
    sleep 4
  fi
}

# "on", "off" or "none": whether the student's running llama-server was started with --lora.
# Lemonade restarts a crashed llama-server on its own, so check after a run, not only before.
ft_adapter_state() {
  powershell -NoProfile -Command "\$p = Get-CimInstance Win32_Process -Filter \"Name='llama-server.exe'\" | Where-Object { \$_.CommandLine -match [regex]::Escape('${FT_STUDENT%-GGUF}') }; if (-not \$p) { 'none' } elseif (\$p.CommandLine -match '--lora') { 'on' } else { 'off' }" | tr -d '\r'
}

# Put condition COND (base, or an adapter .gguf) on the student, reload it, and print the
# `--lora` llama-server got; the /load reply goes to LOAD_JSON. Fails (status 3) when an
# adapter was asked for and did not load, so call it as `x=$(ft_load_condition ...) || exit 3`.
# usage: ft_load_condition COND [LOAD_JSON]
ft_load_condition() {
  local cond=$1 load_json=${2:-/dev/null} mark lora
  if [ "$cond" = base ]; then
    "$FT_PYTHON" "$FT_HOME/evaluate/lora_toggle.py" off >/dev/null || exit 3
  else
    "$FT_PYTHON" "$FT_HOME/evaluate/lora_toggle.py" on "$cond" >/dev/null || exit 3
  fi
  curl -s -m 60 -X POST "$FT_LEMONADE_URL/api/v1/unload" -H 'Content-Type: application/json' \
    -d "{\"model_name\":\"$FT_STUDENT\"}" >/dev/null
  mark=$(wc -l < "$(ft_lemond_log)")
  curl -s -m 600 -X POST "$FT_LEMONADE_URL/api/v1/load" -H 'Content-Type: application/json' \
    -d "$("$FT_PYTHON" "$FT_HOME/evaluate/lora_toggle.py" load-body --ctx "$FT_CTX")" > "$load_json"
  lora=$(tail -n +$((mark + 1)) "$(ft_lemond_log)" | grep -o "\-\-lora [^ ]*" | head -1)
  if [ "$cond" != base ] && [ -z "$lora" ]; then
    echo "ABORT: $cond loaded without --lora; see $(ft_lemond_log)" >&2
    exit 3
  fi
  echo "$lora"
}
