// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { Translate } from '../i18n/useT';
import type { MessageKey } from '../i18n/registry';
import type { CoreGroup, DeviceUsage, NetworkUsage, ProcessGroup, ResourceUsage } from '../types';
import { Chart, GRAPH_SLOTS, type ChartSeries } from './resourceCharts';
import { diskScale, diskUnit, formatBytes, formatGb, pct, rateScale, rateText, rateUnit } from './resourceFormat';

/** The tile whose details are open: this PC's part, or one device or adapter by id. */
export type DetailTarget =
    | { kind: 'cpu' | 'memory' | 'disk' | 'gaia' }
    | { kind: 'device' | 'network'; id: string };

export function targetKey(target: DetailTarget): string {
    return 'id' in target ? `${target.kind}:${target.id}` : target.kind;
}

interface Row {
    label: string;
    value: string;
    /** The value is words, so it follows the language's direction. */
    text?: boolean;
    hint?: string;
    /** A state worth a second look: memory under pressure, a Mac running hot. */
    level?: 'warning' | 'critical';
}

interface Detail {
    series: ChartSeries[];
    max: number;
    top: string;
    smooth?: boolean;
    rows: Row[];
}

const THERMAL: Record<string, MessageKey> = {
    nominal: 'resources.thermal.nominal',
    fair: 'resources.thermal.fair',
    serious: 'resources.thermal.serious',
    critical: 'resources.thermal.critical',
};

/** Core kinds macOS names in English; any other name is shown as the OS gives it. */
const CORE_KINDS: Record<string, MessageKey> = {
    Performance: 'resources.core.performance',
    Efficiency: 'resources.core.efficiency',
    Super: 'resources.core.super',
};

/** "12 Performance": a count of one kind of core, in the interface language. */
function coreKind(t: Translate, group: CoreGroup): string {
    const name = CORE_KINDS[group.name] ? t.bare(CORE_KINDS[group.name]) : group.name;
    return t.bare('resources.coreKind', { count: group.count, name });
}

const PRESSURE: Record<string, MessageKey> = {
    normal: 'resources.pressure.normal',
    warning: 'resources.pressure.warning',
    critical: 'resources.pressure.critical',
};

const ROLES: Record<ProcessGroup['role'], MessageKey> = {
    app: 'resources.role.app',
    backend: 'resources.role.backend',
    agent: 'resources.role.agent',
    tools: 'resources.role.tools',
    model_server: 'resources.role.modelServer',
    model_runtime: 'resources.role.modelRuntime',
};

/** A reading the OS could not give: says so, with the reason on hover. */
function unreadable(t: Translate, label: string, reason: string): Row {
    return { label, value: t('resources.unavailable'), text: true, hint: t('resources.readingUnavailableWhy', { label, reason }) };
}

function percentSeries(t: Translate, values: number[], latest: number): ChartSeries[] {
    return [{ values, label: t('resources.utilization'), reading: pct(latest) }];
}

function cpuDetail(t: Translate, usage: ResourceUsage): Detail | null {
    const cpu = usage.cpu;
    if (!cpu) return null;
    const errors = usage.detail_errors ?? {};
    const rows: Row[] = [{ label: t('resources.utilization'), value: pct(cpu.percent) }];
    if (cpu.ghz != null) rows.push({ label: t('resources.clockSpeed'), value: `${cpu.ghz.toFixed(2)} GHz` });
    const cores = cpu.cores ?? [];
    if (cores.length > 0) {
        const kinds = (cpu.core_groups ?? []).map((g) => coreKind(t, g)).join(' · ');
        rows.push({ label: t('resources.cores'), value: kinds ? `${cores.length} (${kinds})` : String(cores.length), text: Boolean(kinds) });
    } else if (errors.cores) {
        rows.push(unreadable(t, t('resources.cores'), errors.cores));
    }
    if (usage.thermal) {
        rows.push({
            label: t('resources.thermal'),
            value: t(THERMAL[usage.thermal]),
            text: true,
            hint: t('resources.thermalHint'),
            level: usage.thermal === 'serious' ? 'warning' : usage.thermal === 'critical' ? 'critical' : undefined,
        });
    } else if (errors.thermal) {
        rows.push(unreadable(t, t('resources.thermal'), errors.thermal));
    }
    return { series: percentSeries(t, cpu.history, cpu.percent), max: 100, top: '100%', rows };
}

function memoryDetail(t: Translate, usage: ResourceUsage): Detail | null {
    const m = usage.memory;
    if (!m) return null;
    const errors = usage.detail_errors ?? {};
    const rows: Row[] = [
        { label: t('resources.inUseLabel'), value: `${formatGb(m.used_bytes)}/${formatGb(m.total_bytes)} GB` },
        { label: t('resources.available'), value: `${formatGb(Math.max(0, m.total_bytes - m.used_bytes))} GB` },
    ];
    if (m.pressure) {
        rows.push({
            label: t('resources.pressure'),
            value: t(PRESSURE[m.pressure]),
            text: true,
            hint: t('resources.pressureHint'),
            level: m.pressure === 'normal' ? undefined : m.pressure,
        });
    } else if (errors.pressure) {
        rows.push(unreadable(t, t('resources.pressure'), errors.pressure));
    }
    if (m.swap_total_bytes != null && m.swap_used_bytes != null) {
        rows.push(m.swap_total_bytes === 0
            ? { label: t('resources.swap'), value: t('resources.swapNone'), text: true }
            : { label: t('resources.swap'), value: `${formatBytes(m.swap_used_bytes)} / ${formatBytes(m.swap_total_bytes)}` });
    } else if (errors.swap) {
        rows.push(unreadable(t, t('resources.swap'), errors.swap));
    }
    return { series: [{ values: m.history, label: t('resources.inUseLabel'), reading: pct(m.percent) }], max: 100, top: '100%', rows };
}

function deviceDetail(t: Translate, dev: DeviceUsage): Detail {
    const rows: Row[] = [
        { label: t('resources.device'), value: dev.name, text: true },
        { label: t('resources.utilization'), value: pct(dev.percent) },
    ];
    if (dev.memory_used_bytes != null) {
        rows.push({
            label: t('resources.memoryInUse'),
            value: `${formatGb(dev.memory_used_bytes)} GB`,
            hint: dev.memory_shared ? t('resources.sharedMemory') : undefined,
        });
    }
    if (dev.memory_shared) rows.push({ label: t('resources.memoryKind'), value: t('resources.sharedMemoryShort'), text: true, hint: t('resources.sharedMemory') });
    return { series: percentSeries(t, dev.history, dev.percent), max: 100, top: '100%', rows };
}

/** Two rates on one axis: the busier one picks the axis, each reading keeps its own unit. */
function ratesDetail(
    unitOf: (v: number) => [number, string],
    scale: (values: number[]) => number,
    first: { label: string; now: number; history: number[] },
    second: { label: string; now: number; history: number[] },
    rows: Row[],
    peakLabel: string,
): Detail {
    const all = [...first.history, ...second.history];
    const max = scale(all);
    const peak = Math.max(0, ...all);
    const text = (v: number) => rateText(v, unitOf(v));
    return {
        series: [
            { values: first.history, label: first.label, reading: text(first.now) },
            { values: second.history, label: second.label, reading: text(second.now) },
        ],
        max,
        top: text(max),
        smooth: true,
        rows: [
            ...rows,
            { label: first.label, value: text(first.now) },
            { label: second.label, value: text(second.now) },
            { label: peakLabel, value: text(peak) },
        ],
    };
}

function buildDetail(t: Translate, usage: ResourceUsage, target: DetailTarget): Detail | null {
    switch (target.kind) {
        case 'cpu': return cpuDetail(t, usage);
        case 'memory': return memoryDetail(t, usage);
        case 'device': {
            const dev = usage.devices?.find((d) => d.id === target.id);
            return dev ? deviceDetail(t, dev) : null;
        }
        case 'disk': {
            const d = usage.disk;
            return d ? ratesDetail(
                diskUnit, diskScale,
                { label: t('resources.readRate'), now: d.read_bytes_per_s, history: d.read_history },
                { label: t('resources.writeRate'), now: d.write_bytes_per_s, history: d.write_history },
                [], t('resources.peak'),
            ) : null;
        }
        case 'network': {
            const net: NetworkUsage | undefined = usage.networks?.find((n) => n.id === target.id);
            return net ? ratesDetail(
                rateUnit, rateScale,
                { label: t('resources.receiveRate'), now: net.recv_bps, history: net.recv_history },
                { label: t('resources.sendRate'), now: net.send_bps, history: net.send_history },
                [{ label: t('resources.adapter'), value: net.description && net.description !== net.name ? `${net.name} · ${net.description}` : net.name, text: true }],
                t('resources.peak'),
            ) : null;
        }
        case 'gaia': {
            const g = usage.gaia;
            return g ? {
                series: [{ values: g.cpu_history, label: t('resources.cpu'), reading: pct(g.cpu_percent) }],
                max: 100,
                top: '100%',
                rows: [
                    { label: t('resources.cpu'), value: pct(g.cpu_percent), hint: t('resources.gaiaCpuHint') },
                    { label: t('resources.memory'), value: formatBytes(g.memory_bytes), hint: t('resources.gaiaMemoryHint') },
                    ...(g.unreadable ? [{ label: t('resources.gaiaUnreadable'), value: String(g.unreadable), hint: t('resources.gaiaUnreadableHint') }] : []),
                ],
            } : null;
        }
    }
}

/** One bar per logical core, split into the kinds the OS reports. */
function Cores({ t, usage }: { t: Translate; usage: ResourceUsage }) {
    const cores = usage.cpu?.cores ?? [];
    if (cores.length === 0) return null;
    const groups = usage.cpu?.core_groups?.length ? usage.cpu.core_groups : [{ name: '', count: cores.length }];
    let start = 0;
    return (
        <div className="resource-cores">
            {groups.map((group) => {
                const loads = cores.slice(start, start + group.count);
                const first = start;
                start += group.count;
                const busiest = pct(Math.max(0, ...loads));
                return (
                    <div key={`${group.name}-${first}`} className="resource-core-group">
                        <div
                            className="resource-core-bars"
                            role="img"
                            aria-label={group.name
                                ? t('resources.coresSummary', { count: group.count, name: CORE_KINDS[group.name] ? t.bare(CORE_KINDS[group.name]) : group.name, percent: busiest })
                                : t('resources.coresSummaryAll', { count: group.count, percent: busiest })}
                        >
                            {loads.map((load, i) => (
                                <span
                                    key={first + i}
                                    className="resource-core"
                                    title={t('resources.coreLoad', { n: first + i, percent: pct(load) })}
                                >
                                    <span style={{ blockSize: `${Math.max(0, Math.min(100, load))}%` }} />
                                </span>
                            ))}
                        </div>
                        {group.name && (
                            <span className="resource-core-kind">
                                <bdi>{coreKind(t, group)}</bdi>
                            </span>
                        )}
                    </div>
                );
            })}
        </div>
    );
}

/** GAIA's processes by what they do, heaviest job visible at a glance. */
function GaiaTable({ t, groups }: { t: Translate; groups: ProcessGroup[] }) {
    return (
        <table className="resource-processes">
            <thead>
                <tr>
                    {/* Bare: a column heading has no room for the English in brackets. */}
                    <th scope="col">{t.bare('resources.process')}</th>
                    <th scope="col">{t.bare('resources.cpu')}</th>
                    <th scope="col">{t.bare('resources.memory')}</th>
                </tr>
            </thead>
            <tbody>
                {groups.map((g) => (
                    <tr key={g.role} title={g.names.join(', ')}>
                        <th scope="row">
                            {t(ROLES[g.role])}
                            {g.count > 1 && <bdi dir="ltr" className="resource-process-count">{`×${g.count}`}</bdi>}
                        </th>
                        <td><bdi dir="ltr">{g.cpu_percent < 10 ? `${g.cpu_percent.toFixed(1)}%` : pct(g.cpu_percent)}</bdi></td>
                        <td><bdi dir="ltr">{formatBytes(g.memory_bytes)}</bdi></td>
                    </tr>
                ))}
            </tbody>
        </table>
    );
}

interface ResourceDetailsProps {
    t: Translate;
    usage: ResourceUsage;
    target: DetailTarget;
    /** The open tile's name, for the region's label. */
    label: string;
    /** The open tile's colour. */
    tone: string;
    id: string;
}

/**
 * The open tile at full size, as Task Manager's Performance tab shows it: the
 * last minute on labelled axes with a legend, and the figures behind the tile.
 */
export function ResourceDetails({ t, usage, target, label, tone, id }: ResourceDetailsProps) {
    const detail = buildDetail(t, usage, target);
    if (!detail) return null;
    return (
        <div id={id} className={`resource-details tone-${tone}`} role="group" aria-label={t('resources.detailsOf', { label })}>
            <Chart
                series={detail.series}
                max={detail.max}
                top={detail.top}
                smooth={detail.smooth}
                // Bare: an axis label has no room for the English in brackets.
                ago={t.bare('resources.secondsAgo', { n: GRAPH_SLOTS })}
                now={t.bare('resources.now')}
            />
            <div className="resource-details-side">
                <dl className="resource-rows">
                    {detail.rows.map((row) => (
                        <div key={row.label} className={`resource-row${row.level ? ` is-${row.level}` : ''}`} title={row.hint ?? (row.text ? row.value : undefined)}>
                            <dt>{row.label}</dt>
                            <dd><bdi dir={row.text ? 'auto' : 'ltr'}>{row.value}</bdi></dd>
                        </div>
                    ))}
                </dl>
                {target.kind === 'cpu' && <Cores t={t} usage={usage} />}
                {target.kind === 'gaia' && usage.gaia && <GaiaTable t={t} groups={usage.gaia.groups} />}
            </div>
        </div>
    );
}
