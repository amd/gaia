// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The user's Lemonade wants an API key, or a different one (`detail.code` of the switch's 422). */
export const SERVER_NEEDS_KEY = 'server_needs_key';

export function lemonadeKeyRejected(err: unknown): boolean {
    const body = (err as { body?: Record<string, unknown> | null } | null)?.body;
    return body?.code === SERVER_NEEDS_KEY;
}
