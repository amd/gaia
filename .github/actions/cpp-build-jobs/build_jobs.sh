#!/usr/bin/env bash
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
#
# Prints how many C++ files this machine may compile at once: one per core, but
# no more than one per 2 GB of memory. Usage: build_jobs.sh [CORES MEMORY_MIB]
set -euo pipefail

if [ $# -eq 2 ]; then
  cores=$1
  memory_mib=$2
elif [ "$(uname -s)" = Darwin ]; then
  cores=$(sysctl -n hw.ncpu)
  memory_mib=$(($(sysctl -n hw.memsize) / 1048576))
else
  # Git Bash on Windows has both of these as well.
  cores=$(nproc)
  memory_mib=$(awk '/^MemTotal:/ { print int($2 / 1024) }' /proc/meminfo)
fi

for value in "$cores" "$memory_mib"; do
  if ! [[ "$value" =~ ^[1-9][0-9]*$ ]]; then
    echo "::error::cannot size the C++ build: read cores='$cores' memory_mib='$memory_mib' on $(uname -s). Fix .github/actions/cpp-build-jobs/build_jobs.sh." >&2
    exit 1
  fi
done

jobs=$((memory_mib / 2048))
[ "$jobs" -le "$cores" ] || jobs=$cores
[ "$jobs" -ge 1 ] || jobs=1
echo "C++ build: $jobs compiles at once ($cores cores, $memory_mib MiB of memory)" >&2
echo "$jobs"
