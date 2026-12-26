// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Finding the files an answer wrote where its text names them. */

const slashed = (path: string) => path.replace(/\\/g, '/');
const nameOf = (path: string) => path.split(/[\\/]/).pop() ?? '';

/**
 * The written file *said* names: its exact path, or the end of a path only one
 * written file has. Two writes sharing a name are neither.
 */
export function writtenFileFor(files: readonly string[], said: unknown): string | null {
    if (typeof said !== 'string' || files.length === 0) return null;
    const text = said.trim();
    if (!text) return null;
    if (files.includes(text)) return text;
    const end = `/${slashed(text).replace(/^\.?\//, '')}`.toLowerCase();
    // A rooted path that isn't one of them names some other file.
    if (/^(?:[A-Za-z]:|[\\/])/.test(text)) return files.find((f) => slashed(f).toLowerCase() === slashed(text).toLowerCase()) ?? null;
    const matches = files.filter((f) => slashed(f).toLowerCase().endsWith(end));
    return matches.length === 1 ? matches[0] : null;
}

const escapeRe = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

/** Every bare name of a written file in *text*, in order. A name without an extension is too likely to be a word. */
export function findWrittenFiles(files: readonly string[], text: string): Array<{ start: number; end: number; path: string }> {
    if (files.length === 0 || !text.includes('.')) return [];
    const names = [...new Set(files.map(nameOf).filter((n) => /[^.]\.[^.]+$/.test(n)))].sort((a, b) => b.length - a.length);
    if (names.length === 0) return [];
    // Whole names only: not the end of a longer path, nor the start of a longer name.
    const re = new RegExp(`(?<![\\p{L}\\p{N}_./\\\\-])(?:${names.map(escapeRe).join('|')})(?![\\p{L}\\p{N}_\\\\/-]|\\.[\\p{L}\\p{N}])`, 'giu');
    return [...text.matchAll(re)].flatMap((m) => {
        const path = writtenFileFor(files, m[0]);
        return path ? [{ start: m.index, end: m.index + m[0].length, path }] : [];
    });
}
