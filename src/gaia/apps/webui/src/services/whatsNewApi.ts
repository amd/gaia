// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { apiFetch } from './api';

/** The short list from a release's notes. Shown once, after an update to a final release. */
export interface WhatsNewHighlights {
    version: string;
    url: string;
    new: string[];
    fixed: string[];
    /** Entries in the full notes that the list leaves out. */
    more: number;
}

export interface WhatsNewStatus {
    due: boolean;
    version: string;
    highlights: WhatsNewHighlights | null;
}

export async function getWhatsNew(): Promise<WhatsNewStatus> {
    return apiFetch('GET', '/whats-new');
}

/** Record the list as shown, before showing it. 409: another window already did. */
export async function markWhatsNewShown(): Promise<{ shown: boolean }> {
    return apiFetch('POST', '/whats-new/shown');
}
