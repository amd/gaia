// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Wide answer content scrolls sideways inside its own box. The page-wide
 * scrollbar thumb is the same colour as a table's border, so without its own
 * scrollbar colour a clipped table gives no sign that more columns exist.
 */

import { describe, it, expect } from 'vitest';
import bubbleCss from '../MessageBubble.css?raw';

const rule = (selector: string) => {
    const i = bubbleCss.indexOf(`${selector} {`);
    expect(i, `${selector} rule missing`).toBeGreaterThanOrEqual(0);
    return bubbleCss.slice(i, bubbleCss.indexOf('}', i));
};

describe('MessageBubble horizontal scroll cue', () => {
    it.each(['.md-table-wrap', '.code-block pre'])('%s shows a visible thin scrollbar', (selector) => {
        expect(rule(selector)).toMatch(/overflow-x:\s*auto/);
        expect(rule(selector)).toMatch(/--thumb:\s*var\(--text-/);
        const both = ':is(.md-table-wrap, .code-block pre)';
        expect(rule(`${both}::-webkit-scrollbar`)).toMatch(/height:\s*6px/);
        expect(rule(`${both}::-webkit-scrollbar-thumb`)).toMatch(/background:\s*var\(--thumb\)/);
        expect(rule(both)).toMatch(/scrollbar-color:\s*var\(--thumb\)\s+transparent/);
    });

    // Either one puts text on its own see-through layer, where Windows draws it thicker and softer.
    it('keeps the text around it sharp on Windows', () => {
        expect(rule('.md-table-wrap')).not.toMatch(/scrollbar-width/);
        expect(rule('.code-block pre')).not.toMatch(/scrollbar-width/);
        expect(rule('\n.msg')).toMatch(/animation:\s*msgFadeIn[^;]*\bbackwards;/);
    });

    it('fades the far edge of a wide table until it is scrolled to the end', () => {
        const css = rule('.md-table-wrap');
        expect(css).toMatch(/animation-timeline:\s*scroll\(self x\)/);
        const frames = bubbleCss.slice(bubbleCss.indexOf('@keyframes md-table-fade'));
        expect(frames).toMatch(/0%,\s*90%\s*\{\s*mask-image:\s*linear-gradient\(to var\(--fade-to\), black calc\(100% - 40px\), transparent\)/);
        expect(frames).toMatch(/100%\s*\{\s*mask-image:\s*linear-gradient\(to var\(--fade-to\), black 100%/);
    });
});
