// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { tEn, type Translate } from '../../i18n/translator';
import type { ModelPrice } from '../../types';

export function usd(n: number): string {
    return n < 0.1 ? `$${n.toFixed(3)}` : `$${n.toFixed(2)}`;
}

/** "$0.15 in · $0.50 out per 1M tokens"; null with no price, so nothing is shown (never $0). */
export function formatPrice(price: ModelPrice | null | undefined, t: Translate = tEn): string | null {
    if (!price) return null;
    return t('settings.price.perMillion', { input: usd(price.input_per_million), output: usd(price.output_per_million) });
}

/** "$1.23" for a running total. */
export function formatTotal(n: number): string {
    return `$${n.toFixed(2)}`;
}
