// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * An answer whose Markdown can't be drawn shows as written in its own bubble,
 * instead of replacing the whole chat with the error screen (#11471).
 */

import { render } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { MessageBubble } from '../MessageBubble';
import type { Message } from '../../types';

vi.mock('../../services/api');

vi.mock('temml', async (importOriginal) => {
    const real = await importOriginal<typeof import('temml')>();
    const renderToString = (tex: string, options?: object) => {
        if (tex === 'boom') throw new Error('formula renderer crashed');
        return real.default.renderToString(tex, options);
    };
    return { ...real, default: { ...real.default, renderToString }, renderToString };
});

function renderAnswer(content: string) {
    const message: Message = { id: 1, session_id: 's', role: 'assistant', content, created_at: '', rag_sources: null };
    return render(<MessageBubble message={message} />);
}

afterEach(() => {
    vi.restoreAllMocks();
});

describe('malformed markdown', () => {
    it('shows thousands of nested quote markers as written instead of crashing', () => {
        vi.spyOn(console, 'error').mockImplementation(() => {});
        const content = `Before\n\n${'>'.repeat(3000)} tail`;
        const { container } = renderAnswer(content);
        const raw = container.querySelector('.md-raw');
        expect(raw).not.toBeNull();
        expect(raw!.textContent).toBe(content);
    });

    it('keeps the answer when one of its parts fails to render', () => {
        vi.spyOn(console, 'error').mockImplementation(() => {});
        const content = 'Intro text\n\n$$\nboom\n$$';
        const { container } = renderAnswer(content);
        const raw = container.querySelector('.md-raw');
        expect(raw).not.toBeNull();
        expect(raw!.textContent).toBe(content);
    });

    it('formats well-formed markdown as before', () => {
        const { container } = renderAnswer('> quoted **bold**');
        expect(container.querySelector('.md-raw')).toBeNull();
        expect(container.querySelector('blockquote strong')?.textContent).toBe('bold');
    });
});
