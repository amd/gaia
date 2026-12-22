// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

export const UNFINISHED = "Started and never finished";

/** Cloudflare stops a scheduled run after 15 minutes, so an unfinished row older than this was killed. */
const RUNNING_MINUTES = 20;

const RECENT = `finished_at >= strftime('%Y-%m-%dT%H:%M:%fZ', 'now', '-${RUNNING_MINUTES} minutes')`;
/** SQL for collect_log rows of a source that is still being collected: no result yet, so neither ok nor failed. */
export const RUNNING = `(ok = 0 AND detail LIKE '${UNFINISHED}%' AND ${RECENT})`;
