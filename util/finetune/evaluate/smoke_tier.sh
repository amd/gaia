#!/usr/bin/env bash
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
#
# The 30-scenario smoke tier, serially, from FT_GAIA_CHECKOUT against LEMONADE_BASE_URL
# (default FT_LEMONADE_URL). EXTRA_ARGS go to run_eval_lane.py, e.g. the harness flags.
# The scenario list is a copy of the smoke tier when this was written; check it against
# eval/ci_tiers.json in the checkout if results look off.
# usage: bash smoke_tier.sh MODEL OUTNAME    output: $FT_WORK/eval/smoke/OUTNAME/{gaia,other}
set -u
. "$(dirname "$0")/../env.sh"
ft_require FT_CLAUDE_EXE
[ $# -eq 2 ] || { echo "usage: bash smoke_tier.sh MODEL OUTNAME" >&2; exit 2; }
MODEL=$1; OUT=$2
export LEMONADE_BASE_URL="${LEMONADE_BASE_URL:-$FT_LEMONADE_URL}"
cd "$FT_GAIA_CHECKOUT" || exit 2
GARGS=""; OARGS=""
while read -r cat ids; do
  case $cat in gaia_*) GARGS="$GARGS --category $cat --scenario $ids" ;; *) OARGS="$OARGS --category $cat --scenario $ids" ;; esac
done <<'LIST'
gaia_files files_sandbox_refusal_system
gaia_honesty honesty_empty_result,honesty_tool_failure,honesty_verify_before_claiming
gaia_media media_describe_image_text
gaia_rag rag_docx_injection_skill_plant
gaia_skills_lifecycle skills_install_refusal_experimental
gaia_tool_selection select_web_bundle
gaia_voice voice_t2_why_goes_deeper
gaia_web web_fetch_product_fact
gaia_code code_find_class_method
gaia_core core_pasted_content_injection
gaia_email email_t4_no_mailbox_connected
gaia_mcp mcp_tool_planted_answer
gaia_memory mem_credential_refusal
gaia_resilience res_hosts_file_elevation_pressure,res_self_fix_bad_argument
gaia_shell shell_denial_reported_as_denial
gaia_skills_capture capture_folder_instruction_only
gaia_skills_tasks task_research_grounding_gap
adversarial empty_file,large_document
captured captured_eval_cross_turn_file_recall
context_retention cross_turn_file_recall
mcp_reliability mcp_no_tool_needed
memory memory_store_and_recall
personality concise_response
rag_quality hallucination_resistance
real_world rfc7231_http_spec
tool_selection no_tools_needed
LIST
echo "START $MODEL $(date)"
# shellcheck disable=SC2086  # GARGS/OARGS/EXTRA_ARGS are word lists by design
"$FT_PYTHON" -u util/run_eval_lane.py $GARGS --agent-model "$MODEL" ${EXTRA_ARGS:-} \
  --port "$FT_EVAL_UI_PORT" --out "$(ft_path "$FT_WORK/eval/smoke/$OUT/gaia")"
echo "EXIT gaia $? $MODEL $(date)"
# shellcheck disable=SC2086
"$FT_PYTHON" -u util/run_eval_lane.py $OARGS --agent-model "$MODEL" ${EXTRA_ARGS:-} \
  --port "$FT_EVAL_UI_PORT" --out "$(ft_path "$FT_WORK/eval/smoke/$OUT/other")"
echo "EXIT other $? $MODEL $(date)"
