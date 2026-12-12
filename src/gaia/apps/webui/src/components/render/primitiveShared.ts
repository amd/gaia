// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Shared helpers for the generic render primitives (issue #2108); the logic lives in renderCards.core. */
export { MAX_ITEMS, isScalar, scalarText, isOptionalString, truncationLabel } from '../../utils/renderCards.core';
export type { Scalar } from '../../utils/renderCards.core';

/** A diff line's class, from its fixed +/- prefix only: the line's text is untrusted. */
export function lineClass(line: string): string {
    if (line.startsWith('+')) return 'render-diff__line render-diff__line--added';
    if (line.startsWith('-')) return 'render-diff__line render-diff__line--removed';
    return 'render-diff__line';
}
