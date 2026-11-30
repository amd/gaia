// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** How the resource strip words its figures: sizes, rates and counts. */

const GIB = 1024 ** 3;

/** Bytes as Task Manager shows them: binary gigabytes, one decimal, labelled GB. */
export function formatGb(bytes: number): string {
    return (bytes / GIB).toFixed(1);
}

/** A disk graph's ceiling: a 1, 2 or 5 step in the binary unit its label uses, at least 1 MB/s. */
export function diskScale(values: number[]): number {
    const [size] = diskUnit(Math.max(1024 ** 2, ...values));
    return rateScale(values.map((v) => v / size), 1) * size;
}

/** A size for a process or swap file: megabytes until it reaches a gigabyte. */
export function formatBytes(bytes: number): string {
    return bytes >= GIB ? `${formatGb(bytes)} GB` : `${Math.round(bytes / 1024 ** 2)} MB`;
}

/** One rate with its own unit: "8.0 Kbps". */
export function rateText(value: number, unit: [number, string]): string {
    return `${formatRate(value, unit)} ${unit[1]}`;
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

export function seconds(s: number): string {
    return `${s < 10 ? s.toFixed(1) : Math.round(s)} s`;
}

/** Graph ceiling for a rate history: the next 1, 2 or 5 step, at least `floor` (100 Kbps). */
export function rateScale(values: number[], floor = 100e3): number {
    const peak = Math.max(floor, ...values);
    const decade = 10 ** Math.floor(Math.log10(peak));
    const step = [1, 2, 5, 10].find((m) => peak <= m * decade)!;
    return step * decade;
}
