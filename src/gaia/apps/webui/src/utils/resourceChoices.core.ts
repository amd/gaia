// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Which stats the resource strip shows, as pure transitions with no storage or DOM,
 * so the phone applies the same rules as `stores/resourceMonitorStore.ts`.
 * `resourceChoices.core.test.ts` runs both side by side.
 */

import type { MessageKey } from '../i18n/registry';

export type TileKind =
    | 'cpu' | 'gpu' | 'npu' | 'memory' | 'network' | 'power' | 'temp'
    | 'speed' | 'first' | 'reading' | 'cost';

/** This PC's stats, in the order the strip shows them. */
export const HARDWARE_KINDS: readonly TileKind[] = ['cpu', 'gpu', 'npu', 'memory', 'network', 'power', 'temp'];
/** The model's stats, shown after the hardware. */
export const MODEL_KINDS: readonly TileKind[] = ['speed', 'first', 'reading', 'cost'];
export const ALL_KINDS: readonly TileKind[] = [...HARDWARE_KINDS, ...MODEL_KINDS];

/** Each stat's name, as the chooser and the Undo note say it. */
export const KIND_TEXT = {
    cpu: 'resources.cpu',
    gpu: 'resources.gpu',
    npu: 'resources.npu',
    memory: 'resources.memory',
    network: 'resources.network',
    power: 'resources.power',
    temp: 'resources.temp',
    speed: 'resources.speed',
    first: 'resources.first',
    reading: 'resources.readingSpeed',
    cost: 'resources.cost',
} as const satisfies Record<TileKind, MessageKey>;

export type TempUnit = 'C' | 'F';

/** The one-time line explaining that stats appear on their own. */
export type HintState = 'unseen' | 'showing' | 'seen';

/** What is remembered between launches. */
export interface SavedChoices {
    auto: boolean;
    shown: TileKind[];
    off: TileKind[];
    hintSeen: boolean;
    unit: TempUnit;
}

export interface Choices extends SavedChoices {
    /** Hidden with the tile's close control since the app started. */
    closed: TileKind[];
    /** The tile hidden last, for the Undo note. */
    lastClosed: TileKind | null;
    /** Hides since the app started, to offer turning automatic mode off. */
    closes: number;
    hint: HintState;
}

export const DEFAULT_SAVED: SavedChoices = { auto: true, shown: [], off: [], hintSeen: false, unit: 'C' };

export function initialChoices(saved: SavedChoices = DEFAULT_SAVED): Choices {
    return { ...saved, closed: [], lastClosed: null, closes: 0, hint: saved.hintSeen ? 'seen' : 'unseen' };
}

function isKind(value: unknown): value is TileKind {
    return typeof value === 'string' && (ALL_KINDS as readonly string[]).includes(value);
}

/** Reads what was saved; a value that isn't a stat is dropped. */
export function parseSaved(parsed: Partial<SavedChoices>): SavedChoices {
    return {
        auto: parsed.auto !== false,
        shown: Array.isArray(parsed.shown) ? parsed.shown.filter(isKind) : [],
        off: Array.isArray(parsed.off) ? parsed.off.filter(isKind) : [],
        hintSeen: parsed.hintSeen === true,
        unit: parsed.unit === 'F' ? 'F' : 'C',
    };
}

export function savedOf(s: SavedChoices): SavedChoices {
    return { auto: s.auto, shown: s.shown, off: s.off, hintSeen: s.hintSeen, unit: s.unit };
}

function add(list: readonly TileKind[], kinds: readonly TileKind[]): TileKind[] {
    return [...list, ...kinds.filter((k) => !list.includes(k))];
}

function remove(list: readonly TileKind[], kinds: readonly TileKind[]): TileKind[] {
    return list.filter((k) => !kinds.includes(k));
}

type Patch = Partial<Choices>;

/** Whether a stat shows: it has appeared (or was turned on), isn't off, and wasn't hidden since the app started. */
export function tileVisible(s: Pick<Choices, 'shown' | 'off' | 'closed'>, kind: TileKind): boolean {
    return s.shown.includes(kind) && !s.off.includes(kind) && !s.closed.includes(kind);
}

/** The strip switched on: every hardware stat that isn't off shows. */
export function showHardware(s: Choices): Patch {
    return { shown: add(s.shown, remove(HARDWARE_KINDS, s.off)), lastClosed: null };
}

/** Stats that had activity: shown from now on, unless hidden or off. `visible` is whether the strip is on. */
export function reveal(s: Choices, kinds: readonly TileKind[], visible: boolean): Patch | null {
    if (!s.auto || !visible) return null;
    const fresh = kinds.filter((k) => !s.shown.includes(k) && !s.closed.includes(k) && !s.off.includes(k));
    if (fresh.length === 0) return null;
    return { shown: add(s.shown, fresh), hint: s.hint === 'unseen' ? 'showing' : s.hint };
}

export function close(s: Choices, kind: TileKind): Patch {
    return {
        closed: add(s.closed, [kind]),
        lastClosed: kind,
        closes: s.closes + 1,
        hint: s.hint === 'showing' ? 'seen' : s.hint,
        hintSeen: s.hintSeen || s.hint === 'showing',
    };
}

export function undoClose(s: Choices): Patch | null {
    if (!s.lastClosed) return null;
    return { closed: remove(s.closed, [s.lastClosed]), lastClosed: null, closes: Math.max(0, s.closes - 1) };
}

export function keepHidden(s: Choices): Patch | null {
    if (!s.lastClosed) return null;
    return { off: add(s.off, [s.lastClosed]), lastClosed: null };
}

/** The chooser: on shows it now, off turns it off for good. */
export function setTile(s: Choices, kind: TileKind, on: boolean): Patch {
    return on
        ? { shown: add(s.shown, [kind]), off: remove(s.off, [kind]), closed: remove(s.closed, [kind]), lastClosed: null }
        : { shown: remove(s.shown, [kind]), off: add(s.off, [kind]), lastClosed: null };
}

export function setAuto(auto: boolean): Patch {
    return { auto, lastClosed: null };
}

export function dismissHint(): Patch {
    return { hint: 'seen', hintSeen: true };
}

/** Back to automatic: nothing turned off, only what has been active shows. `visible` is whether the strip is on. */
export function resetTiles(s: Choices, visible: boolean): Patch {
    return {
        auto: true,
        off: [],
        closed: [],
        closes: 0,
        lastClosed: null,
        shown: visible ? remove(s.shown, MODEL_KINDS) : [],
    };
}
