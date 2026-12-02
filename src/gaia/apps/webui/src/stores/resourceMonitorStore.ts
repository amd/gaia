// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Whether chats show the resource usage strip, and which stats it shows.
 *
 * The strip is off until someone turns it on, except that the first answer
 * from a local model opens it once. Stats appear on their own the first time
 * they have activity ("automatic"), then stay. ✕ hides one until GAIA
 * restarts; "Keep it hidden" or the chooser turns it off for good.
 */

import { create } from 'zustand';
import { log } from '../utils/logger';

const VISIBLE_KEY = 'gaia.resourceMonitor.visible';
const TILES_KEY = 'gaia.resourceMonitor.tiles';

export type TileKind =
    | 'cpu' | 'gpu' | 'npu' | 'memory' | 'network' | 'power' | 'temp'
    | 'speed' | 'first' | 'reading' | 'cost';

/** This PC's stats, in the order the strip shows them. */
export const HARDWARE_KINDS: readonly TileKind[] = ['cpu', 'gpu', 'npu', 'memory', 'network', 'power', 'temp'];
/** The model's stats, shown on a row of their own after the hardware. */
export const MODEL_KINDS: readonly TileKind[] = ['speed', 'first', 'reading', 'cost'];
const ALL_KINDS: readonly TileKind[] = [...HARDWARE_KINDS, ...MODEL_KINDS];

export type TempUnit = 'C' | 'F';

/** The one-time line explaining that stats appear on their own. */
export type HintState = 'unseen' | 'showing' | 'seen';

interface Saved {
    auto: boolean;
    shown: TileKind[];
    off: TileKind[];
    hintSeen: boolean;
    unit: TempUnit;
}

function isKind(value: unknown): value is TileKind {
    return typeof value === 'string' && (ALL_KINDS as readonly string[]).includes(value);
}

function readStorage(key: string, fallback: string): string | null {
    try {
        return window.localStorage.getItem(key);
    } catch (err) {
        log.ui.warn(`Resource usage setting unavailable; ${fallback}`, err);
        return null;
    }
}

function writeStorage(key: string, value: string): void {
    try {
        window.localStorage.setItem(key, value);
    } catch (err) {
        log.ui.warn(`Could not remember the resource usage setting ${key}`, err);
    }
}

function readSaved(visibleRaw: string | null): Saved {
    const raw = readStorage(TILES_KEY, 'stats appear as they become active');
    if (raw !== null) {
        try {
            const parsed = JSON.parse(raw) as Partial<Saved>;
            return {
                auto: parsed.auto !== false,
                shown: Array.isArray(parsed.shown) ? parsed.shown.filter(isKind) : [],
                off: Array.isArray(parsed.off) ? parsed.off.filter(isKind) : [],
                hintSeen: parsed.hintSeen === true,
                unit: parsed.unit === 'F' ? 'F' : 'C',
            };
        } catch (err) {
            log.ui.warn(`Resource usage tile choices at ${TILES_KEY} are unreadable; starting over`, err);
        }
    }
    // Someone who used the strip before it had choices keeps every hardware tile.
    const usedBefore = visibleRaw !== null;
    return { auto: true, shown: usedBefore ? [...HARDWARE_KINDS] : [], off: [], hintSeen: false, unit: 'C' };
}

function add(list: readonly TileKind[], kinds: readonly TileKind[]): TileKind[] {
    return [...list, ...kinds.filter((k) => !list.includes(k))];
}

function remove(list: readonly TileKind[], kinds: readonly TileKind[]): TileKind[] {
    return list.filter((k) => !kinds.includes(k));
}

interface ResourceMonitorState extends Saved {
    visible: boolean;
    /** Someone switched the strip on or off; it never opens itself after that. */
    chosen: boolean;
    /** Closed with ✕ since GAIA started; cleared by a restart. */
    closed: TileKind[];
    /** The tile the last ✕ closed, for the Undo note. */
    lastClosed: TileKind | null;
    /** ✕ presses since GAIA started, to offer turning automatic mode off. */
    closes: number;
    hint: HintState;
    /** Tiles that just appeared, for a short fade-in. */
    fresh: TileKind[];

    /** The header pulse button or Settings: on shows every hardware tile not turned off. */
    setVisible: (visible: boolean) => void;
    /** The first local answer opens the strip once, with what that answer used. */
    openForLocalAnswer: (kinds: readonly TileKind[]) => void;
    /** Stats that had activity: shown from now on, unless closed or turned off. */
    reveal: (kinds: readonly TileKind[]) => void;
    close: (kind: TileKind) => void;
    undoClose: () => void;
    keepHidden: () => void;
    /** The chooser: on shows it now, off turns it off for good. */
    setTile: (kind: TileKind, on: boolean) => void;
    setAuto: (auto: boolean) => void;
    dismissHint: () => void;
    setUnit: (unit: TempUnit) => void;
    /** Back to automatic: nothing turned off, only what's been active shows. */
    resetTiles: () => void;
    clearFresh: () => void;
    /** Re-read the remembered settings (tests, and a second window's changes). */
    reload: () => void;
}

function initial(): Pick<ResourceMonitorState, keyof Saved | 'visible' | 'chosen' | 'closed' | 'lastClosed' | 'closes' | 'hint' | 'fresh'> {
    const visibleRaw = readStorage(VISIBLE_KEY, 'hiding it');
    const saved = readSaved(visibleRaw);
    return {
        ...saved,
        visible: visibleRaw === '1',
        chosen: visibleRaw !== null,
        closed: [],
        lastClosed: null,
        closes: 0,
        hint: saved.hintSeen ? 'seen' : 'unseen',
        fresh: [],
    };
}

function persist(s: Saved): void {
    writeStorage(TILES_KEY, JSON.stringify({ auto: s.auto, shown: s.shown, off: s.off, hintSeen: s.hintSeen, unit: s.unit }));
}

export const useResourceMonitorStore = create<ResourceMonitorState>((set, get) => {
    const update = (patch: Partial<ResourceMonitorState>) => {
        set(patch);
        persist(get());
    };
    return {
        ...initial(),

        setVisible: (visible) => {
            writeStorage(VISIBLE_KEY, visible ? '1' : '0');
            const s = get();
            update({
                visible,
                chosen: true,
                shown: visible ? add(s.shown, remove(HARDWARE_KINDS, s.off)) : s.shown,
                lastClosed: null,
            });
        },

        openForLocalAnswer: (kinds) => {
            const s = get();
            if (s.chosen || s.visible || !s.auto) return;
            writeStorage(VISIBLE_KEY, '1');
            set({ visible: true, chosen: true });
            get().reveal(kinds);
        },

        reveal: (kinds) => {
            const s = get();
            if (!s.auto || !s.visible) return;
            const fresh = kinds.filter((k) => !s.shown.includes(k) && !s.closed.includes(k) && !s.off.includes(k));
            if (fresh.length === 0) return;
            update({
                shown: add(s.shown, fresh),
                fresh: add(s.fresh, fresh),
                hint: s.hint === 'unseen' ? 'showing' : s.hint,
            });
        },

        close: (kind) => {
            const s = get();
            update({
                closed: add(s.closed, [kind]),
                lastClosed: kind,
                closes: s.closes + 1,
                hint: s.hint === 'showing' ? 'seen' : s.hint,
                hintSeen: s.hintSeen || s.hint === 'showing',
            });
        },

        undoClose: () => {
            const s = get();
            if (!s.lastClosed) return;
            update({
                closed: remove(s.closed, [s.lastClosed]),
                lastClosed: null,
                closes: Math.max(0, s.closes - 1),
            });
        },

        keepHidden: () => {
            const s = get();
            if (!s.lastClosed) return;
            update({ off: add(s.off, [s.lastClosed]), lastClosed: null });
        },

        setTile: (kind, on) => {
            const s = get();
            update(on
                ? { shown: add(s.shown, [kind]), off: remove(s.off, [kind]), closed: remove(s.closed, [kind]), lastClosed: null }
                : { shown: remove(s.shown, [kind]), off: add(s.off, [kind]), lastClosed: null });
        },

        setAuto: (auto) => update({ auto, lastClosed: null }),

        dismissHint: () => update({ hint: 'seen', hintSeen: true }),

        setUnit: (unit) => update({ unit }),

        resetTiles: () => {
            const s = get();
            update({
                auto: true,
                off: [],
                closed: [],
                closes: 0,
                lastClosed: null,
                shown: s.visible && s.chosen ? remove(s.shown, MODEL_KINDS) : [],
            });
        },

        clearFresh: () => set({ fresh: [] }),

        reload: () => set(initial()),
    };
});

/** Whether a stat shows: it has appeared (or was turned on), isn't off, and wasn't closed since GAIA started. */
export function tileVisible(s: Pick<ResourceMonitorState, 'shown' | 'off' | 'closed'>, kind: TileKind): boolean {
    return s.shown.includes(kind) && !s.off.includes(kind) && !s.closed.includes(kind);
}
