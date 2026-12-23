// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/** A Markdown file is drawn by the chat's own renderer, plus what only files have. */

import { act, fireEvent, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { RenderedContent } from '../MessageBubble';
import { useArtifactStore } from '../../stores/artifactStore';

const FILE = { chat: 'c1', path: 'C:\\docs\\README.md', version: 'v1' };
const show = vi.fn();
const original = useArtifactStore.getState().show;
beforeEach(() => { show.mockReset(); useArtifactStore.setState({ show }); });
afterEach(() => useArtifactStore.setState({ show: original }));

const file = (content: string) => render(<div className="dp-page"><RenderedContent content={content} file={FILE} /></div>).container;

const EVERYTHING = `# One

## Two

A **bold**, *slanted*, ~~struck~~ and \`coded\` line with [a link](https://example.com).

- a
  - b
- [x] done
- [ ] not yet

1. first

> quoted

| A | B |
| --- | ---: |
| x | 12 |

\`\`\`python
def f():  # note
    return "x"
\`\`\`

$$
x^2
$$

---
`;

describe('the same Markdown in the chat and in a file', () => {
    it('comes out as the same elements and classes', () => {
        const inFile = file(EVERYTHING).querySelector('.dp-page')!;
        inFile.querySelectorAll('[data-anchor]').forEach((e) => e.removeAttribute('data-anchor'));
        const inChat = render(<RenderedContent content={EVERYTHING} />).container;
        const ids = (html: string) => html.replace(/ (id|aria-controls)="[^"]*"/g, '');
        expect(ids(inFile.innerHTML)).toBe(ids(inChat.innerHTML));
        expect(inChat.querySelector('.code-block .tok-keyword')?.textContent).toBe('def');
        expect(inChat.querySelector('.code-block code')?.textContent).toBe('def f():  # note\n    return "x"');
    });
});

describe('front matter', () => {
    it('is folded away, not drawn as text', () => {
        const c = file('---\ntitle: Tides\n---\n# Hello');
        expect(c.querySelector('details.md-fields')?.hasAttribute('open')).toBe(false);
        expect(c.querySelector('.md-fields pre')?.textContent).toBe('title: Tides');
        expect(c.querySelectorAll('hr')).toHaveLength(0);
    });
});

describe('links and pictures', () => {
    it('opens a file the document links to in the panel', () => {
        const c = file('See [the guide](docs/guide.md#start) or [`run.py`](../run.py).');
        const links = c.querySelectorAll('.file-name-link');
        links.forEach((l) => fireEvent.click(l));
        expect(show.mock.calls).toEqual([['c1', 'C:\\docs\\docs\\guide.md'], ['c1', 'C:\\run.py']]);
    });

    it('draws a picture beside the document through the preview check', () => {
        const img = file('![A boat](img/boat.png)').querySelector('img')!;
        const url = new URL(img.src, 'http://localhost');
        expect(url.pathname).toMatch(/\/sessions\/c1\/artifacts\/image$/);
        expect(url.searchParams.get('path')).toBe('C:\\docs\\img\\boat.png');
        fireEvent.error(img);
    });

    it('says what a picture was when it cannot be shown', () => {
        const c = file('![A boat](img/boat.png)');
        fireEvent.error(c.querySelector('img')!);
        expect(c.querySelector('img')).toBeNull();
        expect(c.querySelector('.md-image-missing')?.textContent).toBe('A boat');
    });

    it.each(['![x](https://example.com/a.png)', '<img src="https://example.com/a.png" alt="x">', '![x](//example.com/a.png)', '![x](\\\\\\\\server\\\\a.png)', '<picture><source srcset="https://example.com/a.png"><img src="http://example.com/b.png" alt="x"></picture>'])('loads nothing for %s', (md) => {
        const c = file(md);
        expect(c.querySelector('img,source')).toBeNull();
        expect(c.textContent).toContain('x');
    });

    it('goes to a heading without leaving the page', () => {
        const c = file('[Setup](#set-up)\n\n<details>\n<summary>More</summary>\n\n## Set up\n\n</details>');
        const heading = c.querySelector<HTMLElement>('[data-anchor="set-up"]')!;
        const scrolled = vi.spyOn(heading, 'scrollIntoView');
        const went = fireEvent.click(c.querySelector('a[href="#set-up"]')!);
        expect(went).toBe(false);
        expect(scrolled).toHaveBeenCalled();
        expect(document.activeElement).toBe(heading);
        expect(c.querySelector('details')!.open).toBe(true);
        expect(heading.id).toBe('');
    });

    it('leaves the chat as it was: no named headings, no local pictures', () => {
        const c = render(<RenderedContent content={'# Hi\n\n![A boat](img/boat.png)\n\n<b>x</b>'} />).container;
        expect(c.querySelector('[data-anchor], img, b')).toBeNull();
    });
});

describe('what READMEs do', () => {
    const lands = (c: HTMLElement, href: string) => { fireEvent.click(c.querySelector(`a[href="${href}"]`)!); return document.activeElement as HTMLElement; };

    it('jumps to footnotes, named places and the second heading of a name', () => {
        const c = file('Tide[^1] [go](#setup) [again](#fixed-1)\n\n<a name="setup"></a>\n\n## Fixed\n\none\n\n## Fixed\n\ntwo\n\n[^1]: By the moon.');
        expect(lands(c, '#user-content-fn-1').textContent).toContain('By the moon.');
        expect(lands(c, '#setup').dataset.anchor).toBe('setup');
        expect(lands(c, '#fixed-1')).toBe(c.querySelectorAll('h3')[1]);
        expect(c.querySelector('[id^="user-content"]')).toBeNull();
        expect(c.querySelectorAll('a:not([href])')).toHaveLength(0);
    });

    it('keeps every word of a <pre>, and the rows of a table with no closing tags', () => {
        expect(file('<pre><b>Usage:</b> run --all</pre>').textContent).toContain('Usage: run --all');
        const table = file('<table><tr><td>a<td>b<tr><td>c</table>').querySelector('table')!;
        expect([...table.querySelectorAll('tr')].map((r) => r.children.length)).toEqual([2, 1]);
    });

    it('asks for no upload and no other drive by itself', () => {
        const c = file('![x](/api/files/uploads/foo.png) ![y](Z:/a.png) [z](/api/files/uploads/foo.png)');
        expect(c.querySelector('img')).toBeNull();
        expect(c.querySelector('a')).toBeNull();
    });

    it('shows a file nested past the parser as it is written', () => {
        expect(file(`${'>'.repeat(20_000)} deep`).textContent).toContain('deep');
        expect(file('*a_'.repeat(20_000)).querySelector('.md-as-written')).not.toBeNull();
    });
});

describe('a long file', () => {
    it('is drawn as it is scrolled, and at once for a link further down', () => {
        const near: Array<(e: Array<{ isIntersecting: boolean }>) => void> = [];
        vi.stubGlobal('IntersectionObserver', class { constructor(cb: (typeof near)[number]) { near.push(cb); } observe() {} disconnect() {} });
        const text = `[Last](#day-99)\n\n${Array.from({ length: 100 }, (_, i) => `## Day ${i}\n\n${'word '.repeat(200)}\n`).join('\n')}`;
        const c = file(text);
        const days = () => c.querySelectorAll('[data-anchor^="day-"]').length;
        const first = days();
        expect(first).toBeLessThan(40);
        act(() => near[near.length - 1]([{ isIntersecting: true }]));
        expect(days()).toBeGreaterThan(first);
        fireEvent.click(c.querySelector('a[href="#day-99"]')!);
        expect(days()).toBe(100);
        expect(document.activeElement?.textContent).toBe('Day 99');
        vi.unstubAllGlobals();
    });
});

describe('raw HTML in a file', () => {
    it('lays the page out as its author meant', () => {
        const c = file('<h1 align="center">Harbour</h1>\n<p align="center">\n  <a href="docs/a.md"><img src="logo.svg" alt="Logo" width="120"></a><br>\n  Tides &amp; berths\n</p>\n\nPress <kbd>Esc</kbd>, H<sub>2</sub>O.\n\n<!-- hidden note -->\n\n<table><tr><td>one<td>two</table>');
        expect(c.querySelector('.md-centred .md-h2')?.textContent).toBe('Harbour');
        expect(c.querySelector<HTMLImageElement>('.md-centred img')?.getAttribute('width')).toBe('120');
        expect(c.textContent).toContain('Tides & berths');
        expect(c.querySelector('kbd')?.textContent).toBe('Esc');
        expect(c.querySelector('sub')?.textContent).toBe('2');
        expect(c.querySelectorAll('.md-table-wrap td')).toHaveLength(2);
        expect(c.textContent).not.toMatch(/hidden note|<|>/);
    });

    it('keeps a placeholder that only looks like a tag', () => {
        expect(file('Run it with <name> here.').textContent).toBe('Run it with <name> here.');
    });

    it('never runs, styles, frames or posts anything', () => {
        const c = file([
            '<script>window.ran = 1</script>', '<style>body{display:none}</style>', '<img src=x onerror="window.ran=1" style="position:fixed">',
            '<iframe src="https://example.com"></iframe>', '<svg onload="window.ran=1"><script>1</script></svg>', '<a href="javascript:window.ran=1">j</a>',
            '<a href=" java&#115;cript:window.ran=1">k</a>', '<form action="https://example.com"><input name=a><button>Go</button></form>', '<details open ontoggle="window.ran=1"><summary>s</summary>t</details>',
            '<object data="x"></object><embed src="x"><base href="https://example.com"><meta http-equiv="refresh" content="0;url=https://example.com"><link rel=stylesheet href="https://example.com/x.css">',
            '<b id="root" class="modal-overlay">b</b>', '<video src="https://example.com/v.mp4" autoplay></video>',
        ].join('\n\n'));
        expect((window as { ran?: number }).ran).toBeUndefined();
        expect(c.querySelector('script,style,iframe,svg:not(.lucide),form,input,button,object,embed,base,meta,link,video,[style],[id],[class*=overlay]')).toBeNull();
        for (const el of c.querySelectorAll('*')) for (const a of el.attributes) expect(a.name).not.toMatch(/^on/);
        for (const a of c.querySelectorAll('a[href]')) expect(a.getAttribute('href')).toMatch(/^(https?:|#|mailto:)/);
        expect(c.textContent).not.toMatch(/display:none|window\.ran = 1/);
    });

    it('stays quick and shallow on markup made to be slow', () => {
        const started = performance.now();
        const c = file(['<b>'.repeat(20000), `<p ${'a="'.repeat(20000)}`, '<'.repeat(20000), '<!--'.repeat(5000)].join('\n\n'));
        expect(performance.now() - started).toBeLessThan(12_000);
        let deepest = 0;
        for (let e: Element | null = c.querySelector('b'); e; e = e.querySelector(':scope > b')) deepest += 1;
        expect(deepest).toBeLessThan(60);
    }, 30_000);
});
