// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Three or more documents fold into one group: what it says while folded, and how it opens. */

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { DocumentCards } from '../DocumentCards';
import { beginDocumentTurn, followDocumentEvent, settleDocumentTurn, useArtifactStore } from '../../../stores/artifactStore';
import { useDocumentGroupStore } from '../../../stores/documentGroupStore';
import { useChatStore } from '../../../stores/chatStore';
import { useSessionPanelStore } from '../../../stores/sessionPanelStore';
import { stripIsolates } from '../../../i18n/registry';
import { announceUndo } from '../../../utils/undoEvents';
import * as documents from '../../../services/artifactApi';
import type { StreamEvent } from '../../../types';

vi.mock('../../../services/artifactApi');

const CHAT = 'chat-1';
const path = (name: string) => `/home/me/notes/${name}`;
const EIGHT = ['a.md', 'b.md', 'c.md', 'd.md', 'e.md', 'f.md', 'g.md', 'h.txt'].map(path);
const previews = vi.mocked(documents.previewDocuments);

let onDisk: Record<string, string | null> = {};

const head = () => screen.getByRole('button', { expanded: undefined, name: /documents/ });
const said = () => stripIsolates(head().textContent ?? '');
const cards = () => screen.queryAllByRole('button', { name: /^Open / });
const event = (e: Record<string, unknown>) => act(() => { followDocumentEvent(CHAT, e as unknown as StreamEvent); });
const write = (name: string, text = '# Draft') => event({ type: 'draft', tool: 'write_file', text, target: path(name) });
const wrote = (success = true, more = {}) => event({ type: 'tool_result', tool: 'write_file', success, ...more });

beforeEach(() => {
    vi.clearAllMocks();
    window.localStorage.clear();
    onDisk = {};
    useChatStore.setState({ currentSessionId: CHAT, isStreaming: false });
    act(() => useChatStore.getState().setLocale('en'));
    useSessionPanelStore.getState().reload();
    useArtifactStore.getState().reload();
    useDocumentGroupStore.setState({ open: {}, chat: null, previews: {} });
    vi.mocked(documents.listDocuments).mockResolvedValue({ session_id: CHAT, items: [] });
    previews.mockImplementation(async (_chat, paths) => ({
        items: paths.map((p) => (onDisk[p] === null ? { path: p, status: 'gone', text: '' } : { path: p, status: 'ok', text: onDisk[p] ?? '# Hello' })),
    }));
});

afterEach(() => vi.unstubAllGlobals());

describe('DocumentGroup', () => {
    it('leaves two documents as cards and folds three', () => {
        const { rerender } = render(<DocumentCards files={EIGHT.slice(0, 2)} message={2} />);
        expect(cards()).toHaveLength(2);
        expect(document.querySelector('.doc-group')).toBeNull();
        rerender(<DocumentCards files={EIGHT.slice(0, 3)} message={2} />);
        expect(cards()).toHaveLength(0);
        expect(said()).toContain('3 documents');
        expect(head().getAttribute('aria-expanded')).toBe('false');
    });

    it('names the first documents and counts the rest, with every name in its tooltip', () => {
        render(<DocumentCards files={EIGHT} message={2} />);
        expect(said()).toContain('8 documents');
        expect(said()).toContain('a.mdb.mdc.md+5');
        expect(head().getAttribute('title')).toBe('a.md\nb.md\nc.md\nd.md\ne.md\nf.md\ng.md\nh.txt');
        expect(document.querySelectorAll('.doc-stack .doc-page')).toHaveLength(3);
    });

    it.each(['{Enter}', ' '])('opens and closes with %j and keeps the focus on the header', async (key) => {
        const user = userEvent.setup();
        render(<DocumentCards files={EIGHT} message={2} />);
        await user.tab();
        expect(document.activeElement).toBe(head());
        await user.keyboard(key);
        expect(head().getAttribute('aria-expanded')).toBe('true');
        expect(document.getElementById(head().getAttribute('aria-controls')!)).toBeTruthy();
        expect(document.activeElement).toBe(head());
        expect(cards().map((b) => stripIsolates(b.getAttribute('aria-label')!))).toEqual(EIGHT.map((p) => `Open ${p.split('/').pop()}`));
        await user.tab();
        expect(document.activeElement).toBe(cards()[0]);
        await user.tab({ shift: true });
        await user.keyboard(key);
        expect(head().getAttribute('aria-expanded')).toBe('false');
        expect(cards()).toHaveLength(0);
        expect(document.activeElement).toBe(head());
    });

    it('opens a document from its page, and shows which one is open while folded', () => {
        render(<DocumentCards files={EIGHT} message={2} />);
        expect(said()).not.toContain('beside the chat');
        fireEvent.click(head());
        fireEvent.click(cards()[4]);
        expect(useArtifactStore.getState().chats[CHAT]).toMatchObject({ active: EIGHT[4], open: true });
        expect(cards().map((c) => c.getAttribute('aria-current'))).toEqual([null, null, null, null, 'true', null, null, null]);
        fireEvent.click(head());
        expect(said()).toContain('One is open beside the chat');
    });

    it('says a document was deleted without being opened, and again after an undo brings it back', async () => {
        onDisk[EIGHT[6]] = null;
        render(<DocumentCards files={EIGHT} message={2} />);
        await waitFor(() => expect(said()).toContain('1 deleted'));
        fireEvent.click(head());
        const card = cards()[6];
        expect(document.getElementById(card.getAttribute('aria-describedby')!)!.textContent).toBe('No longer on disk');
        onDisk[EIGHT[6]] = '# Back';
        act(() => announceUndo(CHAT));
        await waitFor(() => expect(said()).not.toContain('deleted'));
    });

    it('reads the documents when leaving and entering the screen are reported together', async () => {
        vi.stubGlobal('IntersectionObserver', class {
            constructor(private report: (entries: { isIntersecting: boolean }[]) => void) {}
            observe() { this.report([{ isIntersecting: false }, { isIntersecting: true }]); }
            disconnect() {}
        });
        onDisk[EIGHT[6]] = null;
        render(<DocumentCards files={EIGHT} message={2} />);
        await waitFor(() => expect(said()).toContain('1 deleted'));
    });

    it('draws the first lines as text, never as markup', async () => {
        onDisk[EIGHT[0]] = '# Plan **B**\n\n<img src=x onerror="window.pwned=1"><script>window.pwned=1</script>\n\n- one';
        render(<DocumentCards files={EIGHT} message={2} />);
        await waitFor(() => expect(document.querySelector('.doc-stack .doc-page-title')?.textContent).toBe('Plan B'));
        const page = document.querySelector('.doc-stack .doc-page')!;
        expect(page.querySelector('img, script')).toBeNull();
        expect(page.textContent).toContain('<script>');
        expect(page.closest('[aria-hidden="true"]')).toBeTruthy();
    });

    it('still opens documents when their first lines cannot be read', async () => {
        previews.mockRejectedValue(new Error('server down'));
        render(<DocumentCards files={EIGHT} message={2} />);
        await waitFor(() => expect(previews).toHaveBeenCalled());
        fireEvent.click(head());
        fireEvent.click(cards()[0]);
        expect(useArtifactStore.getState().chats[CHAT]?.active).toBe(EIGHT[0]);
    });

    it('asks for at most 50 documents at a time', async () => {
        render(<DocumentCards files={Array.from({ length: 60 }, (_, i) => path(`${i}.md`))} message={2} />);
        await waitFor(() => expect(previews.mock.calls.map(([, paths]) => paths.length)).toEqual([50, 10]));
    });

    it('stays open when the chat is drawn again, and starts folded in another answer', () => {
        const { unmount } = render(<DocumentCards files={EIGHT} message={2} />);
        fireEvent.click(head());
        unmount();
        const again = render(<DocumentCards files={EIGHT} message={2} />);
        expect(head().getAttribute('aria-expanded')).toBe('true');
        again.unmount();
        render(<DocumentCards files={EIGHT} message={4} />);
        expect(head().getAttribute('aria-expanded')).toBe('false');
    });
});

describe('DocumentGroup while GAIA writes', () => {
    it('counts up in place: same header, same order, and a page that fills in', () => {
        render(<DocumentCards live />);
        for (const name of ['a.md', 'b.md', 'c.md']) { write(name); wrote(); }
        const button = head();
        write('d.md', '# Fourth');
        expect(head()).toBe(button);
        expect(said()).toContain('4 documents');
        expect(said()).toContain('Writing d.md');
        expect(said()).toContain('3 ready');
        fireEvent.click(head());
        expect(cards()[3].querySelector('.doc-page-title')!.textContent).toBe('Fourth');
        // Written again: it keeps its place.
        wrote();
        write('b.md');
        expect(cards().map((c) => c.querySelector('.doc-card-name')!.textContent)).toEqual(['a.md', 'b.md', 'c.md', 'd.md']);
    });

    it('says which writes did not finish or were declined without being opened', () => {
        render(<DocumentCards live />);
        for (const name of ['a.md', 'b.md']) { write(name); wrote(); }
        write('c.md'); wrote(false);
        write('d.md'); wrote(false, { status: 'denied', summary: 'Declined by user' });
        expect(said()).toContain('1 not finished');
        expect(said()).toContain('1 declined');
        fireEvent.click(head());
        expect(cards().map((c) => (c as HTMLButtonElement).disabled)).toEqual([false, false, true, true]);
    });

    it('stays as the user left it when the answer finishes, until the next turn', () => {
        const live = render(<DocumentCards live />);
        for (const name of ['a.md', 'b.md', 'c.md']) { write(name); wrote(); }
        fireEvent.click(head());
        act(() => settleDocumentTurn(CHAT));
        live.unmount();
        const done = render(<DocumentCards files={EIGHT.slice(0, 3)} message={7} latest />);
        expect(head().getAttribute('aria-expanded')).toBe('true');
        act(() => beginDocumentTurn(CHAT));
        done.rerender(<DocumentCards files={EIGHT.slice(0, 3)} message={7} />);
        expect(head().getAttribute('aria-expanded')).toBe('true');
        done.unmount();
        render(<DocumentCards files={EIGHT.slice(3, 6)} message={9} latest />);
        expect(head().getAttribute('aria-expanded'), 'the next answer starts folded').toBe('false');
    });
});

describe('DocumentGroup motion', () => {
    class FakeAnimation {
        reversed = 0;
        cancelled = false;
        private settle!: () => void;
        finished = new Promise<void>((done) => { this.settle = done; });
        reverse() { this.reversed++; }
        cancel() { this.cancelled = true; }
        end() { this.settle(); }
    }
    let started: FakeAnimation[] = [];
    const reduced = (reduce: boolean) => vi.stubGlobal('matchMedia', (query: string) => ({
        matches: reduce && query === '(prefers-reduced-motion: reduce)', media: query, addEventListener: () => undefined, removeEventListener: () => undefined,
    }));

    beforeEach(() => {
        started = [];
        document.documentElement.style.setProperty('--duration', '200ms');
        // jsdom has no layout: give every box a size, so the pages count as on screen.
        vi.spyOn(Element.prototype, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 100, 60));
        (Element.prototype as { animate: unknown }).animate = () => { const a = new FakeAnimation(); started.push(a); return a; };
    });
    afterEach(() => {
        vi.restoreAllMocks();
        delete (Element.prototype as { animate?: unknown }).animate;
        document.documentElement.style.removeProperty('--duration');
    });
    const end = () => act(async () => { started.forEach((a) => a.end()); await Promise.resolve(); });

    it('moves only when pressed, never when an open group is drawn', () => {
        reduced(false);
        useDocumentGroupStore.getState().setOpen(`${CHAT}\n2`, true);
        render(<DocumentCards files={EIGHT} message={2} />);
        expect(cards()).toHaveLength(8);
        expect(started).toHaveLength(0);
    });

    it('deals every page out, and keeps them on screen until they are back', async () => {
        reduced(false);
        render(<DocumentCards files={EIGHT} message={2} />);
        fireEvent.click(head());
        expect(started.length).toBe(1 + 2 * EIGHT.length);
        await end();
        expect(started.every((a) => a.cancelled)).toBe(true);
        started = [];
        fireEvent.click(head());
        expect(document.querySelectorAll('.doc-card'), 'still there on the way back').toHaveLength(8);
        await end();
        await waitFor(() => expect(document.querySelectorAll('.doc-card')).toHaveLength(0));
    });

    it('turns round when pressed again on the way', async () => {
        reduced(false);
        render(<DocumentCards files={EIGHT} message={2} />);
        fireEvent.click(head());
        const count = started.length;
        fireEvent.click(head());
        expect(started, 'no second set of animations').toHaveLength(count);
        expect(started.every((a) => a.reversed === 1)).toBe(true);
        await end();
        await waitFor(() => expect(document.querySelectorAll('.doc-card')).toHaveLength(0));
        expect(head().getAttribute('aria-expanded')).toBe('false');
    });

    it('moves nothing with reduced motion', () => {
        reduced(true);
        render(<DocumentCards files={EIGHT} message={2} />);
        fireEvent.click(head());
        expect(cards()).toHaveLength(8);
        fireEvent.click(head());
        expect(document.querySelectorAll('.doc-card')).toHaveLength(0);
        expect(started).toHaveLength(0);
    });
});
