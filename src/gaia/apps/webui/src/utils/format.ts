// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Shared formatting utilities for the GAIA web UI. */

/** A long file name cut in the middle, so its end and extension stay: "a_very_long_fi…ed_by_dana.txt". */
export function middleTruncate(name: string, max = 32): string {
  // Code points, so an emoji is never split into a lone surrogate.
  const chars = Array.from(name);
  if (chars.length <= max) return name;
  const ext = Array.from(/\.[^.\s]{1,8}$/.exec(name)?.[0] ?? '').length;
  const tail = Math.min(Math.max(Math.ceil(max * 0.45), ext + 4), max - 2);
  return `${chars.slice(0, max - tail - 1).join('')}…${chars.slice(-tail).join('')}`;
}

/** Format bytes as human-readable size (e.g., "3.2 MB"). */
export function formatSize(bytes: number): string {
  if (bytes <= 0) return '0 B';
  const k = 1024;
  const sizes = ['B', 'KB', 'MB', 'GB'];
  let i = Math.min(Math.floor(Math.log(bytes) / Math.log(k)), sizes.length - 1);
  // Promote on the rounded value, so 1048575 B reads 1 MB, not 1024 KB.
  if (i < sizes.length - 1 && parseFloat((bytes / Math.pow(k, i)).toFixed(1)) >= k) i += 1;
  return parseFloat((bytes / Math.pow(k, i)).toFixed(1)) + ' ' + sizes[i];
}

/** Four places for a share of a cent, so it never reads as $0.00; else two. */
export function formatUsd(n: number): string {
  return n > 0 && n < 0.01 ? `$${n.toFixed(4)}` : `$${n.toFixed(2)}`;
}

/** A missing call may add to the price. Keep very small subtotals visible. */
export function minimumUsd(n: number, digits = n > 0 && n < 0.01 ? 4 : 2): string {
  if (n > 0 && n < 10 ** -digits) return '> $0';
  // A lower bound must never round up above the measured charge.
  const scale = 10 ** digits;
  const floor = Math.floor((n + Number.EPSILON * n) * scale) / scale;
  return `≥ $${floor.toFixed(digits)}`;
}

/**
 * Get a short hash for a session ID (for linking/troubleshooting).
 * Strips hyphens from the UUID and returns the first 7 characters.
 * Example: "550e8400-e29b-41d4-..." → "550e840"
 */
export function getSessionHash(sessionId: string): string {
  return sessionId.replace(/-/g, '').slice(0, 7);
}

/**
 * Find a session by its short hash (first 7 hex chars of UUID).
 * Returns the matching session ID or null if not found.
 */
export function findSessionByHash(sessions: { id: string }[], hash: string): string | null {
  const normalizedHash = hash.replace(/^#/, '').toLowerCase();
  if (!normalizedHash || normalizedHash.length < 4) return null;
  const match = sessions.find((s) => s.id.replace(/-/g, '').toLowerCase().startsWith(normalizedHash));
  return match ? match.id : null;
}

/** A token count in short form: 950, 1.2K, 12.4K, 32K, 1.5M. */
export function formatTokens(n: number): string {
  if (Math.round(n) < 1000) return String(Math.round(n));
  // Promote on the rounded value, so 999960 reads 1M, not 1000K.
  const [value, unit] = Number((n / 1000).toFixed(1)) < 1000 ? [n / 1000, 'K'] : [n / 1_000_000, 'M'];
  return `${Number(value.toFixed(1))}${unit}`;
}

/** Calendar days from *when* to *now* in local time; rounded because a day can last 23 or 25 hours. */
export function calendarDaysAgo(when: Date, now: Date = new Date()): number {
  const dayStart = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  return Math.round((dayStart(now) - dayStart(when)) / 86_400_000);
}
