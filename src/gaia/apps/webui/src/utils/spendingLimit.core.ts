// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * What the monthly-limit field holds: the amount (null for none), whether it can be saved, whether it
 * differs from the saved limit, and whether it only lowers it (all a phone may do).
 */
export function readLimitDraft(draft: string, saved: number | null): { parsed: number | null; valid: boolean; dirty: boolean; lowers: boolean } {
    const parsed = draft.trim() === '' ? null : Number(draft);
    const valid = parsed === null || (Number.isFinite(parsed) && parsed > 0);
    const lowers = parsed === null ? saved === null : saved === null || parsed <= saved;
    return { parsed, valid, dirty: parsed !== saved, lowers };
}
