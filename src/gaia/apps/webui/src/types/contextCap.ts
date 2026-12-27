// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** GET/PUT /api/providers/context-cap: the largest window GAIA gives any model. */
export interface ContextCap {
    /** null: no cap, each model gets its full window. */
    max_context_tokens: number | null;
    min: number;
    max: number;
    options: number[];
    /** Set when the cap is below the shown model's smallest window. */
    note: string | null;
}
