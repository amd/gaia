// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A web page the chat wrote: rendered sealed off, reloaded when it changes, and only ever listened to. */

import { act, fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { HtmlPreview, PAGE_SANDBOX, PAGE_SANDBOX_OFFLINE, pageUrl } from '../HtmlPreview';
import * as panelApi from '../../../services/sessionPanelApi';
import { resetSessionEnvironmentCache, useSessionEnvironment } from '../../../hooks/useSessionEnvironment';
import type { SessionEnvironment } from '../../../types/sessionPanel';
import { ApiError } from '../../../services/api';
import { ArtifactPane } from '../ArtifactPane';
import { DocumentCards } from '../DocumentCards';
import { useArtifactStore } from '../../../stores/artifactStore';
import { useChatStore } from '../../../stores/chatStore';
import { useSessionPanelStore } from '../../../stores/sessionPanelStore';
import * as documents from '../../../services/artifactApi';
import type { DocumentContent } from '../../../types/artifact';

vi.mock('../../../services/artifactApi');
vi.mock('../../../services/sessionPanelApi', async (original) => ({
    ...(await original<typeof import('../../../services/sessionPanelApi')>()),
    getEnvironment: vi.fn(),
}));
const environment = (internet: boolean): SessionEnvironment => ({ session_id: 'chat-1', folders: [], removed: [], internet, enforced: true, internet_enforced: true });

const CHAT = 'chat-1';
const PAGE = '/home/me/site/solar.html';
const read = vi.mocked(documents.readDocument);
const watch = vi.mocked(documents.watchDocument);
const savePageData = vi.mocked(documents.savePageData);
const readPageData = vi.mocked(documents.readPageData);
const clearPageData = vi.mocked(documents.clearPageData);
let push: Parameters<typeof documents.watchDocument>[2] = () => undefined;

const content = (over: Partial<DocumentContent> = {}): DocumentContent => ({
    path: PAGE, name: 'solar.html', kind: 'html', content: '<h1>Solar</h1>', version: 'v1', size: 14, modified: 0, read_only_reason: null, ...over,
});

const frame = () => document.querySelector('iframe.dp-html-frame') as HTMLIFrameElement;

/** A message as if the page in the frame had posted it. */
function fromPage(data: unknown, { source = frame().contentWindow, origin = 'null' }: { source?: unknown; origin?: string } = {}) {
    act(() => { window.dispatchEvent(new MessageEvent('message', { data, origin, source: source as Window })); });
    // Reports are gathered and shown once a frame.
    act(() => { vi.advanceTimersToNextFrame(); });
}

beforeEach(() => {
    vi.useFakeTimers({ toFake: ['requestAnimationFrame', 'cancelAnimationFrame'] });
    vi.clearAllMocks();
    window.localStorage.clear();
    useChatStore.setState({ currentSessionId: CHAT, isStreaming: false });
    useSessionPanelStore.getState().reload();
    useArtifactStore.getState().reload();
    read.mockResolvedValue(content());
    watch.mockImplementation((_c, _p, onEvent) => { push = onEvent; return () => undefined; });
    readPageData.mockResolvedValue({ path: PAGE, data: {} });
    resetSessionEnvironmentCache();
    vi.mocked(panelApi.getEnvironment).mockResolvedValue(environment(true));
    savePageData.mockResolvedValue(undefined);
    clearPageData.mockResolvedValue({ removed: 1 });
});

/** Let queued saves and their replies run. */
const settle = () => act(async () => { for (let i = 0; i < 5; i++) await Promise.resolve(); });

describe('HtmlPreview', () => {
    it('loads the page sealed off: its own opaque origin, never the app\'s, and no way to move the app', () => {
        render(<HtmlPreview chat={CHAT} path={PAGE} name="solar.html" version="v1" />);
        const sandbox = frame().getAttribute('sandbox') ?? '';
        expect(sandbox).toBe(PAGE_SANDBOX);
        expect(sandbox).toContain('allow-scripts');
        expect(sandbox).not.toContain('allow-same-origin');
        expect(sandbox).not.toContain('allow-top-navigation');
        expect(frame().getAttribute('referrerpolicy')).toBe('no-referrer');
        expect(frame().getAttribute('title')).toBe('Web page: solar.html');
        expect(frame().getAttribute('src')).toBe(pageUrl(CHAT, PAGE, 'v1', 0));
        expect(frame().getAttribute('src')).toContain('/artifacts/page?path=%2Fhome%2Fme%2Fsite%2Fsolar.html&v=v1');
        expect(screen.getByText(/It can use the internet and save what you enter/)).toBeTruthy();
    });

    it('says the page is offline while the chat\'s internet is off', () => {
        render(<HtmlPreview chat={CHAT} path={PAGE} name="solar.html" version="v1" online={false} />);
        expect(screen.getByText(/It runs offline because this chat's internet is off/)).toBeTruthy();
    });

    it('saves what the page stores in GAIA, in order, and answers the page', async () => {
        render(<HtmlPreview chat={CHAT} path={PAGE} name="solar.html" version="v1" />);
        const page = frame().contentWindow as Window;
        const replies = vi.spyOn(page, 'postMessage');
        fromPage({ gaiaArtifact: 1, type: 'storage', op: 'set', key: 'tasks', value: '["a"]', id: 1 });
        fromPage({ gaiaArtifact: 1, type: 'storage', op: 'delete', key: 'old', id: 2 });
        await settle();
        expect(savePageData.mock.calls).toEqual([[CHAT, PAGE, 'tasks', '["a"]'], [CHAT, PAGE, 'old', null]]);
        expect(replies.mock.calls).toEqual([
            [{ gaiaArtifactReply: 1, id: 1, ok: true, error: '' }, '*'],
            [{ gaiaArtifactReply: 1, id: 2, ok: true, error: '' }, '*'],
        ]);
    });

    it('tells the page why a save failed', async () => {
        savePageData.mockRejectedValueOnce(new ApiError('full', 413, 'This page can keep 5 MB.', 'data_full'));
        render(<HtmlPreview chat={CHAT} path={PAGE} name="solar.html" version="v1" />);
        const replies = vi.spyOn(frame().contentWindow as Window, 'postMessage');
        fromPage({ gaiaArtifact: 1, type: 'storage', op: 'set', key: 'big', value: '"x"', id: 7 });
        await settle();
        expect(replies).toHaveBeenCalledWith({ gaiaArtifactReply: 1, id: 7, ok: false, error: 'This page can keep 5 MB.' }, '*');
    });

    it('carries out only well-formed saves from its own frame', async () => {
        render(<HtmlPreview chat={CHAT} path={PAGE} name="solar.html" version="v1" />);
        fromPage({ gaiaArtifact: 1, type: 'storage', op: 'set', key: 'k', value: '1', id: 1 }, { source: window });
        fromPage({ gaiaArtifact: 1, type: 'storage', op: 'set', key: 'k', value: '1', id: 1 }, { origin: 'http://127.0.0.1:4200' });
        fromPage({ gaiaArtifact: 1, type: 'storage', op: 'drop', key: 'k', id: 1 });
        fromPage({ gaiaArtifact: 1, type: 'storage', op: 'set', key: '', value: '1', id: 1 });
        fromPage({ gaiaArtifact: 1, type: 'storage', op: 'set', key: 'k', value: { not: 'text' }, id: 1 });
        fromPage({ gaiaArtifact: 1, type: 'storage', op: 'set', key: 'k', value: '1', id: 'x' });
        fromPage({ gaiaArtifact: 1, type: 'storage', op: 'set', key: 'k'.repeat(513), value: '1', id: 1 });
        await settle();
        expect(savePageData).not.toHaveBeenCalled();
    });

    it('clears what the page saved only after asking, then reloads it', async () => {
        readPageData.mockResolvedValue({ path: PAGE, data: { tasks: '[]' } });
        render(<HtmlPreview chat={CHAT} path={PAGE} name="solar.html" version="v1" />);
        await settle();
        const before = frame().getAttribute('src');
        fireEvent.click(screen.getByRole('button', { name: 'Clear saved data' }));
        expect(clearPageData).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole('button', { name: 'Keep' }));
        expect(clearPageData).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole('button', { name: 'Clear saved data' }));
        readPageData.mockResolvedValue({ path: PAGE, data: {} });
        fireEvent.click(screen.getByRole('button', { name: 'Clear' }));
        await settle();
        expect(clearPageData).toHaveBeenCalledWith(CHAT, PAGE);
        expect(frame().getAttribute('src')).not.toBe(before);
        expect(screen.queryByRole('button', { name: 'Clear saved data' })).toBeNull();
    });

    it('reloads an open page offline, with no new windows, when the chat\'s internet goes off', async () => {
        let flip: (on: boolean) => Promise<unknown> = async () => undefined;
        function Switch() {
            const { change } = useSessionEnvironment(CHAT);
            flip = (on) => change(() => Promise.resolve(environment(on)));
            return null;
        }
        render(<><Switch /><HtmlPreview chat={CHAT} path={PAGE} name="solar.html" version="v1" /></>);
        await settle();
        const first = frame();
        expect(first.getAttribute('sandbox')).toBe(PAGE_SANDBOX);
        await act(async () => { await flip(false); });
        expect(frame()).not.toBe(first);
        expect(frame().getAttribute('sandbox')).toBe(PAGE_SANDBOX_OFFLINE);
        expect(frame().getAttribute('sandbox')).not.toContain('allow-popups');
        expect(frame().getAttribute('src')).toContain('offline=1');
        expect(screen.getByText(/It runs offline/)).toBeTruthy();
        await act(async () => { await flip(true); });
        expect(frame().getAttribute('sandbox')).toBe(PAGE_SANDBOX);
    });

    it('offers no clearing while the page has saved nothing', async () => {
        render(<HtmlPreview chat={CHAT} path={PAGE} name="solar.html" version="v1" />);
        await settle();
        expect(screen.queryByRole('button', { name: 'Clear saved data' })).toBeNull();
    });

    it('says which addresses the page tried to reach, once each', () => {
        render(<HtmlPreview chat={CHAT} path={PAGE} name="solar.html" version="v1" />);
        fromPage({ gaiaArtifact: 1, type: 'blocked', uri: 'https://cdn.example.com/chart.js?v=4' });
        fromPage({ gaiaArtifact: 1, type: 'blocked', uri: 'https://cdn.example.com/other.js' });
        fromPage({ gaiaArtifact: 1, type: 'blocked', uri: 'http://127.0.0.1:4200/api/sessions' });
        expect(screen.getByText('The page tried to reach 2 addresses, which are blocked here.')).toBeTruthy();
        expect(screen.getByText('cdn.example.com')).toBeTruthy();
        expect(screen.getByText('127.0.0.1:4200')).toBeTruthy();
    });

    it('shows the page\'s script errors as text', () => {
        render(<HtmlPreview chat={CHAT} path={PAGE} name="solar.html" version="v1" />);
        fromPage({ gaiaArtifact: 1, type: 'error', message: '<img src=x onerror=alert(1)> is not defined' });
        expect(screen.getByText('The page reported 1 script error:')).toBeTruthy();
        expect(screen.getByText('<img src=x onerror=alert(1)> is not defined')).toBeTruthy();
        expect(document.querySelector('.dp-html-error img')).toBeNull();
    });

    it('ignores messages from anywhere but its own sealed-off frame', () => {
        render(<HtmlPreview chat={CHAT} path={PAGE} name="solar.html" version="v1" />);
        fromPage({ gaiaArtifact: 1, type: 'blocked', uri: 'https://a.example' }, { source: window });
        fromPage({ gaiaArtifact: 1, type: 'blocked', uri: 'https://b.example' }, { origin: 'http://127.0.0.1:4200' });
        fromPage({ gaiaArtifact: 1, type: 'navigate', uri: 'https://c.example' });
        fromPage({ type: 'blocked', uri: 'https://d.example' });
        expect(screen.queryByText(/tried to reach/)).toBeNull();
    });

    it('reopens where the reader was after the page changes', () => {
        const { rerender } = render(<HtmlPreview chat={CHAT} path={PAGE} name="solar.html" version="v1" />);
        fromPage({ gaiaArtifact: 1, type: 'scroll', y: 640 });
        rerender(<HtmlPreview chat={CHAT} path={PAGE} name="solar.html" version="v2" />);
        expect(frame().getAttribute('src')).toBe(pageUrl(CHAT, PAGE, 'v2', 640));
    });

    it('keeps the page running when the pane re-renders after a scroll', () => {
        const { rerender } = render(<HtmlPreview chat={CHAT} path={PAGE} name="solar.html" version="v1" />);
        const first = frame();
        fromPage({ gaiaArtifact: 1, type: 'scroll', y: 640 });
        fromPage({ gaiaArtifact: 1, type: 'error', message: 'boom' });
        rerender(<HtmlPreview chat={CHAT} path={PAGE} name="solar.html" version="v1" />);
        expect(frame()).toBe(first);
        expect(frame().getAttribute('src')).toBe(pageUrl(CHAT, PAGE, 'v1', 0));
    });

    it('counts a flood of errors without drawing each one', () => {
        render(<HtmlPreview chat={CHAT} path={PAGE} name="solar.html" version="v1" />);
        act(() => {
            for (let i = 0; i < 2000; i++) window.dispatchEvent(new MessageEvent('message', { data: { gaiaArtifact: 1, type: 'error', message: `e${i}` }, origin: 'null', source: frame().contentWindow }));
        });
        act(() => { vi.advanceTimersToNextFrame(); });
        expect(screen.getByText(/The page reported 999\+ script errors/)).toBeTruthy();
        expect(screen.getByText('e1999')).toBeTruthy();
    });

    it('does not take a scroll position that is not a number', () => {
        const { rerender } = render(<HtmlPreview chat={CHAT} path={PAGE} name="solar.html" version="v1" />);
        fromPage({ gaiaArtifact: 1, type: 'scroll', y: '640&path=/etc/passwd' });
        rerender(<HtmlPreview chat={CHAT} path={PAGE} name="solar.html" version="v2" />);
        expect(frame().getAttribute('src')).toBe(pageUrl(CHAT, PAGE, 'v2', 0));
    });

    it('starts the notices over for a new version of the page', () => {
        const { rerender } = render(<HtmlPreview chat={CHAT} path={PAGE} name="solar.html" version="v1" />);
        fromPage({ gaiaArtifact: 1, type: 'blocked', uri: 'https://a.example' });
        rerender(<HtmlPreview chat={CHAT} path={PAGE} name="solar.html" version="v2" />);
        expect(screen.queryByText(/tried to reach/)).toBeNull();
    });
});

describe('a web page in the document pane', () => {
    async function openPage() {
        render(<ArtifactPane />);
        act(() => useArtifactStore.getState().show(CHAT, PAGE));
        await act(async () => { await Promise.resolve(); });
    }

    it('renders the page instead of its source, and Source shows the source', async () => {
        await openPage();
        expect(frame()).toBeTruthy();
        expect(screen.queryByText('<h1>Solar</h1>')).toBeNull();
        fireEvent.click(screen.getByRole('button', { name: 'Source' }));
        expect((screen.getByRole('textbox', { name: 'Edit solar.html' }) as HTMLTextAreaElement).value).toBe('<h1>Solar</h1>');
    });

    it('reloads the page when the file changes', async () => {
        await openPage();
        const first = frame();
        read.mockResolvedValue(content({ content: '<h1>Solar v2</h1>', version: 'v2' }));
        act(() => push({ type: 'changed', version: 'v2', size: 17 }));
        await act(async () => { await Promise.resolve(); });
        expect(frame()).not.toBe(first);
        expect(frame().getAttribute('src')).toContain('&v=v2');
    });

    it('streams the source while GAIA writes the page, and renders it once saved', async () => {
        read.mockRejectedValueOnce(new Error('not yet'));
        render(<ArtifactPane />);
        const { followDocumentEvent } = await import('../../../stores/artifactStore');
        act(() => { followDocumentEvent(CHAT, { type: 'draft', tool: 'write_file', text: '<h1>Sol', target: PAGE } as never); });
        expect(screen.getByText('<h1>Sol')).toBeTruthy();
        expect(frame()).toBeNull();
    });
});

describe('the card for a web page', () => {
    it('says it is a web page', () => {
        render(<DocumentCards files={[PAGE]} />);
        expect(screen.getByRole('button', { name: 'Open solar.html' }).textContent).toContain('Web page · Open');
    });
});
