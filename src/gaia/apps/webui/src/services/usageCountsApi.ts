// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { UsageCounts } from '../types/usageCounts';
import { apiFetch } from './api';

export async function getUsageCounts(): Promise<UsageCounts> {
    return apiFetch('GET', '/settings/usage-counts');
}

export async function setUsageCounts(enabled: boolean): Promise<UsageCounts> {
    return apiFetch('PUT', '/settings/usage-counts', { enabled });
}

/** Record the question as asked, before showing it. 409: it already was. */
export async function markUsageCountsAsked(): Promise<{ asked: boolean }> {
    return apiFetch('POST', '/settings/usage-counts/asked');
}
