// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Providers, run modes and model lists, shared by the composer's model menu and Settings › Models. */

import * as api from './api';
import { dropRead, dropReads, keepRead, lastRead, setRead } from '../utils/keptReads';
import { log } from '../utils/logger';
import type { ProviderModelsResponse, ProvidersResponse, RunModeId, RunModesView } from '../types';

const PROVIDERS = 'providers';
const RUN_MODES = 'run-modes';
const modelsKey = (provider: string) => `models:${provider}`;

/** Not a list read while the model server was down: every key in it looks unconnected. */
export function lastProviders(): ProvidersResponse | undefined {
    const last = lastRead<ProvidersResponse>(PROVIDERS);
    return last?.lemonade_error ? undefined : last;
}
export const readProviders = (join = false) => keepRead(PROVIDERS, () => api.listProviders(), join);

export const lastRunModes = () => lastRead<RunModesView>(RUN_MODES);
export const readRunModes = (join = false) => keepRead(RUN_MODES, () => api.getRunModes(), join);
export const keepRunModes = (view: RunModesView) => setRead(RUN_MODES, view);

export const lastModels = (provider: string) => lastRead<ProviderModelsResponse>(modelsKey(provider));
export const readModels = (provider: string, join = false) => keepRead(modelsKey(provider), () => api.listProviderModels(provider), join);
export const keepModels = (provider: string, list: ProviderModelsResponse) => setRead(modelsKey(provider), list);
/** After a key is added or removed: the list belonged to the old one. */
export const forgetModels = (provider: string) => dropRead(modelsKey(provider));

/** After Local only or a connection changed: what was read may offer a model that is no longer allowed. */
export const forgetProviders = () => dropReads((key) => key === PROVIDERS || key.startsWith(modelsKey('')));

const CONNECTED_KEY = 'gaia:connected-run-modes';

/** The remote modes connected when last read, on any launch. Only sizes a card that is still loading; never says one is connected. */
export function lastConnectedModes(): RunModeId[] {
    try {
        const saved: unknown = JSON.parse(localStorage.getItem(CONNECTED_KEY) ?? '[]');
        return Array.isArray(saved) ? saved : [];
    } catch (err) {
        log.ui.warn('Could not read which run modes were connected', err);
        return [];
    }
}

export function rememberConnectedModes(modes: RunModeId[]): void {
    try {
        localStorage.setItem(CONNECTED_KEY, JSON.stringify(modes));
    } catch (err) {
        log.ui.warn('Could not save which run modes are connected', err);
    }
}
