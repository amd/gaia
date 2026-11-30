// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Samples a graph holds; the backend keeps the same minute of history. */
export const GRAPH_SLOTS = 60;

/** Plot inset so a flat 0% line still shows above the bottom border. */
const INSET = 2;

export function plot(values: number[], max: number, slots: number): Array<[number, number]> {
    const pts = values.slice(-slots);
    const offset = slots - pts.length;
    return pts.map((v, i) => [
        ((offset + i) / (slots - 1)) * 100,
        100 - INSET - (Math.max(0, Math.min(max, v)) / max) * (100 - 2 * INSET),
    ]);
}

export function linePath(xy: Array<[number, number]>): string {
    return xy.map(([x, y], i) => `${i ? 'L' : 'M'}${x.toFixed(2)} ${y.toFixed(2)}`).join(' ');
}

/**
 * The same points joined by curves instead of corners. Each curve stays between
 * the two readings it joins, so smoothing never draws a peak that wasn't measured.
 */
export function smoothPath(xy: Array<[number, number]>): string {
    if (xy.length < 3) return linePath(xy);
    const out = [`M${xy[0][0].toFixed(2)} ${xy[0][1].toFixed(2)}`];
    for (let i = 0; i < xy.length - 1; i += 1) {
        const [p0, p1, p2, p3] = [xy[i - 1] ?? xy[i], xy[i], xy[i + 1], xy[i + 2] ?? xy[i + 1]];
        const within = (y: number) => Math.max(Math.min(p1[1], p2[1]), Math.min(Math.max(p1[1], p2[1]), y));
        const c1 = [p1[0] + (p2[0] - p0[0]) / 6, within(p1[1] + (p2[1] - p0[1]) / 6)];
        const c2 = [p2[0] - (p3[0] - p1[0]) / 6, within(p2[1] - (p3[1] - p1[1]) / 6)];
        out.push(`C${c1[0].toFixed(2)} ${c1[1].toFixed(2)} ${c2[0].toFixed(2)} ${c2[1].toFixed(2)} ${p2[0].toFixed(2)} ${p2[1].toFixed(2)}`);
    }
    return out.join(' ');
}

const GRID = 'M0 25H100M0 50H100M0 75H100M25 0V100M50 0V100M75 0V100';

interface SparklineProps {
    values: number[];
    /** The graph's top; 100 for a percentage. */
    max?: number;
    /** A second series drawn dashed, as Task Manager draws network send. */
    dashed?: number[];
    /** Points the graph's width holds; a minute of samples unless the series is per answer. */
    slots?: number;
    /** Join the points with curves: for rates, which jump between samples. */
    smooth?: boolean;
}

/**
 * Task Manager's thumbnail graph of the last minute: a thin line over a light
 * fill and a faint grid, newest on the right.
 */
export function Sparkline({ values, max = 100, dashed, slots = GRAPH_SLOTS, smooth = false }: SparklineProps) {
    const path = smooth ? smoothPath : linePath;
    const xy = plot(values, max, slots);
    const line = path(xy);
    const area = xy.length > 1 ? `${line} L100 100 L${xy[0][0].toFixed(2)} 100 Z` : '';
    const second = dashed ? plot(dashed, max, slots) : [];
    return (
        <svg className="resource-spark" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
            <path className="resource-spark-grid" d={GRID} vectorEffect="non-scaling-stroke" />
            {area && <path className="resource-spark-area" d={area} />}
            {xy.length > 1 && <path className="resource-spark-line" d={line} vectorEffect="non-scaling-stroke" />}
            {second.length > 1 && <path className="resource-spark-line is-dashed" d={path(second)} vectorEffect="non-scaling-stroke" />}
        </svg>
    );
}

export interface ChartSeries {
    values: number[];
    /** What the line measures, for the legend. */
    label: string;
    /** Its latest reading, with its unit. */
    reading: string;
}

interface ChartProps {
    /** The first series is filled; a second is drawn as a dashed line in its own colour. */
    series: ChartSeries[];
    max: number;
    /** The value at the top of the y-axis, with its unit. */
    top: string;
    /** Labels for the two ends of the time axis. */
    ago: string;
    now: string;
    smooth?: boolean;
}

/** The detail view's graph of the last minute: a legend, a labelled y-axis, newest on the right. */
export function Chart({ series, max, top, ago, now, smooth = false }: ChartProps) {
    const path = smooth ? smoothPath : linePath;
    const lines = series.map((s) => plot(s.values, max, GRAPH_SLOTS));
    const first = lines[0] ?? [];
    const area = first.length > 1 ? `${path(first)} L100 100 L${first[0][0].toFixed(2)} 100 Z` : '';
    return (
        <figure className="resource-chart">
            <figcaption className="resource-chart-legend">
                {series.map((s, i) => (
                    <span key={s.label} className={`resource-chart-key${i ? ' is-second' : ''}`}>
                        <span className="resource-chart-swatch" aria-hidden="true" />
                        <bdi>{s.label}</bdi>
                        <bdi dir="ltr" className="resource-chart-reading">{s.reading}</bdi>
                    </span>
                ))}
            </figcaption>
            <div className="resource-chart-plot">
                <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
                    <path className="resource-spark-grid" d={GRID} vectorEffect="non-scaling-stroke" />
                    {area && <path className="resource-spark-area" d={area} />}
                    {lines.map((xy, i) => xy.length > 1 && (
                        <path
                            key={series[i].label}
                            className={`resource-spark-line${i ? ' is-dashed' : ''}`}
                            d={path(xy)}
                            vectorEffect="non-scaling-stroke"
                        />
                    ))}
                </svg>
                <bdi dir="ltr" className="resource-chart-axis is-top">{top}</bdi>
                <bdi dir="ltr" className="resource-chart-axis is-bottom">0</bdi>
            </div>
            {/* Time runs left to right in every language, as the graph does. */}
            <div className="resource-chart-time" dir="ltr">
                <bdi>{ago}</bdi>
                <bdi>{now}</bdi>
            </div>
        </figure>
    );
}
