// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Files the pane shows without editing: each type's view, stepping through an answer's files, the keyboard, and following the disk. */

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ArtifactPane } from '../ArtifactPane';
import { useArtifactStore } from '../../../stores/artifactStore';
import { useChatStore } from '../../../stores/chatStore';
import { useSessionPanelStore } from '../../../stores/sessionPanelStore';
import { stripIsolates } from '../../../i18n/registry';
import * as documents from '../../../services/artifactApi';
import * as api from '../../../services/api';
import { ApiError } from '../../../services/api';
import type { DocumentEvent, FilePreview, PreviewContent } from '../../../types/artifact';
import type { Message } from '../../../types';

vi.mock('../../../services/artifactApi');
vi.mock('../../../services/api', async (real) => ({
    ...(await real<typeof import('../../../services/api')>()),
    openFileInApp: vi.fn(),
    openFileOrFolder: vi.fn(),
}));

const CHAT = 'chat-1';
const at = (name: string) => `C:\\Users\\me\\icons\\${name}`;
const ICONS = ['sun', 'cloud', 'rain', 'snow', 'wind', 'fog', 'storm', 'moon'].map((n) => at(`${n}.svg`));

let info: Partial<FilePreview> = {};
let content: Partial<PreviewContent> = {};
let push: (event: DocumentEvent) => void = () => undefined;

const pane = () => document.querySelector<HTMLElement>('.document-pane')!;
const said = () => stripIsolates(pane().textContent ?? '');
const show = (path: string, page?: number) => act(() => useArtifactStore.getState().show(CHAT, path, page));
const answered = (...paths: string[]) => useChatStore.setState({
    messages: [{ id: 2, session_id: CHAT, role: 'assistant', content: '', created_at: '', rag_sources: null, turnSummary: { files: paths.map((path) => ({ path, name: path })) } } as unknown as Message],
});

async function open(path: string, viewer: FilePreview['viewer'], body: Partial<PreviewContent> = {}) {
    info = { viewer };
    content = body;
    render(<ArtifactPane />);
    show(path);
    await waitFor(() => expect(documents.watchPreview).toHaveBeenCalled());
}

beforeEach(() => {
    vi.clearAllMocks();
    window.localStorage.clear();
    info = {};
    content = {};
    useChatStore.setState({ currentSessionId: CHAT, isStreaming: false, messages: [] });
    act(() => useChatStore.getState().setLocale('en'));
    useSessionPanelStore.getState().reload();
    useArtifactStore.getState().reload();
    vi.mocked(documents.previewFile).mockImplementation(async (_chat, path) => ({
        path, name: path.split('\\').pop()!, size: 1229, modified: 1, version: 'v1', viewer: 'image', openable: true, ...info,
    }));
    vi.mocked(documents.previewContent).mockImplementation(async () => ({ format: 'text', text: '', tables: [], pages: [], page_count: 0, truncated: false, ...content }));
    vi.mocked(documents.watchPreview).mockImplementation((_chat, _path, onEvent) => { push = onEvent; return () => undefined; });
    vi.mocked(documents.documentImageUrl).mockImplementation((_chat, path, stamp) => `/image?path=${encodeURIComponent(path)}&v=${stamp}`);
    vi.mocked(documents.pdfPageUrl).mockImplementation((_chat, _path, page, width) => `/page?page=${page}&width=${width}`);
    vi.mocked(documents.mediaPreviewUrl).mockImplementation(() => '/media');
    vi.mocked(api.openFileInApp).mockResolvedValue({ status: 'ok', path: '' });
    vi.mocked(api.openFileOrFolder).mockResolvedValue({ status: 'ok', path: '' });
});

describe('each type', () => {
    it('draws an SVG only in an <img>, with its type and size', async () => {
        await open(ICONS[0], 'image');
        expect(pane().querySelector<HTMLImageElement>('.fv-picture')!.src).toContain('sun.svg');
        expect(pane().querySelector('iframe, object, embed')).toBeNull();
        expect(said()).toContain('Image · 1.2 KB');
    });

    it('puts a web page in a frame that can do nothing, and can show its source', async () => {
        await open(at('a.html'), 'html', { text: '<h1>Hi</h1><script>alert(1)</script>' });
        const frame = pane().querySelector('iframe')!;
        expect(frame.getAttribute('sandbox')).toBe('');
        expect(frame.getAttribute('src')).toBeNull();
        expect(frame.getAttribute('srcdoc')).toContain('<h1>Hi</h1>');
        expect(frame.getAttribute('srcdoc')).not.toContain('<script');
        fireEvent.click(screen.getByRole('button', { name: 'Source' }));
        expect(pane().querySelector('iframe')).toBeNull();
        expect(pane().querySelector('.fv-source')!.textContent).toBe('<h1>Hi</h1><script>alert(1)</script>');
    });

    it('numbers and marks code', async () => {
        await open(at('a.py'), 'text', { text: 'def f():\n    pass\n' });
        expect(pane().querySelector('.fv-lines')!.textContent).toBe('1\n2');
        expect(pane().querySelector('.tok-keyword')!.textContent).toBe('def');
    });

    it('shows a workbook a sheet at a time, and says when rows are left out', async () => {
        const sheet = { more_rows: false, more_columns: false };
        await open(at('a.xlsx'), 'table', { format: 'tables', tables: [{ name: 'Costs', rows: [['Item', 'Price'], ['Rope', '12']], ...sheet, more_rows: true }, { name: 'Notes', rows: [], ...sheet }] });
        expect(screen.getAllByRole('columnheader').map((c) => c.textContent)).toEqual(['Item', 'Price']);
        expect(said()).toContain('Showing the first 2 rows.');
        fireEvent.click(screen.getByRole('button', { name: 'Notes' }));
        expect(said()).toContain('This sheet is empty.');
    });

    it('draws a PDF a page at a time, as pictures', async () => {
        await open(at('a.pdf'), 'pdf', { format: 'pages', pages: [[300, 400], [400, 300]], page_count: 900, truncated: true });
        const pages = [...pane().querySelectorAll<HTMLImageElement>('.fv-pdf-page')];
        expect(pages.map((p) => stripIsolates(p.alt))).toEqual(['Page 1 of 900', 'Page 2 of 900']);
        expect(pages.every((p) => p.getAttribute('loading') === 'lazy')).toBe(true);
        expect(said()).toContain('Showing the first 2 of 900 pages.');
    });

    it('shows the words on each slide, and says that is all it shows', async () => {
        await open(at('a.pptx'), 'document', { format: 'slides', text: 'One\fTwo' });
        expect(said()).toContain('Slide 1One');
        expect(said()).toContain('Slide 2Two');
        expect(said()).toContain('Text only.');
    });

    it.each([['a.mp3', 'audio'], ['a.mp4', 'video']] as const)('plays %s, and says when it can\'t', async (name, viewer) => {
        await open(at(name), viewer);
        const player = pane().querySelector(viewer)!;
        expect(player.hasAttribute('controls')).toBe(true);
        fireEvent.error(player);
        expect(said()).toContain('This file can\'t be played here.');
    });

    it('is honest about a type it can\'t show, and offers what it can do', async () => {
        await open(at('a.zip'), 'none');
        expect(said()).toContain('No preview for this type of file.');
        fireEvent.click(screen.getByRole('button', { name: 'Open' }));
        expect(api.openFileInApp).toHaveBeenCalledWith(at('a.zip'), CHAT);
        fireEvent.click(screen.getAllByRole('button', { name: 'Show in folder' })[1]);
        expect(api.openFileOrFolder).toHaveBeenCalledWith(at('a.zip'), true, CHAT);
    });

    it('says a file is empty', async () => {
        await open(at('a.csv'), 'empty');
        expect(said()).toContain('This file is empty.');
    });

    it('says only the start of a long log is shown', async () => {
        info = { size: 104_857_600 };
        content = { text: 'line\n', truncated: true };
        vi.mocked(documents.previewFile).mockResolvedValue({ path: at('a.log'), name: 'a.log', size: 104_857_600, modified: 1, version: 'v1', viewer: 'text', openable: true });
        render(<ArtifactPane />);
        show(at('a.log'));
        await waitFor(() => expect(said()).toContain('Showing the first 512 KB of 100 MB.'));
    });

    it('says why a file can\'t be shown', async () => {
        vi.mocked(documents.previewFile).mockRejectedValue(new ApiError('x', 415, 'x', 'damaged', [], { status: 'damaged' }));
        render(<ArtifactPane />);
        show(at('a.docx'));
        await waitFor(() => expect(said()).toContain('This file is damaged, or isn\'t the type its name says.'));
    });

    it('reads a Markdown file the chat only used, which it can\'t edit', async () => {
        vi.mocked(documents.readDocument).mockRejectedValue(new ApiError('x', 404, 'x', 'not_in_chat', [], { status: 'not_in_chat' }));
        info = { viewer: 'markdown' };
        content = { text: '# Handbook' };
        render(<ArtifactPane />);
        show(at('handbook.md'));
        expect(await screen.findByRole('heading', { name: 'Handbook' })).toBeTruthy();
        expect(screen.queryByRole('button', { name: 'Edit' })).toBeNull();
    });
});

describe('the files of one answer', () => {
    const current = () => useArtifactStore.getState().chats[CHAT].active;

    it('steps through eight icons in one tab, by button and by arrow, and goes round', async () => {
        answered(...ICONS);
        await open(ICONS[0], 'image');
        expect(said()).toContain('1 of 8');
        fireEvent.click(screen.getByRole('button', { name: 'Next file' }));
        expect(current()).toBe(ICONS[1]);
        fireEvent.keyDown(pane(), { key: 'ArrowRight' });
        expect(current()).toBe(ICONS[2]);
        for (let i = 0; i < 3; i++) fireEvent.keyDown(pane(), { key: 'ArrowLeft' });
        expect(current()).toBe(ICONS[7]);
        expect(useArtifactStore.getState().chats[CHAT].tabs).toHaveLength(1);
    });

    it('leaves the arrows to a player, a table and a field', async () => {
        answered(...ICONS.slice(0, 1), at('a.mp3'));
        await open(at('a.mp3'), 'audio');
        fireEvent.keyDown(pane().querySelector('audio')!, { key: 'ArrowRight' });
        expect(current()).toBe(at('a.mp3'));
    });

    it('keeps documents in their own tabs beside the shared one', () => {
        for (const path of [at('a.md'), ICONS[0], ICONS[1], at('b.md')]) show(path);
        expect(useArtifactStore.getState().chats[CHAT].tabs).toEqual([at('a.md'), ICONS[1], at('b.md')]);
    });

    it('offers no steps for a file on its own', async () => {
        await open(ICONS[0], 'image');
        expect(screen.queryByRole('button', { name: 'Next file' })).toBeNull();
    });

    it('steps through the pictures full size', async () => {
        answered(ICONS[0], at('a.csv'), ICONS[1]);
        await open(ICONS[0], 'image');
        fireEvent.click(screen.getByRole('button', { name: 'View full size' }));
        expect(stripIsolates(screen.getByRole('dialog').textContent!)).toContain('sun.svg · 1 of 2');
        fireEvent.keyDown(screen.getByRole('dialog'), { key: 'ArrowRight' });
        await waitFor(() => expect(stripIsolates(screen.getByRole('dialog').textContent!)).toContain('· 2 of 2'));
        await waitFor(() => expect(document.querySelector('.fv-picture')).not.toBeNull());
        expect(screen.queryByRole('dialog'), 'stepping keeps it open').not.toBeNull();
        fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' });
        expect(screen.queryByRole('dialog')).toBeNull();
        expect(pane(), 'Esc closes only the viewer').not.toBeNull();
    });
});

describe('the keyboard', () => {
    it('moves into the pane when asked for, and Esc closes it and gives the focus back', async () => {
        render(<button type="button">opener</button>);
        const opener = screen.getByRole('button', { name: 'opener' });
        opener.focus();
        await open(ICONS[0], 'image');
        expect(document.activeElement).toBe(pane());
        fireEvent.keyDown(pane(), { key: 'Escape' });
        expect(pane()).toBeNull();
        expect(document.activeElement).toBe(opener);
    });

    it('stays where the user is typing when GAIA opens a document by itself', () => {
        vi.mocked(documents.readDocument).mockReturnValue(new Promise(() => undefined));
        render(<><textarea aria-label="composer" /><ArtifactPane /></>);
        screen.getByLabelText('composer').focus();
        act(() => useArtifactStore.getState().autoShow(CHAT, at('a.md')));
        expect(pane()).not.toBeNull();
        expect(document.activeElement).toBe(screen.getByLabelText('composer'));
    });
});

describe('following the file', () => {
    it('draws a changed file again', async () => {
        await open(ICONS[0], 'image');
        info = { viewer: 'image', version: 'v2' };
        await act(async () => push({ type: 'changed', version: 'v2', size: 9 }));
        expect(pane().querySelector<HTMLImageElement>('.fv-picture')!.src).toContain('v=v2');
    });

    it('says a file was moved or deleted, and recovers when it is back', async () => {
        await open(ICONS[0], 'image');
        act(() => push({ type: 'deleted' }));
        expect(said()).toContain('This file was moved or deleted.');
        await act(async () => push({ type: 'changed', version: 'v1', size: 9 }));
        expect(said()).not.toContain('This file was moved or deleted.');
    });
});
