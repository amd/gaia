// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Files the document pane doesn't show: their cards, how a group of them is named, and what selecting one does. */

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { DocumentCards } from '../DocumentCards';
import { MessageBubble } from '../../MessageBubble';
import { beginDocumentTurn, followDocumentEvent, useArtifactStore } from '../../../stores/artifactStore';
import { useDocumentGroupStore } from '../../../stores/documentGroupStore';
import { useChatStore } from '../../../stores/chatStore';
import { stripIsolates } from '../../../i18n/registry';
import * as documents from '../../../services/artifactApi';
import * as api from '../../../services/api';
import type { DocumentPreview } from '../../../types/artifact';
import type { Message, StreamEvent } from '../../../types';

vi.mock('../../../services/artifactApi');
vi.mock('../../../services/api', async (real) => ({
    ...(await real<typeof import('../../../services/api')>()),
    openFileInApp: vi.fn(),
    openFileOrFolder: vi.fn(),
}));

const CHAT = 'chat-1';
const path = (name: string) => `C:\\Users\\me\\Documents\\weather\\${name}`;
const ICONS = ['sun', 'cloud', 'rain', 'snow', 'wind', 'fog', 'storm', 'moon'].map((n) => path(`${n}.svg`));
const OPENABLE = /\.(xlsx|docx|pdf|csv|mp3|png|md|txt)$/;

let onDisk: Record<string, Partial<DocumentPreview>> = {};
const listed = (...paths: string[]) => vi.mocked(documents.listDocuments).mockResolvedValue({
    session_id: CHAT, items: [], files: paths.map((p) => ({ path: p, name: p.split('\\').pop()!, message_id: null, change: null, created_at: null })),
});

const said = (el: Element | null | undefined) => stripIsolates(el?.textContent ?? '');
const group = () => document.querySelector<HTMLElement>('.doc-group-head');
const cards = () => [...document.querySelectorAll<HTMLButtonElement>('.doc-card')];
const card = (name: string) => cards().find((c) => c.querySelector('.doc-card-name')!.textContent === name)!;
const pictures = (root: ParentNode = document) => [...root.querySelectorAll<HTMLImageElement>('.doc-page img')];
const ready = async () => { await waitFor(() => expect(documents.previewDocuments).toHaveBeenCalled()); await act(async () => undefined); };

beforeEach(() => {
    vi.clearAllMocks();
    window.localStorage.clear();
    onDisk = {};
    useChatStore.setState({ currentSessionId: CHAT, isStreaming: false });
    act(() => useChatStore.getState().setLocale('en'));
    useArtifactStore.getState().reload();
    useDocumentGroupStore.setState({ open: {}, chat: null, previews: {} });
    listed();
    vi.mocked(documents.documentImageUrl).mockImplementation((_chat, p, stamp) => `/image?path=${encodeURIComponent(p)}&v=${stamp}`);
    vi.mocked(documents.previewDocuments).mockImplementation(async (_chat, paths) => ({
        items: paths.map((p) => ({ path: p, status: 'ok', text: '', size: 1229, modified: 5, openable: OPENABLE.test(p), picture: /\.(svg|png)$/.test(p), ...onDisk[p] })),
    }));
    vi.mocked(api.openFileInApp).mockResolvedValue({ status: 'ok', path: '' });
    vi.mocked(api.openFileOrFolder).mockResolvedValue({ status: 'ok', path: '' });
});

describe('a group of any files', () => {
    it.each([
        ['8 images', ICONS],
        ['3 documents', ['a.md', 'b.docx', 'c.pdf'].map(path)],
        ['4 files', ['a.md', 'b.svg', 'c.xlsx', 'd.py'].map(path)],
        ['3 files', ['a.xlsx', 'b.xlsx', 'c.xlsx'].map(path)],
    ])('says %s', (label, files) => {
        render(<DocumentCards files={files} message={2} />);
        expect(said(document.querySelector('.doc-group-count'))).toBe(label);
        fireEvent.click(group()!);
        expect(cards()).toHaveLength(files.length);
    });

    it('draws each icon as a picture, folded and open, and only ever in an <img>', async () => {
        render(<DocumentCards files={ICONS} message={2} />);
        await waitFor(() => expect(pictures(group()!)).toHaveLength(3));
        fireEvent.click(group()!);
        expect(cards().flatMap((c) => pictures(c)).map((i) => new URL(i.src).searchParams.get('path'))).toEqual(ICONS);
        expect(document.querySelector('.doc-page object, .doc-page iframe, .doc-page embed')).toBeNull();
        expect(said(card('sun.svg').querySelector('.doc-card-meta'))).toBe('Image · 1.2 KB');
    });

    it('draws a picture again once its file has changed', async () => {
        render(<DocumentCards files={ICONS.slice(0, 1)} message={2} />);
        await waitFor(() => expect(pictures()).toHaveLength(1));
        const before = pictures()[0].src;
        onDisk[ICONS[0]] = { modified: 9 };
        act(() => { window.dispatchEvent(new Event('focus')); });
        await waitFor(() => expect(pictures()[0].src).not.toBe(before));
    });
});

describe('a document and another file in one answer', () => {
    it('gives each its card', async () => {
        render(<DocumentCards files={['notes.md', 'totals.csv'].map(path)} message={2} />);
        await ready();
        expect(cards().map((c) => c.querySelector('.doc-card-name')!.textContent)).toEqual(['notes.md', 'totals.csv']);
        expect(group()).toBeNull();
    });
});

describe('one file on its own', () => {
    it.each([
        ['a.xlsx', 'Spreadsheet'], ['a.csv', 'Spreadsheet'], ['a.docx', 'Word document'], ['a.pptx', 'Presentation'], ['a.pdf', 'PDF'],
        ['a.py', 'Code'], ['a.json', 'Data'], ['a.mp3', 'Audio'], ['a.mp4', 'Video'], ['a.zip', 'Archive'], ['Makefile', 'File'], ['a.xyz', 'File'],
    ])('%s says it is: %s', async (name, kind) => {
        render(<DocumentCards files={[path(name)]} message={2} />);
        await ready();
        expect(said(card(name).querySelector('.doc-card-meta'))).toBe(`${kind} · 1.2 KB`);
        expect(card(name).querySelector('.doc-page svg')).toBeTruthy();
    });

    it('says a file is no longer on disk and offers nothing for it', async () => {
        onDisk[path('a.xlsx')] = { status: 'gone', size: null };
        render(<DocumentCards files={[path('a.xlsx')]} message={2} />);
        await waitFor(() => expect(said(card('a.xlsx'))).toContain('No longer on disk'));
        expect(card('a.xlsx').disabled).toBe(true);
    });

    it('falls back to the type icon when a picture cannot be drawn, and offers the file instead', async () => {
        render(<DocumentCards files={ICONS.slice(0, 1)} message={2} />);
        await waitFor(() => expect(pictures()).toHaveLength(1));
        fireEvent.error(pictures()[0]);
        expect(pictures()).toHaveLength(0);
        fireEvent.click(card('sun.svg'));
        expect(screen.queryByRole('dialog')).toBeNull();
        expect(screen.getByRole('menuitem', { name: 'Show in folder' })).toBeTruthy();
    });

    it('still offers the file when its preview could not be read', async () => {
        vi.mocked(documents.previewDocuments).mockRejectedValue(new Error('server down'));
        render(<DocumentCards files={ICONS.slice(0, 1)} message={2} />);
        await waitFor(() => expect(card('sun.svg').querySelector('.doc-page svg')).toBeTruthy());
        fireEvent.click(card('sun.svg'));
        expect(screen.getByRole('menuitem', { name: 'Show in folder' })).toBeTruthy();
    });
});

describe('an answer that also generated a picture', () => {
    it('gives no card to the picture the answer already shows', () => {
        const files = [path('made.png'), path('a.xlsx')].map((p) => ({ path: p, name: p.split('\\').pop()!, openable: true, mtime: 1 }));
        const message = {
            id: 2, session_id: CHAT, role: 'assistant', content: 'Done.', created_at: '', rag_sources: null,
            turnSummary: {
                pages: [], documents: [], files, sites: [], live_data: { attempted: 0, failed: 0 }, cost: { kind: 'local' },
                outputs: [{ kind: 'image', path: 'c:/users/me/Documents/weather/made.png' }],
            },
        } as unknown as Message;
        render(<MessageBubble message={message} />);
        expect(cards().map((c) => c.querySelector('.doc-card-name')!.textContent)).toEqual(['a.xlsx']);
    });
});

describe('selecting a file', () => {
    it('opens a picture full size, steps through the others, and gives the focus back', async () => {
        render(<DocumentCards files={[...ICONS.slice(0, 2), path('notes.md'), path('a.xlsx')]} message={2} />);
        fireEvent.click(group()!);
        await waitFor(() => expect(cards().flatMap((c) => pictures(c))).toHaveLength(2));
        fireEvent.click(card('sun.svg'));
        const viewer = screen.getByRole('dialog', { name: 'Image viewer' });
        expect(said(viewer)).toContain('sun.svg · 1 of 2');
        fireEvent.keyDown(document, { key: 'ArrowRight' });
        expect(said(viewer)).toContain('cloud.svg · 2 of 2');
        fireEvent.click(screen.getByRole('button', { name: 'Close' }));
        expect(screen.queryByRole('dialog')).toBeNull();
        await waitFor(() => expect(document.activeElement).toBe(card('cloud.svg')));
    });

    it('opens a document in the pane, as before', async () => {
        render(<DocumentCards files={[path('notes.md'), ICONS[0]]} message={2} />);
        fireEvent.click(card('notes.md'));
        expect(useArtifactStore.getState().chats[CHAT]).toMatchObject({ active: path('notes.md'), open: true });
    });

    it('offers Open and Show in folder for a workbook, through the app\'s own actions', async () => {
        render(<DocumentCards files={[path('a.xlsx')]} message={2} />);
        await ready();
        expect(card('a.xlsx').getAttribute('aria-haspopup')).toBe('menu');
        fireEvent.click(card('a.xlsx'));
        expect(card('a.xlsx').getAttribute('aria-expanded')).toBe('true');
        const open = screen.getByRole('menuitem', { name: 'Open' });
        expect(document.activeElement).toBe(open);
        fireEvent.click(open);
        expect(api.openFileInApp).toHaveBeenCalledWith(path('a.xlsx'), CHAT);
        await waitFor(() => expect(screen.queryByRole('menu')).toBeNull());
        fireEvent.click(card('a.xlsx'));
        fireEvent.click(screen.getByRole('menuitem', { name: 'Show in folder' }));
        expect(api.openFileOrFolder).toHaveBeenCalledWith(path('a.xlsx'), true, CHAT);
    });

    it('adds Open to a menu opened before the card knew its file', async () => {
        let answer: (value: { items: DocumentPreview[] }) => void = () => undefined;
        vi.mocked(documents.previewDocuments).mockReturnValue(new Promise((done) => { answer = done; }));
        render(<DocumentCards files={[path('a.xlsx')]} message={2} />);
        await ready();
        fireEvent.click(card('a.xlsx'));
        expect(screen.queryByRole('menuitem', { name: 'Open' })).toBeNull();
        await act(async () => answer({ items: [{ path: path('a.xlsx'), status: 'ok', text: '', size: 9, openable: true }] }));
        expect(screen.getByRole('menuitem', { name: 'Open' })).toBeTruthy();
    });

    it('never offers to open a script, only to show where it is', async () => {
        render(<DocumentCards files={[path('a.py')]} message={2} />);
        await ready();
        fireEvent.click(card('a.py'));
        expect(screen.getAllByRole('menuitem').map((i) => i.textContent?.trim())).toEqual(['Show in folder']);
    });

    it('says in the menu why a file could not be opened', async () => {
        vi.mocked(api.openFileInApp).mockRejectedValue(new Error('no app opens it'));
        render(<DocumentCards files={[path('a.xlsx')]} message={2} />);
        await ready();
        fireEvent.click(card('a.xlsx'));
        fireEvent.click(screen.getByRole('menuitem', { name: 'Open' }));
        await waitFor(() => expect(said(screen.getByRole('alert'))).toContain('Couldn\'t open a.xlsx'));
        fireEvent.keyDown(document, { key: 'Escape' });
        expect(screen.queryByRole('menu')).toBeNull();
        expect(document.activeElement).toBe(card('a.xlsx'));
    });
});

/** As the relay sends gaiacpp's `file_write`: the model drafts every file, then the calls end one by one. */
describe('while gaiacpp writes several files in one step', () => {
    const send = (e: Record<string, unknown>) => act(() => { followDocumentEvent(CHAT, e as unknown as StreamEvent); });
    const drafts = (...paths: string[]) => paths.forEach((p) => send({ type: 'draft', tool: 'write_file', text: '<svg', target: p }));
    const call = (p: string, data: Record<string, unknown>, success = true) => {
        send({ type: 'tool_start', tool: 'write_file', detail: 'Writing file' });
        send({ type: 'tool_args', tool: 'write_file', args: { file_path: p, content: '<svg/>' } });
        send({ type: 'tool_result', tool: 'write_file', success, data });
    };
    const statuses = () => useArtifactStore.getState().turn[CHAT]?.map((d) => [d.path.split(/[\\/]/).pop(), d.status]);

    beforeEach(() => act(() => beginDocumentTurn(CHAT)));

    it('counts them in one group from the first words and settles each by its own path', async () => {
        render(<DocumentCards live />);
        drafts(...ICONS.slice(0, 4));
        expect(said(document.querySelector('.doc-group-count'))).toBe('4 images');
        expect(said(group())).toContain('0 ready');
        call(ICONS[0], { path: ICONS[0], bytes_written: 7 });
        expect(statuses()).toEqual([['sun.svg', 'ready'], ['cloud.svg', 'writing'], ['rain.svg', 'writing'], ['snow.svg', 'writing']]);
        call(ICONS[1], { status: 'denied', error: 'Tool \'file_write\' execution denied by user' }, false);
        call(ICONS[2], { error: 'disk full' }, false);
        expect(statuses()?.map(([, s]) => s)).toEqual(['ready', 'declined', 'stopped', 'writing']);
        fireEvent.click(group()!);
        expect(cards().map((c) => c.disabled)).toEqual([false, true, true, true]);
        expect(useArtifactStore.getState().chats[CHAT]?.open ?? false, 'no pane for a picture').toBe(false);
    });

    it('keeps one card when the draft named the file relative to the folder', async () => {
        render(<DocumentCards live />);
        drafts('weather/sun.svg', 'weather/cloud.svg');
        listed(ICONS[0], ICONS[1]);
        call('weather/sun.svg', { path: ICONS[0] });
        call('weather/cloud.svg', { path: ICONS[1] });
        await act(async () => undefined);
        expect(useArtifactStore.getState().turn[CHAT]).toEqual([{ path: ICONS[0], status: 'ready' }, { path: ICONS[1], status: 'ready' }]);
    });

    it('shows a file a call wrote without a draft, once the server lists it', async () => {
        render(<DocumentCards live />);
        listed(path('sales.xlsx'));
        call(path('sales.xlsx'), { path: path('sales.xlsx') });
        await waitFor(() => expect(card('sales.xlsx')).toBeTruthy());
    });
});
