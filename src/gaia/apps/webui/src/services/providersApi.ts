// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Cloud providers the user adds (`/api/providers`): any OpenAI-compatible API. */

import type { AddProviderBody, ProviderInfo, ProviderModelsResponse } from '../types';
import { apiFetch } from './api';

/** Add an OpenAI-compatible provider; it is kept only if its key lists models. */
export async function addProvider(
    body: AddProviderBody,
    signal?: AbortSignal,
): Promise<ProviderInfo & { remembered: boolean; remember_error: string | null }> {
    return apiFetch('POST', '/providers', body, undefined, signal);
}

/** Remove a provider the user added: its registration, key and saved entry. */
export async function removeProvider(provider: string): Promise<{ removed: string; cleared: string[] }> {
    return apiFetch('DELETE', `/providers/${encodeURIComponent(provider)}`);
}

/** Ask Lemonade to re-query a cloud provider's /models endpoint and return the updated list. */
export async function refreshProviderModels(provider: string): Promise<ProviderModelsResponse> {
    return apiFetch('POST', `/providers/${encodeURIComponent(provider)}/refresh`);
}
