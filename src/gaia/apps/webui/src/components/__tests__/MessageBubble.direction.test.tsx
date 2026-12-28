// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Each block of an answer picks its own direction, so a mixed Arabic/English
// answer reads right to left where it is Arabic; code always reads left to right.

import { describe, expect, it } from 'vitest';
import { render } from '@testing-library/react';
import { MessageBubble, RenderedContent } from '../MessageBubble';
import { markStrayDirection } from '../CalendarApproval';
import type { Message } from '../../types';

const ANSWER = [
    '## ملخص التقرير',
    '',
    'يغطي التقرير الربع الثالث.',
    '',
    'The report covers Q3.',
    '',
    '- البند الأول',
    '- Second item',
    '',
    '> اقتباس من المستند',
    '',
    '| العمود | Value |',
    '| --- | --- |',
    '| أ | 1 |',
    '',
    'Run `gaia init` first.',
    '',
    '```python',
    'print("مرحبا")',
    '```',
].join('\n');

describe('text direction in an answer', () => {
    it.each([
        ['rtl', 'مقدمة', 'The action items from the Aug 28 meeting are'],
        ['ltr', 'Introduction', 'البنود المطلوبة هي'],
    ])('keeps the cursor in the last paragraph in the %s interface', (dir, first, last) => {
        const content = `${first}\n\n${last}`;
        const { container, rerender } = render(<div dir={dir}><RenderedContent content={content} isStreaming showCursor /></div>);
        const paragraph = container.querySelector('.md-content > p:last-child');
        expect(paragraph).toHaveAttribute('dir', 'auto');
        expect(paragraph).toHaveTextContent(last);
        expect(container.querySelectorAll('.cursor')).toHaveLength(1);
        expect(paragraph?.lastElementChild).toHaveClass('cursor');

        rerender(<div dir={dir}><RenderedContent content={content} /></div>);
        expect(container.querySelector('.cursor')).toBeNull();
        expect(container.querySelector('.md-content > p:last-child')).toHaveTextContent(last);
    });

    it.each(['- item', '```\nexample\n```'])('leaves the cursor outside a final block: %s', (content) => {
        const { container } = render(<RenderedContent content={content} isStreaming showCursor />);
        expect(container.querySelector('.md-content > .cursor:last-child')).toBeInTheDocument();
    });

    it('shows and removes the cursor while the same words stay on screen', () => {
        const content = 'The next step';
        const { container, rerender } = render(<RenderedContent content={content} isStreaming />);
        expect(container.querySelector('.cursor')).toBeNull();
        rerender(<RenderedContent content={content} isStreaming showCursor />);
        expect(container.querySelector('p > .cursor')).toBeInTheDocument();
        rerender(<RenderedContent content={content} isStreaming />);
        expect(container.querySelector('.cursor')).toBeNull();
    });

    it.each([
        ['ltr', 'التقرير.pdf is ready.', 'التقرير.pdf'],
        ['ltr', 'الاجتماع.wav is ready.', 'الاجتماع.wav'],
        ['ltr', 'صورة.3gp is ready.', 'صورة.3gp'],
        ['ltr', '“ملف الاجتماع.3g2” is ready.', 'ملف الاجتماع.3g2'],
        ['ltr', 'تقرير.ps1 is a script.', 'تقرير.ps1'],
        ['ltr', 'סיכום.PDF is ready.', 'סיכום.PDF'],
        ['ltr', 'التقرير.pdf — Summary: النتائج', 'التقرير.pdf'],
        ['ltr', '“تقرير شهر مايو.xlsx” is ready.', 'تقرير شهر مايو.xlsx'],
        ['ltr', 'التقرير.pdf، صفحة.docx are ready.', 'التقرير.pdf'],
        ['rtl', 'التقرير.pdf — الملخص: Summary', 'التقرير.pdf'],
        ['rtl', 'هذا تقرير.pdf in English.', 'تقرير.pdf'],
    ])('lets the prose set %s direction around a bare filename: %s', (direction, content, name) => {
        const { container, rerender } = render(<RenderedContent content={content} isStreaming showCursor />);
        const check = () => {
            const paragraph = container.querySelector('p')!;
            expect(paragraph.textContent).toBe(content);
            expect(paragraph.matches(`:dir(${direction})`)).toBe(true);
            expect(paragraph.querySelector('bdi[dir="ltr"]')?.textContent).toBe(name);
            expect(paragraph.querySelector('a, [role="button"]')).toBeNull();
        };
        check();
        expect(container.querySelector('p > .cursor:last-child')).toBeInTheDocument();
        rerender(<RenderedContent content={content} />);
        check();
        expect(container.querySelector('.cursor')).toBeNull();
    });

    it('leaves dotted words, unknown suffixes and partial paths as text', () => {
        const content = 'هذا.نص تقرير.pdf.other ملف.abc /tmp/التقرير.pdf';
        const { container } = render(<RenderedContent content={content} />);
        expect(container.querySelector('p')?.textContent).toBe(content);
        expect(container.querySelector('bdi')).toBeNull();
    });

    it.each([
        ['**التقرير.pdf** is ready.', 'strong'],
        ['_الملف.zip_ is ready.', 'em'],
        ['[الملف.doc](https://example.org) is ready.', 'a'],
        ['**[الملف.xls](https://example.org)** is ready.', 'strong a'],
        ['التقرير.ppt **is ready.**', 'p'],
    ])('uses the surrounding words for a formatted filename in %s', (content, parent) => {
        const { container } = render(<RenderedContent content={content} />);
        const p = container.querySelector('p')!;
        expect(p.matches(':dir(ltr)')).toBe(true);
        expect(container.querySelector(parent + ' > bdi')?.textContent).toMatch(/^ال/);
        if (parent.includes('a')) {
            expect(p.querySelectorAll('a')).toHaveLength(1);
            expect(p.querySelector('a')).toHaveAttribute('href', 'https://example.org');
        }
    });

    it.each(['1.5 MB', '١٫٥ MB', '١٢ MiB', '2,5 MB'])('keeps the first filename on the right with a size of %s', (size) => {
        const { container } = render(<RenderedContent content={'- التقرير.pdf (' + size + ')'} />);
        expect(container.querySelector('li')?.matches(':dir(rtl)')).toBe(true);
        expect(container.querySelector('li > .md-filename-line')).toHaveTextContent('التقرير.pdf (' + size + ')');
    });

    it.each(['', 'التقرير.pdf '])('keeps an isolated server address in a single text node after %s', (prefix) => {
        const content = prefix + 'خادم النماذج المحلي على \u2068127.0.0.1:13305\u2069 لا يستجيب';
        const { container } = render(<RenderedContent content={content} />);
        const nodes = Array.from(container.querySelector('p')!.childNodes);
        expect(nodes.some(node => node.nodeType === Node.TEXT_NODE && node.textContent?.includes('127.0.0.1:13305'))).toBe(true);
    });

    it('keeps a filename and its size together while the cursor follows it', () => {
        const content = 'التقرير.pdf (1.5 MB)';
        const { container, rerender } = render(<RenderedContent content={content} isStreaming showCursor />);
        expect(container.querySelector('p > .md-filename-line')).toHaveTextContent(content);
        expect(container.querySelector('p > .cursor:last-child')).toBeInTheDocument();
        rerender(<RenderedContent content={content} />);
        expect(container.querySelector('p > .md-filename-line')).toHaveTextContent(content);
        expect(container.querySelector('.cursor')).toBeNull();
    });

    it('keeps the user-facing filename on a linked upload', () => {
        const content = '[التقرير.pdf](/api/files/uploads/stored.pdf) is ready.';
        const { container } = render(<RenderedContent content={content} />);
        const link = container.querySelector('.attachment-link');
        expect(link).toHaveTextContent('التقرير.pdf');
        expect(link).toHaveAttribute('title', 'التقرير.pdf');
        expect(container.querySelector('p')?.matches(':dir(ltr)')).toBe(true);
    });

    it('keeps Arabic filenames and their list markers on the right without a caption', () => {
        const content = [
            'وجدت هذه الملفات:', 'التقرير.pdf', '“راجع ملف التقرير.pdf”',
            '- التقرير.pdf\n- الميزانية.xlsx (2 MB)\n- **المشروع.zip**\n- التقرير.pdf، الميزانية.xlsx',
        ].join('\n\n');
        const { container } = render(<RenderedContent content={content} />);
        const lines = container.querySelectorAll('p, li');
        expect(lines).toHaveLength(7);
        for (const line of lines) {
            expect(line.matches(':dir(rtl)'), line.textContent ?? '').toBe(true);
        }
    });

    it('keeps genuine Arabic prose and existing file links intact', () => {
        const content = 'تقرير: English summary.\n\nالتقرير.pdf is in C:\\docs\\التقرير.pdf';
        const { container } = render(<RenderedContent content={content} />);
        const [prose, caption] = container.querySelectorAll('p');
        expect(prose.matches(':dir(rtl)')).toBe(true);
        expect(prose.querySelector('bdi')).toBeNull();
        expect(caption.matches(':dir(ltr)')).toBe(true);
        expect(caption.querySelectorAll('.file-path-link')).toHaveLength(1);
        expect(caption.querySelector('.file-path-link')).toHaveTextContent('C:\\docs\\التقرير.pdf');
        expect(caption.querySelectorAll('bdi')).toHaveLength(1);
    });

    it('gives every paragraph, heading, list item, quote and table dir="auto"', () => {
        const { container } = render(<RenderedContent content={ANSWER} />);
        const blocks = container.querySelectorAll('p, h3, ul, li, blockquote, table');
        expect(blocks.length).toBeGreaterThan(8);
        for (const el of blocks) expect(el, el.outerHTML).toHaveAttribute('dir', 'auto');
    });

    it('lets a table\'s cells follow the table, since auto skips a cell with its own direction', () => {
        const { container } = render(<RenderedContent content={ANSWER} />);
        for (const cell of container.querySelectorAll('td, th')) expect(cell, cell.outerHTML).not.toHaveAttribute('dir');
    });

    it('keeps inline code and code blocks left to right', () => {
        const { container } = render(<RenderedContent content={ANSWER} />);
        expect(container.querySelector('code.inline-code')).toHaveAttribute('dir', 'ltr');
        expect(container.querySelector('.code-block')).toHaveAttribute('dir', 'ltr');
    });

    it('applies to what the user typed too', () => {
        const message: Message = {
            id: 1, session_id: 's', role: 'user', content: 'ما هي النتائج الرئيسية؟', created_at: '2026-01-01T00:00:00Z',
        } as Message;
        const { container } = render(<MessageBubble message={message} />);
        expect(container.querySelector('.msg-body p')).toHaveAttribute('dir', 'auto');
    });
});

describe('direction characters in what the user typed', () => {
    const userBubble = (content: string) => render(<MessageBubble message={{
        id: 1, session_id: 's', role: 'user', content, created_at: '2026-01-01T00:00:00Z',
    } as Message} />).container.querySelector('.msg-body')!.textContent;

    it('marks an override so the rest of the message is not drawn reversed', () => {
        expect(userBubble('Open report\u202Etxt.md please')).toBe('Open report[U+202E]txt.md please');
    });

    it('marks every embedding and override, and isolates left unpaired', () => {
        expect(markStrayDirection('a\u202Ab\u202Bc\u202Cd\u202De\u202Ef')).toBe('a[U+202A]b[U+202B]c[U+202C]d[U+202D]e[U+202E]f');
        expect(markStrayDirection('x\u2067y')).toBe('x[U+2067]y');
        expect(markStrayDirection('x\u2069y')).toBe('x[U+2069]y');
        expect(markStrayDirection('\u2066a\n\u2069b')).toBe('[U+2066]a\n[U+2069]b');
    });

    it('keeps Arabic, Hebrew, marks, joiners and paired isolates as written', () => {
        const kept = 'ما هي النتائج؟ שלום \u200F\u200E \u200D\u200C 👩\u200D💻 \u2067عربي\u2069 \u2066\u2068x\u2069\u2069';
        expect(markStrayDirection(kept)).toBe(kept);
        expect(userBubble(kept)).toBe(kept);
    });
});
