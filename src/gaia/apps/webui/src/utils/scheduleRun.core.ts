// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The scheduler's per-run system message, shown as a divider by the Agent UI and the phone app. */
const SCHEDULE_RUN_MARKER = /^\[schedule-run\] Run #(\d+) · (.+)$/;

export type ScheduleRunMarker = { n: string; time: string };

export function parseScheduleRunMarker(content: string): ScheduleRunMarker | null {
    const match = SCHEDULE_RUN_MARKER.exec(content);
    return match ? { n: match[1], time: match[2] } : null;
}
