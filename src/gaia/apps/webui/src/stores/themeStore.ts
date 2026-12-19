// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { create } from 'zustand';
import * as api from '../services/api';
import type { CustomTheme } from '../types';
import { log } from '../utils/logger';

interface ThemeStoreState {
    themes: CustomTheme[];
    invalid: Record<string, string>;
    themesDir: string;
    loaded: boolean;
    loading: boolean;
    error: string | null;
    revision: number;
    loadThemes: () => Promise<CustomTheme[]>;
    removeTheme: (id: string) => Promise<void>;
    reset: () => void;
}

const EMPTY_STATE = {
    themes: [] as CustomTheme[],
    invalid: {} as Record<string, string>,
    themesDir: '',
    loaded: false,
    loading: false,
    error: null as string | null,
    revision: 0,
};

function normalizeInvalid(raw: { [k: string]: string | undefined }): Record<string, string> {
    const out: Record<string, string> = {};
    for (const [key, value] of Object.entries(raw)) {
        if (typeof value === 'string') out[key] = value;
    }
    return out;
}

export const useThemeStore = create<ThemeStoreState>((set, get) => ({
    ...EMPTY_STATE,

    loadThemes: async () => {
        const listFn = api.listThemes;
        if (typeof listFn !== 'function') return get().themes;
        let request: Promise<api.CustomTheme[] | { themes: CustomTheme[]; invalid: { [k: string]: string | undefined }; themes_dir: string }>;
        try {
            request = listFn();
        } catch (err) {
            log.system.warn('Custom themes list unavailable.', err);
            return get().themes;
        }
        if (!request || typeof (request as Promise<unknown>).then !== 'function') {
            return get().themes;
        }
        set({ loading: true });
        try {
            const res = await (request as ReturnType<typeof api.listThemes>);
            const themes = Array.isArray(res?.themes) ? res.themes : [];
            const invalid = normalizeInvalid(res?.invalid ?? {});
            const themesDir = typeof res?.themes_dir === 'string' ? res.themes_dir : '';
            set((state) => ({
                themes,
                invalid,
                themesDir,
                loaded: true,
                loading: false,
                error: null,
                revision: state.revision + 1,
            }));
            return themes;
        } catch (err) {
            const message = err instanceof Error ? err.message : String(err);
            log.system.warn('Failed to load custom themes.', err);
            set({ loading: false, error: message });
            return get().themes;
        }
    },

    removeTheme: async (id) => {
        await api.removeTheme(id);
        await get().loadThemes();
    },

    reset: () => set({ ...EMPTY_STATE }),
}));
