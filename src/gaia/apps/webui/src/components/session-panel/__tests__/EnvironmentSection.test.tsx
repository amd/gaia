// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Environment (#5276): where the chat runs and what it may touch, each change sent to the backend. */

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { EnvironmentSection } from '../EnvironmentSection';
import { formatWindow } from '../../modelMeta';
import { OfflineNotice } from '../OfflineNotice';
import { PermissionModeChip } from '../../PermissionModeChip';
import { useChatStore } from '../../../stores/chatStore';
import { stripIsolates } from '../../../i18n/registry';
import { announceMobileAccess } from '../../../utils/mobileAccessEvents';
import { useSessionPanelStore } from '../../../stores/sessionPanelStore';
import { ENV, resetPanelState, SID, stubPanelApi } from './testUtils';
import sessionPanelCss from '../SessionPanel.css?raw';

vi.mock('../../../services/api');

let mocked: ReturnType<typeof stubPanelApi>;

function setPlace(remote: boolean) {
    useChatStore.setState({
        sessions: [{
            id: SID, title: 't', created_at: '', updated_at: '', model: 'm', system_prompt: null, message_count: 0,
            document_ids: [], inference_remote: remote,
            inference_provider_name: remote ? 'Fireworks AI' : null,
            inference_description: remote ? 'Your messages are sent to Fireworks AI.' : null,
        } as never],
        currentSessionId: SID,
    });
}

beforeEach(() => {
    vi.clearAllMocks();
    mocked = stubPanelApi();
    resetPanelState();
    setPlace(false);
});

describe('Runs on', () => {
    it('names this PC, the device and backend, the model and its memory', async () => {
        render(<EnvironmentSection sessionId={SID} busy={false} />);
        expect(await screen.findByText(/This PC · GPU · Vulkan/)).toBeInTheDocument();
        expect(screen.getByText('Gemma 4 E4B')).toBeInTheDocument();
        // Memory is a hover detail on the model, not a line of its own.
        expect(screen.getByTitle('6.2 GB in use · 40.5 GB free')).toHaveTextContent('Gemma 4 E4B');
        expect(screen.getByText('64K tokens')).toBeInTheDocument();
    });

    it("gives this chat's window, as the context meter does, not the server's larger load", async () => {
        const status = await mocked.getLocalModelStatus();
        mocked.getLocalModelStatus.mockResolvedValue({ ...status, ctx_size: 131072 });
        const usage = {
            window: 65536, reply_reserve: 4096, system: 3000, tools: 2000, documents: 0, history: 1000, query: 0,
            used: 6000, history_budget: 12000, history_used: 1000, turns_in_view: 2, turns_hidden: 0,
            at_risk: [], at_risk_tokens: 0,
        };
        render(<EnvironmentSection sessionId={SID} busy={false} usage={usage} />);
        expect(await screen.findByText('64K tokens')).toBeInTheDocument();
        expect(screen.queryByText('128K tokens')).not.toBeInTheDocument();
    });

    it('formats a window as Settings lists it, and any other size in thousands', () => {
        expect([65536, 131072, 32768, 200000, 1_000_000, 8000].map(formatWindow)).toEqual(['64K', '128K', '32K', '200K', '1M', '8.0K']);
    });

    it("doesn't describe another chat's model as this one's", async () => {
        useChatStore.setState({
            sessions: [{ ...useChatStore.getState().sessions[0], effective_model: 'Qwen3.6-35B-A3B-GGUF' }],
        });
        render(<EnvironmentSection sessionId={SID} busy={false} />);
        expect(await screen.findByText(/not loaded right now/)).toBeInTheDocument();
        expect(screen.queryByText('Gemma 4 E4B')).not.toBeInTheDocument();
        expect(screen.queryByText(/GB in use/)).not.toBeInTheDocument();
    });

    it('names the cloud provider for a cloud chat, without reading local status', async () => {
        setPlace(true);
        render(<EnvironmentSection sessionId={SID} busy={false} />);
        expect(await screen.findByText(/Fireworks AI \(cloud\)/)).toBeInTheDocument();
        expect(mocked.getLocalModelStatus).not.toHaveBeenCalled();
    });

    it('says a warming model is warming up, and reads it again until it loads', async () => {
        vi.useFakeTimers({ shouldAdvanceTime: true });
        try {
            const loaded = await mocked.getLocalModelStatus();
            mocked.getLocalModelStatus.mockReset();
            mocked.getLocalModelStatus
                .mockResolvedValueOnce({ ...(loaded as object), state: 'warming' } as never)
                .mockResolvedValue(loaded as never);
            render(<EnvironmentSection sessionId={SID} busy={false} />);
            const modelLine = (pattern: RegExp) => (_: string, el: Element | null) =>
                !!el?.classList.contains('sp-row-label') && pattern.test(stripIsolates(el.textContent ?? ''));
            expect(await screen.findByText(modelLine(/^Gemma 4 E4B · Warming up$/))).toBeInTheDocument();

            await act(async () => { await vi.advanceTimersByTimeAsync(3000); });

            await waitFor(() => expect(screen.queryByText(modelLine(/Warming up/))).not.toBeInTheDocument());
            expect(screen.getByText('Gemma 4 E4B')).toBeInTheDocument();
        } finally {
            vi.useRealTimers();
        }
    });

    it("names this chat's model when nothing is loaded, without guessing at its memory", async () => {
        useChatStore.setState({
            sessions: [{ ...useChatStore.getState().sessions[0], effective_model: 'Gemma-4-E4B-it-GGUF' }],
        });
        const loaded = await mocked.getLocalModelStatus();
        mocked.getLocalModelStatus.mockReset();
        mocked.getLocalModelStatus.mockResolvedValue({
            ...(loaded as object), state: 'idle', model: null, display_name: null, placement: null,
            memory: { source: 'AMD iGPU', total_gb: 96, free_gb: 96, model_gb: null },
        } as never);
        render(<EnvironmentSection sessionId={SID} busy={false} />);
        const line = (pattern: RegExp) => (_: string, el: Element | null) =>
            !!el?.classList.contains('sp-row-label') && pattern.test(stripIsolates(el.textContent ?? ''));
        expect(await screen.findByText(line(/^Gemma.?4.?E4B\S* · Not loaded — it loads with your next message$/))).toBeInTheDocument();
        // Memory is the model line's hover text: what is free, never a guessed figure in use.
        expect(screen.getByText(line(/Not loaded/))).toHaveAttribute('title', '96.0 GB free');
        expect(screen.queryByText(/in use unknown/)).not.toBeInTheDocument();
    });

    it('re-reads where it runs when a reply ends, not before', async () => {
        const { rerender } = render(<EnvironmentSection sessionId={SID} busy={false} />);
        await waitFor(() => expect(mocked.getLocalModelStatus).toHaveBeenCalledTimes(1));
        rerender(<EnvironmentSection sessionId={SID} busy />);
        rerender(<EnvironmentSection sessionId={SID} busy={false} />);
        await waitFor(() => expect(mocked.getLocalModelStatus).toHaveBeenCalledTimes(2));
    });

    describe('with the model server not answering', () => {
        const URL = 'http://localhost:13305/api/v1';
        const STOPPED = {
            state: 'stopped', active_model: 'Gemma-4-E4B-it-GGUF', active_display_name: 'Gemma 4 E4B', active_remote: false,
            model: null, display_name: null, placement: null, ctx_size: null, memory: null, memory_error: null,
            error_detail: `The local model server is not reachable at ${URL} (connection refused).`,
            base_url: URL, busy: false, restarting: false, restart_error: null,
        };
        // What the backend sends: an English line, and the cause the UI words itself.
        const down = (owner: 'gaia' | 'user') => ({
            ...STOPPED, owner, error_cause: 'model_server_down',
            error: `The model server isn't answering at ${URL}. `
                + (owner === 'gaia' ? 'Restart starts it.' : "GAIA doesn't start a server it doesn't run; start it yourself."),
        });
        afterEach(() => useChatStore.setState({ locale: 'en' }));

        async function rowError(status: object, locale: 'en' | 'ar') {
            useChatStore.setState({ locale });
            mocked.getLocalModelStatus.mockResolvedValue(status as never);
            const { container } = render(<EnvironmentSection sessionId={SID} busy={false} />);
            await waitFor(() => expect(container.querySelector('.sp-row .sp-error')).not.toBeNull());
            return container.querySelector('.sp-row .sp-error') as HTMLElement;
        }

        it.each([
            ['gaia', `The model server isn't answering at ${URL}. Restart starts it.`],
            ['user', `The model server isn't answering at ${URL}. GAIA doesn't start a server it doesn't run; start it yourself.`],
        ] as const)('says so in English for a %s server', async (owner, line) => {
            const el = await rowError(down(owner), 'en');
            expect(stripIsolates(el.textContent ?? '')).toBe(line);
            expect(el.querySelector('bdi[dir="ltr"]')).toHaveTextContent(URL);
        });

        it.each([
            ['gaia', `خادم النماذج لا يستجيب على ${URL}. اضغط «إعادة التشغيل» لتشغيله.`],
            ['user', `خادم النماذج لا يستجيب على ${URL}. لا يشغّل GAIA خادمًا لا يديره، فشغّله بنفسك.`],
        ] as const)('says so in Arabic for a %s server, the address left to right', async (owner, line) => {
            const el = await rowError(down(owner), 'ar');
            const gloss = el.querySelector('.i18n-gloss')?.textContent ?? '';
            expect(stripIsolates((el.textContent ?? '').replace(gloss, '')).trim()).toBe(line);
            expect(el.querySelector('bdi[dir="ltr"]')).toHaveTextContent(URL);
        });

        it("keeps the backend's own words for any other failure", async () => {
            const el = await rowError({ ...STOPPED, owner: 'gaia', error: 'Lemonade answered /health with HTTP 404.', error_cause: null }, 'ar');
            expect(el).toHaveTextContent('Lemonade answered /health with HTTP 404.');
        });
    });
});

describe('Can read and write', () => {
    it('shows a document the turn indexed once the reply ends, without a reload', async () => {
        const { rerender } = render(<EnvironmentSection sessionId={SID} busy={false} />);
        await screen.findByRole('list');
        expect(screen.queryByText('outside.md')).toBeNull();

        mocked.getEnvironment.mockResolvedValue({
            ...ENV,
            folders: [...ENV.folders, { path: 'C:\\Users\\me\\.gaia\\documents\\outside.md', kind: 'file', source: 'document', removable: false }],
        } as never);
        rerender(<EnvironmentSection sessionId={SID} busy />);
        rerender(<EnvironmentSection sessionId={SID} busy={false} />);

        expect(await screen.findByText('outside.md')).toBeInTheDocument();
    });

    it('lists folders first, with where each came from', async () => {
        render(<EnvironmentSection sessionId={SID} busy={false} />);
        const list = await screen.findByRole('list');
        const rows = within(list).getAllByRole('listitem');
        expect(rows[0]).toHaveTextContent('project');
        // A folder shows its path, with where it came from on hover.
        expect(within(rows[0]).getByTitle('Added by you')).toHaveTextContent('C:\\Users\\me\\project');
        // A file shows where it came from, with its path on hover.
        expect(within(rows[1]).getByText('Document in this chat')).toHaveAttribute('title', 'C:\\Users\\me\\report.pdf');
        expect(rows[1]).not.toHaveTextContent('C:\\Users\\me\\report.pdf');
    });

    it("keeps GAIA's own folders behind one line until asked", async () => {
        render(<EnvironmentSection sessionId={SID} busy={false} />);
        const own = await screen.findByRole('button', { name: /GAIA's own folders/ });
        expect(own).toHaveAttribute('aria-expanded', 'false');
        expect(own).toHaveTextContent('1');
        expect(screen.queryByTitle("GAIA's documents folder")).not.toBeInTheDocument();
        fireEvent.click(own);
        expect(screen.getByTitle("GAIA's documents folder")).toBeInTheDocument();
    });

    it('leaves the chat\'s documents to their own section when asked to', async () => {
        render(<EnvironmentSection sessionId={SID} busy={false} hideDocuments />);
        await screen.findByText('project');
        expect(screen.queryByText('report.pdf')).not.toBeInTheDocument();
    });
});

describe('rows that show only when they apply', () => {
    it('shows how full the context is once it is measured, and opens the breakdown', async () => {
        const { rerender } = render(<EnvironmentSection sessionId={SID} busy={false} />);
        await screen.findByText('project');
        expect(screen.queryByRole('button', { name: /Context/ })).not.toBeInTheDocument();

        rerender(<EnvironmentSection sessionId={SID} busy={false} usage={{ window: 64000, used: 17280 } as never} />);
        const row = screen.getByRole('button', { name: /Context/ });
        expect(row).toHaveTextContent('27%');
        fireEvent.click(row);
        expect(useSessionPanelStore.getState().sections.context).toBe(true);
    });

    it('names the repository and branch once the chat has changed files', async () => {
        mocked.getSessionGit.mockResolvedValue({
            available: true,
            repos: [{
                root: 'C:\\Users\\me\\project', branch: 'feature/panel', remote: null, default_branch: 'main', gh: false,
                files: ['a.ts', 'b.ts'], uncommitted: ['a.ts', 'b.ts'], ignored: [], draft: { title: '', body: '' }, pr_blocked: null,
            }],
        });
        render(<EnvironmentSection sessionId={SID} busy={false} />);
        await screen.findByText('project');
        expect(screen.queryByText('feature/panel')).not.toBeInTheDocument();
        expect(mocked.getSessionGit).not.toHaveBeenCalled();

        act(() => useSessionPanelStore.getState().setSignals(SID, { changedFiles: 2 }));
        expect(await screen.findByText('feature/panel')).toBeInTheDocument();
        expect(screen.getByText('2 uncommitted')).toBeInTheDocument();
        // The folder's name, not its whole Windows path.
        expect(screen.getByText('feature/panel').parentElement).toHaveTextContent(/^project feature\/panel$/);
    });

    it('names the mailbox for an email chat', async () => {
        useChatStore.setState({
            sessions: [{ ...useChatStore.getState().sessions[0], agent_type: 'email', mail_provider: 'google' }],
        });
        render(<EnvironmentSection sessionId={SID} busy={false} />);
        expect(await screen.findByText('Gmail')).toBeInTheDocument();
    });

    it("lists a library copy under the document's own name (#7224)", async () => {
        const copy = 'C:\\Users\\me\\.gaia\\documents\\6bebd6da81b2_outside.md';
        mocked.getEnvironment.mockResolvedValue({
            ...ENV,
            folders: [{ path: copy, name: 'outside.md', kind: 'file', source: 'document', removable: false }],
        });
        render(<EnvironmentSection sessionId={SID} busy={false} />);
        const row = (await screen.findAllByRole('listitem'))[0];
        expect(within(row).getByText('outside.md')).toHaveAttribute('title', copy);
        expect(within(row).queryByText('6bebd6da81b2_outside.md')).not.toBeInTheDocument();
    });

    it('removes a folder through the backend and shows what it answered', async () => {
        mocked.removeEnvironmentFolder.mockResolvedValue({
            ...ENV,
            folders: ENV.folders.slice(1),
            removed: ['C:\\Users\\me\\project'],
        });
        render(<EnvironmentSection sessionId={SID} busy={false} />);
        fireEvent.click(await screen.findByRole('button', { name: 'Remove C:\\Users\\me\\project from this chat' }));
        await waitFor(() => expect(mocked.removeEnvironmentFolder).toHaveBeenCalledWith(SID, 'C:\\Users\\me\\project'));
        expect(await screen.findByText(/Removed: project\. GAIA is refused there/)).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: /Remove C:\\Users\\me\\project from/ })).not.toBeInTheDocument();
    });

    it('adds a folder picked by browsing', async () => {
        mocked.browseFiles.mockImplementation(async (path?: string) => ({
            current_path: path ?? 'C:\\Users\\me',
            parent_path: path ? 'C:\\Users\\me' : null,
            entries: [{ name: 'notes', path: 'C:\\Users\\me\\notes', type: 'folder', size: 0, extension: null, modified: null }],
            quick_links: [],
        }));
        mocked.addEnvironmentFolder.mockResolvedValue(ENV);
        render(<EnvironmentSection sessionId={SID} busy={false} />);
        fireEvent.click(await screen.findByRole('button', { name: /Add folder/ }));
        const dialog = await screen.findByRole('dialog', { name: 'Add a folder to this chat' });
        fireEvent.click(await within(dialog).findByRole('button', { name: /notes/ }));
        await waitFor(() => expect(within(dialog).getByLabelText('Folder path')).toHaveValue('C:\\Users\\me\\notes'));
        fireEvent.click(within(dialog).getByRole('button', { name: 'Use this folder' }));
        await waitFor(() => expect(mocked.addEnvironmentFolder).toHaveBeenCalledWith(SID, 'C:\\Users\\me\\notes'));
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });

    describe('in the desktop app', () => {
        const pickFolder = vi.fn<(defaultPath?: string) => Promise<string | null>>();
        beforeEach(() => {
            window.gaiaAPI = { dialog: { pickFolder } } as unknown as NonNullable<typeof window.gaiaAPI>;
            mocked.checkEnvironmentFolder.mockResolvedValue({ refusal: null });
        });
        afterEach(() => {
            delete window.gaiaAPI;
        });

        it('adds the folder chosen in the OS picker, without GAIA\'s popup', async () => {
            pickFolder.mockResolvedValue('/Users/me/notes');
            mocked.addEnvironmentFolder.mockResolvedValue(ENV);
            render(<EnvironmentSection sessionId={SID} busy={false} />);
            fireEvent.click(await screen.findByRole('button', { name: /Add folder/ }));
            await waitFor(() => expect(mocked.addEnvironmentFolder).toHaveBeenCalledWith(SID, '/Users/me/notes'));
            expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
            expect(mocked.browseFiles).not.toHaveBeenCalled();
        });

        it('refuses the home folder as soon as it is picked in the OS picker (#7996)', async () => {
            const why = "GAIA can't be given /Users/me: it is your home directory. Pick a narrower folder.";
            pickFolder.mockResolvedValue('/Users/me');
            mocked.checkEnvironmentFolder.mockResolvedValue({ refusal: why });
            render(<EnvironmentSection sessionId={SID} busy={false} />);
            fireEvent.click(await screen.findByRole('button', { name: /Add folder/ }));
            expect(await screen.findByRole('alert')).toHaveTextContent(why);
            expect(mocked.addEnvironmentFolder).not.toHaveBeenCalled();
        });

        it('adds nothing when the OS picker is cancelled', async () => {
            pickFolder.mockResolvedValue(null);
            render(<EnvironmentSection sessionId={SID} busy={false} />);
            fireEvent.click(await screen.findByRole('button', { name: /Add folder/ }));
            await waitFor(() => expect(pickFolder).toHaveBeenCalledTimes(1));
            expect(mocked.addEnvironmentFolder).not.toHaveBeenCalled();
            expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
        });

        it("says when the OS picker couldn't open", async () => {
            pickFolder.mockRejectedValue(new Error('no window'));
            render(<EnvironmentSection sessionId={SID} busy={false} />);
            fireEvent.click(await screen.findByRole('button', { name: /Add folder/ }));
            expect(await screen.findByRole('alert')).toHaveTextContent("Couldn't open the folder picker: no window");
        });
    });

    it("says why a folder can't be added", async () => {
        mocked.browseFiles.mockResolvedValue({ current_path: 'C:\\Users\\me', parent_path: null, entries: [], quick_links: [] });
        mocked.addEnvironmentFolder.mockRejectedValue(
            new Error("GAIA can't be given C:\\Users\\me: it is your home directory."),
        );
        render(<EnvironmentSection sessionId={SID} busy={false} />);
        fireEvent.click(await screen.findByRole('button', { name: /Add folder/ }));
        fireEvent.click(await screen.findByRole('button', { name: 'Use this folder' }));
        expect(await screen.findByRole('alert')).toHaveTextContent('it is your home directory');
    });

    it("says a separate agent isn't held to these settings, and offers no controls", async () => {
        mocked.getEnvironment.mockResolvedValue({ ...ENV, enforced: false });
        useChatStore.setState({ sessions: [{ ...useChatStore.getState().sessions[0], agent_type: 'gaia' }] });
        render(<EnvironmentSection sessionId={SID} busy={false} />);
        // Not a boundary: say so rather than listing folders as if they were the limit.
        expect(await screen.findByText('Files GAIA can reach')).toBeInTheDocument();
        expect(screen.queryByText(/its own process/)).not.toBeInTheDocument();
        // The explanation waits behind its button, so the list isn't buried under a paragraph.
        expect(screen.queryByText(/one at a time, never all of it at once/)).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'About these folders' }));
        expect(screen.getByText(/one at a time, never all of it at once/)).toBeInTheDocument();
        expect(screen.queryByText('Can read and write')).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: /Add folder/ })).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: /^Remove / })).not.toBeInTheDocument();
    });

    it('keeps the Internet switch usable when only the folders are not enforced', async () => {
        mocked.getEnvironment.mockResolvedValue({ ...ENV, enforced: false, internet_enforced: true });
        useChatStore.setState({ sessions: [{ ...useChatStore.getState().sessions[0], agent_type: 'gaia' }] });
        render(<EnvironmentSection sessionId={SID} busy={false} />);
        const toggle = await screen.findByRole('switch', { name: 'Internet for this chat' });
        expect(toggle).toBeEnabled();
        expect(screen.queryByText(/can't be changed from this chat/)).not.toBeInTheDocument();
    });

    it('shows Internet as text for an agent that keeps its own network rules', async () => {
        mocked.getEnvironment.mockResolvedValue({ ...ENV, enforced: false, internet_enforced: false });
        useChatStore.setState({ sessions: [{ ...useChatStore.getState().sessions[0], agent_type: 'my-sidecar' }] });
        render(<EnvironmentSection sessionId={SID} busy={false} />);
        expect(await screen.findByText('On')).toBeInTheDocument();
        expect(screen.queryByRole('switch', { name: 'Internet for this chat' })).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'About Internet for this chat' })).not.toBeInTheDocument();
        expect(screen.queryByText(/can't be changed from/)).not.toBeInTheDocument();
    });

    it("doesn't claim another agent's scope", async () => {
        mocked.getEnvironment.mockResolvedValue({ ...ENV, enforced: false });
        useChatStore.setState({ sessions: [{ ...useChatStore.getState().sessions[0], agent_type: 'my-sidecar' }] });
        render(<EnvironmentSection sessionId={SID} busy={false} />);
        fireEvent.click(await screen.findByRole('button', { name: 'About these folders' }));
        expect(screen.getByText(/applies its own limits/)).toBeInTheDocument();
        expect(screen.queryByText(/inside your user folder/)).not.toBeInTheDocument();
    });

    it('offers no Remove for an attached document; it leaves through the document bar', async () => {
        render(<EnvironmentSection sessionId={SID} busy={false} />);
        await screen.findByText('report.pdf');
        expect(screen.queryByRole('button', { name: /report\.pdf/ })).not.toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Remove C:\\Users\\me\\project from this chat' })).toBeInTheDocument();
    });
});

describe('Internet', () => {
    it('explains the filter and cloud model before changing the switch', async () => {
        render(<EnvironmentSection sessionId={SID} busy={false} />);
        const info = await screen.findByRole('button', { name: 'About Internet for this chat' });
        fireEvent.click(info);
        expect(info).toHaveAttribute('aria-expanded', 'true');
        expect(screen.getByText(/Scripts can still use the network/)).toHaveTextContent(/cloud model.*receives your messages/);
        expect(mocked.setInternet).not.toHaveBeenCalled();
    });

    it('turns off for the chat and the composer says so, with a way back on', async () => {
        mocked.setInternet.mockImplementation(async (_sid, on) => ({ ...ENV, internet: on }));
        render(
            <>
                <EnvironmentSection sessionId={SID} busy={false} />
                <OfflineNotice sessionId={SID} />
            </>,
        );
        const toggle = await screen.findByRole('switch', { name: 'Internet for this chat' });
        expect(toggle).toHaveAttribute('aria-checked', 'true');
        expect(screen.queryByText(/GAIA blocks web tools/)).not.toBeInTheDocument();

        fireEvent.click(toggle);
        await waitFor(() => expect(mocked.setInternet).toHaveBeenCalledWith(SID, false));
        expect(await screen.findByText(/GAIA blocks web tools/)).toHaveTextContent(/scripts can still go online/i);
        expect(toggle).toHaveAttribute('aria-checked', 'false');
        expect(screen.getByTitle(/Blocks web tools.*Scripts can still go online/)).toHaveTextContent('Internet');
        // The state is written beside the switch, not left to the knob's colour.
        expect(toggle.parentElement).toHaveTextContent('Off');

        fireEvent.click(screen.getByRole('button', { name: 'Turn on' }));
        await waitFor(() => expect(mocked.setInternet).toHaveBeenLastCalledWith(SID, true));
        await waitFor(() => expect(screen.queryByText(/GAIA blocks web tools/)).not.toBeInTheDocument());
    });

    it("keeps the user's change when an earlier read answers after it", async () => {
        let answerLateRead: (env: typeof ENV) => void = () => {};
        mocked.getEnvironment.mockReturnValueOnce(new Promise((resolve) => { answerLateRead = resolve; }));
        mocked.setInternet.mockResolvedValue({ ...ENV, internet: false });
        render(<EnvironmentSection sessionId={SID} busy={false} />);
        await waitFor(() => expect(mocked.getEnvironment).toHaveBeenCalled());
        // The first read is still out; meanwhile the user's change lands via another reader.
        const { useSessionEnvironment } = await import('../../../hooks/useSessionEnvironment');
        let change: ReturnType<typeof useSessionEnvironment>['change'] | null = null;
        function Grab() { change = useSessionEnvironment(SID).change; return null; }
        render(<Grab />);
        await act(async () => { await change!(() => mocked.setInternet(SID, false)); });
        await act(async () => { answerLateRead(ENV); });
        expect(screen.getByRole('switch', { name: 'Internet for this chat' })).toHaveAttribute('aria-checked', 'false');
    });

    it("shows the saved switch and why when the running turn couldn't be told", async () => {
        const detail = "Internet is off from the next message, but the running agent couldn't be told (gone), so the Agent UI ended its turn. Send the message again.";
        mocked.setInternet.mockRejectedValue(Object.assign(new Error(detail), { detail, httpStatus: 502 }));
        render(<EnvironmentSection sessionId={SID} busy={false} />);
        const toggle = await screen.findByRole('switch', { name: 'Internet for this chat' });
        mocked.getEnvironment.mockResolvedValue({ ...ENV, internet: false });

        fireEvent.click(toggle);

        expect(await screen.findByRole('alert')).toHaveTextContent(detail);
        await waitFor(() => expect(toggle).toHaveAttribute('aria-checked', 'false'));
    });

    it('shows the offline notice for a chat saved with internet off', async () => {
        mocked.getEnvironment.mockResolvedValue({ ...ENV, internet: false });
        render(<OfflineNotice sessionId={SID} />);
        const notice = await screen.findByRole('status');
        expect(notice).toHaveTextContent(/GAIA blocks web tools/);
        expect(notice).toHaveTextContent(/scripts can still go online/i);
    });
});

describe('Phone access', () => {
    it('asks the app to start it, then shows the connected device', async () => {
        const requests: boolean[] = [];
        const onRequest = (e: Event) => requests.push((e as CustomEvent<boolean>).detail);
        window.addEventListener('gaia:mobile-access-request', onRequest);
        render(<EnvironmentSection sessionId={SID} busy={false} />);
        const toggle = await screen.findByRole('switch', { name: 'Phone access' });
        fireEvent.click(toggle);
        expect(requests).toEqual([true]);
        expect(screen.getByText('Starting…')).toBeInTheDocument();

        mocked.getTunnelStatus.mockResolvedValue({
            active: true, url: 'https://x', token: 't', startedAt: null, error: null,
            device: { name: 'iPhone', lastSeen: '2026-10-16T20:00:00+00:00' },
        });
        act(() => announceMobileAccess(true));
        expect(await screen.findByText(/iPhone connected/)).toBeInTheDocument();
        expect(toggle).toHaveAttribute('aria-checked', 'true');
        window.removeEventListener('gaia:mobile-access-request', onRequest);
    });

    it('shows no error for phone access the user never got running', async () => {
        mocked.getTunnelStatus.mockResolvedValue({
            active: false, url: null, token: null, startedAt: null,
            error: 'ngrok is not installed. Install it from https://ngrok.com/download or run: choco install ngrok',
        });
        render(<EnvironmentSection sessionId={SID} busy={false} />);
        await screen.findByRole('switch', { name: 'Phone access' });
        await waitFor(() => expect(mocked.getTunnelStatus).toHaveBeenCalled());
        expect(screen.queryByText(/ngrok/)).toBeNull();
    });
});

describe('Permission mode', () => {
    it('mirrors the composer chip both ways', async () => {
        mocked.setPermissionMode.mockImplementation(async (_sid, mode) => ({ session_id: SID, mode, grants: [] }));
        render(
            <>
                <PermissionModeChip sessionId={SID} />
                <EnvironmentSection sessionId={SID} busy={false} />
            </>,
        );
        const full = await screen.findByRole('radio', { name: /Full access/ });
        await waitFor(() => expect(screen.getByRole('radio', { name: /Ask/ })).toHaveAttribute('aria-checked', 'true'));

        // Full access needs a second, explicit step.
        fireEvent.click(full);
        expect(mocked.setPermissionMode).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole('button', { name: 'Turn it on' }));
        await waitFor(() => expect(mocked.setPermissionMode).toHaveBeenCalledWith(SID, 'full_access'));
        await waitFor(() => expect(screen.getByRole('button', { name: 'Permission mode: full access' })).toBeInTheDocument());

        // And the chip's change shows up in the panel.
        fireEvent.click(screen.getByRole('button', { name: 'Permission mode: full access' }));
        fireEvent.click(await screen.findByRole('button', { name: /Ask before acting/ }));
        await waitFor(() => expect(screen.getByRole('radio', { name: /Ask/ })).toHaveAttribute('aria-checked', 'true'));
    });

    it('turns on Workspace in one click and tells the chip, with why commands still ask', async () => {
        mocked.setPermissionMode.mockImplementation(async (_sid, mode) => ({
            session_id: SID, mode, grants: [], workspace_folders: ['/home/me/proj'], commands_ask: 'unsupported_os',
        }));
        render(
            <>
                <PermissionModeChip sessionId={SID} />
                <EnvironmentSection sessionId={SID} busy={false} />
            </>,
        );
        const workspace = await screen.findByRole('radio', { name: /Workspace/ });
        await waitFor(() => expect(screen.getByRole('radio', { name: /Ask/ })).toHaveAttribute('aria-checked', 'true'));

        fireEvent.click(workspace);
        await waitFor(() => expect(workspace).toHaveAttribute('aria-checked', 'true'));
        expect(mocked.setPermissionMode).toHaveBeenCalledExactlyOnceWith(SID, 'workspace');
        expect(screen.getByRole('status')).toHaveTextContent('no sandbox for them on this operating system');
        expect(screen.getByRole('button', { name: 'Permission mode: workspace' })).toBeInTheDocument();
    });

    it.each(['chip', 'panel'])('rechecks both controls after Workspace saves from the %s but the agent cannot be told', async (source) => {
        render(
            <>
                <PermissionModeChip sessionId={SID} />
                <EnvironmentSection sessionId={SID} busy={false} />
            </>,
        );
        const chip = await screen.findByRole('button', { name: 'Permission mode: ask before acting' });
        await waitFor(() => expect(screen.getByRole('radio', { name: /Ask/ })).toHaveAttribute('aria-checked', 'true'));
        mocked.setPermissionMode.mockRejectedValueOnce(new Error('Workspace is saved, but the agent could not be told.'));
        mocked.getPermissions.mockResolvedValueOnce({
            session_id: SID, mode: 'workspace', grants: [], workspace_folders: ['/home/me/proj'], commands_ask: 'unsupported_os',
        });
        const workspace = screen.getByRole('radio', { name: /Workspace/ });
        if (source === 'chip') {
            fireEvent.click(chip);
            fireEvent.click(await screen.findByRole('button', { name: /Workspace/ }));
        } else fireEvent.click(workspace);

        expect(await screen.findByText(/Workspace is saved/)).toBeVisible();
        expect(workspace).toHaveAttribute('aria-checked', 'true');
        expect(screen.getByRole('button', { name: 'Permission mode: workspace' })).toBeInTheDocument();
        expect(screen.getAllByText(/no sandbox for them on this operating system/)).toHaveLength(source === 'chip' ? 2 : 1);
    });

    it('offers Workspace on the native agent without changing permissions on open', async () => {
        render(<EnvironmentSection sessionId={SID} busy={false} />);
        await waitFor(() => expect(screen.getByRole('radio', { name: /Ask/ })).toHaveAttribute('aria-checked', 'true'));
        expect(screen.getByRole('radio', { name: /Workspace/ })).toHaveAttribute('aria-checked', 'false');
        expect(screen.getByRole('radio', { name: /Full access/ })).toHaveAttribute('aria-checked', 'false');
        expect(mocked.setPermissionMode).not.toHaveBeenCalled();
    });

    it('keeps Ask after a double-click on Full access, until "Turn it on"', async () => {
        mocked.setPermissionMode.mockImplementation(async (_sid, mode) => ({ session_id: SID, mode, grants: [] }));
        render(<EnvironmentSection sessionId={SID} busy={false} />);
        const full = await screen.findByRole('radio', { name: /Full access/ });
        await waitFor(() => expect(screen.getByRole('radio', { name: /Ask/ })).toHaveAttribute('aria-checked', 'true'));

        fireEvent.click(full);
        fireEvent.click(full);
        await act(async () => {});
        expect(mocked.setPermissionMode).not.toHaveBeenCalled();
        expect(full).toHaveAttribute('aria-checked', 'false');

        fireEvent.click(screen.getByRole('button', { name: 'Turn it on' }));
        await waitFor(() => expect(full).toHaveAttribute('aria-checked', 'true'));
        expect(mocked.setPermissionMode).toHaveBeenCalledExactlyOnceWith(SID, 'full_access');
    });

    it('never saves Full access from repeated clicks or Cancel', async () => {
        mocked.setPermissionMode.mockImplementation(async (_sid, mode) => ({ session_id: SID, mode, grants: [] }));
        render(<EnvironmentSection sessionId={SID} busy={false} />);
        const full = await screen.findByRole('radio', { name: /Full access/ });
        await waitFor(() => expect(screen.getByRole('radio', { name: /Ask/ })).toHaveAttribute('aria-checked', 'true'));

        for (let i = 0; i < 3; i++) fireEvent.click(full);
        fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
        fireEvent.click(full);
        fireEvent.click(full);
        await act(async () => {});
        expect(mocked.setPermissionMode).not.toHaveBeenCalled();
        expect(full).toHaveAttribute('aria-checked', 'false');
        expect(screen.getByRole('button', { name: 'Turn it on' })).toBeInTheDocument();
    });

    it('keeps the Arabic Permissions segmented pill on one line by hiding glosses inside .sp-segmented', async () => {
        act(() => useChatStore.getState().setLocale('ar'));
        try {
            render(
                <>
                    <style>{sessionPanelCss}</style>
                    <EnvironmentSection sessionId={SID} busy={false} />
                </>,
            );
            const group = await screen.findByRole('radiogroup', { name: /Permission/ });
            const buttons = within(group).getAllByRole('radio');
            expect(buttons).toHaveLength(4); // Ask, Auto, Workspace, Full access
            for (const btn of buttons) {
                expect(getComputedStyle(btn).whiteSpace).toBe('nowrap');
                const gloss = btn.querySelector('.i18n-gloss');
                expect(gloss).not.toBeNull();
                expect(getComputedStyle(gloss!).display).toBe('none');
            }
        } finally {
            act(() => useChatStore.getState().setLocale('en'));
            localStorage.removeItem('gaia-chat-locale');
        }
    });
});

describe('EnvironmentSection marks hidden characters in names', () => {
    it('shows a right-to-left override in a folder as a code', async () => {
        mocked.getEnvironment.mockResolvedValue({
            ...ENV,
            folders: [{ path: 'C:\\Users\\me\\exe\u202Etxt', kind: 'folder', source: 'added', removable: true }],
        });
        render(<EnvironmentSection sessionId={SID} busy={false} />);
        const list = await screen.findByRole('list');
        expect(list).toHaveTextContent('exe[U+202E]txt');
        expect(list.textContent).not.toContain('\u202E');
        expect(list.querySelector('.sp-item-name')!.getAttribute('title')).toBe('C:\\Users\\me\\exe[U+202E]txt');
    });
});
