// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useLayoutEffect, useRef, useState } from 'react';
import { Cpu, X } from 'lucide-react';
import { useChatPerformance } from '../hooks/useChatPerformance';
import { useResourceUsage } from '../hooks/useResourceUsage';
import { useT, type Translate } from '../i18n/useT';
import { displayModelName, useModelNames, useModelStore } from '../stores/modelStore';
import type { ChatPerformance, ContextUsage, DeviceUsage, NetworkUsage, ResourceUsage } from '../types';
import { formatWindow, placement } from './modelMeta';
import './ResourceMonitor.css';

/** Samples a graph holds; the backend keeps the same minute of history. */
export const GRAPH_SLOTS = 60;

const GIB = 1024 ** 3;

/** Bytes as Task Manager shows them: binary gigabytes, one decimal, labelled GB. */
export function formatGb(bytes: number): string {
    return (bytes / GIB).toFixed(1);
}

function pct(value: number): string {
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

/** Disk rates in bytes per second, in binary units as Task Manager labels them. */
const DISK_UNITS: Array<[number, string]> = [[1024 ** 3, 'GB/s'], [1024 ** 2, 'MB/s'], [1024, 'KB/s']];

/** The unit Task Manager would pick for a disk rate. */
export function diskUnit(bytesPerS: number): [number, string] {
    return DISK_UNITS.find(([size]) => bytesPerS >= size) ?? DISK_UNITS[DISK_UNITS.length - 1];
}

/** A token count as the context panel shortens it: "412", "1.8K", "12K", "1.2M". */
export function shortTokens(n: number): string {
    if (n < 1000) return String(n);
    if (n < 1_000_000) return `${(n / 1000).toFixed(n < 10_000 ? 1 : 0)}K`;
    return `${(n / 1_000_000).toFixed(1).replace(/\.0$/, '')}M`;
}

function seconds(s: number): string {
    return `${s < 10 ? s.toFixed(1) : Math.round(s)} s`;
}

/** Graph ceiling for a rate history: the next 1, 2 or 5 step, at least `floor` (100 Kbps). */
export function rateScale(values: number[], floor = 100e3): number {
    const peak = Math.max(floor, ...values);
    const decade = 10 ** Math.floor(Math.log10(peak));
    const step = [1, 2, 5, 10].find((m) => peak <= m * decade)!;
    return step * decade;
}

/** Plot inset so a flat 0% line still shows above the bottom border. */
const INSET = 2;

function plot(values: number[], max: number, slots: number): Array<[number, number]> {
    const pts = values.slice(-slots);
    const offset = slots - pts.length;
    return pts.map((v, i) => [
        ((offset + i) / (slots - 1)) * 100,
        100 - INSET - (Math.max(0, Math.min(max, v)) / max) * (100 - 2 * INSET),
    ]);
}

function linePath(xy: Array<[number, number]>): string {
    return xy.map(([x, y], i) => `${i ? 'L' : 'M'}${x.toFixed(2)} ${y.toFixed(2)}`).join(' ');
}

interface SparklineProps {
    values: number[];
    /** The graph's top; 100 for a percentage. */
    max?: number;
    /** A second series drawn dashed, as Task Manager draws network send. */
    dashed?: number[];
    /** Points the graph's width holds; a minute of samples unless the series is per answer. */
    slots?: number;
}

/**
 * Task Manager's thumbnail graph of the last minute: a thin line over a light
 * fill and a faint grid, newest on the right.
 */
export function Sparkline({ values, max = 100, dashed, slots = GRAPH_SLOTS }: SparklineProps) {
    const xy = plot(values, max, slots);
    const line = linePath(xy);
    const area = xy.length > 1 ? `${line} L100 100 L${xy[0][0].toFixed(2)} 100 Z` : '';
    const second = dashed ? plot(dashed, max, slots) : [];
    return (
        <svg className="resource-spark" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
            <path className="resource-spark-grid" d="M0 25H100M0 50H100M0 75H100M25 0V100M50 0V100M75 0V100" vectorEffect="non-scaling-stroke" />
            {area && <path className="resource-spark-area" d={area} />}
            {xy.length > 1 && <path className="resource-spark-line" d={line} vectorEffect="non-scaling-stroke" />}
            {second.length > 1 && <path className="resource-spark-line is-dashed" d={linePath(second)} vectorEffect="non-scaling-stroke" />}
        </svg>
    );
}

interface Tile {
    key: string;
    tone: 'cpu' | 'memory' | 'gpu' | 'npu' | 'disk' | 'network' | 'model';
    label: string;
    value: string;
    detail?: string;
    /** The detail is words, not a figure, so it follows the language's direction. */
    detailIsText?: boolean;
    /** The device's own name, for screen readers; sighted users get it on hover. */
    name?: string;
    title: string;
    /** Absent on a tile that has nothing to graph. */
    history?: number[];
    max?: number;
    dashed?: number[];
    slots?: number;
    /** The graph box holds the model's icon instead of a graph. */
    icon?: boolean;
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

/** A part that can't be read while CPU and memory still can: says so, with the reason on hover. */
function unavailable(t: Translate, tone: Tile['tone'], label: string, reason: string): Tile {
    return {
        key: `${tone}-unavailable`,
        tone,
        label,
        value: '',
        detail: t('resources.unavailable'),
        detailIsText: true,
        title: t('resources.unavailableWhy', { label, reason }),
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

export function buildTiles(t: Translate, usage: ResourceUsage): Tile[] {
    const tiles: Tile[] = [];
    if (usage.cpu) {
        const ghz = usage.cpu.ghz != null ? `${usage.cpu.ghz.toFixed(2)} GHz` : undefined;
        tiles.push({
            key: 'cpu',
            tone: 'cpu',
            label: t('resources.cpu'),
            value: pct(usage.cpu.percent),
            detail: ghz,
            title: [t('resources.cpu'), pct(usage.cpu.percent), ghz].filter(Boolean).join(' · '),
            history: usage.cpu.history,
        });
    }
    if (usage.memory) {
        const m = usage.memory;
        const size = `${formatGb(m.used_bytes)}/${formatGb(m.total_bytes)} GB`;
        tiles.push({
            key: 'memory',
            tone: 'memory',
            label: t('resources.memory'),
            value: pct(m.percent),
            detail: size,
            title: `${t('resources.memory')} · ${size} (${pct(m.percent)})`,
            history: m.history,
        });
    }
    const devices = usage.devices ?? [];
    for (const dev of devices) {
        const mem = dev.memory_used_bytes != null ? `${formatGb(dev.memory_used_bytes)} GB` : undefined;
        tiles.push({
            key: dev.id,
            tone: dev.kind,
            label: kindLabel(t, dev, devices),
            value: pct(dev.percent),
            detail: mem,
            name: dev.name,
            title: [dev.name, pct(dev.percent), mem && t('resources.inUse', { size: mem })].filter(Boolean).join(' · '),
            history: dev.history,
        });
    }
    if (usage.devices_error) tiles.push(unavailable(t, 'gpu', t('resources.gpu'), usage.devices_error));
    if (usage.npus_error) tiles.push(unavailable(t, 'npu', t('resources.npu'), usage.npus_error));
    if (usage.disk) {
        const d = usage.disk;
        const unit = diskUnit(Math.max(d.read_bytes_per_s, d.write_bytes_per_s));
        const one = (v: number) => `${formatRate(v, diskUnit(v))} ${diskUnit(v)[1]}`;
        tiles.push({
            key: 'disk',
            tone: 'disk',
            label: t('resources.disk'),
            value: unit[1],
            detail: t('resources.readWrite', {
                read: formatRate(d.read_bytes_per_s, unit),
                write: formatRate(d.write_bytes_per_s, unit),
            }),
            detailIsText: true,
            title: [
                t('resources.disk'),
                t('resources.read', { rate: one(d.read_bytes_per_s) }),
                t('resources.write', { rate: one(d.write_bytes_per_s) }),
            ].join(' · '),
            history: d.read_history,
            dashed: d.write_history,
            max: rateScale([...d.read_history, ...d.write_history], 1024 ** 2),
        });
    }
    if (usage.disk_error) tiles.push(unavailable(t, 'disk', t('resources.disk'), usage.disk_error));
    const networks = shownNetworks(usage.networks ?? []);
    for (const net of networks) {
        // One unit for both, the larger one's, as Task Manager shows "S: 0 R: 8.0 Kbps"; it sits beside the label.
        const unit = rateUnit(Math.max(net.send_bps, net.recv_bps));
        const send = formatRate(net.send_bps, unit);
        const recv = formatRate(net.recv_bps, unit);
        tiles.push({
            key: net.id,
            tone: 'network',
            label: kindLabel(t, net, networks),
            value: unit[1],
            detail: t('resources.sendRecv', { send, recv }),
            name: net.name,
            title: [
                net.name,
                net.description,
                t('resources.send', { rate: rate(net.send_bps) }),
                t('resources.receive', { rate: rate(net.recv_bps) }),
            ].join(' · '),
            history: net.recv_history,
            dashed: net.send_history,
            max: rateScale([...net.recv_history, ...net.send_history]),
        });
    }
    if (usage.networks_error) tiles.push(unavailable(t, 'network', t('resources.network'), usage.networks_error));
    return tiles;
}

/** What the open chat knows about its model: the last answers and how full the window is. */
export interface ModelReadings {
    performance: ChatPerformance | null;
    /** Why the model's figures could not be read at all. */
    performanceError: string | null;
    context: ContextUsage | null;
    /** Why the context window could not be measured. */
    contextUnavailable: string | null;
}

/** Where a loaded model runs, short enough to sit beside the tile's label: "GPU", "NPU", "Cloud". */
function shortPlacement(t: Translate, now: ChatPerformance['now']): string {
    if (now.provider === 'unknown') return '';
    // Bare: the tile has no room for the English in brackets beside its label.
    if (now.provider !== 'local') return t.bare('ctx.cloud');
    return now.device ? now.device.toUpperCase() : '';
}

function modelTile(key: string, label: string, rest: Partial<Tile>): Tile {
    return { key: `model-${key}`, tone: 'model', label, value: '', title: label, ...rest };
}

/** A per-answer series without the answers whose figure is unknown: a gap, never a point at zero. */
function known(values: Array<number | null>): number[] {
    return values.filter((v): v is number => v != null);
}

/** Graph ceiling for a per-answer series: the next 1, 2 or 5 step above its peak. */
function answerScale(values: number[]): number {
    return rateScale(values, 10);
}

/**
 * The model's tiles: which model answers and where, how fast the last answer
 * came, the tokens it took, and how full the context window is. The graphs
 * hold one point per answer in this chat, not one per second.
 */
export function buildModelTiles(t: Translate, readings: ModelReadings): Tile[] {
    const { performance, performanceError, context, contextUnavailable } = readings;
    const tiles: Tile[] = [];
    const missing = (key: string, label: string, reason: string): Tile =>
        modelTile(key, label, {
            detail: t('resources.unavailable'),
            detailIsText: true,
            title: t('resources.figureUnavailableWhy', { label, reason }),
        });

    if (performance) {
        const now = performance.now;
        const where = placement(now, t);
        const window = now.ctx_size ? t('resources.windowOf', { size: formatWindow(now.ctx_size) }) : null;
        if (!now.model) {
            tiles.push(missing('name', t('resources.model'), now.error ?? t('resources.notReported')));
        } else tiles.push(modelTile('name', t('resources.model'), {
            value: shortPlacement(t, now),
            // A model that isn't loaded says so where its name would be; the name stays on hover.
            detail: now.provider === 'local' && now.loaded === false
                ? t('resources.notLoaded')
                : displayModelName(now.model),
            detailIsText: true,
            icon: true,
            name: now.model,
            title: [now.model, where, window, now.error].filter(Boolean).join(' · '),
        }));

        const turns = performance.turns;
        const last = turns[turns.length - 1];
        const speed = t('resources.tokensPerSecond');
        if (!last) {
            tiles.push(modelTile('speed', speed, {
                detail: t('resources.noAnswerYet'),
                detailIsText: true,
                title: t('resources.noAnswerYetWhy'),
            }));
        } else {
            const why = last.unknown ?? {};
            const rates = known(turns.map((turn) => turn.generation_tokens_per_second));
            if (last.generation_tokens_per_second == null) {
                tiles.push(missing('speed', speed, why.generation_tokens_per_second ?? t('resources.notReported')));
            } else {
                const first = last.first_token_seconds != null
                    ? t('resources.firstWord', { time: seconds(last.first_token_seconds) })
                    : undefined;
                tiles.push(modelTile('speed', speed, {
                    value: String(Math.round(last.generation_tokens_per_second)),
                    detail: first,
                    detailIsText: true,
                    title: [
                        t('resources.speedTitle', { rate: t('ctx.rate', { n: Math.round(last.generation_tokens_per_second) }) }),
                        first,
                        t('resources.perAnswer'),
                    ].filter(Boolean).join(' · '),
                    history: rates,
                    max: answerScale(rates),
                    slots: Math.max(2, rates.length),
                }));
            }
            const tokens = t('resources.tokensInOut');
            if (last.tokens_in == null || last.tokens_out == null) {
                tiles.push(missing('tokens', tokens, why.tokens ?? t('resources.notReported')));
            } else {
                const out = known(turns.map((turn) => turn.tokens_out));
                const { tokens_in: totalIn, tokens_out: totalOut } = performance.totals;
                tiles.push(modelTile('tokens', tokens, {
                    detail: `${shortTokens(last.tokens_in)} → ${shortTokens(last.tokens_out)}`,
                    title: [
                        t('resources.tokensTitle', {
                            in: last.tokens_in.toLocaleString('en-US'),
                            out: last.tokens_out.toLocaleString('en-US'),
                        }),
                        last.tokens_cached != null
                            ? t('resources.tokensCached', { n: last.tokens_cached.toLocaleString('en-US') })
                            : null,
                        totalIn != null && totalOut != null
                            ? t('resources.tokensChat', { in: totalIn.toLocaleString('en-US'), out: totalOut.toLocaleString('en-US') })
                            : null,
                        t('resources.tokensGraph'),
                    ].filter(Boolean).join(' · '),
                    history: out,
                    max: answerScale(out),
                    slots: Math.max(2, out.length),
                }));
            }
        }
    } else if (performanceError) {
        tiles.push(missing('name', t('resources.model'), performanceError));
    }

    if (context && context.window > 0) {
        const share = (context.used / context.window) * 100;
        const size = `${shortTokens(context.used)}/${formatWindow(context.window)}`;
        const turns = performance?.turns ?? [];
        const fills = known(turns.map((turn) => turn.last_prompt_tokens)).map((used) => (used / context.window) * 100);
        tiles.push(modelTile('context', t('resources.context'), {
            value: share > 0 && share < 1 ? '<1%' : pct(share),
            detail: size,
            title: t('resources.contextTitle', {
                used: context.used.toLocaleString('en-US'),
                window: context.window.toLocaleString('en-US'),
            }),
            history: fills.length > 0 ? fills : undefined,
            slots: Math.max(2, fills.length),
        }));
    } else if (contextUnavailable) {
        tiles.push(missing('context', t('resources.context'), contextUnavailable));
    }
    return tiles;
}

/** Narrowest a tile gets with its graph, and without one. */
export const TILE_MIN_PX = 140;
export const TILE_MIN_NO_GRAPH_PX = 104;
const TILE_GAP_PX = 12;
/** More rows of graphs than this would crowd the chat, so a narrow strip shows figures only. */
const MAX_GRAPH_ROWS = 2;

export interface TileLayout {
    columns: number;
    graphs: boolean;
}

/**
 * How `count` tiles share `width`: graphs while they fit in two rows, and
 * columns that fill the rows evenly, so none ends with one stray tile.
 */
export function tileLayout(count: number, width: number): TileLayout {
    const fit = (min: number) => Math.max(1, Math.floor((width + TILE_GAP_PX) / (min + TILE_GAP_PX)));
    const graphs = Math.ceil(count / fit(TILE_MIN_PX)) <= MAX_GRAPH_ROWS;
    const rows = Math.ceil(count / fit(graphs ? TILE_MIN_PX : TILE_MIN_NO_GRAPH_PX));
    return { columns: Math.ceil(count / rows), graphs };
}

/** The tile list's layout for its measured width. Null until measured, and where nothing can measure. */
function useTileLayout(count: number): [React.RefObject<HTMLUListElement | null>, TileLayout | null] {
    const ref = useRef<HTMLUListElement>(null);
    const [width, setWidth] = useState(0);
    useLayoutEffect(() => {
        const el = ref.current;
        if (!el || count === 0 || typeof ResizeObserver === 'undefined') return undefined;
        const observer = new ResizeObserver(() => setWidth(el.clientWidth));
        observer.observe(el);
        setWidth(el.clientWidth);
        return () => observer.disconnect();
    }, [count]);
    return [ref, width > 0 && count > 0 ? tileLayout(count, width) : null];
}

/** The chat the strip sits in; without one it shows this PC's hardware only. */
export interface MonitoredChat {
    sessionId: string;
    /** A reply is running; the model's figures refresh once it ends. */
    busy: boolean;
    context: ContextUsage | null;
    contextUnavailable: string | null;
}

interface ResourceMonitorProps {
    onClose: () => void;
    chat?: MonitoredChat;
}

/**
 * This PC's CPU, memory, GPU, NPU, disk and network use as live graphs, then
 * the chat's model: where it runs, its speed, its tokens and its context window.
 */
export function ResourceMonitor({ onClose, chat }: ResourceMonitorProps) {
    const t = useT();
    const { usage, error } = useResourceUsage(true);
    const { performance, error: performanceError } = useChatPerformance(chat?.sessionId ?? null, chat?.busy ?? false);
    // Re-render when the backend's friendly model names arrive.
    useModelNames();
    useModelStore((state) => state.active?.display_name);
    const tiles = usage?.ready ? buildTiles(t, usage) : [];
    if (chat && tiles.length > 0) {
        tiles.push(...buildModelTiles(t, {
            performance,
            performanceError,
            context: chat.context,
            contextUnavailable: chat.contextUnavailable,
        }));
    }

    const [listRef, layout] = useTileLayout(tiles.length);

    return (
        <section className="resource-strip" aria-label={t('resources.region')}>
            {tiles.length > 0 ? (
                <ul
                    ref={listRef}
                    className={`resource-tiles${error ? ' is-stale' : ''}${layout && !layout.graphs ? ' no-graphs' : ''}`}
                    style={layout ? { gridTemplateColumns: `repeat(${layout.columns}, minmax(0, 1fr))` } : undefined}
                >
                    {tiles.map((tile) => (
                        <li key={tile.key} className={`resource-tile tone-${tile.tone}`} title={tile.title}>
                            {tile.history
                                ? <Sparkline values={tile.history} max={tile.max} dashed={tile.dashed} slots={tile.slots} />
                                : (
                                    <span className={`resource-spark ${tile.icon ? 'is-icon' : 'is-empty'}`} aria-hidden="true">
                                        {tile.icon && <Cpu size={16} />}
                                    </span>
                                )}
                            <span className="resource-text">
                                <span className="resource-head">
                                    <span className="resource-label">
                                        <bdi>{tile.label}</bdi>
                                        {tile.name && <span className="resource-sr-only">{` (${tile.name})`}</span>}
                                    </span>
                                    {tile.value && <bdi dir="ltr" className="resource-value">{tile.value}</bdi>}
                                </span>
                                {tile.detail && (
                                    <bdi dir={tile.detailIsText ? 'auto' : 'ltr'} className="resource-detail">{tile.detail}</bdi>
                                )}
                            </span>
                        </li>
                    ))}
                </ul>
            ) : (
                <p className="resource-status" role="status">{error ? t('resources.error') : t('resources.reading')}</p>
            )}
            {error && tiles.length > 0 && (
                <p className="resource-status is-error" role="status" title={error}>{t('resources.error')}</p>
            )}
            <button
                type="button"
                className="btn-icon-sm resource-close"
                onClick={onClose}
                aria-label={t('resources.hide')}
                title={t('resources.hide')}
            >
                <X size={14} aria-hidden="true" />
            </button>
        </section>
    );
}
