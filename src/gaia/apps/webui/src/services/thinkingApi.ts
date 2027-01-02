// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** How hard a local model thinks before it answers (`/api/providers/local/thinking`). */

import type { SamplingValues, ThinkingChoice } from '../types';
import { apiFetch } from './api';

export async function getThinkingChoice(model: string): Promise<ThinkingChoice> {
    return apiFetch('GET', `/providers/local/thinking?model=${encodeURIComponent(model)}`);
}

/** Remember a thinking level for a model; null returns it to the model's default. */
export async function setThinkingChoice(model: string, level: string | null): Promise<ThinkingChoice> {
    return apiFetch('PUT', '/providers/local/thinking', { model, level });
}

/** Replace only sampling overrides. An empty object restores all sampling defaults. */
export async function setSampling(model: string, sampling: SamplingValues): Promise<ThinkingChoice> {
    return apiFetch('PUT', '/providers/local/thinking', { model, sampling });
}

/** Restore both thinking and sampling in one write, leaving context size alone. */
export async function resetModelChoices(model: string): Promise<ThinkingChoice> {
    return apiFetch('PUT', '/providers/local/thinking', { model, reset: true });
}
