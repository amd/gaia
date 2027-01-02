// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Pins what the shell sends when a chat starts, when it shows first-run setup,
// and which sidebar destination is open.

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { addMenuRow, pickFromAddMenu } from '../test/addMenu';
vi.mock('../services/api');
vi.mock('../services/memoryApi');
vi.mock('../services/scheduleApi');

import App from '../App';
import { useBrowserPaneStore } from '../stores/browserPaneStore';
import { usePickedElementsStore } from '../stores/pickedElementsStore';
import type { PickedElement } from '../../services/browser-pane/contract';
import saveButton from '../../../../../../tests/fixtures/browser_pane/picked/save_button.json';
import { useModelNeededStore } from '../stores/modelNeededStore';
import * as api from '../services/api';
import * as memoryApi from '../services/memoryApi';
import * as scheduleApi from '../services/scheduleApi';
import { NEW_CHAT_DRAFT_KEY, chatDraftKey, clearSavedDraft, readDraft, readSavedDraft } from '../utils/savedDraft';
import { interruptedDrafts, keepInterrupted } from '../utils/interruptedDrafts';
import { requestPersonalize } from '../utils/connectorPersonalize';
import { NEW_CHAT_RESEARCH, researchOn, restoreDraftChoices, useChatStore } from '../stores/chatStore';
import { useWorkStore } from '../stores/workStore';
import { useModelStore } from '../stores/modelStore';
import type { DefaultPermissionMode, PermissionMode, Session, SetupCheck, StartCard } from '../types';
import { AGENT_PROGRAMS } from '../test/setupApiMocks';

const mocked = vi.mocked(api);

function session(over: Partial<Session> = {}): Session {
    return {
        id: 'sess-legacy-0001',
        title: 'Old doc chat',
        created_at: '2026-01-01T00:00:00Z',
        updated_at: '2026-01-01T00:00:00Z',
        model: '',
        system_prompt: null,
        message_count: 4,
        document_ids: [],
        ...over,
    };
}

const READY: SetupCheck = { ready: true, steps: [] };
const NOT_READY: SetupCheck = {
    ready: false,
    stage: 'setup',
    reasons: ['The local model server is not installed'],
    steps: [
        { key: 'server', label: 'Install the model server', detail: '' },
        { key: 'models', label: 'Download models', detail: '' },
    ],
};

beforeEach(() => {
    // App opens an SSE channel on mount; jsdom has no EventSource.
    vi.stubGlobal('EventSource', class {
        close() { /* noop */ }
        addEventListener() { /* noop */ }
    });

    mocked.getActiveModel.mockResolvedValue({
        provider: 'local', model: 'Gemma-4-E4B-it-GGUF', label: 'Gemma', remote: false, is_default: true,
    });
    mocked.checkSetup.mockResolvedValue(READY);
    mocked.requestWarmUp.mockResolvedValue({ state: 'ready' });
    mocked.getWarmUp.mockResolvedValue({ state: 'ready' });
    mocked.getStartScreen.mockResolvedValue({ cards: [], working_folder: { path: '/w', name: 'w', gaia_folder: false, choosable: true } });
    mocked.getSetupPlan.mockRejectedValue(new Error('no plan'));
    mocked.getSystemStatus.mockResolvedValue({
        lemonade_running: true,
        model_loaded: 'Gemma-4-E4B-it-GGUF',
    } as never);
    mocked.listAgents.mockResolvedValue({ agents: [], total: 0 });
    mocked.listSkills.mockResolvedValue({ skills: [], invalid: {} });
    mocked.listSessions.mockResolvedValue({ sessions: [], total: 0 });
    mocked.getActiveRuns.mockResolvedValue({ session_ids: [], queued: [], awaiting_user: {} });
    mocked.getContextUsage.mockResolvedValue({ available: false, reason: 'No answer yet.' });
    mocked.getTunnelStatus.mockResolvedValue({ active: false } as never);
    mocked.createSession.mockResolvedValue(session({ id: 'sess-new-0001', title: 'New Task', message_count: 0, agent_type: 'gaia' }));
    mocked.getMessages.mockResolvedValue({ messages: [] } as never);
    mocked.getPermissions.mockResolvedValue({ session_id: 'sess-new-0001', mode: 'ask', grants: [] });
    mocked.setPermissionMode.mockResolvedValue({ session_id: 'sess-new-0001', mode: 'full_access', grants: [] });
    mocked.listAllPermissions.mockResolvedValue({ default_mode: 'ask', sessions: [] });
    mocked.sendMessageStream.mockImplementation(() => new AbortController());
    mocked.getOnboardingPreflight.mockResolvedValue({
        compatible: true, blockers: [], warnings: [], ram_gb: 32, gpu_name: null, npu_detected: false, disk_free_gb: 100,
    } as never);
    mocked.getSetupStatus.mockResolvedValue({ state: 'idle' });
    mocked.getAgentPrograms.mockResolvedValue(AGENT_PROGRAMS);
    mocked.getLemonadeTarget.mockResolvedValue({
        mode: 'gaia', saved_mode: null, source: 'gaia', base_url: null, saved_base_url: null,
        api_key_stored: false, gaia_installed: false, offer: false, what_gaia_does: '',
    });
    // ChatView's mount effects chain off these; auto-mocked they return undefined.
    mocked.listDocuments.mockResolvedValue({ documents: [] } as never);
    mocked.getMessageCount.mockResolvedValue({ count: 0 } as never);
    vi.mocked(memoryApi.getMemorySettings).mockResolvedValue({
        memory_enabled: true, mcp_memory_enabled: false, system_discovery_consent: false,
    });

    useModelStore.setState({ active: null, error: null, restoreNotice: null });
    useChatStore.setState({
        sessions: [], currentSessionId: null, messages: [], agents: [], pendingPrompt: null, messageQueues: {},
        draftPermissionMode: 'ask', draftPermissionModeChosen: false, defaultPermissionMode: 'ask', draftFolder: null, showMemoryDashboard: false, showSchedules: false, settingsSection: null,
        draftDocumentIds: [], draftPrivate: false, unsentDrafts: [], draftInternet: true, research: {}, locale: 'en',
    });
});

afterEach(() => {
    vi.clearAllMocks();
    vi.unstubAllGlobals();
});

/** A selected id must also be present in the library before a first send. */
function indexedFiles(...ids: string[]) {
    const documents = ids.map(id => ({
        id, filename: id + '.txt', filepath: '/home/docs/' + id + '.txt', file_size: 21,
        indexing_status: 'complete' as const, indexed_at: '', chunk_count: 1, last_accessed_at: null, sessions_using: 0,
    }));
    mocked.listDocuments.mockResolvedValue({
        documents, total: ids.length, total_size_bytes: ids.length * 21, total_chunks: ids.length,
    });
}

async function sendFirstMessage(text: string) {
    const box = await screen.findByLabelText('Message');
    await waitFor(() => expect(box).toBeEnabled());
    await userEvent.type(box, text);
    await userEvent.click(screen.getByRole('button', { name: 'Send' }));
}

describe('the chat-create error', () => {
    it('stays until it is dismissed', async () => {
        mocked.setPermissionMode.mockRejectedValue(new Error('mode refused'));
        render(<App />);
        await sendFirstMessage('go');

        const message = await screen.findByText(/The chat was created, but/);
        expect(message).toHaveTextContent('mode refused');

        await userEvent.click(within(message.closest('[role="alert"]') as HTMLElement).getByRole('button', { name: 'Dismiss' }));

        expect(screen.queryByText(/The chat was created, but/)).not.toBeInTheDocument();
    });
});

describe('the window width', () => {
    const PHONE = '(max-width: 768px)';

    afterEach(() => useChatStore.setState({ sidebarCollapsed: false, sidebarOpen: true }));

    /** A window whose width can change while the app is open. */
    function stubWidth(phone: boolean) {
        const listeners = new Set<() => void>();
        const setWidth = () => { window.innerWidth = phone ? 600 : 1200; };
        setWidth();
        vi.stubGlobal('matchMedia', (query: string) => ({
            get matches() { return query === PHONE && phone; },
            media: query,
            addEventListener: (_: string, listener: () => void) => { if (query === PHONE) listeners.add(listener); },
            removeEventListener: (_: string, listener: () => void) => { listeners.delete(listener); },
        }));
        return (next: boolean) => act(() => {
            phone = next;
            setWidth();
            listeners.forEach((listener) => listener());
        });
    }

    it('offers mobile access as soon as a window widens with its drawer open', async () => {
        const resize = stubWidth(true);
        render(<App />);
        await screen.findByLabelText('Message');
        act(() => useChatStore.setState({ sidebarOpen: true }));
        expect(screen.queryByRole('button', { name: 'Mobile access' })).not.toBeInTheDocument();

        resize(false);

        expect(screen.getByRole('button', { name: 'Mobile access' })).toBeInTheDocument();
    });

    it('applies a collapsed sidebar as soon as a window widens with its drawer open', async () => {
        const resize = stubWidth(true);
        useChatStore.setState({ sidebarCollapsed: true });
        render(<App />);
        await screen.findByLabelText('Message');
        act(() => useChatStore.setState({ sidebarOpen: true }));
        expect(document.querySelector('.sb')).not.toHaveClass('is-collapsed');

        resize(false);

        expect(document.querySelector('.sb')).toHaveClass('is-collapsed');
    });
});

describe('a new chat', () => {
    it('creates the session on the flagship agent with its first message', async () => {
        render(<App />);
        await sendFirstMessage('hello there');

        await waitFor(() => expect(mocked.createSession).toHaveBeenCalledOnce());
        expect(mocked.createSession.mock.calls[0][0]).toMatchObject({ title: 'New chat', agent_type: 'gaia' });
        await waitFor(() => expect(mocked.sendMessageStream).toHaveBeenCalled());
        expect(mocked.sendMessageStream.mock.calls[0].slice(0, 2)).toEqual(['sess-new-0001', 'hello there']);
    });

    it('still uses the flagship after viewing a legacy chat', async () => {
        const legacy = session({ agent_type: 'doc' });
        mocked.listSessions.mockResolvedValue({ sessions: [legacy], total: 1 });
        useChatStore.setState({ sessions: [legacy], currentSessionId: legacy.id });

        render(<App />);
        await userEvent.click(await screen.findByRole('button', { name: 'New chat' }));
        await sendFirstMessage('new question');

        await waitFor(() => expect(mocked.createSession).toHaveBeenCalledOnce());
        expect(mocked.createSession.mock.calls[0][0]).toMatchObject({ agent_type: 'gaia' });
        // Creating a new chat must never rewrite an existing conversation.
        expect(mocked.updateSession).not.toHaveBeenCalledWith(legacy.id, expect.anything());
        expect(useChatStore.getState().sessions.find((s) => s.id === legacy.id)?.agent_type).toBe('doc');
    });

    it('applies a permission mode picked before the chat existed', async () => {
        useChatStore.setState({ draftPermissionMode: 'full_access' });
        render(<App />);
        await sendFirstMessage('go');

        await waitFor(() => expect(mocked.setPermissionMode).toHaveBeenCalledWith('sess-new-0001', 'full_access'));
        expect(useChatStore.getState().draftPermissionMode).toBe('ask');
    });

    it('starts with the documents indexed while no chat was open, then forgets them', async () => {
        indexedFiles('doc-lark-1');
        useChatStore.setState({ draftDocumentIds: ['doc-lark-1'] });
        render(<App />);
        await sendFirstMessage('what is the dock code?');

        await waitFor(() => expect(mocked.createSession).toHaveBeenCalledOnce());
        expect(mocked.createSession.mock.calls[0][0]).toMatchObject({ document_ids: ['doc-lark-1'] });
        expect(useChatStore.getState().draftDocumentIds).toEqual([]);
    });

    it('starts with the folder picked on the new-chat page, then forgets it', async () => {
        useChatStore.setState({ draftFolder: '/home/u/site' });
        render(<App />);
        await sendFirstMessage('list the pages');

        await waitFor(() => expect(mocked.createSession).toHaveBeenCalledOnce());
        expect(mocked.createSession.mock.calls[0][0]).toMatchObject({ folders: ['/home/u/site'] });
        expect(useChatStore.getState().draftFolder).toBeNull();
    });

    it('researches the first message when Research was on, and keeps it on for that chat only', async () => {
        useChatStore.setState({ research: { [NEW_CHAT_RESEARCH]: true } });
        render(<App />);
        await sendFirstMessage('the history of RISC-V');

        await waitFor(() => expect(mocked.sendMessageStream).toHaveBeenCalled());
        expect(mocked.sendMessageStream.mock.calls[0].slice(0, 2)).toEqual(['sess-new-0001', '/research the history of RISC-V']);
        const state = useChatStore.getState();
        expect(researchOn(state, 'sess-new-0001')).toBe(true);
        expect(researchOn(state, null)).toBe(false);
    });

    it('sends "ask" too, so a full-access default in config cannot hide behind the chip', async () => {
        render(<App />);
        await sendFirstMessage('go');

        await waitFor(() => expect(mocked.setPermissionMode).toHaveBeenCalledWith('sess-new-0001', 'ask'));
    });

    it('starts in full access when config makes that the default, and returns to it after', async () => {
        mocked.listAllPermissions.mockResolvedValue({ default_mode: 'full_access', sessions: [] });
        render(<App />);
        await waitFor(() => expect(useChatStore.getState().draftPermissionMode).toBe('full_access'));
        expect(await screen.findByRole('button', { name: 'Permission mode: full access' })).toBeInTheDocument();
        await sendFirstMessage('go');

        await waitFor(() => expect(mocked.setPermissionMode).toHaveBeenCalledWith('sess-new-0001', 'full_access'));
        expect(useChatStore.getState().draftPermissionMode).toBe('full_access');
    });

    it('does not send the message when the permission mode could not be set', async () => {
        mocked.setPermissionMode.mockRejectedValue(new Error('backend said no'));
        render(<App />);
        await sendFirstMessage('go');

        expect(await screen.findByRole('alert')).toHaveTextContent(/permission mode could not be set.*backend said no/);
        expect(mocked.sendMessageStream).not.toHaveBeenCalled();
        // The unsent message waits in the new chat's own box, not back in New Chat.
        expect(await screen.findByLabelText('Message')).toHaveValue('go');
        expect(localStorage.getItem('gaia:draft:new-chat')).toBeNull();
    });

    it('explains the Internet filter and applies it before the first message', async () => {
        render(<App />);
        const item = await addMenuRow('Internet off for this chat');
        expect(item).toHaveAttribute('aria-pressed', 'false');
        expect(item).toHaveAccessibleDescription(/Blocks web tools.*Scripts can still go online/);
        expect(screen.queryByRole('button', { name: 'Internet for this chat' })).not.toBeInTheDocument();
        await pickFromAddMenu('Internet off for this chat');
        const chip = screen.getByRole('button', { name: 'Internet for this chat' });
        expect(chip).toHaveAttribute('aria-pressed', 'false');
        expect(chip).toHaveTextContent('Internet: Off');
        await sendFirstMessage('compare these datasheets');

        await waitFor(() => expect(mocked.sendMessageStream).toHaveBeenCalled());
        expect(mocked.setInternet).toHaveBeenCalledWith('sess-new-0001', false);
        // Off before the first turn was sent, not after.
        expect(mocked.setInternet.mock.invocationCallOrder[0])
            .toBeLessThan(mocked.sendMessageStream.mock.invocationCallOrder[0]);
        // The next new chat starts with the internet on again.
        expect(useChatStore.getState().draftInternet).toBe(true);
    });

    it('leaves the internet alone when the switch stayed on', async () => {
        render(<App />);
        await sendFirstMessage('go');

        await waitFor(() => expect(mocked.sendMessageStream).toHaveBeenCalled());
        expect(mocked.setInternet).not.toHaveBeenCalled();
    });

    it('does not send the message when the internet could not be turned off', async () => {
        mocked.setInternet.mockRejectedValue(new Error('agent keeps its own network rules'));
        useChatStore.setState({ draftInternet: false });
        render(<App />);
        await sendFirstMessage('go');

        expect(await screen.findByRole('alert')).toHaveTextContent(/internet setting could not be set.*own network rules/);
        expect(mocked.sendMessageStream).not.toHaveBeenCalled();
    });

    it('forgets the first message once sent, so New Chat does not offer it again', async () => {
        render(<App />);
        await sendFirstMessage('summarise my notes');
        await waitFor(() => expect(mocked.sendMessageStream).toHaveBeenCalled());
        expect(localStorage.getItem('gaia:draft:new-chat')).toBeNull();
    });
});

describe('the Settings default for new chats, without a reload', () => {
    const CHOICE = { ask: 'Ask', auto: 'Auto', full_access: 'Full access' } as const;

    function backendDefault(mode: DefaultPermissionMode) {
        mocked.listAllPermissions.mockResolvedValue({ default_mode: mode, sessions: [] });
    }

    beforeEach(() => {
        mocked.setDefaultPermissionMode.mockImplementation(async (mode) => {
            backendDefault(mode);
            return { default_mode: mode };
        });
    });

    async function chooseInSettings(mode: DefaultPermissionMode) {
        act(() => useChatStore.getState().openSettings('permissions'));
        const choice = await screen.findByRole('radio', { name: CHOICE[mode] });
        await waitFor(() => expect(choice).toBeEnabled());
        const before = mocked.listAllPermissions.mock.calls.length;
        await userEvent.click(choice);
        if (mode === 'full_access') await userEvent.click(screen.getByRole('button', { name: 'Turn on full access for new chats' }));
        await waitFor(() => expect(mocked.listAllPermissions.mock.calls.length).toBeGreaterThan(before));
        act(() => useChatStore.getState().closeSettings());
    }

    it('turning it off makes the next new chat ask', async () => {
        backendDefault('full_access');
        render(<App />);
        await waitFor(() => expect(useChatStore.getState().draftPermissionMode).toBe('full_access'));

        await chooseInSettings('ask');
        await sendFirstMessage('go');

        await waitFor(() => expect(mocked.setPermissionMode).toHaveBeenCalledWith('sess-new-0001', 'ask'));
        expect(mocked.setPermissionMode).not.toHaveBeenCalledWith('sess-new-0001', 'full_access');
    });

    it('choosing Auto makes the next new chat start in auto', async () => {
        render(<App />);
        await waitFor(() => expect(useChatStore.getState().defaultPermissionModeKnown).toBe(true));

        await chooseInSettings('auto');
        await sendFirstMessage('go');

        await waitFor(() => expect(mocked.setPermissionMode).toHaveBeenCalledWith('sess-new-0001', 'auto'));
    });

    it('turning it on makes the next new chat start in full access', async () => {
        render(<App />);
        await waitFor(() => expect(useChatStore.getState().defaultPermissionModeKnown).toBe(true));

        await chooseInSettings('full_access');
        await sendFirstMessage('go');

        await waitFor(() => expect(mocked.setPermissionMode).toHaveBeenCalledWith('sess-new-0001', 'full_access'));
    });

    it('keeps a mode the user picked on the chip for this draft', async () => {
        render(<App />);
        await waitFor(() => expect(useChatStore.getState().defaultPermissionModeKnown).toBe(true));
        act(() => useChatStore.getState().setDraftPermissionMode('ask'));

        await chooseInSettings('full_access');
        await sendFirstMessage('go');

        await waitFor(() => expect(mocked.setPermissionMode).toHaveBeenCalledWith('sess-new-0001', 'ask'));
    });
});

describe('a new chat sent several times before it opens', () => {
    async function typeFirstMessage(text: string) {
        const box = await screen.findByLabelText('Message');
        await waitFor(() => expect(box).toBeEnabled());
        await userEvent.type(box, text);
        return box;
    }

    // One act: all three presses land before React re-renders, like a bouncy key.
    it('creates one chat and sends the message once on three quick Enters', async () => {
        render(<App />);
        const box = await typeFirstMessage('hello there');
        act(() => {
            for (let i = 0; i < 3; i++) fireEvent.keyDown(box, { key: 'Enter' });
        });

        await waitFor(() => expect(mocked.sendMessageStream).toHaveBeenCalled());
        expect(mocked.createSession).toHaveBeenCalledOnce();
        expect(mocked.sendMessageStream).toHaveBeenCalledOnce();
        expect(useChatStore.getState().sessions).toHaveLength(1);
    });

    it('creates one chat and sends the message once on three quick Send clicks', async () => {
        render(<App />);
        await typeFirstMessage('hello there');
        const send = screen.getByRole('button', { name: 'Send' });
        act(() => {
            for (let i = 0; i < 3; i++) fireEvent.click(send);
        });

        await waitFor(() => expect(mocked.sendMessageStream).toHaveBeenCalled());
        expect(mocked.createSession).toHaveBeenCalledOnce();
        expect(mocked.sendMessageStream).toHaveBeenCalledOnce();
        expect(useChatStore.getState().sessions).toHaveLength(1);
    });

    it('keeps a late private failure separate until the user restores it into an empty box', async () => {
        let fail!: () => void;
        const other = session({ id: 'other', agent_type: 'gaia' });
        mocked.createSession.mockImplementationOnce(() => new Promise((_, reject) => {
            fail = () => reject(new Error('could not reach server'));
        }));
        mocked.listSessions.mockResolvedValue({ sessions: [other], total: 1 });
        render(<App />);
        await pickFromAddMenu('Private chat');
        await sendFirstMessage('earlier private text');
        await waitFor(() => expect(mocked.createSession).toHaveBeenCalledOnce());
        fireEvent.change(screen.getByLabelText('Message'), { target: { value: 'earlier detail' } });
        await userEvent.click(screen.getByRole('button', { name: other.title }));
        await userEvent.click(screen.getByText('New chat', { selector: '.sb-nav-label' }));
        expect(screen.queryByRole('button', { name: 'Memory for this chat: Private' })).toBeNull();
        const box = await typeFirstMessage('separate draft');
        await act(async () => fail());
        expect(screen.queryByText('earlier private text')).toBeNull();
        expect(box).toHaveValue('separate draft');
        expect(localStorage.getItem('gaia:draft:new-chat')).toBe('separate draft');
        await userEvent.click(screen.getByRole('button', { name: /An earlier message was not sent/ }));
        expect(screen.getByText('earlier private text earlier detail')).toBeVisible();
        const restore = screen.getByRole('button', { name: 'Restore draft' });
        expect(restore).toBeDisabled();
        fireEvent.change(box, { target: { value: '' } });
        await userEvent.click(restore);
        expect(box).toHaveValue('earlier private text\n\nearlier detail');
        expect(box).toHaveFocus();
        expect(useChatStore.getState().draftPrivate).toBe(true);
        expect(localStorage.getItem('gaia:draft:new-chat')).toBeNull();
        expect(mocked.sendMessageStream).not.toHaveBeenCalled();
    });

    it('returns submitted and unfinished follow-ups together when a model prompt is cancelled', async () => {
        const ensure = useModelNeededStore.getState().ensure;
        let cancel!: () => void;
        useModelNeededStore.setState({ ensure: () => new Promise((resolve) => { cancel = () => resolve(false); }) });
        try {
            render(<App />);
            const box = await typeFirstMessage('outline');
            fireEvent.keyDown(box, { key: 'Enter' });
            await waitFor(() => expect(cancel).toBeDefined());
            fireEvent.change(box, { target: { value: 'chart' } });
            fireEvent.keyDown(box, { key: 'Enter' });
            fireEvent.change(box, { target: { value: 'one more thought' } });
            await act(async () => cancel());
            expect(screen.getByLabelText('Message')).toHaveValue('outline\n\nchart\n\none more thought');
            expect(mocked.createSession).not.toHaveBeenCalled();
            expect(mocked.sendMessageStream).not.toHaveBeenCalled();
        } finally {
            useModelNeededStore.setState({ ensure });
        }
    });

    it.each(['existing chat', 'New chat'])('releases the first request’s choices before going to %s', async (destination) => {
        let created!: () => void;
        const older = session({ id: 'older', agent_type: 'gaia' });
        indexedFiles('doc-one', 'doc-two');
        const first = session({ id: 'flight', title: 'First', message_count: 0, private: true });
        mocked.createSession.mockImplementationOnce(() => new Promise((resolve) => { created = () => resolve(first); }));
        mocked.listSessions.mockResolvedValue({ sessions: [older], total: 1 });
        mocked.setInternet.mockResolvedValue(undefined as never);
        useChatStore.setState({
            draftPermissionMode: 'full_access', draftPermissionModeChosen: true,
            draftFolder: '/home/u/plans', draftDocumentIds: ['doc-one'], draftPrivate: true,
            draftInternet: false, research: { [NEW_CHAT_RESEARCH]: true },
        });
        render(<App />);
        const input = await typeFirstMessage('earlier work');
        fireEvent.keyDown(input, { key: 'Enter' });
        await waitFor(() => expect(mocked.createSession).toHaveBeenCalledOnce());
        expect(mocked.createSession.mock.calls[0][0]).toMatchObject({
            private: true, folders: ['/home/u/plans'], document_ids: ['doc-one'],
        });
        fireEvent.change(input, { target: { value: 'private follow-up' } });
        if (destination === 'existing chat') {
            await userEvent.click(await screen.findByRole('button', { name: older.title }));
        }
        await userEvent.click(screen.getByText('New chat', { selector: '.sb-nav-label' }));
        expect(useChatStore.getState()).toMatchObject({
            draftPermissionMode: 'ask', draftPermissionModeChosen: false, draftFolder: null,
            draftDocumentIds: [], draftPrivate: false, draftInternet: true,
        });
        expect(researchOn(useChatStore.getState(), null)).toBe(false);
        expect(screen.getByLabelText('Message')).toHaveValue('');
        // Same permissions and filenames can be an intentional new choice.
        const second = {
            draftPermissionMode: 'full_access' as const, draftPermissionModeChosen: true,
            draftDocumentIds: ['doc-one', 'doc-two'], draftPrivate: true, draftInternet: false,
            draftFolder: '/home/u/other', research: { [NEW_CHAT_RESEARCH]: true },
        };
        act(() => useChatStore.setState(second));
        const next = await typeFirstMessage('new question');
        await act(async () => created());
        expect(mocked.setPermissionMode).toHaveBeenCalledWith('flight', 'full_access');
        expect(mocked.setInternet).toHaveBeenCalledWith('flight', false);
        const state = useChatStore.getState();
        expect(state).toMatchObject(second);
        expect(researchOn(state, first.id)).toBe(true);
        expect(state.currentSessionId).toBeNull();
        expect(next).toHaveValue('new question');
        expect(readDraft(chatDraftKey(first.id))).toBe('private follow-up');
        expect(readSavedDraft(chatDraftKey(first.id))).toBe('');
        expect(state.messageQueues[first.id]?.map((m) => m.text)).toEqual(['/research earlier work']);
        clearSavedDraft(chatDraftKey(first.id));
        clearSavedDraft(NEW_CHAT_DRAFT_KEY);
    });

    it('uses the configured default when a pending Full access chat finishes in the background', async () => {
        let finish!: () => void;
        const other = session({ id: 'other' });
        mocked.listSessions.mockResolvedValue({ sessions: [other], total: 1 });
        mocked.createSession.mockImplementationOnce(() => new Promise((resolve) => {
            finish = () => resolve(session({ id: 'a', message_count: 0 }));
        }));
        render(<App />);
        await screen.findByLabelText('Message');
        act(() => useChatStore.getState().setDraftPermissionMode('full_access'));
        await sendFirstMessage('first');
        await waitFor(() => expect(mocked.createSession).toHaveBeenCalledOnce());
        await userEvent.click(await screen.findByRole('button', { name: other.title }));
        await act(async () => finish());
        await userEvent.click(screen.getByText('New chat', { selector: '.sb-nav-label' }));
        expect(await screen.findByRole('button', { name: 'Permission mode: ask before acting' })).toBeVisible();
        await sendFirstMessage('unrelated');
        await waitFor(() => expect(mocked.setPermissionMode).toHaveBeenCalledWith('sess-new-0001', 'ask'));
        expect(mocked.setPermissionMode).toHaveBeenCalledWith('a', 'full_access');
    });

    it.each(['saved', 'refused'])('does not take the new draft when a connector permission is %s late', async (result) => {
        const other = session({ id: 'older', agent_type: 'gaia' });
        mocked.listSessions.mockResolvedValue({ sessions: [other], total: 1 });
        let finish!: () => void;
        mocked.setPermissionMode.mockImplementationOnce(() => new Promise((resolve, reject) => {
            finish = () => result === 'saved'
                ? resolve({ session_id: 'sess-new-0001', mode: 'full_access', grants: [] })
                : reject(new Error('permission refused'));
        }));
        render(<App />);
        const box = await typeFirstMessage('my own notes');
        act(() => useChatStore.getState().setDraftPermissionMode('full_access'));
        act(() => requestPersonalize({ connectorId: 'google', displayName: 'Google' }));
        await waitFor(() => expect(mocked.setPermissionMode).toHaveBeenCalledWith('sess-new-0001', 'full_access'));
        expect(box).toHaveValue('my own notes');
        await userEvent.click(await screen.findByRole('button', { name: other.title }));
        await userEvent.click(screen.getByText('New chat', { selector: '.sb-nav-label' }));
        const next = await screen.findByLabelText('Message');
        expect(next).toHaveValue('my own notes');
        expect(useChatStore.getState().draftPermissionMode).toBe('ask');
        act(() => {
            useChatStore.getState().setDraftPermissionMode('ask');
            useChatStore.getState().setDraftInternet(false);
        });
        fireEvent.change(next, { target: { value: 'local project' } });
        await act(async () => finish());
        expect(next).toHaveValue('local project');
        const state = useChatStore.getState();
        expect(state).toMatchObject({
            currentSessionId: null, draftInternet: false, draftPermissionMode: 'ask', draftPermissionModeChosen: true,
        });
        expect(readDraft(NEW_CHAT_DRAFT_KEY)).toBe('local project');
        const prompt = result === 'saved' ? state.messageQueues['sess-new-0001']?.[0].text : readDraft(chatDraftKey('sess-new-0001'));
        expect(prompt).toContain('I just connected Google');
        expect(prompt).not.toContain('my own notes');
        if (result === 'saved') {
            await waitFor(() => expect(mocked.sendMessageStream).toHaveBeenCalledOnce());
            expect(mocked.sendMessageStream.mock.calls[0].slice(0, 2)).toEqual(['sess-new-0001', prompt]);
        } else {
            expect(mocked.sendMessageStream).not.toHaveBeenCalled();
        }
    });

    it('uses the new Private and Internet choices when sending while a connector is still opening', async () => {
        let finish!: () => void;
        mocked.createSession.mockImplementationOnce(() => new Promise((resolve) => {
            finish = () => resolve(session({ id: 'personalize', message_count: 0 }));
        }));
        mocked.setInternet.mockResolvedValue(undefined as never);
        render(<App />);
        await screen.findByLabelText('Message');
        act(() => useChatStore.getState().setDraftPermissionMode('full_access'));
        act(() => requestPersonalize({ connectorId: 'google', displayName: 'Google' }));
        await waitFor(() => expect(mocked.createSession).toHaveBeenCalledOnce());
        act(() => {
            useChatStore.getState().setDraftPrivate(true);
            useChatStore.getState().setDraftInternet(false);
        });
        await sendFirstMessage('work offline');
        await waitFor(() => expect(mocked.createSession).toHaveBeenCalledTimes(2));
        expect(mocked.createSession.mock.calls[1][0]).toMatchObject({ private: true });
        expect(mocked.setInternet).toHaveBeenCalledWith('sess-new-0001', false);
        expect(mocked.setPermissionMode).toHaveBeenCalledWith('sess-new-0001', 'ask');
        await act(async () => finish());
        expect(mocked.setPermissionMode).toHaveBeenCalledWith('personalize', 'full_access');
        expect(useChatStore.getState().currentSessionId).toBe('sess-new-0001');
    });

    it.each(['opens', 'fails'])('keeps a file-only draft when a delayed connector chat %s', async (result) => {
        let finish!: () => void;
        mocked.createSession.mockImplementationOnce(() => new Promise((resolve, reject) => {
            finish = () => result === 'opens'
                ? resolve(session({ id: 'personalize-files', message_count: 0 }))
                : reject(new Error('connector failed'));
        }));
        mocked.uploadFile.mockResolvedValue({ url: '/api/files/notes.pdf' } as never);
        const { container } = render(<App />);
        await screen.findByLabelText('Message');
        act(() => useChatStore.getState().setDraftPermissionMode('full_access'));
        act(() => requestPersonalize({ connectorId: 'google', displayName: 'Google' }));
        await waitFor(() => expect(mocked.createSession).toHaveBeenCalledOnce());
        const input = container.querySelector('input[type="file"]') as HTMLInputElement;
        await userEvent.upload(input, new File(['test'], 'notes.pdf', { type: 'application/pdf' }));
        expect(await screen.findByText('notes.pdf')).toBeVisible();
        await act(async () => finish());
        expect(screen.getByText('notes.pdf')).toBeVisible();
        expect(screen.getByLabelText('Message')).toHaveValue('');
        expect(useChatStore.getState()).toMatchObject({ currentSessionId: null, draftPermissionMode: 'ask' });
        expect(mocked.uploadFile).toHaveBeenCalledOnce();
    });

    it('keeps an unsent project draft together after a visit to another chat', async () => {
        const project = { id: 'p', name: 'Move house', updated: 1, next_step: '', notes: '', archived: false, links: [] };
        const desk = { projects: [project], mode: 'personal' as const, revision: 0, choices: [], watches: [], dismissed: [] };
        const older = session({ id: 'other', title: 'Other work', agent_type: 'gaia' });
        const newer = session({ id: 'third', title: 'Third thing', agent_type: 'gaia' });
        mocked.listSessions.mockResolvedValue({ sessions: [older, newer], total: 2 });
        mocked.apiFetch.mockResolvedValue(desk);
        render(<App />);
        const box = await screen.findByLabelText('Message');
        await waitFor(() => expect(box).toBeEnabled());
        await userEvent.type(box, 'Book the truck');
        act(() => useWorkStore.setState({ draftProject: 'p', desk }));
        await userEvent.click(await screen.findByRole('button', { name: older.title }));
        await userEvent.click(await screen.findByRole('button', { name: newer.title }));
        await userEvent.click(screen.getByText('New chat', { selector: '.sb-nav-label' }));
        expect(await screen.findByLabelText('Message')).toHaveValue('Book the truck');
        expect(useWorkStore.getState().draftProject).toBe('p');
    });

    it('keeps the project while the message is rewritten, but not for the next new chat', async () => {
        const project = { id: 'p', name: 'Move house', updated: 1, next_step: '', notes: '', archived: false, links: [] };
        const desk = { projects: [project], mode: 'personal' as const, revision: 0, choices: [], watches: [], dismissed: [] };
        mocked.apiFetch.mockResolvedValue(desk);
        render(<App />);
        const box = await screen.findByLabelText('Message');
        await waitFor(() => expect(box).toBeEnabled());
        await userEvent.type(box, 'Suggested words');
        act(() => useWorkStore.setState({ draftProject: 'p', desk }));
        await userEvent.clear(box);
        expect(useWorkStore.getState().draftProject).toBe('p');
        await userEvent.click(screen.getByText('New chat', { selector: '.sb-nav-label' }));
        expect(useWorkStore.getState().draftProject).toBeNull();
    });

    it.each(['active', 'archived', 'unlink', 'retry'])('rechecks the project on return after a failed handoff (%s)', async (state) => {
        const older = session({ id: 'other', title: 'Other work', agent_type: 'gaia' });
        const project = { id: 'p', name: 'Move house', updated: 1, next_step: '', notes: '', archived: false, links: [] };
        const desk = { projects: [project], mode: 'personal' as const, revision: 0, choices: [], watches: [], dismissed: [] };
        mocked.listSessions.mockResolvedValue({ sessions: [older], total: 1 });
        mocked.apiFetch.mockResolvedValue(desk);
        let fail!: () => void;
        mocked.createSession.mockImplementationOnce(() => new Promise((_, reject) => {
            fail = () => reject(new Error('not connected'));
        }));
        try {
            render(<App />);
            const box = await screen.findByLabelText('Message');
            await waitFor(() => expect(box).toBeEnabled());
            await userEvent.type(box, 'Book the truck');
            act(() => useWorkStore.setState({ draftProject: 'p', desk }));
            await userEvent.click(screen.getByRole('button', { name: 'Send' }));
            await waitFor(() => expect(mocked.createSession).toHaveBeenCalledOnce());
            await userEvent.click(await screen.findByRole('button', { name: older.title }));
            await act(async () => fail());
            const records = interruptedDrafts();
            const record = records.find(d => d.text === 'Book the truck');
            expect(record?.project).toBe('p');
            const current = state === 'archived' ? { ...desk, projects: [{ ...project, archived: true }] } : desk;
            let reject!: () => void;
            if (state === 'retry') mocked.apiFetch.mockImplementationOnce(() => new Promise((_, fail) => {
                reject = () => fail(new Error('offline'));
            }));
            act(() => {
                useWorkStore.setState({ desk: state === 'retry' ? null : current });
                useChatStore.setState({ unsentDrafts: [record!] });
            });
            await userEvent.click(screen.getByText('New chat', { selector: '.sb-nav-label' }));
            await userEvent.click(screen.getByRole('button', { name: /An earlier message was not sent/ }));
            if (state === 'retry') {
                expect(screen.getByRole('button', { name: 'Restore draft' })).toBeDisabled();
                await act(async () => reject());
                expect(await screen.findByRole('button', { name: 'Restore without project' })).toBeEnabled();
                expect(interruptedDrafts().find(d => d.saved === record?.saved)?.project).toBe('p');
                await userEvent.click(screen.getByRole('button', { name: 'Try again' }));
                await waitFor(() => expect(screen.getByRole('button', { name: 'Restore draft' })).toBeEnabled());
            }
            await userEvent.click(screen.getByRole('button', { name: 'Restore draft' }));
            expect(screen.getByLabelText('Message')).toHaveValue('Book the truck');
            if (state === 'archived') {
                expect(screen.getByText(/project is no longer available/i)).toBeVisible();
            } else {
                expect(useWorkStore.getState().draftProject).toBe('p');
                expect(interruptedDrafts().find(d => d.saved === record?.saved)?.project).toBe('p');
                if (state === 'unlink') await userEvent.click(screen.getByRole('button', { name: /Move house/ }));
            }
            if (state !== 'active' && state !== 'retry') {
                expect(useWorkStore.getState().draftProject).toBeNull();
                expect(interruptedDrafts().find(d => d.saved === record?.saved)?.project).toBeUndefined();
            }
            expect(mocked.createSession).toHaveBeenCalledOnce();
            mocked.apiFetch.mockImplementation(async (_method, _path, body) => ({ ...(body as object), revision: 1 }));
            await userEvent.click(screen.getByRole('button', { name: 'Send' }));
            await waitFor(() => expect(mocked.createSession).toHaveBeenCalledTimes(2));
            await waitFor(() => expect(useChatStore.getState().currentSessionId).toBe('sess-new-0001'));
            const collected = () => useWorkStore.getState().desk?.projects[0].links;
            if (state === 'active' || state === 'retry') await waitFor(() => expect(collected()).toEqual([
                { kind: 'chat', id: 'sess-new-0001', message_id: null },
            ]));
            else expect(collected()).toEqual([]);
        } finally {
            clearSavedDraft(NEW_CHAT_DRAFT_KEY);
            mocked.apiFetch.mockReset();
            act(() => useWorkStore.setState(useWorkStore.getInitialState()));
        }
    });

    it.each(['after returning', 'before returning'])('brings the original choices back on %s draft recovery', async (recovery) => {
        const older = session({ id: 'other', title: 'Other work', agent_type: 'gaia' });
        mocked.listSessions.mockResolvedValue({ sessions: [older], total: 1 });
        let fail!: () => void;
        mocked.createSession.mockImplementationOnce(() => new Promise((_, reject) => {
            fail = () => reject(new Error('not connected'));
        }));
        mocked.listDocuments.mockResolvedValue({
            documents: [{ ...prepareBrowserFile(), id: 'doc-only' }], total: 1, total_size_bytes: 21, total_chunks: 1,
        });
        const options = {
            draftPermissionMode: recovery === 'after returning' ? 'ask' as const : 'full_access' as const,
            draftPermissionModeChosen: true, draftInternet: false, draftFolder: '/home/me/local',
            draftDocumentIds: ['doc-only'], research: { [NEW_CHAT_RESEARCH]: true },
        };
        useChatStore.setState(options);
        render(<App />);
        await sendFirstMessage('Review offline');
        await waitFor(() => expect(mocked.createSession).toHaveBeenCalledOnce());
        await userEvent.click(await screen.findByRole('button', { name: older.title }));
        const fresh = () => userEvent.click(screen.getByText('New chat', { selector: '.sb-nav-label' }));
        if (recovery === 'before returning') await fresh();
        expect(useChatStore.getState()).toMatchObject({ draftInternet: true, draftDocumentIds: [], draftFolder: null });
        await act(async () => fail());
        if (recovery === 'after returning') await fresh();
        expect(screen.getByLabelText('Message')).toHaveValue('');
        await userEvent.click(screen.getByRole('button', { name: /An earlier message was not sent/ }));
        await userEvent.click(screen.getByRole('button', { name: 'Restore draft' }));
        expect(screen.getByLabelText('Message')).toHaveValue('Review offline');
        expect(useChatStore.getState()).toMatchObject(options);
        const kept = interruptedDrafts().find((item) => item.text === 'Review offline');
        expect(kept?.choices).toMatchObject({ draftInternet: false, draftFolder: '/home/me/local' });
        expect(localStorage.getItem('gaia:draft:new-chat')).toBeNull();
        expect(mocked.sendMessageStream).not.toHaveBeenCalled();
        await userEvent.click(screen.getByRole('button', { name: 'Send' }));
        await waitFor(() => expect(mocked.setInternet).toHaveBeenCalledWith('sess-new-0001', false));
        expect(mocked.createSession.mock.calls[1][0]).toMatchObject({ document_ids: ['doc-only'], folders: ['/home/me/local'] });
        expect(mocked.setPermissionMode).toHaveBeenCalledWith('sess-new-0001', options.draftPermissionMode);
        expect(interruptedDrafts().find((item) => item.text === 'Review offline')).toBeUndefined();
    });

    it.each(['still in the box', 'in another chat'])('keeps earlier private edits in memory after failure %s', async (where) => {
        let fail!: () => void;
        mocked.createSession.mockImplementationOnce(() => new Promise((_, reject) => {
            fail = () => reject(new Error('offline'));
        }));
        const writes = vi.spyOn(Storage.prototype, 'setItem');
        try {
            render(<App />);
            await pickFromAddMenu('Private chat');
            const box = await typeFirstMessage('earlier private edits');
            act(() => useChatStore.getState().setDraftPrivate(false));
            fireEvent.keyDown(box, { key: 'Enter' });
            await waitFor(() => expect(mocked.createSession).toHaveBeenCalledOnce());
            if (where === 'in another chat') {
                await userEvent.click(screen.getByText('New chat', { selector: '.sb-nav-label' }));
            }
            await act(async () => fail());
            if (where === 'in another chat') {
                expect(useChatStore.getState().unsentDrafts[0]).toMatchObject({ privateChat: true });
                await userEvent.click(screen.getByRole('button', { name: /An earlier message was not sent/ }));
                await userEvent.click(screen.getByRole('button', { name: 'Restore draft' }));
            }
            expect(screen.getByLabelText('Message')).toHaveValue('earlier private edits');
            expect(writes).not.toHaveBeenCalledWith(expect.anything(), expect.stringContaining('earlier private edits'));
        } finally {
            writes.mockRestore();
            clearSavedDraft(NEW_CHAT_DRAFT_KEY);
        }
    });

    it.each([
        ['ask', false, 'full_access', true],
        ['full_access', true, 'ask', false],
    ] as const)('restores a %s draft (internet %s) under newer choices, never looser', async (mode, internet, newerMode, newerInternet) => {
        const kept = keepInterrupted({ text: 'Review the plan', privateChat: false, files: [], choices: {
            draftPermissionMode: mode, draftPermissionModeChosen: true, draftInternet: internet,
            draftFolder: '/home/me/local', draftDocumentIds: [], researchOn: true,
        } });
        useChatStore.setState({
            unsentDrafts: [kept], draftPermissionMode: newerMode, draftPermissionModeChosen: true,
            draftInternet: newerInternet, draftFolder: '/home/me/newer',
        });
        render(<App />);
        try {
            await userEvent.click(await screen.findByRole('button', { name: /An earlier message was not sent/ }));
            await userEvent.click(screen.getByRole('button', { name: 'Restore draft' }));
            expect(screen.getByLabelText('Message')).toHaveValue(kept.text);
            const merged = { draftPermissionMode: 'ask', draftInternet: false, draftFolder: '/home/me/newer' };
            expect(useChatStore.getState()).toMatchObject(merged);
            expect(researchOn(useChatStore.getState(), null)).toBe(true);
            // A restart brings back what the screen showed.
            expect(interruptedDrafts().find((item) => item.text === kept.text)?.choices).toMatchObject(merged);
        } finally {
            clearSavedDraft(NEW_CHAT_DRAFT_KEY);
        }
    });

    it.each(['workspace', 'full_access'] as const)('restores a %s draft\'s mode only with the folder it was picked for', (mode) => {
        const restored = (picked: string | null, newer: string | null) => {
            useChatStore.setState({ draftPermissionMode: 'ask', draftPermissionModeChosen: false, draftFolder: newer });
            restoreDraftChoices({
                draftPermissionMode: mode, draftPermissionModeChosen: true, draftInternet: true,
                draftFolder: picked, draftDocumentIds: [], researchOn: false,
            }, false);
            const s = useChatStore.getState();
            return [s.draftPermissionMode, s.draftFolder];
        };
        expect(restored('/home/me/a', '/home/me/b')).toEqual(['ask', '/home/me/b']);
        expect(restored(null, '/home/me/b')).toEqual(['ask', '/home/me/b']);
        expect(restored('/home/me/a', '/home/me/a')).toEqual([mode, '/home/me/a']);
        expect(restored('/home/me/a', null)).toEqual([mode, '/home/me/a']);
    });

    it('waits for an unrelated page selection to be removed before recovery', async () => {
        let fail!: () => void;
        mocked.createSession.mockImplementationOnce(() => new Promise((_, reject) => {
            fail = () => reject(new Error('offline'));
        }));
        const other = session({ id: 'other', title: 'Other work', agent_type: 'gaia' });
        mocked.listSessions.mockResolvedValue({ sessions: [other], total: 1 });
        render(<App />);
        await sendFirstMessage('Question without a selection');
        await waitFor(() => expect(mocked.createSession).toHaveBeenCalledOnce());
        await userEvent.click(screen.getByText('New chat', { selector: '.sb-nav-label' }));
        const picks = usePickedElementsStore.getState();
        act(() => picks.applyPick({ run: 1, elements: [{ ...saveButton, crop: null } as PickedElement] }));
        await userEvent.click(await screen.findByRole('button', { name: other.title }));
        await act(async () => fail());
        await userEvent.click(screen.getByText('New chat', { selector: '.sb-nav-label' }));
        expect(screen.getByLabelText('Message')).toHaveValue('');
        await userEvent.click(screen.getByRole('button', { name: /An earlier message was not sent/ }));
        expect(screen.getByRole('button', { name: 'Restore draft' })).toBeDisabled();
        expect(usePickedElementsStore.getState().chips).toHaveLength(1);
        act(() => { picks.take(); });
        await userEvent.click(screen.getByRole('button', { name: 'Restore draft' }));
        expect(screen.getByLabelText('Message')).toHaveValue('Question without a selection');
        clearSavedDraft(NEW_CHAT_DRAFT_KEY);
    });

    function prepareBrowserFile() {
        const path = '/home/docs/notes.txt';
        const doc = {
            id: 'doc-notes', filename: 'notes.txt', filepath: path, file_size: 21, indexing_status: 'complete' as const,
            indexed_at: '', chunk_count: 1, last_accessed_at: null, sessions_using: 0,
        };
        mocked.browseFiles.mockResolvedValue({
            current_path: '/home/docs', parent_path: '/home', quick_links: [],
            entries: [{ name: 'notes.txt', path, type: 'file', size: 21, extension: '.txt', modified: '' }],
        });
        mocked.uploadDocumentByPath.mockResolvedValue(doc);
        mocked.listDocuments.mockResolvedValue({ documents: [doc], total: 1, total_size_bytes: 21, total_chunks: 1 });
        return doc;
    }

    async function askAboutBrowserFile() {
        act(() => useChatStore.getState().setShowFileBrowser(true));
        const name = await screen.findByText('notes.txt', { selector: '.fb-entry *' });
        fireEvent.click(within(name.closest('.fb-entry') as HTMLElement).getByRole('checkbox'));
        fireEvent.click(screen.getByRole('button', { name: /Ask GAIA about these/i }));
    }

    function showInterruptedDocuments(...ids: string[]) {
        const choices = {
            draftPermissionMode: 'ask' as const, draftPermissionModeChosen: true, draftInternet: false,
            draftFolder: null, draftDocumentIds: ids, researchOn: false,
        };
        const kept = keepInterrupted({ text: 'Check the figures', privateChat: false, files: [], choices });
        useChatStore.setState({ unsentDrafts: [kept] });
        render(<App />);
        return kept;
    }

    it('checks a restored draft against the current library and sends only surviving document IDs', async () => {
        const doc = prepareBrowserFile();
        const result = { documents: [doc], total: 1, total_size_bytes: 21, total_chunks: 1 };
        const kept = showInterruptedDocuments('gone', doc.id);
        await waitFor(() => expect(useChatStore.getState().documents).toEqual([doc]));
        let finish!: () => void;
        mocked.listDocuments.mockImplementationOnce(() => new Promise(resolve => {
            finish = () => resolve(result);
        }));
        await userEvent.click(screen.getByRole('button', { name: /An earlier message was not sent/ }));
        const restore = screen.getByRole('button', { name: 'Restore draft' });
        expect(restore).toBeDisabled();
        expect(interruptedDrafts()).toContainEqual(kept);
        await act(async () => finish());
        expect(restore).toBeEnabled();
        expect(screen.getByText(/no longer in Documents/)).toBeVisible();
        await userEvent.click(restore);
        expect(screen.getByLabelText('Message')).toHaveValue(kept.text);
        expect(screen.getByText(/no longer in Documents/)).toBeVisible();
        expect(useChatStore.getState().draftDocumentIds).toEqual([doc.id]);
        expect(interruptedDrafts().find(d => d.saved === kept.saved)?.choices.draftDocumentIds).toEqual([doc.id]);
        expect(mocked.createSession).not.toHaveBeenCalled();
        await userEvent.click(screen.getByRole('button', { name: 'Send' }));
        await waitFor(() => expect(mocked.setInternet).toHaveBeenCalledWith('sess-new-0001', false));
        expect(mocked.createSession.mock.calls[0][0]).toMatchObject({ document_ids: [doc.id] });
    });

    it('ignores an older launch reply and never restores over new typing', async () => {
        const doc = prepareBrowserFile();
        let launch!: () => void;
        mocked.listDocuments.mockImplementationOnce(() => new Promise(resolve => {
            launch = () => resolve({ documents: [], total: 0, total_size_bytes: 0, total_chunks: 0 });
        }));
        const kept = showInterruptedDocuments(doc.id);
        await userEvent.click(await screen.findByRole('button', { name: /An earlier message was not sent/ }));
        const restore = screen.getByRole('button', { name: 'Restore draft' });
        await waitFor(() => expect(restore).toBeEnabled());
        const box = screen.getByLabelText('Message');
        fireEvent.change(box, { target: { value: 'Different question' } });
        await act(async () => launch());
        expect(restore).toBeDisabled();
        expect(useChatStore.getState().documents).toEqual([doc]);
        expect(interruptedDrafts()).toContainEqual(kept);
        expect(box).toHaveValue('Different question');
        fireEvent.change(box, { target: { value: '' } });
        await userEvent.click(restore);
        expect(useChatStore.getState().draftDocumentIds).toEqual([doc.id]);
        clearSavedDraft(NEW_CHAT_DRAFT_KEY);
    });

    it('does not reattach a deleted file when another view publishes an older list', async () => {
        const doc = prepareBrowserFile();
        const empty = { documents: [], total: 0, total_size_bytes: 0, total_chunks: 0 };
        mocked.listDocuments.mockResolvedValue(empty);
        const kept = showInterruptedDocuments(doc.id);
        await userEvent.click(await screen.findByRole('button', { name: /An earlier message was not sent/ }));
        const restore = screen.getByRole('button', { name: 'Restore draft' });
        await waitFor(() => expect(restore).toBeEnabled());
        expect(screen.getByText(/no longer in Documents/)).toBeVisible();
        let fresh!: () => void;
        mocked.listDocuments.mockImplementationOnce(() => new Promise(resolve => {
            fresh = () => resolve(empty);
        }));
        act(() => useChatStore.getState().setDocuments([doc]));
        expect(restore).toBeDisabled();
        expect(interruptedDrafts()).toContainEqual(kept);
        await act(async () => fresh());
        await userEvent.click(restore);
        expect(useChatStore.getState().draftDocumentIds).toEqual([]);
        expect(screen.getByLabelText('Message')).toHaveValue(kept.text);
        clearSavedDraft(NEW_CHAT_DRAFT_KEY);
    });

    it.each(['unavailable', 'incomplete'])('keeps a draft when the library is %s and permits a fresh check', async (reason) => {
        const kept = showInterruptedDocuments('deleted');
        await waitFor(() => expect(mocked.listDocuments).toHaveBeenCalled());
        if (reason === 'unavailable') mocked.listDocuments.mockRejectedValueOnce(new Error('offline'));
        else mocked.listDocuments.mockResolvedValueOnce({ documents: [], total: 1, total_size_bytes: 21, total_chunks: 1 });
        await userEvent.click(await screen.findByRole('button', { name: /An earlier message was not sent/ }));
        const restore = screen.getByRole('button', { name: 'Restore draft' });
        expect(restore).toBeDisabled();
        expect(interruptedDrafts()).toContainEqual(kept);
        expect(screen.getByLabelText('Message')).toHaveValue('');
        mocked.listDocuments.mockResolvedValue({ documents: [], total: 0, total_size_bytes: 0, total_chunks: 0 });
        await userEvent.click(await screen.findByRole('button', { name: 'Try again' }));
        await waitFor(() => expect(restore).toBeEnabled());
        await userEvent.click(restore);
        expect(screen.getByLabelText('Message')).toHaveValue(kept.text);
        expect(useChatStore.getState().draftDocumentIds).toEqual([]);
        expect(mocked.createSession).not.toHaveBeenCalled();
        clearSavedDraft(NEW_CHAT_DRAFT_KEY);
    });

    async function returnToOfflineDraft() {
        const doc = prepareBrowserFile();
        mocked.listDocuments.mockResolvedValue({
            documents: [doc, { ...doc, id: 'doc-original', filename: 'original.txt', filepath: '/home/docs/original.txt' }],
            total: 2, total_size_bytes: 42, total_chunks: 2,
        });
        const choices = {
            draftPermissionMode: 'workspace' as const, draftPermissionModeChosen: true, draftInternet: false,
            draftFolder: '/home/me/local', draftDocumentIds: ['doc-original'], researchOn: true,
        };
        const kept = keepInterrupted({ text: 'Review offline', privateChat: false, files: [], choices });
        useChatStore.setState({ unsentDrafts: [kept] });
        render(<App />);
        await userEvent.click(await screen.findByRole('button', { name: /An earlier message was not sent/ }));
        await userEvent.click(screen.getByRole('button', { name: 'Restore draft' }));
        expect(screen.getByLabelText('Message')).toHaveValue(kept.text);
        return kept;
    }

    it.each(['another file', 'Personalize'])('honors Private on an empty composer when asking about %s', async (source) => {
        prepareBrowserFile();
        let fail!: () => void;
        mocked.createSession.mockImplementationOnce(() => new Promise((_, reject) => {
            fail = () => reject(Object.assign(new Error('missing'), { httpStatus: 422, detail: "Unknown agent_type 'gaia'." }));
        }));
        render(<App />);
        try {
            await pickFromAddMenu('Private chat');
            expect(screen.getByLabelText('Message')).toHaveValue('');
            if (source === 'another file') await askAboutBrowserFile();
            else act(() => requestPersonalize({ connectorId: 'google', displayName: 'Google' }));
            await waitFor(() => expect(mocked.createSession).toHaveBeenCalledOnce());
            const before = interruptedDrafts();
            fireEvent.change(screen.getByLabelText('Message'), { target: { value: 'later question' } });
            await act(async () => fail());
            expect(mocked.createSession.mock.calls[0][0]).toMatchObject({ private: true });
            expect(useChatStore.getState().unsentDrafts[0]).toMatchObject({ privateChat: true });
            expect(interruptedDrafts()).toEqual(before);
        } finally {
            clearSavedDraft(NEW_CHAT_DRAFT_KEY);
            useChatStore.setState({ showFileBrowser: false });
        }
    });

    it.each(['another file', 'Personalize'])('isolates a restored draft when asking about %s', async (source) => {
        const file = prepareBrowserFile();
        const kept = await returnToOfflineDraft();
        try {
            if (source === 'another file') await askAboutBrowserFile();
            else act(() => requestPersonalize({ connectorId: 'google', displayName: 'Google' }));
            await waitFor(() => expect(mocked.createSession).toHaveBeenCalledOnce());
            expect(mocked.createSession.mock.calls[0][0]).toMatchObject({
                document_ids: source === 'another file' ? [file.id] : [], folders: [],
            });
            await waitFor(() => expect(mocked.setInternet).toHaveBeenCalledWith('sess-new-0001', false));
            expect(mocked.setPermissionMode).toHaveBeenCalledWith('sess-new-0001', 'ask');
            expect(interruptedDrafts()).toContainEqual(kept);
            expect(readDraft(NEW_CHAT_DRAFT_KEY)).toBe(kept.text);
            expect(useChatStore.getState()).toMatchObject({
                draftFolder: kept.choices.draftFolder, draftDocumentIds: kept.choices.draftDocumentIds,
                draftInternet: false, draftPermissionMode: 'workspace', research: { [NEW_CHAT_RESEARCH]: true },
            });
        } finally {
            clearSavedDraft(NEW_CHAT_DRAFT_KEY);
            useChatStore.setState({ showFileBrowser: false });
        }
    });

    it('keeps only one editable copy of a returned follow-up after retry fails', async () => {
        let fail!: () => void;
        mocked.createSession.mockImplementationOnce(() => new Promise((_, reject) => {
            fail = () => reject(new Error('disconnected'));
        }));
        const kept = await returnToOfflineDraft();
        try {
            const box = screen.getByLabelText('Message');
            fireEvent.keyDown(box, { key: 'Enter' });
            await waitFor(() => expect(mocked.createSession).toHaveBeenCalledOnce());
            fireEvent.change(box, { target: { value: 'Include the first page' } });
            expect(readSavedDraft(NEW_CHAT_DRAFT_KEY)).toBe('Include the first page');
            await act(async () => fail());
            const both = kept.text + '\n\nInclude the first page';
            expect(box).toHaveValue(both);
            expect(interruptedDrafts()).toContainEqual({ ...kept, text: both });
            expect(readSavedDraft(NEW_CHAT_DRAFT_KEY)).toBe('');
        } finally {
            clearSavedDraft(NEW_CHAT_DRAFT_KEY);
        }
    });

    it('keeps a private follow-up out of storage when asking about a file during creation', async () => {
        const doc = prepareBrowserFile();
        let finish!: () => void;
        let finishFile!: () => void;
        mocked.createSession.mockImplementationOnce(() => new Promise((resolve) => {
            finish = () => resolve(session({ id: 'first', message_count: 0, private: true }));
        })).mockImplementationOnce(() => new Promise((resolve) => {
            finishFile = () => resolve(session({ id: 'file', message_count: 0 }));
        }));
        const writes = vi.spyOn(Storage.prototype, 'setItem');
        try {
            render(<App />);
            await pickFromAddMenu('Private chat');
            await sendFirstMessage('first');
            await waitFor(() => expect(mocked.createSession).toHaveBeenCalledOnce());
            fireEvent.change(screen.getByLabelText('Message'), { target: { value: 'private follow-up' } });
            await askAboutBrowserFile();
            await waitFor(() => expect(mocked.createSession).toHaveBeenCalledTimes(2));
            expect(writes).not.toHaveBeenCalledWith(expect.anything(), expect.stringContaining('private follow-up'));
            expect(mocked.createSession.mock.calls[1][0]).toMatchObject({ document_ids: [doc.id] });
            await act(async () => finishFile());
            await act(async () => finish());
            expect(readDraft(chatDraftKey('first'))).toBe('private follow-up');
            expect(readDraft(NEW_CHAT_DRAFT_KEY)).toBe('');
            expect(writes).not.toHaveBeenCalledWith(expect.anything(), expect.stringContaining('private follow-up'));
        } finally {
            writes.mockRestore();
            useChatStore.setState({ showFileBrowser: false });
        }
    });

    it('brings back the connector’s choices after a late missing-agent response', async () => {
        let fail!: () => void;
        mocked.createSession.mockImplementationOnce(() => new Promise((_, reject) => {
            fail = () => reject(Object.assign(new Error('missing'), { httpStatus: 422, detail: "Unknown agent_type 'gaia'." }));
        }));
        render(<App />);
        const box = await screen.findByLabelText('Message');
        act(() => {
            useChatStore.getState().setDraftInternet(false);
            useChatStore.getState().setDraftFolder('/local');
            useChatStore.getState().setDraftPermissionMode('workspace');
            requestPersonalize({ connectorId: 'google', displayName: 'Google' });
        });
        await waitFor(() => expect(mocked.createSession).toHaveBeenCalledOnce());
        fireEvent.change(box, { target: { value: 'Later draft' } });
        await act(async () => fail());
        expect(box).toHaveValue('Later draft');
        expect(useChatStore.getState().draftInternet).toBe(true);
        const [kept] = useChatStore.getState().unsentDrafts;
        expect(kept.choices).toMatchObject({ draftInternet: false, draftFolder: '/local', draftPermissionMode: 'workspace' });
        await userEvent.click(screen.getByRole('button', { name: /An earlier message was not sent/ }));
        fireEvent.change(box, { target: { value: '' } });
        await userEvent.click(screen.getByRole('button', { name: 'Restore draft' }));
        expect(useChatStore.getState()).toMatchObject({ draftInternet: false, draftFolder: '/local', draftPermissionMode: 'workspace' });
        expect(box).toHaveValue(kept.text);
        expect(mocked.sendMessageStream).not.toHaveBeenCalled();
        clearSavedDraft(NEW_CHAT_DRAFT_KEY);
    });

    it('keeps the connector request active when it replaces a pending composer', async () => {
        let finish!: () => void;
        mocked.createSession.mockImplementationOnce(() => new Promise((resolve) => {
            finish = () => resolve(session({ id: 'first', message_count: 0 }));
        }));
        render(<App />);
        await sendFirstMessage('first');
        await waitFor(() => expect(mocked.createSession).toHaveBeenCalledOnce());
        act(() => requestPersonalize({ connectorId: 'google', displayName: 'Google' }));
        await waitFor(() => expect(mocked.createSession).toHaveBeenCalledTimes(2));
        await waitFor(() => expect(useChatStore.getState().currentSessionId).toBe('sess-new-0001'));
        await act(async () => finish());
        expect(useChatStore.getState().currentSessionId).toBe('sess-new-0001');
        expect(useChatStore.getState().messageQueues.first?.map((m) => m.text)).toEqual(['first']);
    });

    it.each(['directly', 'via another chat'])('holds selected page content for its own chat when leaving %s', async (route) => {
        let finish!: () => void;
        const older = session({ id: 'older', agent_type: 'gaia' });
        const first = session({ id: 'browser-first', title: 'New chat', agent_type: 'gaia', message_count: 0 });
        mocked.createSession.mockImplementationOnce(() => new Promise((resolve) => { finish = () => resolve(first); }));
        mocked.listSessions.mockResolvedValue({ sessions: [older], total: 1 });
        render(<App />);
        const picks = usePickedElementsStore.getState();
        await screen.findByLabelText('Message');
        act(() => picks.applyPick({ run: 1, elements: [{ ...saveButton, crop: null } as PickedElement] }));
        await sendFirstMessage('Explain this button');
        await waitFor(() => expect(mocked.createSession).toHaveBeenCalledOnce());
        if (route === 'via another chat') await userEvent.click(await screen.findByRole('button', { name: older.title }));
        await userEvent.click(screen.getByText('New chat', { selector: '.sb-nav-label' }));
        expect(screen.queryByRole('list', { name: 'Picked elements' })).toBeNull();
        const next = await typeFirstMessage('Other project');
        act(() => picks.applyPick({ run: 2, elements: [{ ...saveButton, ref: 'p2', name: 'Other', crop: null } as PickedElement] }));
        await act(async () => finish());
        expect(next).toHaveValue('Other project');
        expect(usePickedElementsStore.getState().chips.map((c) => c.element.ref)).toEqual(['p2']);
        expect(useChatStore.getState().messageQueues[first.id]).toBeUndefined();
        expect(mocked.sendMessageStream).not.toHaveBeenCalled();
        expect(JSON.stringify(localStorage)).not.toContain(saveButton.selector);
        await userEvent.click(await screen.findByRole('button', { name: 'Open chat' }));
        expect(await screen.findByLabelText('Message')).toHaveValue('Explain this button');
        expect(usePickedElementsStore.getState().chips.map((c) => c.element.ref)).toEqual(['p1']);
        expect(mocked.sendMessageStream).not.toHaveBeenCalled();
        await userEvent.click(screen.getByRole('button', { name: 'Send' }));
        await waitFor(() => expect(mocked.sendMessageStream).toHaveBeenCalledOnce());
        const [id, message, options] = mocked.sendMessageStream.mock.calls[0];
        expect([id, message]).toEqual([first.id, 'Explain this button']);
        expect((options as api.SendExtras).pageElements?.map((el) => el.ref)).toEqual(['p1']);
        await userEvent.click(screen.getByText('New chat', { selector: '.sb-nav-label' }));
        expect(screen.getByLabelText('Message')).toHaveValue('Other project');
        expect(usePickedElementsStore.getState().chips.map((c) => c.element.ref)).toEqual(['p2']);
        act(() => picks.take());
    });

    it('keeps the page request and selection on a round trip in one render', async () => {
        const older = session({ id: 'older', title: 'Previous topic', agent_type: 'gaia' });
        mocked.listSessions.mockResolvedValue({ sessions: [older], total: 1 });
        mocked.getMessages.mockImplementationOnce(() => new Promise(() => { /* wait for history */ }));
        render(<App />);
        await screen.findByLabelText('Message');
        const picks = usePickedElementsStore.getState();
        act(() => picks.applyPick({ run: 1, elements: [{ ...saveButton, crop: null } as PickedElement] }));
        await sendFirstMessage('Read this button');
        await waitFor(() => expect(useChatStore.getState().pendingPrompt?.browser).toBe(true));
        const store = useChatStore.getState();
        const id = store.currentSessionId!;
        const box = screen.getByLabelText('Message');
        fireEvent.change(box, { target: { value: 'And that one' } });
        act(() => {
            store.setCurrentSession(older.id);
            store.setCurrentSession(id);
        });
        expect(box).toHaveValue('Read this button\n\nAnd that one');
        expect(readSavedDraft(chatDraftKey(id))).toBe('Read this button\n\nAnd that one');
        expect(mocked.sendMessageStream).not.toHaveBeenCalled();
        expect(mocked.deleteSession).not.toHaveBeenCalled();
        act(() => picks.take());
        clearSavedDraft(chatDraftKey(id));
    });

    it('keeps the follow-up editable until the first selection goes out after history loads', async () => {
        let loadHistory!: () => void;
        mocked.getMessages.mockImplementationOnce(() => new Promise((resolve) => {
            loadHistory = () => resolve({ messages: [] } as never);
        }));
        render(<App />);
        await screen.findByLabelText('Message');
        act(() => usePickedElementsStore.getState().applyPick({ run: 1, elements: [{ ...saveButton, crop: null } as PickedElement] }));
        await sendFirstMessage('Review this control');
        await waitFor(() => expect(useChatStore.getState().pendingPrompt?.browser).toBe(true));
        const box = await screen.findByLabelText('Message');
        await userEvent.type(box, 'Check the contrast too{Enter}');
        expect(mocked.sendMessageStream).not.toHaveBeenCalled();
        expect(box).toHaveValue('Check the contrast too');
        await act(async () => loadHistory());
        await waitFor(() => expect(mocked.sendMessageStream).toHaveBeenCalledOnce());
        const [, message, options] = mocked.sendMessageStream.mock.calls[0];
        expect(message).toBe('Review this control');
        expect((options as api.SendExtras).pageElements?.map((el) => el.ref)).toEqual(['p1']);
        expect(box).toHaveValue('Check the contrast too');
    });

    it('leaves the browser selection with the original text when a file starts a question', async () => {
        const older = session({ id: 'notes', title: 'Other work', agent_type: 'gaia' });
        mocked.listSessions.mockResolvedValue({ sessions: [older], total: 1 });
        render(<App />);
        await userEvent.click(await screen.findByRole('button', { name: older.title }));
        const box = await screen.findByLabelText('Message');
        fireEvent.change(box, { target: { value: 'Check this control' } });
        const picks = usePickedElementsStore.getState();
        act(() => picks.applyPick({ run: 1, elements: [{ ...saveButton, crop: null } as PickedElement] }));
        act(() => useChatStore.getState().setPendingPrompt({ sessionId: older.id, text: 'Read the file only' }));
        await waitFor(() => expect(mocked.sendMessageStream).toHaveBeenCalledOnce());
        const [, message, options] = mocked.sendMessageStream.mock.calls[0];
        expect(message).toBe('Read the file only');
        expect((options as api.SendExtras).pageElements).toBeUndefined();
        expect(box).toHaveValue('Check this control');
        expect(usePickedElementsStore.getState().chips).toHaveLength(1);
        act(() => { picks.take(); });
        clearSavedDraft(chatDraftKey(older.id));
    });

    it('leaves the original tabs and selected elements together when Personalize opens a chat', async () => {
        const pane = useBrowserPaneStore.getState();
        render(<App />);
        await screen.findByLabelText('Message');
        act(() => {
            pane.setOpen(true);
            usePickedElementsStore.getState().applyPick({ run: 1, elements: [{ ...saveButton, crop: null } as PickedElement] });
        });
        act(() => requestPersonalize({ connectorId: 'google', displayName: 'Google' }));
        await waitFor(() => expect(mocked.sendMessageStream).toHaveBeenCalledOnce());
        expect(useBrowserPaneStore.getState().draftOpen).toBe(true);
        expect(useBrowserPaneStore.getState().openChats).not.toContain('sess-new-0001');
        expect((mocked.sendMessageStream.mock.calls[0][2] as api.SendExtras).pageElements).toBeUndefined();
        await userEvent.click(screen.getByText('New chat', { selector: '.sb-nav-label' }));
        expect(usePickedElementsStore.getState().chips.map((chip) => chip.element.ref)).toEqual(['p1']);
        act(() => {
            usePickedElementsStore.getState().take();
            pane.setOpen(false);
        });
    });

    it('restores the page request ahead of any early follow-ups without sending the words alone', async () => {
        let finish!: () => void;
        const first = session({ id: 'page-and-follow-up', title: 'New chat', agent_type: 'gaia', message_count: 0 });
        mocked.createSession.mockImplementationOnce(() => new Promise((resolve) => { finish = () => resolve(first); }));
        render(<App />);
        const box = await screen.findByLabelText('Message');
        act(() => usePickedElementsStore.getState().applyPick({ run: 1, elements: [{ ...saveButton, crop: null } as PickedElement] }));
        await sendFirstMessage('Explain this button');
        await waitFor(() => expect(mocked.createSession).toHaveBeenCalledOnce());
        await userEvent.type(box, 'Also check its label{Enter}');
        expect(box).toHaveValue('');
        fireEvent.change(box, { target: { value: 'Keep it brief' } });
        await userEvent.click(screen.getByText('New chat', { selector: '.sb-nav-label' }));
        await act(async () => finish());
        await userEvent.click(await screen.findByRole('button', { name: 'Open chat' }));
        const draft = 'Explain this button\n\nAlso check its label\n\nKeep it brief';
        expect(await screen.findByLabelText('Message')).toHaveValue(draft);
        expect(useChatStore.getState().messageQueues[first.id]).toBeUndefined();
        expect(mocked.sendMessageStream).not.toHaveBeenCalled();
        await userEvent.click(screen.getByRole('button', { name: 'Send' }));
        await waitFor(() => expect(mocked.sendMessageStream).toHaveBeenCalledOnce());
        const [id, message, options] = mocked.sendMessageStream.mock.calls[0];
        expect([id, message]).toEqual([first.id, draft]);
        expect((options as api.SendExtras).pageElements?.map((el) => el.ref)).toEqual(['p1']);
    });

    it('ends selection during chat creation and sends only the original elements, before the follow-up', async () => {
        let finish!: () => void;
        const first = session({ id: 'active-page', title: 'New chat', agent_type: 'gaia', message_count: 0 });
        mocked.createSession.mockImplementationOnce(() => new Promise((resolve) => { finish = () => resolve(first); }));
        render(<App />);
        const box = await screen.findByLabelText('Message');
        const picks = usePickedElementsStore.getState();
        act(() => picks.applyPick({ run: 1, elements: [{ ...saveButton, crop: null } as PickedElement] }));
        await sendFirstMessage('Explain this button');
        await waitFor(() => expect(mocked.createSession).toHaveBeenCalledOnce());
        act(() => picks.applyPick({ run: 1, elements: [{ ...saveButton, ref: 'p2', crop: null } as PickedElement] }));
        await userEvent.type(box, 'Then check the label{Enter}');
        await act(async () => finish());
        await waitFor(() => expect(mocked.sendMessageStream).toHaveBeenCalledOnce());
        const [id, message, options] = mocked.sendMessageStream.mock.calls[0];
        expect([id, message]).toEqual([first.id, 'Explain this button']);
        expect((options as api.SendExtras).pageElements?.map((el) => el.ref)).toEqual(['p1']);
        expect(useChatStore.getState().messageQueues[first.id]?.map((m) => m.text)).toEqual(['Then check the label']);
        await userEvent.click(screen.getByText('New chat', { selector: '.sb-nav-label' }));
        expect(usePickedElementsStore.getState().chips).toHaveLength(0);
    });

    it.each(['New chat', 'the sidebar'])('keeps a private browser request while leaving through %s before history loads', async (route) => {
        const older = session({ id: 'older', title: 'Previous topic', agent_type: 'gaia' });
        const first = session({ id: 'private-page', private: true, title: 'New chat', agent_type: 'gaia', message_count: 0 });
        mocked.listSessions.mockResolvedValue({ sessions: [older], total: 1 });
        mocked.createSession.mockResolvedValueOnce(first);
        mocked.getMessages.mockImplementationOnce(() => new Promise(() => { /* keep history loading */ }));
        render(<App />);
        await screen.findByLabelText('Message');
        act(() => usePickedElementsStore.getState().applyPick({ run: 1, elements: [{ ...saveButton, crop: null } as PickedElement] }));
        await sendFirstMessage('Check the private page');
        await waitFor(() => expect(useChatStore.getState().pendingPrompt?.sessionId).toBe(first.id));
        if (route === 'the sidebar') await userEvent.click(await screen.findByRole('button', { name: older.title }));
        await userEvent.click(screen.getByText('New chat', { selector: '.sb-nav-label' }));
        expect(await screen.findByLabelText('Message')).toHaveValue('');
        expect(useChatStore.getState().pendingPrompt).toBeNull();
        expect(readDraft(chatDraftKey(first.id))).toBe('Check the private page');
        expect(JSON.stringify(localStorage)).not.toContain('Check the private page');
        expect(mocked.deleteSession).not.toHaveBeenCalled();
        await userEvent.click(await screen.findByRole('button', { name: 'Open chat' }));
        expect(await screen.findByLabelText('Message')).toHaveValue('Check the private page');
        expect(usePickedElementsStore.getState().chips.map((chip) => chip.element.ref)).toEqual(['p1']);
        expect(mocked.sendMessageStream).not.toHaveBeenCalled();
        act(() => usePickedElementsStore.getState().take());
    });

    it('keeps a browser selection until the user restores a failed request', async () => {
        let fail!: () => void;
        mocked.createSession.mockImplementationOnce(() => new Promise((_, reject) => {
            fail = () => reject(new Error('connection lost'));
        }));
        render(<App />);
        await screen.findByLabelText('Message');
        act(() => usePickedElementsStore.getState().applyPick({ run: 1, elements: [{ ...saveButton, crop: null } as PickedElement] }));
        await sendFirstMessage('Review the form');
        await waitFor(() => expect(mocked.createSession).toHaveBeenCalledOnce());
        await userEvent.click(screen.getByText('New chat', { selector: '.sb-nav-label' }));
        await act(async () => fail());
        expect(usePickedElementsStore.getState().chips).toHaveLength(0);
        await userEvent.click(screen.getByRole('button', { name: /An earlier message was not sent/ }));
        act(() => usePickedElementsStore.getState().applyPick({ run: 2, elements: [{ ...saveButton, ref: 'p2', crop: null } as PickedElement] }));
        expect(screen.getByRole('button', { name: 'Restore draft' })).toBeDisabled();
        act(() => usePickedElementsStore.getState().remove('p2'));
        await userEvent.click(screen.getByRole('button', { name: 'Restore draft' }));
        expect(screen.getByLabelText('Message')).toHaveValue('Review the form');
        expect(usePickedElementsStore.getState().chips.map((c) => c.element.ref)).toEqual(['p1']);
        expect(mocked.sendMessageStream).not.toHaveBeenCalled();
        act(() => usePickedElementsStore.getState().take());
    });

    it('finishes a slow creation in the original chat without taking a new private draft', async () => {
        let created!: () => void;
        const older = session({ id: 'other', agent_type: 'gaia' });
        const first = session({ id: 'first-start', title: 'New chat', message_count: 0, agent_type: 'gaia' });
        mocked.createSession.mockImplementationOnce(() => new Promise((resolve) => { created = () => resolve(first); }));
        mocked.listSessions.mockResolvedValue({ sessions: [older], total: 1 });
        render(<App />);
        const box = await typeFirstMessage('review slides');
        fireEvent.keyDown(box, { key: 'Enter' });
        await waitFor(() => expect(mocked.createSession).toHaveBeenCalledOnce());
        await userEvent.click(await screen.findByRole('button', { name: older.title }));
        await userEvent.click(screen.getByText('New chat', { selector: '.sb-nav-label' }));
        await pickFromAddMenu('Private chat');
        const next = await typeFirstMessage('private party plan');
        await act(async () => created());
        expect(useChatStore.getState().currentSessionId).toBeNull();
        expect(useChatStore.getState().draftPrivate).toBe(true);
        expect(screen.getByLabelText('Message')).toBe(next);
        expect(next).toHaveValue('private party plan');
        expect(readSavedDraft(chatDraftKey(first.id))).toBe('');
        expect(localStorage.getItem('gaia:draft:new-chat')).toBeNull();
        expect(useChatStore.getState().messageQueues[first.id]?.map((m) => m.text)).toEqual(['review slides']);
    });

    it('carries a follow-up still being typed into the new chat without sending it', async () => {
        let created!: () => void;
        mocked.createSession.mockImplementationOnce(() => new Promise((resolve) => {
            created = () => resolve(session({ id: 'slow-start', title: 'New chat', message_count: 0 }));
        }));
        render(<App />);
        const box = await typeFirstMessage('outline the deck');
        fireEvent.keyDown(box, { key: 'Enter' });
        await waitFor(() => expect(mocked.createSession).toHaveBeenCalledOnce());
        fireEvent.change(box, { target: { value: 'add a chart too' } });
        await act(async () => created());
        await waitFor(() => expect(mocked.sendMessageStream).toHaveBeenCalledOnce());
        expect(mocked.sendMessageStream.mock.calls[0][1]).toBe('outline the deck');
        expect(screen.getByLabelText('Message')).toHaveValue('add a chart too');
        expect(localStorage.getItem('gaia:draft:new-chat')).toBeNull();
    });

    it('lets the message be sent again, still typed, when the chat could not be created', async () => {
        mocked.createSession.mockRejectedValueOnce(new Error('backend unreachable'));
        render(<App />);
        const box = await typeFirstMessage('hello there');
        fireEvent.keyDown(box, { key: 'Enter' });

        expect(await screen.findByRole('alert')).toHaveTextContent('backend unreachable');
        expect(box).toHaveValue('hello there');
        expect(box).toBeEnabled();
        const send = screen.getByRole('button', { name: 'Send' });
        expect(send).toBeEnabled();

        await userEvent.click(send);
        await waitFor(() => expect(mocked.sendMessageStream).toHaveBeenCalledOnce());
        expect(mocked.createSession).toHaveBeenCalledTimes(2);
        expect(mocked.sendMessageStream.mock.calls[0].slice(0, 2)).toEqual(['sess-new-0001', 'hello there']);
    });
});

describe('a private new chat', () => {
    it('keeps an unsent first message in the private chat if permission setup fails', async () => {
        const fresh = session({ id: 'private-setup', title: 'New task', private: true, message_count: 0 });
        mocked.createSession.mockResolvedValue(fresh);
        mocked.setPermissionMode.mockRejectedValue(new Error('backend said no'));
        const writes = vi.spyOn(Storage.prototype, 'setItem');
        try {
            render(<App />);
            await pickFromAddMenu('Private chat');
            await sendFirstMessage('outline the surprise party');
            expect(await screen.findByRole('alert')).toHaveTextContent(/permission mode could not be set/);
            expect(mocked.sendMessageStream).not.toHaveBeenCalled();
            expect(screen.getByLabelText('Message')).toHaveValue('outline the surprise party');
            expect(writes).not.toHaveBeenCalledWith(expect.anything(), expect.stringContaining('surprise party'));
            await userEvent.click(screen.getByText('New chat', { selector: '.sb-nav-label' }));
            const row = await within(screen.getByRole('navigation', { name: 'Recent chats' })).findByRole('button', { name: 'New chat' });
            expect(row).toHaveAccessibleDescription('Draft');
            expect(mocked.deleteSession).not.toHaveBeenCalled();
            await userEvent.click(row);
            expect(screen.getByLabelText('Message')).toHaveValue('outline the surprise party');
        } finally {
            writes.mockRestore();
            clearSavedDraft(chatDraftKey(fresh.id));
        }
    });

    it('keeps the private chat and its unsent draft when an older list arrives', async () => {
        let showHistory!: () => void;
        mocked.listSessions.mockImplementationOnce(() => new Promise((resolve) => {
            showHistory = () => resolve({ sessions: [session()], total: 1 });
        }));
        const fresh = session({ id: 'sess-fresh-0004', title: 'Fresh chat', private: true, message_count: 0 });
        mocked.createSession.mockResolvedValue(fresh);
        render(<App />);
        await pickFromAddMenu('Private chat');
        await sendFirstMessage('hello');
        await waitFor(() => expect(mocked.sendMessageStream).toHaveBeenCalled());
        expect(mocked.createSession).toHaveBeenCalledWith(expect.objectContaining({ private: true }));
        const box = screen.getByLabelText('Message');
        const writes = vi.spyOn(Storage.prototype, 'setItem');
        try {
            fireEvent.change(box, { target: { value: 'private follow-up' } });
            await act(async () => showHistory());
            expect(useChatStore.getState().currentSessionId).toBe(fresh.id);
            expect(useChatStore.getState().sessions.map((s) => s.id)).toEqual([fresh.id, session().id]);
            expect(screen.getByRole('button', { name: 'Turn off private chat' })).toBeInTheDocument();
            expect(box).toHaveValue('private follow-up');
            fireEvent.change(box, { target: { value: 'still private' } });
            expect(readSavedDraft(chatDraftKey(fresh.id))).toBe('');
            expect(writes).not.toHaveBeenCalledWith(expect.anything(), expect.stringMatching(/private follow-up|still private/));
        } finally {
            writes.mockRestore();
            clearSavedDraft(chatDraftKey(fresh.id));
        }
    });

    it('is created private before its first message goes out', async () => {
        mocked.createSession.mockImplementation(async (data) => session({
            id: 'sess-new-0001', title: 'New Task', message_count: 0, agent_type: 'gaia', private: !!data?.private,
        }));
        render(<App />);
        await pickFromAddMenu('Private chat');
        expect(screen.getByRole('button', { name: 'Memory for this chat: Private' })).toHaveTextContent('Private');
        await sendFirstMessage('Please remember: my bank PIN hint is the dog');

        await waitFor(() => expect(mocked.sendMessageStream).toHaveBeenCalled());
        expect(mocked.createSession).toHaveBeenCalledOnce();
        expect(mocked.createSession.mock.calls[0][0]).toMatchObject({ private: true });
        // The first message goes to the chat that already exists as private.
        expect(mocked.sendMessageStream.mock.calls[0][0]).toBe('sess-new-0001');
        expect(mocked.createSession.mock.invocationCallOrder[0])
            .toBeLessThan(mocked.sendMessageStream.mock.invocationCallOrder[0]);
        expect(mocked.toggleSessionPrivacy).not.toHaveBeenCalled();
        expect(useChatStore.getState().sessions.find((s) => s.id === 'sess-new-0001')?.private).toBe(true);
        expect(await screen.findByRole('button', { name: 'Turn off private chat' })).toHaveAttribute('data-private', 'true');
        // The next new chat starts non-private again.
        expect(useChatStore.getState().draftPrivate).toBe(false);
    });

    it('sends a first message after you leave before its chat opens, without saving it in the queue', async () => {
        let created!: () => void;
        const older = session({ id: 'older', agent_type: 'gaia' });
        const first = session({ id: 'private-left', title: 'Party', private: true, message_count: 0, agent_type: 'gaia' });
        mocked.createSession.mockImplementationOnce(() => new Promise((resolve) => { created = () => resolve(first); }));
        mocked.listSessions.mockResolvedValue({ sessions: [older], total: 1 });
        const writes = vi.spyOn(Storage.prototype, 'setItem');
        try {
            render(<App />);
            await pickFromAddMenu('Private chat');
            await sendFirstMessage('plan the surprise party');
            await waitFor(() => expect(mocked.createSession).toHaveBeenCalledOnce());
            await userEvent.click(await screen.findByRole('button', { name: older.title }));
            await act(async () => created());
            await waitFor(() => expect(mocked.sendMessageStream).toHaveBeenCalledOnce());
            expect(mocked.sendMessageStream.mock.calls[0].slice(0, 2)).toEqual([first.id, 'plan the surprise party']);
            expect(writes).toHaveBeenCalledWith('gaia-chat-message-queues', '{}');
            expect(writes).not.toHaveBeenCalledWith(expect.anything(), expect.stringContaining('surprise party'));
        } finally {
            writes.mockRestore();
        }
    });

    it('sends a follow-up entered with Enter when the reply ends, without saving it in the queue', async () => {
        let created!: () => void;
        const first = session({ id: 'private-follow-up', title: 'Party', private: true, message_count: 0, agent_type: 'gaia' });
        mocked.createSession.mockImplementationOnce(() => new Promise((resolve) => { created = () => resolve(first); }));
        const writes = vi.spyOn(Storage.prototype, 'setItem');
        try {
            render(<App />);
            await pickFromAddMenu('Private chat');
            await sendFirstMessage('plan the surprise party');
            await waitFor(() => expect(mocked.createSession).toHaveBeenCalledOnce());
            await userEvent.type(screen.getByLabelText('Message'), 'and a secret cake{Enter}');
            await act(async () => created());
            await waitFor(() => expect(mocked.sendMessageStream).toHaveBeenCalledOnce());
            await userEvent.type(screen.getByLabelText('Message'), 'then secret music{Enter}');
            expect(useChatStore.getState().messageQueues[first.id]?.map((m) => m.text)).toEqual(['and a secret cake', 'then secret music']);
            expect(screen.getByText(/^Waiting only in this window\./)).toBeVisible();
            const reply = mocked.sendMessageStream.mock.calls[0][2] as api.StreamCallbacks;
            await act(async () => reply.onDone({ type: 'done', message_id: 7, content: 'Planned.' } as never));
            await waitFor(() => expect(mocked.sendMessageStream).toHaveBeenCalledTimes(2));
            expect(mocked.sendMessageStream.mock.calls[1].slice(0, 2)).toEqual([first.id, 'and a secret cake']);
            expect(writes).not.toHaveBeenCalledWith(expect.anything(), expect.stringMatching(/surprise party|secret/));
        } finally {
            writes.mockRestore();
        }
    });

    it('takes waiting messages off disk when their chat turns private, and saves them again after', () => {
        const chat = session({ id: 'turned-private' });
        const store = useChatStore.getState();
        const saved = () => localStorage.getItem('gaia-chat-message-queues');
        store.setSessions([chat]);
        store.updateQueue(chat.id, () => [{ id: 1, text: 'still waiting', state: 'queued' }]);
        expect(saved()).toContain('still waiting');
        store.updateSessionInList(chat.id, { private: true });
        expect(saved()).toBe('{}');
        expect(useChatStore.getState().messageQueues[chat.id]).toHaveLength(1);
        store.updateSessionInList(chat.id, { private: false });
        expect(saved()).toContain('still waiting');
        // The list can be the first to say so, as after a restart.
        store.setSessions([{ ...chat, private: true }]);
        expect(saved()).toBe('{}');
        // Gone from a later list, it still isn't saved.
        store.setSessions([]);
        store.updateQueue(chat.id, (q) => [...q, { id: 2, text: 'one more', state: 'queued' }]);
        expect(saved()).toBe('{}');
        store.updateQueue(chat.id, () => []);
    });

    it('is not private unless the toggle is on', async () => {
        render(<App />);
        await sendFirstMessage('hello');

        await waitFor(() => expect(mocked.createSession).toHaveBeenCalledOnce());
        expect(mocked.createSession.mock.calls[0][0]).toMatchObject({ private: false });
    });
});

describe('first-run setup', () => {
    it('a cold start shows a neutral loading screen until the setup check answers, never the chat', async () => {
        let answer!: (c: SetupCheck) => void;
        mocked.checkSetup.mockImplementation(() => new Promise((r) => { answer = r; }));
        mocked.getSystemStatus.mockResolvedValue({ lemonade_running: false, model_loaded: null, initialized: false } as never);
        render(<App />);

        expect(await screen.findByText('Starting GAIA…')).toBeInTheDocument();
        await waitFor(() => expect(mocked.getSystemStatus).toHaveBeenCalled());
        expect(screen.queryByLabelText('Message')).not.toBeInTheDocument();

        answer(NOT_READY);
        expect(await screen.findByRole('heading', { name: /^(Checking this PC|This PC is checked|This PC can run GAIA)$/ })).toBeInTheDocument();
        expect(screen.queryByLabelText('Message')).not.toBeInTheDocument();
    });

    it('a PC set up before goes straight to chat while the check runs', async () => {
        mocked.checkSetup.mockImplementation(() => new Promise(() => { /* still checking */ }));
        mocked.getSystemStatus.mockResolvedValue({ lemonade_running: true, model_loaded: null, initialized: true } as never);
        render(<App />);
        expect(await screen.findByLabelText('Message')).toBeInTheDocument();
        expect(screen.queryByText('Starting GAIA…')).not.toBeInTheDocument();
    });

    it('shows a localized blocking notice while upgrading an older embedded Lemonade, then enters chat', async () => {
        let finishUpgrade!: (status: { state: 'ready' }) => void;
        mocked.checkSetup
            .mockResolvedValueOnce({ ready: false, stage: 'upgrade', steps: [] })
            .mockResolvedValueOnce(READY);
        mocked.startSetup.mockResolvedValue({ state: 'running', upgrade_embedded: true } as never);
        // Idle until the update starts; other screens read the status too.
        mocked.getSetupStatus.mockImplementation(() => (mocked.startSetup.mock.calls.length
            ? new Promise((resolve) => { finishUpgrade = resolve; })
            : Promise.resolve({ state: 'idle' })));
        render(<App />);

        expect(await screen.findByText('Updating the local model server…')).toBeInTheDocument();
        expect(screen.queryByLabelText('Message')).not.toBeInTheDocument();
        await waitFor(() => expect(mocked.startSetup).toHaveBeenCalledWith(false, false, { upgradeEmbedded: true }));

        finishUpgrade({ state: 'ready' });
        expect(await screen.findByLabelText('Message')).toBeInTheDocument();
        expect(mocked.checkSetup).toHaveBeenCalledTimes(2);
    });

    it('updates the server quietly for a cloud chat model too, not the first-run screen', async () => {
        mocked.getActiveModel.mockResolvedValue({
            provider: 'fireworks', model: 'fireworks.accounts/fireworks/models/kimi', label: 'Kimi', remote: true, is_default: false,
        });
        let finishUpgrade!: (status: { state: 'ready' }) => void;
        mocked.checkSetup
            .mockResolvedValueOnce({ ready: false, stage: 'upgrade', steps: [] })
            .mockResolvedValueOnce(READY);
        mocked.startSetup.mockResolvedValue({ state: 'running', upgrade_embedded: true } as never);
        mocked.getSetupStatus.mockImplementation(() => (mocked.startSetup.mock.calls.length
            ? new Promise((resolve) => { finishUpgrade = resolve; })
            : Promise.resolve({ state: 'idle' })));
        render(<App />);

        expect(await screen.findByText('Updating the local model server…')).toBeInTheDocument();
        expect(screen.queryByRole('heading', { name: 'Set up GAIA' })).not.toBeInTheDocument();
        await waitFor(() => expect(mocked.startSetup).toHaveBeenCalledWith(true, false, { upgradeEmbedded: true }));

        finishUpgrade({ state: 'ready' });
        expect(await screen.findByLabelText('Message')).toBeInTheDocument();
        expect(mocked.checkSetup.mock.calls).toEqual([[true], [true]]);
    });

    it('a re-check during an update follows it instead of starting a second one', async () => {
        mocked.checkSetup
            .mockResolvedValueOnce({ ready: false, stage: 'upgrade', steps: [] })
            .mockResolvedValueOnce(READY);
        let done = false;
        mocked.getSetupStatus.mockImplementation(async () => (done
            ? { state: 'ready' }
            : { state: 'running', upgrade_embedded: true } as never));
        render(<App />);

        expect(await screen.findByText('Updating the local model server…')).toBeInTheDocument();
        done = true;
        expect(await screen.findByLabelText('Message', {}, { timeout: 5000 })).toBeInTheDocument();
        expect(mocked.startSetup).not.toHaveBeenCalled();
    });

    it('does not retry a refused server replacement on reload until asked', async () => {
        const error = "GAIA's Lemonade Server (pid 123) is managed by a running GAIA daemon";
        mocked.checkSetup.mockResolvedValue({ ready: false, stage: 'upgrade', steps: [] });
        mocked.getSetupStatus.mockResolvedValue({ state: 'failed', error, upgrade_embedded: true } as never);
        mocked.startSetup.mockResolvedValue({ state: 'running', upgrade_embedded: true } as never);
        render(<App />);
        await screen.findByText(/Another GAIA session/);
        expect(mocked.startSetup).not.toHaveBeenCalled();
        await userEvent.click(screen.getByRole('button', { name: 'Try again' }));
        await waitFor(() => expect(mocked.startSetup).toHaveBeenCalledTimes(1));
    });

    it('keeps a shared server refusal available without filling the chat with process details', async () => {
        const error = "GAIA's Lemonade Server (pid 123) belongs to GAIA daemon pid 456";
        mocked.checkSetup.mockResolvedValue({ ready: false, stage: 'upgrade', steps: [] });
        mocked.startSetup.mockResolvedValue({ state: 'running', upgrade_embedded: true } as never);
        mocked.getSetupStatus.mockImplementation(async () => (mocked.startSetup.mock.calls.length
            ? { state: 'failed', error } as never : { state: 'idle' }));
        render(<App />);
        expect(await screen.findByText(/Another GAIA session/)).toBeInTheDocument();
        expect(screen.getByText(error)).not.toBeVisible();
        await userEvent.click(screen.getByText('Technical details'));
        expect(screen.getByText(error)).toBeVisible();
    });

    it('a failed update says so and offers to try again, not "could not check"', async () => {
        mocked.checkSetup.mockResolvedValue({ ready: false, stage: 'upgrade', steps: [] });
        mocked.startSetup.mockResolvedValue({ state: 'running', upgrade_embedded: true } as never);
        mocked.getSetupStatus.mockImplementation(async () => (mocked.startSetup.mock.calls.length
            ? { state: 'failed', error: 'download refused' } as never
            : { state: 'idle' }));
        render(<App />);

        expect(await screen.findByText(/couldn't update its local model server.*Details: download refused/)).toBeInTheDocument();
        expect(screen.queryByText(/Could not check whether GAIA is set up/)).not.toBeInTheDocument();

        await userEvent.click(screen.getByRole('button', { name: 'Try again' }));
        await waitFor(() => expect(mocked.startSetup).toHaveBeenCalledTimes(2));
    });

    it('a failed update names no command and reads in Arabic, its fallback reason too', async () => {
        useChatStore.setState({ locale: 'ar' });
        mocked.checkSetup.mockResolvedValue({ ready: false, stage: 'upgrade', steps: [] });
        mocked.startSetup.mockResolvedValue({ state: 'running', upgrade_embedded: true } as never);
        mocked.getSetupStatus.mockImplementation(async () => (mocked.startSetup.mock.calls.length
            ? { state: 'cancelled' } as never
            : { state: 'idle' }));
        render(<App />);

        const notice = await screen.findByText(/تعذّر على GAIA تحديث خادم النماذج المحلي/);
        expect(notice.textContent).toContain('توقّف التحديث قبل أن يكتمل.');
        expect(notice.textContent).not.toMatch(/gaia init|The update stopped/);
    });

    /** This suite has no plan to choose from, so setup offers its own model set. */
    async function runSetup() {
        await userEvent.click(await screen.findByRole('button', { name: 'Use the recommended set' }));
    }

    async function finishSetupWith(card: StartCard) {
        mocked.checkSetup.mockResolvedValue(NOT_READY);
        mocked.startSetup.mockResolvedValue({ state: 'ready', steps: [] });
        mocked.getStartScreen.mockResolvedValue({ cards: [card], working_folder: { path: '/w', name: 'w', gaia_folder: false, choosable: true } });
        render(<App />);
        await runSetup();
        await userEvent.click(await screen.findByRole('button', { name: new RegExp(card.title) }));
    }

    it('a first task picked at the end of setup starts the first chat', async () => {
        await finishSetupWith({ skill: 'coding', title: 'Work on code', note: '', prompt: 'Look around w and tell me what this project does.', needs_input: false });
        await waitFor(() => expect(mocked.createSession).toHaveBeenCalledOnce());
        await waitFor(() => expect(mocked.sendMessageStream).toHaveBeenCalled());
        expect(mocked.sendMessageStream.mock.calls[0][1]).toBe('Look around w and tell me what this project does.');
    });

    it('a first task that needs a subject opens a new chat with it typed in', async () => {
        await finishSetupWith({ skill: 'summarize', title: 'Summarize something', note: '', prompt: 'Summarize this: ', needs_input: true });
        expect(await screen.findByLabelText('Message')).toHaveValue('Summarize this: ');
        expect(mocked.createSession).not.toHaveBeenCalled();
    });

    it('re-reads the agents when setup finishes, so the agent it installed counts', async () => {
        mocked.checkSetup.mockResolvedValue(NOT_READY);
        mocked.startSetup.mockResolvedValue({ state: 'ready', steps: [] });
        render(<App />);
        await waitFor(() => expect(mocked.listAgents).toHaveBeenCalled());
        mocked.listAgents.mockResolvedValue({
            agents: [{ id: 'gaia', name: 'GAIA', namespaced_agent_id: 'installed:gaia' }] as never, total: 1,
        });

        await runSetup();
        await userEvent.click(await screen.findByRole('button', { name: 'Start chatting' }));

        expect(await screen.findByLabelText('Message')).toBeInTheDocument();
        await waitFor(() =>
            expect(screen.queryByText(/The GAIA agent isn.t installed/)).not.toBeInTheDocument(),
        );
    });

    it('shows the setup screen when GAIA is not set up', async () => {
        mocked.checkSetup.mockResolvedValue(NOT_READY);
        render(<App />);

        expect(await screen.findByRole('heading', { name: /^(Checking this PC|This PC is checked|This PC can run GAIA)$/ })).toBeInTheDocument();
        // Setup reads as progress: the check's reason is not shown as a problem.
        expect(screen.queryByText('The local model server is not installed.')).not.toBeInTheDocument();
        expect(screen.queryByLabelText('Message')).not.toBeInTheDocument();
    });

    it('goes straight to the chat when GAIA is ready', async () => {
        render(<App />);

        await waitFor(() => expect(mocked.checkSetup).toHaveBeenCalledWith(false));
        await waitFor(() => expect(screen.getByLabelText('Message')).toBeEnabled());
        expect(screen.queryByRole('heading', { name: 'Set up GAIA' })).not.toBeInTheDocument();
    });

    it('skips the local chat model check when a cloud model is active', async () => {
        mocked.getActiveModel.mockResolvedValue({
            provider: 'fireworks', model: 'fireworks.accounts/fireworks/models/kimi', label: 'Kimi', remote: true, is_default: false,
        });
        render(<App />);
        await waitFor(() => expect(mocked.checkSetup).toHaveBeenCalledWith(true));
    });
});

// A chat's link (#<short hash>) reloaded to the home page: with no session
// selected yet, the hash-sync effect cleared the hash before the deferred URL
// handler read it.
describe('opening the app on a chat link', () => {
    afterEach(() => {
        window.history.replaceState(null, '', '/');
        useChatStore.setState({ sessions: [], currentSessionId: null });
    });

    it.each(['?view=home#2676152', '?session=2676152&view=home'])('honours New chat before %s resolves', async (link) => {
        const chat = session({ id: '2676152b-4c2d-4b6e-af47-c790ffd3f2b7' });
        let showHistory!: () => void;
        mocked.listSessions.mockImplementationOnce(() => new Promise((resolve) => {
            showHistory = () => resolve({ sessions: [chat], total: 1 });
        }));
        window.history.replaceState(null, '', '/' + link);
        localStorage.setItem('gaia:last-session', chat.id);
        render(<App />);
        await userEvent.click(await screen.findByRole('button', { name: 'New chat' }));
        await act(async () => showHistory());
        expect(useChatStore.getState().currentSessionId).toBeNull();
        expect(window.location.search).toBe('?view=home');
        expect(window.location.hash).toBe('');
        expect(localStorage.getItem('gaia:last-session')).toBeNull();
        expect(screen.getByLabelText('Message')).toBeEnabled();
    });

    it('opens that chat and keeps its link', async () => {
        const chat = session({ id: '2676152b-4c2d-4b6e-af47-c790ffd3f2b7' });
        mocked.listSessions.mockResolvedValue({ sessions: [chat], total: 1 });
        useChatStore.setState({ sessions: [], currentSessionId: null });
        window.history.replaceState(null, '', '/#2676152');

        render(<App />);

        await waitFor(() =>
            expect(useChatStore.getState().currentSessionId).toBe(chat.id),
        );
        expect(window.location.hash).toBe('#2676152');
    });

    it('drops a link to a chat that no longer exists', async () => {
        mocked.listSessions.mockResolvedValue({ sessions: [session()], total: 1 });
        useChatStore.setState({ sessions: [], currentSessionId: null });
        window.history.replaceState(null, '', '/#deadbee');

        render(<App />);

        await waitFor(() => expect(mocked.listSessions).toHaveBeenCalled());
        await waitFor(() => expect(window.location.hash).toBe(''));
        expect(useChatStore.getState().currentSessionId).toBeNull();
    });
});

describe('sidebar destinations', () => {
    it('opens Scheduled tasks over the chat, and Documents in its place', async () => {
        vi.mocked(scheduleApi).listSchedules.mockResolvedValue({ schedules: [], total: 0 });
        render(<App />);
        await userEvent.click(await screen.findByRole('button', { name: 'More tools' }));
        await userEvent.click(await screen.findByRole('button', { name: 'Scheduled' }));

        expect(await screen.findByRole('dialog', { name: 'Scheduled' })).toBeInTheDocument();
        expect(screen.getByLabelText('Message')).toBeInTheDocument();

        // The backdrop covers the sidebar for a pointer, not for a screen reader or voice control.
        fireEvent.click(screen.getByRole('button', { name: 'Documents' }));

        expect(await screen.findByRole('dialog', { name: 'Document library' })).toBeInTheDocument();
        expect(screen.queryByRole('dialog', { name: 'Scheduled' })).not.toBeInTheDocument();
    });
});

describe('New chat right after sending a first message', () => {
    // v0.26.0-rc18: New chat clicked ~20 ms after Enter dropped the prompt.
    // The chat existed but had not sent it yet, so it was cleaned up as an
    // empty draft with the prompt inside, and nothing said so.
    it('uses a returned private prompt only once, even after leaving and reopening New chat', async () => {
        const older = session({ id: 'other-chat', title: 'Another chat', agent_type: 'gaia' });
        const first = session({ id: 'private-chat', title: 'New chat', message_count: 0, private: true, agent_type: 'gaia' });
        mocked.getMessages.mockImplementation(() => new Promise(() => { /* hold history */ }));
        mocked.deleteSession.mockResolvedValue({ deleted: true } as never);
        mocked.listSessions.mockResolvedValue({ sessions: [older], total: 1 });
        mocked.createSession.mockResolvedValue(first);
        render(<App />);
        await pickFromAddMenu('Private chat');
        await sendFirstMessage('private text to erase');
        await waitFor(() => expect(useChatStore.getState().pendingPrompt?.sessionId).toBe(first.id));
        await userEvent.click(screen.getByText('New chat', { selector: '.sb-nav-label' }));
        expect(screen.getByLabelText('Message')).toHaveValue('private text to erase');
        fireEvent.change(screen.getByLabelText('Message'), { target: { value: '' } });
        await userEvent.click(screen.getByRole('button', { name: 'Memory for this chat: Private' }));
        await userEvent.click(screen.getByRole('button', { name: older.title }));
        await userEvent.click(screen.getByText('New chat', { selector: '.sb-nav-label' }));
        expect(screen.getByLabelText('Message')).toHaveValue('');
        expect(localStorage.getItem('gaia:draft:new-chat')).toBeNull();
    });

    it('keeps the unsent message in the new chat box', async () => {
        mocked.getMessages.mockImplementation(() => new Promise(() => { /* history still loading */ }));
        mocked.deleteSession.mockResolvedValue({ deleted: true } as never);
        render(<App />);
        await sendFirstMessage('Reply with exactly: RACE-LOST-1');
        await waitFor(() => expect(useChatStore.getState().pendingPrompt?.sessionId).toBe('sess-new-0001'));

        // The untitled chat is called "New chat" too, in its row and header.
        const buttons = await screen.findAllByRole('button', { name: 'New chat' });
        await userEvent.click(buttons.find((b) => b.classList.contains('sb-nav-item'))!);

        expect(useChatStore.getState().currentSessionId).toBeNull();
        expect(useChatStore.getState().pendingPrompt).toBeNull();
        expect(await screen.findByLabelText('Message')).toHaveValue('Reply with exactly: RACE-LOST-1');
        expect(mocked.sendMessageStream).not.toHaveBeenCalled();
        // The chat it came from is now an empty draft, and is cleaned up as one.
        await waitFor(() => expect(mocked.deleteSession).toHaveBeenCalledWith('sess-new-0001'));
    });

    it("leaves another chat's unsent message where it is", async () => {
        render(<App />);
        await screen.findByRole('button', { name: 'New chat' });
        useChatStore.getState().setPendingPrompt({ sessionId: 'elsewhere', text: 'NOT-MINE' });

        await userEvent.click(screen.getByRole('button', { name: 'New chat' }));

        expect(useChatStore.getState().pendingPrompt).toEqual({ sessionId: 'elsewhere', text: 'NOT-MINE' });
        expect(await screen.findByLabelText('Message')).toHaveValue('');
    });

    it('clears attached files when clicking New chat while already on New chat', async () => {
        mocked.uploadFile.mockResolvedValue({ url: '/api/files/sample.csv' } as never);
        const { container } = render(<App />);
        await screen.findByLabelText('Message');

        const input = container.querySelector('input[type="file"]') as HTMLInputElement;
        expect(input).not.toBeNull();
        const file = new File(['item,count\napples,3\n'], 'sample.csv', { type: 'text/csv' });
        await userEvent.upload(input, file);
        expect(await screen.findByText('sample.csv')).toBeInTheDocument();

        await userEvent.click(screen.getByRole('button', { name: 'New chat' }));
        await waitFor(() => expect(screen.queryByText('sample.csv')).not.toBeInTheDocument());
    });
});

describe('the keyboard shortcuts sheet', () => {
    // Earlier tests leave dialogs open or the sidebar collapsed; start clean here.
    beforeEach(() => useChatStore.setState({ showDocLibrary: false, showFileBrowser: false, sidebarCollapsed: false }));

    it('opens with Ctrl+/ and closes with it again', async () => {
        render(<App />);
        await screen.findByLabelText('Message');
        fireEvent.keyDown(window, { key: '/', ctrlKey: true });
        expect(await screen.findByRole('dialog', { name: 'Keyboard shortcuts' })).toBeInTheDocument();
        fireEvent.keyDown(window, { key: '/', ctrlKey: true });
        await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Keyboard shortcuts' })).not.toBeInTheDocument());
    });

    it('keeps the other shortcuts from acting behind an open dialog', async () => {
        render(<App />);
        await screen.findByLabelText('Message');
        const collapsed = () => useChatStore.getState().sidebarCollapsed;
        const before = collapsed();
        fireEvent.keyDown(window, { key: '/', ctrlKey: true });
        await screen.findByRole('dialog', { name: 'Keyboard shortcuts' });

        fireEvent.keyDown(window, { key: 'b', ctrlKey: true });
        fireEvent.keyDown(window, { key: ',', ctrlKey: true });
        expect(collapsed()).toBe(before);
        expect(screen.queryByRole('dialog', { name: 'Settings' })).not.toBeInTheDocument();

        fireEvent.keyDown(window, { key: '/', ctrlKey: true });
        await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Keyboard shortcuts' })).not.toBeInTheDocument());
        fireEvent.keyDown(window, { key: 'b', ctrlKey: true });
        expect(collapsed()).toBe(!before);
    });

    const realPlatform = Object.getOwnPropertyDescriptor(navigator, 'platform');
    const onPlatform = (platform: string) => Object.defineProperty(navigator, 'platform', { value: platform, configurable: true });
    afterEach(() => {
        if (realPlatform) Object.defineProperty(navigator, 'platform', realPlatform);
        else delete (navigator as { platform?: string }).platform;
        delete window.gaiaAPI;
    });

    it('starts a new chat with ⌘N on a Mac and Ctrl+N elsewhere in the desktop app, and keeps Mod+Shift+O working', async () => {
        const existing = session({ id: 'sess-existing-1', title: 'Existing chat' });
        mocked.listSessions.mockResolvedValue({ sessions: [existing], total: 1 });
        render(<App />);
        await screen.findByText('Existing chat');
        window.gaiaAPI = {} as typeof window.gaiaAPI;

        for (const [platform, event] of [
            ['MacIntel', { key: 'n', metaKey: true }],
            ['Win32', { key: 'n', ctrlKey: true }],
            ['Linux x86_64', { key: 'n', ctrlKey: true }],
            ['MacIntel', { key: 'O', metaKey: true, shiftKey: true }],
        ] as const) {
            onPlatform(platform);
            act(() => { useChatStore.getState().setCurrentSession(existing.id); });
            expect(useChatStore.getState().currentSessionId).toBe(existing.id);

            fireEvent.keyDown(window, event);
            await waitFor(() => expect(useChatStore.getState().currentSessionId).toBeNull());
        }
    });

    it('ignores Mod+N in a browser, Ctrl+N on a Mac, with Shift or Alt held, or behind a dialog', async () => {
        const existing = session({ id: 'sess-existing-2', title: 'Existing chat' });
        mocked.listSessions.mockResolvedValue({ sessions: [existing], total: 1 });
        render(<App />);
        await screen.findByText('Existing chat');
        act(() => { useChatStore.getState().setCurrentSession(existing.id); });

        onPlatform('Win32');
        fireEvent.keyDown(window, { key: 'n', ctrlKey: true });
        expect(useChatStore.getState().currentSessionId).toBe(existing.id);

        window.gaiaAPI = {} as typeof window.gaiaAPI;
        onPlatform('MacIntel');
        fireEvent.keyDown(window, { key: 'n', ctrlKey: true });
        fireEvent.keyDown(window, { key: 'N', metaKey: true, shiftKey: true });
        fireEvent.keyDown(window, { key: 'n', metaKey: true, altKey: true });
        expect(useChatStore.getState().currentSessionId).toBe(existing.id);

        fireEvent.keyDown(window, { key: '/', metaKey: true });
        await screen.findByRole('dialog', { name: 'Keyboard shortcuts' });
        fireEvent.keyDown(window, { key: 'n', metaKey: true });
        expect(useChatStore.getState().currentSessionId).toBe(existing.id);
    });
});
