// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The resource strip's tiles from a usage sample, with no DOM or store, so the phone app can import it. */

import type { Translate } from '../i18n/translator';
import type { DeviceUsage, NetworkUsage, ResourceUsage } from '../types';
import { formatBinaryGbNumber } from './sizeUnits.core';

export type TileKind =
    | 'cpu' | 'gpu' | 'npu' | 'memory' | 'network' | 'power' | 'temp'
    | 'speed' | 'first' | 'reading' | 'cost';

/** This PC's stats, in the order the strip shows them. */
export const HARDWARE_KINDS: readonly TileKind[] = ['cpu', 'gpu', 'npu', 'memory', 'network', 'power', 'temp'];
/** The model's stats, shown on a row of their own after the hardware. */
export const MODEL_KINDS: readonly TileKind[] = ['speed', 'first', 'reading', 'cost'];

export type TempUnit = 'C' | 'F';

/** Samples a graph holds; the backend keeps the same minute of history. */
export const GRAPH_SLOTS = 60;
/** Answers a model stat's graph shows. */
export const ANSWER_SLOTS = 20;

/** Bytes in binary GB (1024 cubed bytes), one decimal, labelled GB as Task Manager shows them. */
export function formatGb(bytes: number): string {
    return formatBinaryGbNumber(bytes);
}

export function pct(value: number): string {
    return `${Math.round(value)}%`;
}

/** Rates in bits per second, scaled the way Task Manager labels them. */
const RATE_UNITS: Array<[number, string]> = [[1e9, 'Gbps'], [1e6, 'Mbps'], [1e3, 'Kbps']];

/** The unit Task Manager would pick for a rate. */
export function rateUnit(bps: number): [number, string] {
    return RATE_UNITS.find(([size]) => bps >= size) ?? RATE_UNITS[RATE_UNITS.length - 1];
}

/** One rate in a given unit: "0", "8.0", "160". */
export function formatRate(bps: number, [size]: [number, string]): string {
    const v = bps / size;
    if (v < 0.05) return '0';
    return v >= 100 ? v.toFixed(0) : v.toFixed(1);
}

/** Graph ceiling for a rate history: the next 1, 2 or 5 step, at least 100 Kbps. */
export function rateScale(values: number[]): number {
    const peak = Math.max(100e3, ...values);
    const decade = 10 ** Math.floor(Math.log10(peak));
    const step = [1, 2, 5, 10].find((m) => peak <= m * decade)!;
    return step * decade;
}

/** A temperature in the chosen unit, rounded: "64 °C", "147 °F". */
export function formatTemp(celsius: number, unit: TempUnit): string {
    const value = unit === 'F' ? celsius * 9 / 5 + 32 : celsius;
    return `${Math.round(value)} °${unit}`;
}

/** Watts with one decimal below 10 W, whole watts above. */
export function formatWatts(watts: number): string {
    return `${watts < 10 ? watts.toFixed(1) : Math.round(watts)} W`;
}

/** A gap in a reading's history carries the last value, so a graph doesn't dip to zero. */
export function fillGaps(values: Array<number | null>): number[] {
    const out: number[] = [];
    let last: number | null = null;
    for (const v of values) {
        if (v != null) last = v;
        if (last != null) out.push(last);
    }
    return out;
}

export type Tone = 'cpu' | 'memory' | 'gpu' | 'npu' | 'network' | 'power' | 'temp' | 'local' | 'cloud';

export interface Tile {
    key: string;
    kind: TileKind;
    tone: Tone;
    label: string;
    value: string;
    detail?: string;
    /** The device's own name, for screen readers; sighted users get it in the tip. */
    name?: string;
    /** What the hover tip says, one line per entry. */
    tip: string[];
    history: number[];
    max?: number;
    dashed?: number[];
    slots?: number;
    /** Drawn in the warning colour: the PC is slowing down to cool off. */
    warn?: boolean;
    /** Measured right now, while the answer is written, rather than at its end. */
    live?: boolean;
}

const KIND_LABELS = {
    gpu: 'resources.gpu',
    npu: 'resources.npu',
    ethernet: 'resources.ethernet',
    wifi: 'resources.wifi',
    network: 'resources.network',
} as const;

function kindLabel<T extends DeviceUsage | NetworkUsage>(t: Translate, item: T, all: T[]): string {
    const label = t(KIND_LABELS[item.kind]);
    const same = all.filter((d) => d.kind === item.kind);
    // Numbered from 0 the way Task Manager does, only when there are several.
    return same.length > 1 ? t('resources.numbered', { label, n: same.indexOf(item) }) : label;
}

function rate(bps: number): string {
    const unit = rateUnit(bps);
    return `${formatRate(bps, unit)} ${unit[1]}`;
}

/** A part that can't be read while CPU and memory still can: says so, with the reason in its tip. */
function unavailable(t: Translate, kind: TileKind, tone: Tone, label: string, reason: string): Tile {
    return {
        key: `${tone}-unavailable`,
        kind,
        tone,
        label,
        value: '',
        detail: t('resources.unavailable'),
        tip: [t('resources.unavailableWhy', { label, reason })],
        history: [],
    };
}

function isIdle(net: NetworkUsage): boolean {
    return [net.send_bps, net.recv_bps, ...net.send_history, ...net.recv_history].every((v) => v === 0);
}

/** Adapters that carried traffic this minute; when none did, the first so Network still shows. */
function shownNetworks(all: NetworkUsage[]): NetworkUsage[] {
    const busy = all.filter((n) => !isIdle(n));
    return busy.length > 0 ? busy : all.slice(0, 1);
}

const POWER_TIPS = {
    chip: 'resources.tip.powerChip',
    graphics: 'resources.tip.powerGraphics',
    battery: 'resources.tip.powerBattery',
    system: 'resources.tip.powerSystem',
} as const;

const TEMP_TIPS = {
    board: 'resources.tip.tempBoard',
    cpu: 'resources.tip.tempCpu',
    system: 'resources.tip.tempSystem',
} as const;

const HEAT_LEVELS = {
    normal: 'resources.heat.normal',
    fair: 'resources.heat.fair',
    serious: 'resources.heat.serious',
    critical: 'resources.heat.critical',
} as const;

/** This PC's tiles, in the strip's order: CPU, GPU, NPU, memory, network, power, temperature. */
export function buildTiles(t: Translate, usage: ResourceUsage, unit: TempUnit = 'C'): Tile[] {
    const byKind: Record<string, Tile[]> = {};
    const push = (tile: Tile) => { (byKind[tile.kind] ??= []).push(tile); };
    if (usage.cpu) {
        const ghz = usage.cpu.ghz != null ? `${usage.cpu.ghz.toFixed(2)} GHz` : undefined;
        push({
            key: 'cpu',
            kind: 'cpu',
            tone: 'cpu',
            label: t('resources.cpu'),
            value: pct(usage.cpu.percent),
            tip: [[t('resources.cpu'), pct(usage.cpu.percent), ghz].filter(Boolean).join(' · ')],
            history: usage.cpu.history,
        });
    }
    if (usage.memory) {
        const m = usage.memory;
        push({
            key: 'memory',
            kind: 'memory',
            tone: 'memory',
            label: t('resources.memory'),
            value: pct(m.percent),
            tip: [`${t('resources.memory')} · ${t('resources.inUse', { size: `${formatGb(m.used_bytes)}/${formatGb(m.total_bytes)} GB` })} (${pct(m.percent)})`],
            history: m.history,
        });
    }
    const devices = usage.devices ?? [];
    for (const dev of devices) {
        const mem = dev.memory_used_bytes != null ? `${formatGb(dev.memory_used_bytes)} GB` : undefined;
        push({
            key: dev.id,
            kind: dev.kind,
            tone: dev.kind,
            label: kindLabel(t, dev, devices),
            value: pct(dev.percent),
            name: dev.name,
            tip: [[dev.name, pct(dev.percent), mem && t('resources.inUse', { size: mem })].filter(Boolean).join(' · ')],
            history: dev.history,
        });
    }
    if (usage.devices_error) push(unavailable(t, 'gpu', 'gpu', t('resources.gpu'), usage.devices_error));
    if (usage.npus_error) push(unavailable(t, 'npu', 'npu', t('resources.npu'), usage.npus_error));
    const networks = shownNetworks(usage.networks ?? []);
    for (const net of networks) {
        // One unit for both, the larger one's.
        const netUnit = rateUnit(Math.max(net.send_bps, net.recv_bps));
        push({
            key: net.id,
            kind: 'network',
            tone: 'network',
            label: kindLabel(t, net, networks),
            value: '',
            detail: t('resources.sendRecv', { send: formatRate(net.send_bps, netUnit), recv: formatRate(net.recv_bps, netUnit), unit: netUnit[1] }),
            name: net.name,
            tip: [
                [net.name, net.description].filter(Boolean).join(' · '),
                t('resources.send', { rate: rate(net.send_bps) }),
                t('resources.receive', { rate: rate(net.recv_bps) }),
            ],
            history: net.recv_history,
            dashed: net.send_history,
            max: rateScale([...net.recv_history, ...net.send_history]),
        });
    }
    if (usage.networks_error) push(unavailable(t, 'network', 'network', t('resources.network'), usage.networks_error));
    if (usage.power) {
        const p = usage.power;
        const history = fillGaps(p.history);
        push({
            key: 'power',
            kind: 'power',
            tone: 'power',
            label: t('resources.power'),
            value: formatWatts(p.watts),
            detail: usage.on_battery ? t('resources.onBattery') : undefined,
            tip: [t(POWER_TIPS[p.source]), ...(usage.on_battery ? [t('resources.tip.onBattery')] : [])],
            history,
            // A steady scale, so a graph of a quiet PC doesn't look busy.
            max: Math.max(50, ...history) * 1.1,
        });
    }
    if (usage.power_error && !usage.power) push(unavailable(t, 'power', 'power', t('resources.power'), usage.power_error));
    if (usage.temperature) {
        const h = usage.temperature;
        const slowing = h.throttled === true;
        const value = h.celsius != null ? formatTemp(h.celsius, unit) : h.level ? t(HEAT_LEVELS[h.level]) : '';
        const why = h.throttled == null
            ? []
            : !slowing
                ? [t('resources.tip.notSlowing')]
                : h.speed_percent != null && h.speed_percent < 100
                    ? [t('resources.tip.slowingTo', { pct: h.speed_percent })]
                    : [t('resources.tip.slowing')];
        push({
            key: 'temp',
            kind: 'temp',
            tone: 'temp',
            label: t('resources.temp'),
            value,
            detail: slowing ? t('resources.slowing') : undefined,
            tip: [t(TEMP_TIPS[h.source]), ...why],
            history: fillGaps(h.history),
            max: h.celsius != null ? 100 : 3,
            warn: slowing,
        });
    }
    if (usage.temperature_error && !usage.temperature) push(unavailable(t, 'temp', 'temp', t('resources.temp'), usage.temperature_error));
    return HARDWARE_KINDS.flatMap((kind) => byKind[kind] ?? []);
}
