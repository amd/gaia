// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The session panel's container (#5279): docking, size, sections, overlay, and when it reads. */

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { SessionPanel, SessionPanelToggle } from '../SessionPanel';
import { useSessionPanelStore, PANEL_DEFAULT_WIDTH, PANEL_MIN_WIDTH } from '../../../stores/sessionPanelStore';
import { useChatStore } from '../../../stores/chatStore';
import { useModelStore } from '../../../stores/modelStore';
import { useBrowserPaneStore } from '../../../stores/browserPaneStore';
import type { Message, TurnSummary } from '../../../types';
import { resetPanelState, SID, stubPanelApi, stubWindowWidth } from './testUtils';
import { useSlideDraftStore } from '../../../stores/slideDraftStore';

vi.mock('../../../services/api');

const SUMMARY: TurnSummary = {
    pages: [],
    documents: [],
    files: [],
    sites: [],
    live_data: { attempted: 2, failed: 2 },
    cost: { kind: 'local' },
    model: { remote: false, provider: 'lemonade', provider_name: 'Lemonade', name: 'Gemma' },
};

const ANSWERED: Message[] = [
    { id: 1, session_id: SID, role: 'user', content: 'q', created_at: '', rag_sources: null },
    { id: 2, session_id: SID, role: 'assistant', content: 'a', created_at: '', rag_sources: null, turnSummary: SUMMARY },
];

let mocked: ReturnType<typeof stubPanelApi>;

function Panel({ busy = false, messages = ANSWERED, onJump = vi.fn(() => true) }: { busy?: boolean; messages?: Message[]; onJump?: (id: number) => boolean }) {
    return (
        <>
            <SessionPanelToggle messages={messages} busy={busy} />
            <SessionPanel sessionId={SID} messages={messages} busy={busy} onJumpToMessage={onJump} />
        </>
    );
}

function panel() {
    return screen.getByRole('complementary', { name: 'Session panel' });
}

beforeEach(() => {
    vi.clearAllMocks();
    mocked = stubPanelApi();
    resetPanelState();
    stubWindowWidth(false);
    useChatStore.setState({
        sessions: [{ id: SID, title: 't', created_at: '', updated_at: '', model: 'm', system_prompt: null, message_count: 2, document_ids: [], inference_remote: false } as never],
        currentSessionId: SID,
    });
});

afterEach(() => {
    delete (window as { matchMedia?: unknown }).matchMedia;
    vi.useRealTimers();
});

describe('SessionPanel', () => {
    function writtenFiles() {
        const files = ['summary.md', 'notes.txt'].map((name) => ({
            path: 'C:\\work\\' + name, name, openable: true, mtime: 100,
        }));
        const messages = [ANSWERED[0], { ...ANSWERED[1], turnSummary: {
            ...SUMMARY, files, live_data: { attempted: 0, failed: 0 },
        } }];
        mocked.getOutputs.mockResolvedValue({ session_id: SID, items: files.map(({ name, path }, i) => ({
            id: name, name, path, kind: 'file', detail: null, message_id: 2, created_at: null,
            change: i ? 'edited' : 'created', state: 'present', openable: true, revealable: true,
        })) });
        mocked.getSessionChanges.mockResolvedValue({
            files: files.map(({ path }, i) => ({
                path: path.replace(/\\/g, '/').toLowerCase(), change: 'created',
                additions: 3, deletions: 0, message_ids: i ? [1, 2] : [2], changed_since: null,
                unified: '', binary: false, too_large: false, truncated: false, before_size: 0, after_size: 10,
            })),
            totals: { files: 2, additions: 6, deletions: 0, uncounted: 0 }, turns: 2, pending: false, untracked: [], incomplete: false,
        });
        mocked.getFileStatus.mockResolvedValue({ files: files.map(({ path }) => ({ path, exists: true, mtime: 100 })) });
        mocked.openFileInApp.mockResolvedValue({ status: 'ok', path: files[0].path });
        mocked.openFileOrFolder.mockResolvedValue({ status: 'ok', path: files[0].path });
        return { messages, files };
    }

    it('lists each written file once, with its actions and change details', async () => {
        const jump = vi.fn(() => true);
        const { messages, files } = writtenFiles();
        render(<Panel messages={messages} onJump={jump} />);
        await screen.findByRole('button', { name: 'Review changes' });
        await screen.findByRole('list', { name: 'What this chat produced' });
        for (const { name } of files) expect(within(panel()).getAllByText(name)).toHaveLength(1);
        expect(screen.queryByRole('button', { name: /^This answer/ })).not.toBeInTheDocument();
        const row = within(screen.getByText('summary.md').closest('li')!);
        fireEvent.click(row.getByRole('button', { name: 'Open' }));
        expect(mocked.openFileInApp).toHaveBeenCalledWith(files[0].path, SID);
        fireEvent.click(row.getByRole('button', { name: 'Show in folder' }));
        expect(mocked.openFileOrFolder).toHaveBeenCalledWith(files[0].path, true, SID);
        fireEvent.click(row.getByRole('button', { name: /Go to/ }));
        expect(jump).toHaveBeenCalledWith(2);
        expect(row.getByRole('button', { name: 'Open here' })).toBeInTheDocument();
        const edited = screen.getByText('notes.txt').closest('li');
        expect(edited).toHaveTextContent('File edited');
        expect(edited).toHaveTextContent('Created · +3 −0 · 2 turns');
        expect(screen.getByRole('button', { name: 'Undo all' })).toBeInTheDocument();
    });

    it('keeps tracked changes separate from a file later seen at the same path', async () => {
        const { messages, files } = writtenFiles();
        const { name, path } = files[0];
        mocked.getOutputs.mockResolvedValue({ session_id: SID, items: [{
            id: name, name, path, kind: 'file', detail: null, message_id: 3, created_at: null,
            change: null, state: 'present', openable: true, revealable: true, observed_only: true,
        }] });
        render(<Panel messages={messages} />);
        const list = await screen.findByRole('list', { name: 'Chat outputs and files seen during commands' });
        await waitFor(() => expect(within(panel()).getAllByText(name)).toHaveLength(2));
        expect(list).not.toHaveTextContent('+3');
        expect(screen.getByRole('button', { name: 'Review changes' })).toBeInTheDocument();
    });

    it('keeps tracked files and review available when Outputs fails', async () => {
        const { messages } = writtenFiles();
        mocked.getOutputs.mockRejectedValueOnce(new Error('read failed'));
        render(<Panel messages={messages} />);
        expect(await screen.findByText(/Couldn't list what this chat produced: read failed/)).toBeInTheDocument();
        expect(await screen.findByText('notes.txt')).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Review changes' })).toBeInTheDocument();
    });

    it('keeps the output actions when Changes fails', async () => {
        const { messages } = writtenFiles();
        mocked.getSessionChanges.mockRejectedValueOnce(new Error('read failed'));
        render(<Panel messages={messages} />);
        expect(await screen.findByText(/Couldn't total this chat's changes: read failed/)).toBeInTheDocument();
        const name = await screen.findByText('summary.md');
        expect(within(name.closest('li')!).getByRole('button', { name: 'Open' })).toBeInTheDocument();
    });

    it("names this turn's model the way the model chip does, not by its raw id", () => {
        useModelStore.setState({ names: { 'Gemma-4-E4B-it-GGUF': 'Gemma 4 E4B' } });
        const local = { ...SUMMARY, model: { ...SUMMARY.model!, remote: true, name: 'Gemma-4-E4B-it-GGUF' } };
        render(<Panel messages={[ANSWERED[0], { ...ANSWERED[1], turnSummary: local }]} />);
        expect(screen.getByText('Gemma 4 E4B')).toHaveAttribute('title', 'Gemma-4-E4B-it-GGUF');
        useModelStore.setState({ names: {} });
    });

    it('is docked with every section once opened', async () => {
        render(<Panel />);
        expect(panel()).toHaveClass('is-docked');
        for (const name of ['This answer', 'Environment', 'Context & performance', 'Session']) {
            expect(screen.getByRole('button', { name: new RegExp(`^${name}`) })).toBeInTheDocument();
        }
        await waitFor(() => expect(mocked.getOutputs).toHaveBeenCalledWith(SID));
    });

    it('leads with the environment, and keeps how it ran under Details', () => {
        render(<Panel />);
        const heads = [...panel().querySelectorAll('.sp-section-title, .sp-group-title')].map((el) => el.textContent);
        const at = (name: string) => heads.findIndex((h) => h?.startsWith(name));

        expect(at('Environment')).toBe(0);
        expect(at('Environment')).toBeLessThan(at('Details'));
        expect(at('Details')).toBeLessThan(at('Context & performance'));
        expect(screen.getByRole('button', { name: /^Context & performance/ })).toHaveAttribute('aria-expanded', 'false');
    });

    it('starts closed for someone who never opened or closed it', () => {
        resetPanelState({ open: false });
        render(<Panel />);
        expect(screen.queryByRole('complementary')).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: /Show session panel/ }));
        expect(panel()).toHaveClass('is-docked');
        expect(window.localStorage.getItem('gaia.sessionPanel.open')).toBe('1');
    });

    it('indexes a long live deck and lets the user jump to a slide by title', () => {
        const markdown = ['Plan', 'Build', 'Test', 'Release', 'Measure'].map((name) => `## ${name}\n- Notes\n`).join('\n');
        useSlideDraftStore.getState().update(SID, { status: 'writing', markdown });
        try {
            render(<Panel />);
            const option = screen.getByRole('option', { name: /Release/ }) as HTMLOptionElement;
            const slide = screen.getByText('Release').closest('.sd-slide')!;
            const jump = vi.fn();
            Object.defineProperty(slide, 'scrollIntoView', { value: jump });
            fireEvent.change(screen.getByRole('combobox', { name: 'Slide preview' }), { target: { value: option.value } });
            expect(jump).toHaveBeenCalledWith(expect.objectContaining({ block: 'center' }));
        } finally {
            useSlideDraftStore.setState({ drafts: {} });
        }
    });

    it("opens on its own when a reply makes the chat's first file, and not while the browser pane is open", () => {
        resetPanelState({ open: false });
        const made: Message[] = [
            ...ANSWERED,
            { id: 3, session_id: SID, role: 'user', content: 'save it', created_at: '', rag_sources: null },
            { id: 4, session_id: SID, role: 'assistant', content: 'saved', created_at: '', rag_sources: null, turnSummary: { ...SUMMARY, outputs: [{ kind: 'image', name: 'chart.png', path: 'C:\\chart.png' }] } },
        ];
        useBrowserPaneStore.setState({ openChats: [SID] });
        const { rerender } = render(<Panel busy messages={ANSWERED} />);
        rerender(<Panel busy={false} messages={made} />);
        expect(screen.queryByRole('complementary')).not.toBeInTheDocument();

        useBrowserPaneStore.setState({ openChats: [] });
        rerender(<Panel busy messages={ANSWERED} />);
        rerender(<Panel busy={false} messages={made} />);
        expect(panel()).toHaveClass('is-docked');
        expect(window.localStorage.getItem('gaia.sessionPanel.open')).toBeNull();
    });

    it('hides an auto-opened panel for the browser pane without counting it as the user closing it', () => {
        resetPanelState({ open: false });
        const made: Message[] = [
            ...ANSWERED,
            { id: 3, session_id: SID, role: 'user', content: 'save it', created_at: '', rag_sources: null },
            { id: 4, session_id: SID, role: 'assistant', content: 'saved', created_at: '', rag_sources: null, turnSummary: { ...SUMMARY, outputs: [{ kind: 'image', name: 'chart.png', path: 'C:\\chart.png' }] } },
        ];
        const { rerender } = render(<Panel busy messages={ANSWERED} />);
        rerender(<Panel busy={false} messages={made} />);
        expect(panel()).toHaveClass('is-docked');

        act(() => useSessionPanelStore.getState().yieldSide());
        expect(screen.queryByRole('complementary')).not.toBeInTheDocument();
        expect(window.localStorage.getItem('gaia.sessionPanel.open')).toBeNull();
        expect(useSessionPanelStore.getState().closedByUser).toBe(false);

        // The next chat's first file still opens it.
        rerender(<Panel busy messages={ANSWERED} />);
        rerender(<Panel busy={false} messages={made} />);
        expect(panel()).toHaveClass('is-docked');
    });

    it('closes a panel the user opened, as before, when the browser pane takes the side', () => {
        render(<Panel />);
        act(() => useSessionPanelStore.getState().yieldSide());
        expect(screen.queryByRole('complementary')).not.toBeInTheDocument();
        expect(window.localStorage.getItem('gaia.sessionPanel.open')).toBe('0');
    });

    it('closes, remembers it, and reopens from the header toggle', () => {
        const { unmount } = render(<Panel />);
        fireEvent.click(screen.getByRole('button', { name: 'Close session panel' }));
        expect(screen.queryByRole('complementary')).not.toBeInTheDocument();
        unmount();
        useSessionPanelStore.getState().reload();
        render(<Panel />);
        expect(screen.queryByRole('complementary')).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: /Show session panel/ }));
        expect(panel()).toBeInTheDocument();
    });

    it("reads nothing while closed, and nothing on a timer while open", async () => {
        useSessionPanelStore.getState().setOpen(false);
        vi.useFakeTimers();
        const { rerender } = render(<Panel />);
        await act(async () => { vi.advanceTimersByTime(60_000); });
        expect(mocked.getOutputs).not.toHaveBeenCalled();
        expect(mocked.getEnvironment).not.toHaveBeenCalled();
        expect(mocked.getSessionChanges).not.toHaveBeenCalled();

        act(() => useSessionPanelStore.getState().setOpen(true));
        rerender(<Panel />);
        await act(async () => { await Promise.resolve(); });
        const calls = mocked.getOutputs.mock.calls.length;
        expect(calls).toBe(1);
        await act(async () => { vi.advanceTimersByTime(120_000); });
        expect(mocked.getOutputs.mock.calls.length).toBe(calls);
    });

    it('refreshes its sections when a reply ends', async () => {
        const { rerender } = render(<Panel busy={false} />);
        await waitFor(() => expect(mocked.getOutputs).toHaveBeenCalledTimes(1));
        rerender(<Panel busy />);
        rerender(<Panel busy={false} />);
        await waitFor(() => expect(mocked.getOutputs).toHaveBeenCalledTimes(2));
        expect(mocked.getSessionChanges).toHaveBeenCalledTimes(2);
    });

    it('collapses a section, stops reading it, and remembers it', async () => {
        render(<Panel />);
        await waitFor(() => expect(mocked.getOutputs).toHaveBeenCalledTimes(1));
        const head = screen.getByRole('button', { name: /^Environment/ });
        fireEvent.click(head);
        expect(head).toHaveAttribute('aria-expanded', 'false');
        expect(useSessionPanelStore.getState().sections.environment).toBe(false);
        expect(JSON.parse(window.localStorage.getItem('gaia.sessionPanel.sections') ?? '{}').environment).toBe(false);
    });

    it('resizes from the keyboard within its limits and remembers the width', () => {
        render(<Panel />);
        const handle = screen.getByRole('separator', { name: 'Resize session panel' });
        expect(handle).toHaveAttribute('aria-valuenow', String(PANEL_DEFAULT_WIDTH));
        fireEvent.keyDown(handle, { key: 'ArrowLeft' });
        expect(useSessionPanelStore.getState().width).toBe(PANEL_DEFAULT_WIDTH + 16);
        fireEvent.keyDown(handle, { key: 'Home' });
        expect(useSessionPanelStore.getState().width).toBe(PANEL_MIN_WIDTH);
        expect(window.localStorage.getItem('gaia.sessionPanel.width')).toBe(String(PANEL_MIN_WIDTH));
        fireEvent.doubleClick(handle);
        expect(useSessionPanelStore.getState().width).toBe(PANEL_DEFAULT_WIDTH);
    });

    it('resizes by dragging its left edge', () => {
        render(<Panel />);
        const handle = screen.getByRole('separator', { name: 'Resize session panel' });
        fireEvent.pointerDown(handle, { button: 0, clientX: 1000, pointerId: 1 });
        fireEvent.pointerMove(handle, { clientX: 960, pointerId: 1 });
        expect(panel().style.width).toBe(`${PANEL_DEFAULT_WIDTH + 40}px`);
        fireEvent.pointerUp(handle, { clientX: 960, pointerId: 1 });
        expect(useSessionPanelStore.getState().width).toBe(PANEL_DEFAULT_WIDTH + 40);
    });

    it('opens as an overlay on a narrow window and closes on Escape', () => {
        stubWindowWidth(true);
        render(<Panel />);
        expect(screen.queryByRole('dialog', { name: 'Session panel' })).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: /Show session panel/ }));
        const overlay = screen.getByRole('dialog', { name: 'Session panel' });
        expect(overlay).toHaveClass('is-overlay');
        expect(screen.queryByRole('separator')).not.toBeInTheDocument();
        fireEvent.keyDown(document, { key: 'Escape' });
        expect(screen.queryByRole('dialog', { name: 'Session panel' })).not.toBeInTheDocument();
        // The docked preference is untouched by the overlay.
        expect(useSessionPanelStore.getState().open).toBe(true);
    });

    it('warns on the closed toggle when every live-data lookup failed', () => {
        useSessionPanelStore.getState().setOpen(false);
        render(<Panel />);
        expect(screen.getByRole('button', { name: "Show session panel: couldn't get live data" })).toBeInTheDocument();
    });

    it("opens the context section when asked, e.g. from the meter's Details", () => {
        useSessionPanelStore.getState().setOpen(false);
        render(<Panel />);
        expect(useSessionPanelStore.getState().sections.context).toBe(false);
        act(() => useSessionPanelStore.getState().reveal('context'));
        expect(panel()).toBeInTheDocument();
        expect(screen.getByRole('button', { name: /^Context & performance/ })).toHaveAttribute('aria-expanded', 'true');
        expect(mocked.getContextUsage).toHaveBeenCalledWith(SID);
    });

    it('hides "This answer" until there is an answer to describe', () => {
        render(<Panel messages={[]} />);
        expect(screen.queryByRole('button', { name: /^This answer/ })).not.toBeInTheDocument();
    });

    it('survives a broken remembered setting', () => {
        window.localStorage.setItem('gaia.sessionPanel.sections', '{not json');
        useSessionPanelStore.getState().reload();
        render(<Panel />);
        expect(panel()).toBeInTheDocument();
    });
});
