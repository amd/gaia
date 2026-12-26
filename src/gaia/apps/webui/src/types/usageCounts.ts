// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Settings › Safety and privacy: count this install (src/gaia/usage_counts.py).
 *
 * Every key of the one message GAIA sends, each with a line in the app.
 * tests/unit/test_usage_counts.py fails when this list and the message differ.
 */
export const USAGE_COUNT_FIELDS = ['v', 'app', 'version', 'os', 'first', 'age'] as const;

export type UsageCountPayload = Record<(typeof USAGE_COUNT_FIELDS)[number], unknown>;

export interface UsageCounts {
    /** `null`: never asked, so nothing is sent. */
    enabled: boolean | null;
    /** What stops counting whatever the setting says. */
    blocked_by: { kind: 'env' | 'dev_build' | 'test'; name?: string } | null;
    /** What this install's first message would be. */
    example: UsageCountPayload;
    last_payload: UsageCountPayload | null;
    /** UTC day of `last_payload`, YYYY-MM-DD. */
    last_sent: string | null;
    /** Why the record of earlier counts can't be read. */
    error: string | null;
}
