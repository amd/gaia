// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { Translate } from '../i18n/translator';
import type { DeviceUsage, Message, NetworkUsage, ResourceUsage, TurnPerformance } from '../types';
import { shortModelName } from './modelList.core';
import { HARDWARE_KINDS, type TempUnit, type TileKind } from './resourceChoices.core';
import { formatBinaryGbNumber } from './sizeUnits.core';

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

type Tone = 'cpu' | 'memory' | 'gpu' | 'npu' | 'network' | 'power' | 'temp' | 'local' | 'cloud';

export interface Tile {
    key: string;
    kind: TileKind;
    tone: Tone;
    label: string;
    value: string;
    detail?: string;
    /** The device's own name, for screen readers. */
    name?: string;
    /** What the desktop's hover tip says, one line per entry; the phone shows it on a tap. */
    tip: string[];
    history: number[];
    max?: number;
    dashed?: number[];
    slots?: number;
    /** The PC is slowing down to cool off. */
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
function unavailable(t: Translate, kind: TileKind, label: string, reason: string): Tile {
    return {
        key: `${kind}-unavailable`,
        kind,
        tone: kind as Tone,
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
    if (usage.devices_error) push(unavailable(t, 'gpu', t('resources.gpu'), usage.devices_error));
    if (usage.npus_error) push(unavailable(t, 'npu', t('resources.npu'), usage.npus_error));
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
    if (usage.networks_error) push(unavailable(t, 'network', t('resources.network'), usage.networks_error));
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
    if (usage.power_error && !usage.power) push(unavailable(t, 'power', t('resources.power'), usage.power_error));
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
    if (usage.temperature_error && !usage.temperature) push(unavailable(t, 'temp', t('resources.temp'), usage.temperature_error));
    return HARDWARE_KINDS.flatMap((kind) => byKind[kind] ?? []);
}

/** The model stats a finished answer carries, and its locality. */
export interface ModelStats {
    local: boolean;
    model: string | null;
    speed: number | null;
    first: number | null;
    reading: number | null;
    readingApprox: boolean;
    reusedPercent: number | null;
    chatUsd: number | null;
    costFloor: boolean;
    split: TurnPerformance['time'] | null;
    loadSeconds: number | null;
    history: Record<'speed' | 'first' | 'reading' | 'cost', number[]>;
    /** Id of the answer these stats describe, so a new answer is noticed. */
    lastId: number;
}

function numbers(values: Array<number | null | undefined>): number[] {
    return values.filter((v): v is number => typeof v === 'number' && Number.isFinite(v));
}

/** This chat's measured turns, read for the model tiles; null before any answer was measured. */
export function modelStats(turns: readonly TurnPerformance[]): ModelStats | null {
    if (turns.length === 0) return null;
    const perf = turns[turns.length - 1];
    const local = perf.cost.kind === 'local';
    const same = turns.filter((p) => (p.cost.kind === 'local') === local).slice(-ANSWER_SLOTS);
    const cloud = turns.filter((p) => p.cost.kind !== 'local');
    let running = 0;
    const costHistory = cloud.map((p) => (running += p.cost.usd ?? 0)).slice(-ANSWER_SLOTS);
    const priced = cloud.filter((p) => p.cost.kind === 'estimate' && p.cost.usd != null);
    const tokensIn = perf.tokens_in;
    const loads = perf.loads.reduce((sum, l) => sum + (l.seconds || 0), 0);
    return {
        local,
        model: perf.model,
        speed: perf.generation_tokens_per_second,
        first: perf.first_token_seconds,
        reading: local ? perf.prefill_tokens_per_second : null,
        readingApprox: perf.prefill_source === 'client',
        reusedPercent: tokensIn && perf.tokens_cached != null ? Math.round((perf.tokens_cached / tokensIn) * 100) : null,
        chatUsd: priced.length ? priced.reduce((sum, p) => sum + (p.cost.usd ?? 0), 0) : null,
        // A cloud answer whose price or usage is unknown makes the total a floor.
        costFloor: cloud.some((p) => p.cost.kind === 'unknown' || p.cost.kind === 'unreported'),
        split: perf.time ?? null,
        loadSeconds: loads > 0 ? loads : null,
        history: {
            speed: numbers(same.map((p) => p.generation_tokens_per_second)),
            first: numbers(same.map((p) => p.first_token_seconds)),
            reading: numbers(same.map((p) => p.prefill_tokens_per_second)),
            cost: costHistory,
        },
        lastId: perf.message_id,
    };
}

function usd(n: number): string {
    return n > 0 && n < 0.01 ? `$${n.toFixed(4)}` : `$${n.toFixed(2)}`;
}

/** "0", "1.4", "12": one decimal under ten seconds, none for a whole zero. */
function seconds(n: number): string {
    if (n === 0) return '0';
    return n < 10 ? n.toFixed(1) : Math.round(n).toString();
}

/**
 * The model's tiles: speed, first word, reading (local), cost (cloud).
 * *live* is the speed of the answer being written, in tokens per second, where one is measured.
 * *modelName* turns a model id into the name shown; the desktop passes the backend's own names.
 */
export function buildModelTiles(t: Translate, stats: ModelStats | null, live: number | null = null, modelName: (id: string) => string = shortModelName): Tile[] {
    const tiles: Tile[] = [];
    // Only a model on this PC reports a live speed.
    if (live != null) tiles.push(liveSpeedTile(t, stats, live));
    if (!stats) return tiles;
    const tone: Tone = stats.local ? 'local' : 'cloud';
    const model = stats.model ? modelName(stats.model) : t('resources.theModel');
    const updated = t('resources.tip.updated');
    if (stats.chatUsd != null && !stats.local) {
        tiles.push({
            key: 'cost',
            kind: 'cost',
            tone,
            label: t('resources.cost'),
            value: `${stats.costFloor ? '≥ ' : ''}${usd(stats.chatUsd)}`,
            tip: [t('resources.tip.cost', { model }), ...(stats.costFloor ? [t('resources.tip.costFloor')] : [])],
            history: stats.history.cost,
            max: Math.max(...stats.history.cost, 0.0001) * 1.15,
            slots: ANSWER_SLOTS,
        });
    }
    if (stats.speed != null && live == null) {
        const split = stats.split;
        // The whole wait, so time spent loading the model or starting up is never hidden.
        const where = split && split.model_seconds != null
            ? [t('resources.tip.split', { total: seconds(split.wall_seconds), model: seconds(split.model_seconds), tools: seconds(split.tool_seconds) })]
            : [];
        tiles.push({
            key: 'speed',
            kind: 'speed',
            tone,
            label: t('resources.speed'),
            value: `${stats.speed.toFixed(1)} tok/s`,
            tip: [t('resources.tip.speed', { model }), ...where, updated],
            history: stats.history.speed,
            max: Math.max(...stats.history.speed, 1) * 1.15,
            slots: ANSWER_SLOTS,
        });
    }
    if (stats.first != null) {
        tiles.push({
            key: 'first',
            kind: 'first',
            tone,
            label: t('resources.first'),
            value: `${seconds(stats.first)} s`,
            tip: [
                t('resources.tip.first'),
                ...(stats.loadSeconds != null ? [t('resources.tip.load', { s: seconds(stats.loadSeconds) })] : []),
                updated,
            ],
            history: stats.history.first,
            max: Math.max(...stats.history.first, 1) * 1.15,
            slots: ANSWER_SLOTS,
        });
    }
    if (stats.reading != null) {
        tiles.push({
            key: 'reading',
            kind: 'reading',
            tone,
            label: t('resources.readingSpeed'),
            value: `${stats.readingApprox ? '≈ ' : ''}${Math.round(stats.reading)} tok/s`,
            tip: [
                t('resources.tip.reading'),
                ...(stats.reusedPercent != null ? [t('resources.tip.reused', { pct: stats.reusedPercent })] : []),
                ...(stats.readingApprox ? [t('resources.tip.readingApprox')] : []),
                updated,
            ],
            history: stats.history.reading,
            max: Math.max(...stats.history.reading, 1) * 1.15,
            slots: ANSWER_SLOTS,
        });
    }
    return tiles;
}

/** The Speed tile while an answer is written: its live rate, drawn after the chat's last answers. */
function liveSpeedTile(t: Translate, stats: ModelStats | null, live: number): Tile {
    // The graph is this PC's answers; a cloud chat's last ones are another model's.
    const earlier = stats?.local ? stats.history.speed : [];
    const history = [...earlier, live].slice(-ANSWER_SLOTS);
    return {
        key: 'speed',
        kind: 'speed',
        tone: 'local',
        label: t('resources.speed'),
        value: `${live.toFixed(1)} tok/s`,
        tip: [t('resources.tip.speedLive')],
        history,
        max: Math.max(...history, 1) * 1.15,
        slots: ANSWER_SLOTS,
        live: true,
    };
}

/** Hardware with sustained activity: busy for the last two samples, or slowing to cool. */
export function activeHardware(usage: ResourceUsage): TileKind[] {
    const busy = (history: number[], over: number) => history.length >= 2 && history.slice(-2).every((v) => v >= over);
    const kinds = new Set<TileKind>();
    for (const dev of usage.devices ?? []) {
        if (busy(dev.history, dev.kind === 'npu' ? 15 : 20)) kinds.add(dev.kind);
    }
    for (const net of usage.networks ?? []) {
        if (busy(net.recv_history, 1e6) || busy(net.send_history, 1e6)) kinds.add('network');
    }
    if (usage.temperature?.throttled) kinds.add('temp');
    return [...kinds];
}

/** The model stats a finished answer has values for. */
export function activeModelKinds(stats: ModelStats | null): TileKind[] {
    if (!stats) return [];
    return [
        ...(stats.speed != null ? (['speed'] as const) : []),
        ...(stats.first != null ? (['first'] as const) : []),
        ...(stats.reading != null ? (['reading'] as const) : []),
        ...(stats.chatUsd != null && !stats.local ? (['cost'] as const) : []),
    ];
}
