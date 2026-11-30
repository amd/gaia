// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A web page the chat wrote: rendered sealed off, reloaded when it changes, and only ever listened to. */

import { act, fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { HtmlPreview, pageUrl } from '../HtmlPreview';
import { ArtifactPane } from '../ArtifactPane';
import { DocumentCards } from '../DocumentCards';
import { useArtifactStore } from '../../../stores/artifactStore';
import { useChatStore } from '../../../stores/chatStore';
import { useSessionPanelStore } from '../../../stores/sessionPanelStore';
import * as documents from '../../../services/artifactApi';
import type { DocumentContent } from '../../../types/artifact';

vi.mock('../../../services/artifactApi');

const CHAT = 'chat-1';
const PAGE = '/home/me/site/solar.html';
const read = vi.mocked(documents.readDocument);
const watch = vi.mocked(documents.watchDocument);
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
});

describe('HtmlPreview', () => {
    it('loads the page sealed off: scripts only, nothing else', () => {
        render(<HtmlPreview chat={CHAT} path={PAGE} name="solar.html" version="v1" />);
        expect(frame().getAttribute('sandbox')).toBe('allow-scripts');
        expect(frame().getAttribute('referrerpolicy')).toBe('no-referrer');
        expect(frame().getAttribute('title')).toBe('Web page: solar.html');
        expect(frame().getAttribute('src')).toBe(pageUrl(CHAT, PAGE, 'v1', 0));
        expect(frame().getAttribute('src')).toContain('/artifacts/page?path=%2Fhome%2Fme%2Fsite%2Fsolar.html&v=v1');
        expect(screen.getByText(/It runs sealed off/)).toBeTruthy();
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
