// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import AsyncStorage from '@react-native-async-storage/async-storage';
import { Platform } from 'react-native';
import { create } from 'zustand';

import { normalizeBaseUrl } from '@/api/http';
import type { RouteOrigin } from '@/features/pairing/homeNetwork';

export interface ConnectionConfig {
    baseUrl: string;
    /** A bearer token sent from JavaScript; a paired PC's token never is (it stays in the Keychain). */
    token?: string | null;
    /** The paired PC, for a connection that goes over TLS pinned to its certificate. */
    pcId?: string;
    pinned?: true;
    /** Every address the paired PC answers at, `baseUrl` among them; requests to any of them stay pinned. */
    origins?: string[];
    /** The same addresses with how each is reached (home, Tailscale, relay). */
    routes?: RouteOrigin[];
}

interface ConnectionState {
    connection: ConnectionConfig | null;
    /** False while the paired PC saved on this phone is being read at launch; nothing should decide "not paired" until then. */
    restored: boolean;
    /** The PC that said this phone is no longer paired with it, for a one-line note on the pairing screen. */
    removedFrom: string | null;
    /** "Pair again" found that this PC no longer knows the phone: the pairing screen says so, then forgets it. */
    forgottenPc: { id: string; name: string } | null;
    /** The person chose "Look around first" on the welcome: the app opens with no PC until one is paired. Kept across launches. */
    browsing: boolean;
    /** Throws GaiaConfigError for an address that isn't an http(s) URL; nothing is stored then. */
    setConnection(connection: ConnectionConfig): void;
    clearConnection(): void;
    beginRestore(): void;
    finishRestore(connection: ConnectionConfig | null, browsing?: boolean): void;
    /** Into the app with no PC paired; pairing one ends it. */
    browseWithoutPc(): void;
    /** The PC refused this phone's token (it was unpaired there): back to pairing, with a note naming it. */
    connectionRemoved(pcName: string): void;
    /** "Pair again" answered that the PC no longer knows this phone: off it, to the pairing screen that says so. */
    pcForgotPhone(pc: { id: string; name: string }): void;
}

// The PC's address for development, inlined by Expo when Metro starts; GAIA's port changes at every launch.
// A production phone build ignores it: it reaches a PC only by pairing, over pinned TLS.
export function seedUrl(env: string | undefined, dev: boolean, os: string): string | null {
    return env && (dev || os === 'web') ? env : null;
}
const SEED_URL = seedUrl(process.env.EXPO_PUBLIC_GAIA_URL, __DEV__, Platform.OS);

const BROWSING_KEY = 'gaia:browse-without-pc';

/** Whether "Look around first" was chosen on an earlier launch; an unreadable answer is logged and taken as no. */
export async function readBrowsingWithoutPc(): Promise<boolean> {
    try {
        return (await AsyncStorage.getItem(BROWSING_KEY)) === '1';
    } catch (err) {
        console.warn('Could not read whether this phone was set to look around without a PC; showing the welcome', err);
        return false;
    }
}

function saveBrowsing(on: boolean) {
    const saving = on ? AsyncStorage.setItem(BROWSING_KEY, '1') : AsyncStorage.removeItem(BROWSING_KEY);
    saving.catch((err: unknown) => console.warn('Could not save whether this phone looks around without a PC', err));
}

/** Which PC a connection reaches: one paired again at a new address is still the same PC. */
export function pcOf(connection: ConnectionConfig | null): string | null {
    return connection && (connection.pcId ?? connection.baseUrl);
}

export const useConnectionStore = create<ConnectionState>((set, get) => ({
    connection: SEED_URL ? { baseUrl: normalizeBaseUrl(SEED_URL) } : null,
    restored: true,
    removedFrom: null,
    forgottenPc: null,
    browsing: false,
    setConnection: (connection) => {
        if (get().browsing) saveBrowsing(false);
        set({ connection: { ...connection, baseUrl: normalizeBaseUrl(connection.baseUrl) }, removedFrom: null, forgottenPc: null, browsing: false });
    },
    clearConnection: () => set({ connection: null }),
    beginRestore: () => set({ restored: false }),
    finishRestore: (connection, browsing = false) =>
        set((state) => {
            // Pairing that finished while this was reading wins.
            const next = state.connection ?? (connection ? { ...connection, baseUrl: normalizeBaseUrl(connection.baseUrl) } : null);
            if (next && browsing) saveBrowsing(false);
            return { restored: true, connection: next, browsing: next === null && (browsing || state.browsing) };
        }),
    browseWithoutPc: () => {
        saveBrowsing(true);
        set({ browsing: true, removedFrom: null });
    },
    connectionRemoved: (pcName) => set({ connection: null, removedFrom: pcName }),
    pcForgotPhone: (pc) => set({ connection: null, removedFrom: null, forgottenPc: pc }),
}));
