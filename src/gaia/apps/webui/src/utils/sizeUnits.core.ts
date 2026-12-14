// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The app's two size conventions, kept apart on purpose.
 *
 * Memory figures display in binary GB (1 GB = 1024 cubed bytes, labelled GB as Windows
 * Task Manager shows them), so a 128 GiB PC reads 128 GB everywhere memory is named.
 * File and download sizes stay decimal GB (1 GB = 1e9 bytes), because catalog sizes and
 * progress byte counts already count that way. Backend `*_gb` quantities are decimal
 * internally and need no change; conversion happens only here, at display.
 */

/** Bytes in one decimal GB. */
export const DECIMAL_GB_BYTES = 1e9;
/** Bytes in one binary GB (1024 cubed). */
export const GIB_BYTES = 1024 ** 3;
/** Decimal GB in one binary GB, and the factor memory figures convert by at display. */
export const GB_PER_GIB = GIB_BYTES / DECIMAL_GB_BYTES;

/** A byte count in decimal GB. */
export function bytesToDecimalGb(bytes: number): number {
    return bytes / DECIMAL_GB_BYTES;
}

/** A binary GB count in decimal GB. */
export function binaryGbToDecimalGb(gib: number): number {
    return gib * GB_PER_GIB;
}

/** A decimal GB figure in binary GB, for display: 137.4 decimal GB is the 128 GB PC. */
export function decimalGbToBinaryGb(gb: number): number {
    return gb / GB_PER_GIB;
}

/** Bytes as a bare binary GB number to one place, for a label that adds "GB" itself: "63.6". */
export function formatBinaryGbNumber(bytes: number): string {
    return (bytes / GIB_BYTES).toFixed(1);
}

/** "1.8 TB" once the figure shown would reach the next unit; null below that. */
function asTb(gb: number, shownGb: number, step: number): string | null {
    return shownGb >= step ? `${(gb / step).toFixed(1)} TB` : null;
}

/** A decimal GB figure: "23.3 GB", "300 MB" under 1 GB, "1.8 TB" from 1000 GB. The input is GB, not bytes. */
export function formatDecimalSize(gb: number): string {
    if (gb > 0 && gb < 1) return `${Math.max(1, Math.round(gb * 1000))} MB`;
    return asTb(gb, Number(gb.toFixed(1)), 1000) ?? `${gb.toFixed(1)} GB`;
}

/** "251 GB", or "1.8 TB" from 1000 GB. The input is decimal GB. */
export function formatWholeDecimalGb(gb: number): string {
    return asTb(gb, Math.round(gb), 1000) ?? `${Math.round(gb)} GB`;
}

/** A byte count in decimal units: "23.3 GB", "300 MB" under 1 GB, "1.8 TB" from 1000 GB. */
export function formatDecimalBytes(bytes: number): string {
    return formatDecimalSize(bytesToDecimalGb(bytes));
}

/** A binary GB figure labelled GB: "128.0 GB", "410 MB" under 1 binary GB, "1.5 TB" from 1024. The input is already binary GB. */
export function formatBinarySize(gib: number): string {
    if (gib > 0 && gib < 1) return `${Math.max(1, Math.round(gib * 1024))} MB`;
    return asTb(gib, Number(gib.toFixed(1)), 1024) ?? `${gib.toFixed(1)} GB`;
}

/** A backend memory figure (decimal GB in) shown in binary GB: "96.0 GB" for a 103.1 decimal GB capacity. */
export function formatDecimalGbAsBinary(gb: number): string {
    return formatBinarySize(decimalGbToBinaryGb(gb));
}

/** A memory-fit number from the plan (decimal GB in), shown in binary GB: "96.0 GB" for 103.1. */
export function formatBinaryFitGb(gb: number): string {
    return `${decimalGbToBinaryGb(gb).toFixed(1)} GB`;
}

/**
 * Installed memory in binary GB, as Task Manager and the spec sheet name the PC.
 * Lemonade's "128.00 GB" report is already a GiB count, so it reads as-is (128.0 GB).
 * The OS fallback arrives in decimal GB and converts. The OS figure is the smaller
 * amount a PC that sets memory aside for its GPU can use.
 */
export function totalMemoryBinary(reported: string | null | undefined, ramGb: number | null | undefined): string | null {
    const gib = reported ? Number.parseFloat(reported) : Number.NaN;
    if (Number.isFinite(gib) && reported?.trim().toUpperCase().endsWith('GB')) return formatBinarySize(gib);
    if (reported) return reported;
    return ramGb != null ? formatDecimalGbAsBinary(ramGb) : null;
}
