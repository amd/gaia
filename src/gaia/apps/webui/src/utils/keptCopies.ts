// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { Say } from '../i18n/registry';

/** Where an undo saved the versions it did not put back, or '' when there are none. */
export function keptCopiesNote(copies: string[] | undefined, say: Say): string {
    if (!copies?.length) return '';
    const at = Math.max(copies[0].lastIndexOf('/'), copies[0].lastIndexOf('\\'));
    return ` ${say('chg.keptCopies', { folder: copies[0].slice(0, at) })}`;
}
