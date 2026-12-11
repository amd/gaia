// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect } from 'vitest';
import { REMOTE_IMAGE_CLASS, rehypeRemoteImageLinks, safeUrlTransform } from '../markdown';

describe('safeUrlTransform — image sources', () => {
    it.each([
        'https://example.com/x.png',
        'http://example.com/x.png',
        'http://localhost:4200/api/files/image?path=x.png',
        'http://127.0.0.1:13305/x.png',
        'data:image/png;base64,iVBORw0KGgo=',
        '#frag',
        'mailto:a@example.com',
        '/api/media/image/x.png',
    ])('loads nothing from %s', (url) => {
        expect(safeUrlTransform(url, 'src')).toBe('');
    });

    it('still loads an image the composer uploaded', () => {
        expect(safeUrlTransform('/api/files/uploads/x.png', 'src')).toBe('/api/files/uploads/x.png');
    });

    it('leaves link targets as they were', () => {
        expect(safeUrlTransform('https://example.com/x.png', 'href')).toBe('https://example.com/x.png');
        expect(safeUrlTransform('#frag', 'href')).toBe('#frag');
    });
});

type Node = { type: string; tagName?: string; properties?: Record<string, unknown>; children?: Node[]; value?: string };

const img = (src: string, alt = ''): Node => ({ type: 'element', tagName: 'img', properties: { src, alt }, children: [] });
const el = (tagName: string, children: Node[], properties: Record<string, unknown> = {}): Node => ({ type: 'element', tagName, properties, children });

function run(tree: Node): Node {
    (rehypeRemoteImageLinks() as (t: Node) => void)(tree);
    return tree;
}

describe('rehypeRemoteImageLinks', () => {
    it('replaces a remote image with a link labelled by its alt text', () => {
        const tree = run({ type: 'root', children: [el('p', [img('https://example.com/x.png', 'a chart')])] });

        expect(tree.children![0].children![0]).toEqual({
            type: 'element',
            tagName: 'a',
            properties: { href: 'https://example.com/x.png', className: [REMOTE_IMAGE_CLASS] },
            children: [{ type: 'text', value: 'a chart' }],
        });
    });

    it('leaves an upload image alone', () => {
        const upload = img('/api/files/uploads/x.png', 'shot');
        const tree = run({ type: 'root', children: [upload] });

        expect(tree.children![0]).toBe(upload);
    });

    it('reaches images nested deep in the tree', () => {
        const tree = run({ type: 'root', children: [el('ul', [el('li', [el('strong', [img('http://example.com/x.png')])])])] });

        expect(tree.children![0].children![0].children![0].children![0].tagName).toBe('a');
    });

    it('makes a remote image inside a link plain text', () => {
        const tree = run({ type: 'root', children: [el('a', [el('span', [img('https://example.com/b.svg', 'badge')])], { href: 'https://example.com' })] });

        expect(tree.children![0].children![0].children![0]).toEqual({ type: 'text', value: 'badge' });
    });
});
