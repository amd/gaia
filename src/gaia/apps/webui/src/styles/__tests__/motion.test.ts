// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/**
 * GAIA's motion is one system (#5259): every animation and transition takes
 * its duration and easing from the tokens in index.css, and the reduced-motion
 * rule stops all of it. jsdom runs no animations, so this reads the stylesheets.
 */

import { describe, expect, it } from 'vitest';
import { DURATION, UNDO_HOLD } from '../../components/motion/spec';

const CSS_SOURCES = import.meta.glob('/src/**/*.css', {
    query: '?raw',
    import: 'default',
    eager: true,
}) as Record<string, string>;

const REDUCED_QUERY = '@media (prefers-reduced-motion: reduce)';

function stripComments(css: string): string {
    return css.replace(/\/\*[\s\S]*?\*\//g, '');
}

/** [start, end) of every `@media (prefers-reduced-motion: reduce)` block. */
function reducedRanges(css: string): Array<[number, number]> {
    const ranges: Array<[number, number]> = [];
    let from = 0;
    for (;;) {
        const at = css.indexOf(REDUCED_QUERY, from);
        if (at < 0) break;
        let depth = 0;
        let i = css.indexOf('{', at);
        do {
            if (css[i] === '{') depth++;
            else if (css[i] === '}') depth--;
            i++;
        } while (depth > 0 && i < css.length);
        ranges.push([at, i]);
        from = i;
    }
    return ranges;
}

const MOTION_TOKEN = /^--(?:duration|ease|stagger|toast-hold)\b/;

/** Animation/transition timings or easings that don't come from a motion token, outside reduced-motion blocks. */
function hardcodedMotion(): string[] {
    const found: string[] = [];
    const decl = /((?:animation|transition)(?:-[a-z-]+)?)\s*:\s*([^;{}]+)(?=[;}])/g;
    for (const [file, raw] of Object.entries(CSS_SOURCES)) {
        const css = stripComments(raw);
        const skip = reducedRanges(css);
        for (const m of css.matchAll(decl)) {
            if (skip.some(([a, b]) => m.index! >= a && m.index! < b)) continue;
            // A fallback or a non-motion variable is a hidden literal.
            const foreign = [...m[2].matchAll(/var\(\s*(--[\w-]+)\s*(,)?/g)]
                .some(([, name, fallback]) => fallback || !MOTION_TOKEN.test(name));
            const value = m[2].replace(/var\([^)]*\)/g, '');
            const time = /(?<![\w-])(?!0s\b)\d*\.?\d+m?s\b/.test(value);
            const easing = /(?<![\w-])(ease(-in|-out|-in-out)?|linear|cubic-bezier|steps)(?![\w-])/.test(value);
            if (foreign || time || easing) found.push(`${file}: ${m[1]}: ${m[2].trim()}`);
        }
    }
    return found;
}

describe('motion system', () => {
    it('takes every duration and easing from the motion tokens', () => {
        expect(hardcodedMotion()).toEqual([]);
    });

    it('defines every motion token it uses', () => {
        const index = CSS_SOURCES['/src/styles/index.css'];
        const used = new Set<string>();
        for (const raw of Object.values(CSS_SOURCES)) {
            for (const m of stripComments(raw).matchAll(/var\((--(?:duration|ease|stagger|toast-hold)[\w-]*)\)/g)) used.add(m[1]);
        }
        const missing = [...used].filter((name) => !new RegExp(`${name}\\s*:`).test(index));
        expect(missing).toEqual([]);
    });

    it('stops every animation and transition under reduced motion', () => {
        const css = stripComments(CSS_SOURCES['/src/styles/index.css']);
        const block = reducedRanges(css).map(([a, b]) => css.slice(a, b)).join('\n');
        expect(block).toMatch(/\*,\s*\*::before,\s*\*::after\s*\{/);
        expect(block).toMatch(/animation-duration:\s*0\.01ms\s*!important/);
        expect(block).toMatch(/animation-iteration-count:\s*1\s*!important/);
        expect(block).toMatch(/transition-duration:\s*0\.01ms\s*!important/);
        expect(block).toMatch(/scroll-behavior:\s*auto\s*!important/);
    });

    it('drops the live status shimmer under reduced motion', () => {
        const css = stripComments(CSS_SOURCES['/src/styles/motion.css']);
        const block = reducedRanges(css).map(([a, b]) => css.slice(a, b)).join('\n');
        expect(block).toMatch(/\.thinking-indicator\.is-live \.thinking-indicator-text\s*\{[^}]*mask-image:\s*none/);
    });

    // Keyframe names are global: two definitions of one name and the stylesheet
    // that loads last wins everywhere, so a toast started sliding the way the
    // Memory page's did once that page had been opened.
    it('gives every keyframe one definition, and uses each one', () => {
        const css = Object.fromEntries(Object.entries(CSS_SOURCES).map(([file, raw]) => [file, stripComments(raw)]));
        const defined = new Map<string, string[]>();
        for (const [file, text] of Object.entries(css))
            for (const m of text.matchAll(/@keyframes\s+([\w-]+)/g)) defined.set(m[1], [...(defined.get(m[1]) ?? []), file]);
        expect(defined.size).toBeGreaterThan(30);
        const all = Object.values(css).join('\n');
        const twice = [...defined].filter(([, files]) => files.length > 1).map(([name, files]) => `${name}: ${files.join(', ')}`);
        const unused = [...defined.keys()].filter((name) => !new RegExp(`animation(?:-name)?\\s*:[^;{}]*\\b${name}\\b`).test(all));
        expect({ twice, unused }).toEqual({ twice: [], unused: [] });
    });

    it('gives every enter and exit a short cross-fade under reduced motion, never an instant change', () => {
        const raw = CSS_SOURCES['/src/components/motion/motion.css'];
        expect(raw).toBeTruthy();
        const css = stripComments(raw);
        const block = reducedRanges(css).map(([a, b]) => css.slice(a, b)).join('\n');
        // The global rule makes animations 0.01 ms; these rules must out-rank it and keep --duration-fast.
        expect(block).toMatch(/\.presence\.is-entering,\s*\.presence\.is-exiting\s*\{[^}]*animation-duration:\s*var\(--duration-fast\)\s*!important/);
        expect(block).toMatch(/\.presence\.is-entering\s*\{\s*animation-name:\s*presenceFadeIn\s*!important/);
        expect(block).toMatch(/\.presence\.is-exiting\s*\{\s*animation-name:\s*presenceFadeOut\s*!important/);
    });

    it('defines an exit for every Presence kind, entering at --duration and leaving at --duration-fast', () => {
        const css = stripComments(CSS_SOURCES['/src/components/motion/motion.css']);
        for (const kind of ['Fade', 'SlideUp', 'SlideDown', 'Height']) {
            expect(css).toMatch(new RegExp(`@keyframes presence${kind}In\\b`));
            expect(css).toMatch(new RegExp(`@keyframes presence${kind}Out\\b`));
        }
        expect(css).toMatch(/\.presence\.is-entering\s*\{\s*animation:\s*presenceFadeIn var\(--duration\) var\(--ease\)/);
        expect(css).toMatch(/\.presence\.is-exiting\s*\{\s*animation:\s*presenceFadeOut var\(--duration-fast\) var\(--ease\) forwards/);
        expect(css).toMatch(/--presence-offset:\s*8px/);
    });

    it('keeps the JS durations equal to the tokens, and the undo hold at 5 s', () => {
        const index = stripComments(CSS_SOURCES['/src/styles/index.css']);
        const ms = (name: string) => Number(new RegExp(`${name}:\\s*(\\d+)ms`).exec(index)?.[1]);
        expect({ fast: ms('--duration-fast'), standard: ms('--duration'), slow: ms('--duration-slow') }).toEqual(DURATION);
        expect(ms('--undo-hold')).toBe(5000);
        expect(UNDO_HOLD).toBe(ms('--undo-hold'));
    });

    it('loops only on live state, never on an idle view', () => {
        const css = Object.values(CSS_SOURCES).map(stripComments).join('\n');
        const loops = [...css.matchAll(/([^{}]+)\{[^{}]*animation(?:-iteration-count)?:[^;}]*\binfinite\b[^}]*\}/g)]
            .map((m) => m[1].trim());
        // Each looping selector is drawn only while something is running.
        const live = /spin|spinner|is-live|cursor|thinking-dots|skeleton|starting|is-running/;
        expect(loops.filter((selector) => !live.test(selector))).toEqual([]);
    });
});
