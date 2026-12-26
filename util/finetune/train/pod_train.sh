#!/usr/bin/env bash
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
#
# One unattended training run on RunPod: create a pod with direct SSH, upload run_pod.sh,
# ft_train_unsloth.py and the data, train, fetch the adapter and log, and terminate the pod
# on every exit path (no idle billing). Pods cost money while they exist.
# usage: bash pod_train.sh NAME TRAIN_JSONL [extra ft_train_unsloth.py args]
#   output: $FT_WORK/ft/NAME/*.gguf (the LoRA) and run.log
set -u
. "$(dirname "$0")/../env.sh"
[ $# -ge 2 ] || { echo "usage: bash pod_train.sh NAME TRAIN_JSONL [extra ft_train_unsloth.py args]" >&2; exit 2; }
[ -f "$FT_SSH_KEY" ] && [ -f "$FT_SSH_KEY.pub" ] || {
  echo "ERROR: FT_SSH_KEY=$FT_SSH_KEY needs a key pair; create it with: ssh-keygen -t ed25519 -f \"$FT_SSH_KEY\" -N ''" >&2
  exit 2
}
NAME=$1; DATA=$(realpath "$2"); shift 2
[ -s "$DATA" ] || { echo "ERROR: no training data at $DATA" >&2; exit 2; }
OUT=$FT_WORK/ft/$NAME; mkdir -p "$OUT"
CTL=("$FT_RUNPOD_PYTHON" "$FT_HOME/train/runpod_ctl.py")
KEY=$FT_SSH_KEY
POD=""
cleanup() { if [ -n "$POD" ]; then "${CTL[@]}" delete "$POD" --yes; fi; }
trap cleanup EXIT
GPUS=("NVIDIA RTX A6000" "NVIDIA L40" "NVIDIA RTX 6000 Ada Generation" "NVIDIA L40S" "NVIDIA A100 80GB PCIe" "NVIDIA A100-SXM4-80GB" "NVIDIA RTX PRO 6000 Blackwell Server Edition" "NVIDIA H100 80GB HBM3" "NVIDIA H100 NVL" "NVIDIA H200")
info() { "${CTL[@]}" status "$POD" --porcelain | tr -d '\r'; }
HOST=""; PORT=""; tried=""
for attempt in 1 2 3 4 5 6 7 8; do
  POD=""
  for cloud in COMMUNITY SECURE; do
    for g in "${GPUS[@]}"; do
      case "$tried" in *"|$cloud/$g|"*) continue ;; esac
      o=$("${CTL[@]}" create "$g" --cloud $cloud --pubkey "$FT_SSH_KEY.pub" --yes 2>&1 | tail -1)
      case "$o" in created*) POD=$(echo "$o" | awk '{print $3}' | tr -d :); echo "$(date) $o"; tried="$tried|$cloud/$g|"; break 2 ;; esac
    done
  done
  [ -n "$POD" ] || { echo "no GPU available"; exit 2; }
  for i in $(seq 60); do
    read -r H P UP < <(info)
    echo "attempt $attempt try $i host=[$H] port=[$P] uptime=[$UP]" >> "$OUT/ssh.log"
    if [ "$H" != "-" ] && ssh -i "$KEY" -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=10 -p "$P" "root@$H" true 2>>"$OUT/ssh.log"; then HOST=$H; PORT=$P; break; fi
    [ "$H" = "-" ] && [ "${UP:-0}" -gt 20 ] && break   # running but no public IP: proxy-only host
    sleep 10
  done
  [ -n "$HOST" ] && break
  echo "$(date) pod $POD has no direct SSH; terminating and trying another"
  "${CTL[@]}" delete "$POD" --yes; POD=""
done
[ -n "$HOST" ] || { echo "pod never came up"; exit 3; }
echo "$(date) ssh root@$HOST -p $PORT"
# Keepalive: a dropped link otherwise leaves this waiting while the pod bills idle.
S=(ssh -i "$KEY" -o StrictHostKeyChecking=no -o ServerAliveInterval=30 -o ServerAliveCountMax=6 -p "$PORT" "root@$HOST")
CP=(scp -q -i "$KEY" -o StrictHostKeyChecking=no -P "$PORT")
"${S[@]}" "mkdir -p /workspace/ft/harness"
"${CP[@]}" "$FT_HOME/train/run_pod.sh" "root@$HOST:/workspace/ft/"
"${CP[@]}" "$FT_HOME/train/ft_train_unsloth.py" "root@$HOST:/workspace/ft/harness/"
"${CP[@]}" "$DATA" "root@$HOST:/workspace/ft/train.jsonl"
"${S[@]}" "cd /workspace/ft && sed -i 's/\r$//' run_pod.sh harness/ft_train_unsloth.py && bash run_pod.sh $* > run.log 2>&1; echo EXIT \$? >> run.log"
"${CP[@]}" "root@$HOST:/workspace/ft/out/run1/lora_gguf/*.gguf" "root@$HOST:/workspace/ft/run.log" "$OUT/" 2>/dev/null
tail -3 "$OUT/run.log"
ls -la "$OUT"
echo "$(date) RUN_DONE $NAME"
