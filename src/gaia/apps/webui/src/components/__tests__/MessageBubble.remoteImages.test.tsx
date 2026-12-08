// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A reply's markdown images: remote ones never load by themselves, the app's own uploads do. */

import { describe, it, expect } from 'vitest';
import { render } from '@testing-library/react';
import { MessageBubble } from '../MessageBubble';
import type { Message } from '../../types';

const baseMessage: Message = {
    id: 1,
    session_id: 'sess-1',
    role: 'assistant',
    content: '',
    created_at: '2026-12-07T00:00:00.000Z',
    rag_sources: null,
};

function renderReply(content: string) {
    return render(<MessageBubble message={{ ...baseMessage, content }} />).container;
}

describe('remote images in a reply', () => {
    it.each([
        'https://example.com/pixel.png?d=the%20user%27s%20notes',
        'http://example.com/pixel.png',
        'HTTPS://EXAMPLE.COM/PIXEL.PNG',
    ])('shows %s as a link, not an image', (url) => {
        const page = renderReply(`Here it is: ![a chart](${url})`);

        expect(page.querySelector('img')).toBeNull();
        const link = page.querySelector('a.md-remote-image');
        expect(link?.getAttribute('href')).toBe(url);
        expect(link?.getAttribute('target')).toBe('_blank');
        expect(link?.getAttribute('rel')).toContain('noopener');
        expect(link?.textContent).toBe('a chart');
        expect(link?.getAttribute('title')).toMatch(/opens in your browser/);
    });

    it('labels an image with no alt text by its address', () => {
        const page = renderReply('![](https://example.com/x.png)');

        expect(page.querySelector('img')).toBeNull();
        expect(page.querySelector('a.md-remote-image')?.textContent).toBe('https://example.com/x.png');
    });

    it('turns a reference-style image into a link too', () => {
        const page = renderReply('See ![the logo][logo].\n\n[logo]: https://example.com/logo.png');

        expect(page.querySelector('img')).toBeNull();
        expect(page.querySelector('a.md-remote-image')?.getAttribute('href')).toBe('https://example.com/logo.png');
    });

    it('keeps an image inside a link as text, with no link nested in a link', () => {
        const page = renderReply('[![badge](https://example.com/b.svg)](https://example.com/project)');

        expect(page.querySelector('img')).toBeNull();
        expect(page.querySelector('a a')).toBeNull();
        const link = page.querySelector('a');
        expect(link?.getAttribute('href')).toBe('https://example.com/project');
        expect(link?.textContent).toBe('badge');
    });

    it.each([
        '//example.com/x.png',
        'data:image/png;base64,iVBORw0KGgo=',
        'data:image/svg+xml,<svg/>',
        'file:///C:/Users/me/secret.png',
        'javascript:alert(1)',
        '/api/files/image?path=C:/Users/me/x.png',
        'x.png',
    ])('loads nothing for %s and shows its alt text', (url) => {
        const page = renderReply(`![shown instead](${url})`);

        expect(page.querySelector('img')).toBeNull();
        expect(page.textContent).toContain('shown instead');
    });

    it('turns a remote image in a list or table into a link as well', () => {
        const page = renderReply('- ![one](https://example.com/1.png)\n\n| a |\n|---|\n| ![two](https://example.com/2.png) |');

        expect(page.querySelector('img')).toBeNull();
        expect(page.querySelectorAll('a.md-remote-image')).toHaveLength(2);
    });
});

describe("the app's own images in a reply", () => {
    it('shows an uploaded image inline from the backend', () => {
        const page = renderReply('![screenshot](/api/files/uploads/0b9e7a52-shot.png)');

        const img = page.querySelector('img.md-image');
        expect(img?.getAttribute('src')).toBe('/api/files/uploads/0b9e7a52-shot.png');
        expect(img?.getAttribute('alt')).toBe('screenshot');
        expect(page.querySelector('a.md-remote-image')).toBeNull();
    });

    it('keeps an ordinary link a plain link', () => {
        const page = renderReply('[docs](https://amd-gaia.ai/docs)');

        expect(page.querySelector('a.md-remote-image')).toBeNull();
        expect(page.querySelector('a.md-link')?.getAttribute('href')).toBe('https://amd-gaia.ai/docs');
    });
});
