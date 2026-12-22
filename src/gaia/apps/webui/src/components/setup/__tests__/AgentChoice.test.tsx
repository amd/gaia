// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import * as api from '../../../services/api';
import { stripIsolates } from '../../../i18n/registry';
import { useChatStore } from '../../../stores/chatStore';
import { AGENT_PROGRAMS, SETTINGS, withoutGaiacpp } from '../../../test/setupApiMocks';
import type { AgentDownload } from '../../../types';
import { AgentChoice } from '../AgentChoice';

vi.mock('../../../services/api', async (importOriginal) => {
    const real = await importOriginal<typeof api>();
    return { ...real, getAgentPrograms: vi.fn(), updateSettings: vi.fn(), startAgentDownload: vi.fn(), getAgentDownload: vi.fn() };
});

const mockedApi = vi.mocked(api);

const radio = (name: RegExp) => screen.findByRole('radio', { name });
const job = (over: Partial<AgentDownload>): AgentDownload => ({ state: 'downloading', bytes_done: 0, bytes_total: 6_800_000, error: null, ...over });

beforeEach(() => {
    vi.clearAllMocks();
    useChatStore.setState({ locale: 'en' });
    mockedApi.getAgentPrograms.mockResolvedValue(AGENT_PROGRAMS);
    mockedApi.updateSettings.mockImplementation(async (body) => ({ ...SETTINGS, ...body }));
});

afterEach(() => {
    vi.useRealTimers();
});

describe('AgentChoice', () => {
    it('shows each agent as one short row with its size, the comparison behind a toggle', async () => {
        render(<AgentChoice />);
        const py = await radio(/gaiapy/);
        const cpp = await radio(/gaiacpp/);
        expect(py).toHaveAttribute('aria-checked', 'true');
        expect(cpp).toHaveAttribute('aria-checked', 'false');
        expect(py).toHaveTextContent(/^Full-featuredgaiapy412 MB$/);
        expect(cpp).toHaveTextContent(/^Fast and lightgaiacpp7 MBRecommended$/);
        // The friendly name leads; the id is the quiet second label docs and the CLI use.
        expect(cpp.querySelector('.agent-choice-what')?.firstElementChild).toHaveTextContent('Fast and light');
        expect(cpp.querySelector('.agent-choice-name')).toHaveTextContent('gaiacpp');

        const more = screen.getByRole('button', { name: 'Compare the two' });
        expect(more).toHaveAttribute('aria-expanded', 'false');
        expect(screen.queryByText(/most tested/)).not.toBeVisible();
        expect(screen.queryByText('You can switch later in Settings › Models › Agent.')).not.toBeVisible();

        fireEvent.click(more);
        expect(more).toHaveAttribute('aria-expanded', 'true');
        expect(screen.getByText(/Full-featured \(gaiapy\) has every tool and feature, and is the most tested/)).toBeVisible();
        expect(screen.getByText(/Fast and light \(gaiacpp\) starts in a fraction of a second/)).toBeVisible();
        expect(screen.getByText('You can switch later in Settings › Models › Agent.')).toBeVisible();
    });

    it('lists gaiacpp first as the recommended agent, never as Beta', async () => {
        render(<AgentChoice />);
        await radio(/gaiacpp/);
        const rows = screen.getAllByRole('radio');
        expect(rows.map((r) => r.querySelector('.agent-choice-name')?.textContent)).toEqual(['gaiacpp', 'gaiapy']);
        expect(within(rows[0]).getByText('Recommended')).toHaveClass('setup-choice-tag');
        expect(within(rows[1]).queryByText('Recommended')).not.toBeInTheDocument();
        expect(screen.queryByText(/beta/i)).not.toBeInTheDocument();
    });

    it('recommends gaiapy where this release has no gaiacpp to offer', async () => {
        mockedApi.getAgentPrograms.mockResolvedValue(withoutGaiacpp('no build for this PC'));
        render(<AgentChoice />);
        const cpp = await radio(/gaiacpp/);
        expect(within(cpp).queryByText('Recommended')).not.toBeInTheDocument();
        expect(within(cpp).getByText('Not installed')).toBeVisible();
        expect(within(await radio(/gaiapy/)).getByText('Recommended')).toHaveClass('setup-choice-tag');
    });

    it('lists what changes on gaiacpp, not just "fewer features"', async () => {
        render(<AgentChoice />);
        await radio(/gaiacpp/);
        fireEvent.click(screen.getByRole('button', { name: 'Compare the two' }));
        const differences = within(screen.getByRole('list')).getAllByRole('listitem').map((li) => stripIsolates(li.textContent ?? ''));
        expect(differences).toEqual([
            "File changes it makes can't be undone from the chat.",
            'Document search matches words, not meaning.',
            "It can't transcribe audio, turn a document into speech, make music, read your mail or use pages in the browser pane.",
            'With a local model, the context meter shows how full the conversation is only on a Lemonade Server that counts each request.',
        ]);
        expect(screen.queryByText(/fewer tools and features/)).not.toBeInTheDocument();
    });

    it('selects nothing for a saved agent this version cannot run, and lets the user pick one', async () => {
        mockedApi.getAgentPrograms.mockResolvedValue({ ...AGENT_PROGRAMS, current: 'gaiacode' });
        render(<AgentChoice inSettings />);
        const py = await radio(/gaiapy/);
        expect(py).toHaveAttribute('aria-checked', 'false');
        expect(await radio(/gaiacpp/)).toHaveAttribute('aria-checked', 'false');

        fireEvent.click(py);
        await waitFor(() => expect(mockedApi.updateSettings).toHaveBeenCalledWith({ flagship_agent: 'gaiapy' }));
        await waitFor(() => expect(py).toHaveAttribute('aria-checked', 'true'));
    });

    it('says when the other agent is answering, and choosing the saved one again switches back', async () => {
        mockedApi.getAgentPrograms.mockResolvedValue({ ...AGENT_PROGRAMS, current: 'gaiapy', running: 'gaiacpp' });
        render(<AgentChoice inSettings />);
        const py = await radio(/gaiapy/);
        expect(py).toHaveAttribute('aria-checked', 'true');
        expect(screen.getByRole('status')).toHaveTextContent(
            'gaiacpp is answering right now: a terminal session started it. Choose gaiapy again to switch back to it.');

        fireEvent.click(py);
        await waitFor(() => expect(mockedApi.updateSettings).toHaveBeenCalledWith({ flagship_agent: 'gaiapy' }));
        await waitFor(() => expect(screen.queryByText(/is answering right now/)).not.toBeInTheDocument());
    });

    it('says nothing about what runs when it is the saved agent, and re-picking it saves nothing', async () => {
        mockedApi.getAgentPrograms.mockResolvedValue({ ...AGENT_PROGRAMS, current: 'gaiapy', running: 'gaiapy' });
        render(<AgentChoice inSettings />);
        fireEvent.click(await radio(/gaiapy/));
        expect(screen.queryByText(/is answering right now/)).not.toBeInTheDocument();
        expect(mockedApi.updateSettings).not.toHaveBeenCalled();
    });

    it('shows no size it could not read', async () => {
        mockedApi.getAgentPrograms.mockResolvedValue({ ...AGENT_PROGRAMS, programs: AGENT_PROGRAMS.programs.map((p) => ({ ...p, size_bytes: null })) });
        render(<AgentChoice />);
        expect(await radio(/gaiacpp/)).toHaveTextContent(/^Fast and lightgaiacppRecommended$/);
        expect(await radio(/gaiapy/)).toHaveTextContent(/^Full-featuredgaiapy$/);
        expect(document.querySelector('.agent-choice-size')).toBeNull();
    });

    it('tags a gaiacpp built from this checkout', async () => {
        mockedApi.getAgentPrograms.mockResolvedValue({
            ...AGENT_PROGRAMS,
            programs: AGENT_PROGRAMS.programs.map((p) => (p.id === 'gaiacpp' ? { ...p, from_checkout: true } : p)),
        });
        render(<AgentChoice />);
        expect(await radio(/gaiacpp/)).toHaveTextContent('Built from this checkout');
        expect(await radio(/gaiapy/)).not.toHaveTextContent('Built from this checkout');
    });

    it('saves the agent picked', async () => {
        render(<AgentChoice inSettings />);
        fireEvent.click(await radio(/gaiacpp/));
        expect(mockedApi.updateSettings).toHaveBeenCalledWith({ flagship_agent: 'gaiacpp' });
        await waitFor(() => expect(screen.getByRole('radio', { name: /gaiacpp/ })).toHaveAttribute('aria-checked', 'true'));
        expect(screen.queryByRole('alert')).toBeNull();
    });

    it('keys like radios: an arrow moves to the other agent and picks it', async () => {
        render(<AgentChoice inSettings />);
        const py = await radio(/gaiapy/);
        py.focus();
        fireEvent.keyDown(py, { key: 'ArrowDown' });
        expect(mockedApi.updateSettings).toHaveBeenCalledWith({ flagship_agent: 'gaiacpp' });
    });

    it.each([true, false])("can't pick gaiacpp where it can't be had, and says why in view under its row (inSettings %s)", async (inSettings) => {
        mockedApi.getAgentPrograms.mockResolvedValue(withoutGaiacpp('This is a development build; gaiacpp comes with releases.'));
        render(<AgentChoice inSettings={inSettings} onPending={vi.fn()} />);
        const cpp = await radio(/gaiacpp/);
        expect(cpp).toHaveAttribute('aria-disabled', 'true');
        expect(within(cpp).getByText('Not installed')).toBeVisible();
        const why = "It isn't on this PC and can't be downloaded here: This is a development build; gaiacpp comes with releases.";
        expect(cpp).toHaveAccessibleDescription(why);
        // Read without opening anything: the comparison stays shut, and the reason is said once.
        expect(screen.getByRole('button', { name: 'Compare the two' })).toHaveAttribute('aria-expanded', 'false');
        expect(screen.getAllByText(why)).toHaveLength(1);
        expect(screen.getByText(why)).toBeVisible();
        expect(screen.getByText(why).closest('[hidden]')).toBeNull();
        expect(cpp.nextElementSibling).toBe(screen.getByText(why));
        fireEvent.click(cpp);
        const py = screen.getByRole('radio', { name: /gaiapy/ });
        py.focus();
        fireEvent.keyDown(py, { key: 'ArrowDown' });
        expect(mockedApi.updateSettings).not.toHaveBeenCalled();
        expect(mockedApi.startAgentDownload).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole('button', { name: 'Compare the two' }));
        expect(screen.getAllByText(why)).toHaveLength(1);
    });

    it.each([
        ['no_release', "this GAIA release doesn't include it", 'لا يتضمّنه'],
        ['custom_build', 'this custom build of GAIA has none to download. Use Full-featured.', 'الإصدار المخصّص'],
        ['unreachable', 'Check your internet connection, or try again later', 'تحقّق من اتصالك بالإنترنت'],
        ['unverifiable', "can't be verified, so GAIA won't install it", 'تعذّر التحقّق من نسخة'],
    ] as const)('says a reason the server names by code (%s) in the language in use', async (code, en, ar) => {
        const listing = withoutGaiacpp('english from the server');
        mockedApi.getAgentPrograms.mockResolvedValue({
            ...listing,
            programs: listing.programs.map((p) => (p.id === 'gaiacpp' ? { ...p, unavailable_code: code } : p)),
        });
        const { unmount } = render(<AgentChoice inSettings />);
        await radio(/gaiacpp/);
        expect(document.querySelector('.agent-choice-why')).toHaveTextContent(en);
        unmount();

        useChatStore.setState({ locale: 'ar' });
        render(<AgentChoice inSettings />);
        await radio(/gaiacpp/);
        const why = document.querySelector('.agent-choice-why');
        expect(why).toHaveTextContent(ar);
        expect(why).not.toHaveTextContent('english from the server');
    });

    it("shows the server's refusal and puts the choice back", async () => {
        mockedApi.updateSettings.mockRejectedValue(new api.ApiError('gaiacpp is not installed on this PC.', 422, 'gaiacpp is not installed on this PC.', null));
        render(<AgentChoice inSettings />);
        fireEvent.click(await radio(/gaiacpp/));
        expect(await screen.findByRole('alert')).toHaveTextContent("Couldn't switch the agent: gaiacpp is not installed on this PC.");
        await waitFor(() => expect(screen.getByRole('radio', { name: /gaiapy/ })).toHaveAttribute('aria-checked', 'true'));
        expect(screen.getByRole('button', { name: 'Compare the two' })).toHaveAttribute('aria-expanded', 'false');
    });

    it('after a failure that may have saved, shows what the server holds', async () => {
        mockedApi.updateSettings.mockRejectedValue(new api.ApiError('Saved, but the running agent could not be stopped.', 500, 'Saved, but the running agent could not be stopped.', null));
        render(<AgentChoice inSettings />);
        fireEvent.click(await radio(/gaiacpp/));
        mockedApi.getAgentPrograms.mockResolvedValue({ ...AGENT_PROGRAMS, current: 'gaiacpp' });
        expect(await screen.findByRole('alert')).toHaveTextContent('the running agent could not be stopped');
        await waitFor(() => expect(mockedApi.getAgentPrograms).toHaveBeenCalledTimes(2));
        expect(screen.getByRole('radio', { name: /gaiacpp/ })).toHaveAttribute('aria-checked', 'true');
    });

    it('says when it could not read the agents, instead of guessing', async () => {
        mockedApi.getAgentPrograms.mockRejectedValue(new Error('Service unavailable.'));
        render(<AgentChoice />);
        expect(await screen.findByRole('alert')).toHaveTextContent("Couldn't read which agent is in use: Service unavailable.");
        expect(screen.queryByRole('radio')).toBeNull();
    });

    it('keeps gaiapy selectable even when the listing says it is not installed', async () => {
        mockedApi.getAgentPrograms.mockResolvedValue({
            ...AGENT_PROGRAMS,
            current: 'gaiacpp',
            programs: AGENT_PROGRAMS.programs.map((p) => (p.id === 'gaiapy' ? { ...p, installed: false } : p)),
        });
        render(<AgentChoice inSettings />);
        const py = await radio(/gaiapy/);
        expect(py).not.toHaveAttribute('aria-disabled');
        expect(screen.queryByRole('button', { name: /Download/ })).toBeNull();
        fireEvent.click(py);
        expect(mockedApi.updateSettings).toHaveBeenCalledWith({ flagship_agent: 'gaiapy' });
        expect(mockedApi.startAgentDownload).not.toHaveBeenCalled();
    });

    it('a busy agent (409) says to finish the answer first, and keeps the current one', async () => {
        const busy = 'GAIA is answering in another chat. Finish or stop the answer first, then switch.';
        mockedApi.updateSettings.mockRejectedValue(new api.ApiError(busy, 409, busy, null));
        render(<AgentChoice inSettings />);
        fireEvent.click(await radio(/gaiacpp/));
        expect(await screen.findByRole('alert')).toHaveTextContent(`Couldn't switch the agent: ${busy}`);
        await waitFor(() => expect(screen.getByRole('radio', { name: /gaiapy/ })).toHaveAttribute('aria-checked', 'true'));
        expect(mockedApi.getAgentPrograms).toHaveBeenCalledTimes(1);
    });

    it.each([
        ['agent_switch_chat_busy', 409, 'GAIA is answering in a chat', 'يجيب GAIA حاليًا في محادثة'],
        ['agent_switch_setup_busy', 409, 'GAIA is still setting up', 'ما زال GAIA يكمِل الإعداد'],
        ['agent_switch_terminal_busy', 409, 'GAIA is answering in a terminal window', 'يجيب GAIA حاليًا في نافذة طرفية'],
        ['gaiacpp_not_installed', 422, 'Fast and light is not installed on this PC', 'غير مثبّت على هذا الجهاز'],
    ] as const)('translates structured switch error %s into Arabic without leaking raw English', async (code, status, en, ar) => {
        const raw = 'raw English from server';
        mockedApi.updateSettings.mockRejectedValue(
            new api.ApiError(raw, status, raw, code, [], { status: code, message: raw }),
        );
        const { unmount } = render(<AgentChoice inSettings />);
        fireEvent.click(await radio(/gaiacpp/));
        expect(await screen.findByRole('alert')).toHaveTextContent(en);
        unmount();

        useChatStore.setState({ locale: 'ar' });
        render(<AgentChoice inSettings />);
        fireEvent.click(await radio(/gaiacpp/));
        const alert = await screen.findByRole('alert');
        expect(stripIsolates(alert.textContent ?? '')).toContain(ar);
        expect(alert.textContent).not.toContain(raw);
    });

    it.each([
        ['en', 'A chat is waiting for your answer', 'Open “Alder budget”'],
        ['pt-BR', 'Uma conversa está esperando sua resposta', 'Abrir “Alder budget”'],
        ['es-419', 'Un chat está esperando tu respuesta', 'Abrir “Alder budget”'],
        ['ar', 'محادثة تنتظر إجابتك', 'فتح “Alder budget”'],
    ] as const)('names the chat waiting on the user, in %s, and opens it from Settings', async (locale, message, open) => {
        const raw = 'raw English from server';
        mockedApi.updateSettings.mockRejectedValue(
            new api.ApiError(raw, 409, raw, 'agent_switch_chat_busy', [], {
                status: 'agent_switch_chat_busy', message: raw, chats: [{ id: 'chat-a', title: 'Alder budget', waiting: true }],
            }),
        );
        useChatStore.setState({ locale, settingsSection: 'model' });
        render(<AgentChoice inSettings />);
        fireEvent.click(await radio(/gaiacpp/));
        const alert = await screen.findByRole('alert');
        expect(stripIsolates(alert.textContent ?? '')).toContain(message);
        expect(alert.textContent).not.toContain(raw);
        fireEvent.click(within(alert).getByRole('button', { name: (n) => stripIsolates(n).includes(open) }));
        expect(useChatStore.getState().currentSessionId).toBe('chat-a');
        expect(useChatStore.getState().settingsSection).toBeNull();
    });

    it('keeps the generic message when a chat is still answering, and still lists the chats', async () => {
        const raw = 'raw English from server';
        mockedApi.updateSettings.mockRejectedValue(
            new api.ApiError(raw, 409, raw, 'agent_switch_chat_busy', [], {
                status: 'agent_switch_chat_busy', message: raw,
                chats: [{ id: 'a', title: 'One', waiting: true }, { id: 'b', title: 'Two', waiting: false }],
            }),
        );
        render(<AgentChoice inSettings />);
        fireEvent.click(await radio(/gaiacpp/));
        const alert = await screen.findByRole('alert');
        expect(alert).toHaveTextContent('GAIA is answering in a chat');
        expect(within(alert).getAllByRole('button')).toHaveLength(2);
    });

    it('translates agent_stop_failed into Arabic while keeping the saved agent and cause', async () => {
        const raw = 'raw stop failure from server';
        mockedApi.updateSettings.mockRejectedValue(
            new api.ApiError(raw, 500, raw, 'agent_stop_failed', [], {
                status: 'agent_stop_failed', agent: 'gaiacpp', error: 'daemon offline', message: raw,
            }),
        );
        mockedApi.getAgentPrograms.mockResolvedValueOnce(AGENT_PROGRAMS).mockResolvedValue({ ...AGENT_PROGRAMS, current: 'gaiacpp' });
        useChatStore.setState({ locale: 'ar' });
        render(<AgentChoice inSettings />);
        fireEvent.click(await radio(/gaiacpp/));
        const alert = await screen.findByRole('alert');
        const text = stripIsolates(alert.textContent ?? '');
        expect(text).toContain('تم حفظ اختيار الوكيل');
        expect(text).toContain('gaiacpp');
        expect(text).toContain('daemon offline');
        expect(text).not.toContain(raw);
    });

    it('waits while setup is busy', async () => {
        const onPending = vi.fn();
        render(<AgentChoice disabled onPending={onPending} />);
        fireEvent.click(await radio(/gaiacpp/));
        expect(onPending).not.toHaveBeenCalled();
        expect(mockedApi.updateSettings).not.toHaveBeenCalled();
    });
});

describe('AgentChoice in Settings: downloading gaiacpp', () => {
    beforeEach(() => {
        mockedApi.getAgentPrograms.mockResolvedValue(withoutGaiacpp());
    });

    const download = () => screen.findByRole('button', { name: 'Download gaiacpp' });

    it('selecting never downloads: the row waits, and arrow keys skip it', async () => {
        render(<AgentChoice inSettings />);
        const cpp = await radio(/gaiacpp/);
        expect(cpp).toHaveAttribute('aria-disabled', 'true');
        expect(cpp).toHaveAccessibleDescription("Download gets it first; GAIA switches to it once it's in.");
        fireEvent.click(cpp);
        const py = screen.getByRole('radio', { name: /gaiapy/ });
        py.focus();
        fireEvent.keyDown(py, { key: 'ArrowDown' });
        fireEvent.keyDown(py, { key: 'End' });
        expect(mockedApi.startAgentDownload).not.toHaveBeenCalled();
        expect(mockedApi.updateSettings).not.toHaveBeenCalled();
        expect(py).toHaveAttribute('aria-checked', 'true');
        expect(await download()).toBeVisible();
    });

    it('Download downloads it with a bar, then switches to it', async () => {
        mockedApi.startAgentDownload.mockResolvedValue(job({ bytes_done: 2_720_000 }));
        mockedApi.getAgentDownload.mockResolvedValue(job({ state: 'done', bytes_done: 6_800_000 }));
        render(<AgentChoice inSettings />);
        fireEvent.click(await download());
        expect(mockedApi.startAgentDownload).toHaveBeenCalledTimes(1);
        expect(mockedApi.updateSettings).not.toHaveBeenCalled();

        const bar = await screen.findByRole('progressbar', { name: /gaiacpp/ });
        await waitFor(() => expect(bar).toHaveAttribute('aria-valuenow', '40'));
        expect(screen.getByText('3 MB / 7 MB')).toBeVisible();
        expect(screen.getByRole('radio', { name: /gaiapy/ })).toHaveAttribute('aria-checked', 'true');
        expect(screen.queryByRole('button', { name: 'Download gaiacpp' })).toBeNull();

        mockedApi.getAgentPrograms.mockResolvedValue({ ...AGENT_PROGRAMS, current: 'gaiapy' });
        await waitFor(() => expect(mockedApi.updateSettings).toHaveBeenCalledWith({ flagship_agent: 'gaiacpp' }), { timeout: 3000 });
        await waitFor(() => expect(screen.getByRole('radio', { name: /gaiacpp/ })).toHaveAttribute('aria-checked', 'true'));
        expect(screen.queryByRole('progressbar')).toBeNull();
        expect(screen.queryByRole('button', { name: 'Download gaiacpp' })).toBeNull();
    });

    it('a failed download says so in view, keeps the agent, and retries', async () => {
        mockedApi.startAgentDownload.mockResolvedValueOnce(job({ state: 'failed', error: 'Checksum mismatch for gaiacpp-win32-x64.' }));
        render(<AgentChoice inSettings />);
        fireEvent.click(await download());
        const alert = await screen.findByRole('alert');
        expect(alert).toHaveTextContent("Fast and light didn't download.");
        expect(alert).toHaveTextContent('Full-featured stays the agent.');
        expect(alert).toBeVisible();
        expect(screen.getByRole('radio', { name: /gaiapy/ })).toHaveAttribute('aria-checked', 'true');
        expect(mockedApi.updateSettings).not.toHaveBeenCalled();
        expect(screen.queryByRole('button', { name: 'Download gaiacpp' })).toBeNull();

        mockedApi.startAgentDownload.mockResolvedValueOnce(job({ bytes_done: 1_000_000 }));
        mockedApi.getAgentDownload.mockResolvedValue(job({ bytes_done: 1_000_000 }));
        await act(async () => { fireEvent.click(within(alert).getByRole('button', { name: /Retry/ })); });
        expect(mockedApi.startAgentDownload).toHaveBeenCalledTimes(2);
        expect(await screen.findByRole('progressbar', { name: /gaiacpp/ })).toBeVisible();
    });

    it('a failed download names both agents by their chosen-language names, never gaiacpp or gaiapy', async () => {
        mockedApi.startAgentDownload.mockResolvedValueOnce(job({ state: 'failed', error: 'Checksum mismatch.' }));
        render(<AgentChoice inSettings />);
        fireEvent.click(await download());
        await screen.findByRole('alert');
        act(() => { useChatStore.setState({ locale: 'ar' }); });
        const alert = await screen.findByRole('alert');
        const text = stripIsolates(alert.textContent ?? '');
        expect(text).toContain('لم يكتمل تنزيل سريع وخفيف');
        expect(text).toContain('يبقى كامل الميزات هو الوكيل');
        expect(text).not.toContain('gaiapy');
    });

    it('a download the server forgot (it restarted) is a failure with Retry, not a vanished row', async () => {
        mockedApi.startAgentDownload.mockResolvedValue(job({ bytes_done: 2_720_000 }));
        mockedApi.getAgentDownload.mockResolvedValue({ state: 'idle', bytes_done: 0, bytes_total: null, error: null });
        render(<AgentChoice inSettings />);
        fireEvent.click(await download());
        const alert = await screen.findByRole('alert', {}, { timeout: 3000 });
        expect(alert).toHaveTextContent("Fast and light didn't download.");
        expect(alert).toHaveTextContent('The download stopped because GAIA restarted.');
        expect(within(alert).getByRole('button', { name: /Retry/ })).toBeVisible();
        expect(mockedApi.updateSettings).not.toHaveBeenCalled();
    });

    it('follows a download already running, and does not switch for it', async () => {
        mockedApi.getAgentPrograms.mockResolvedValue({ ...withoutGaiacpp(), download: job({ bytes_done: 2_720_000 }) });
        mockedApi.getAgentDownload.mockResolvedValueOnce(job({ bytes_done: 2_720_000 })).mockResolvedValue(job({ state: 'done', bytes_done: 6_800_000 }));
        render(<AgentChoice inSettings />);
        expect(await screen.findByRole('progressbar', { name: /gaiacpp/ })).toHaveAttribute('aria-valuenow', '40');
        expect(mockedApi.startAgentDownload).not.toHaveBeenCalled();
        mockedApi.getAgentPrograms.mockResolvedValue(AGENT_PROGRAMS);
        await waitFor(() => expect(screen.queryByRole('progressbar')).toBeNull(), { timeout: 4000 });
        await waitFor(() => expect(screen.getByRole('radio', { name: /gaiacpp/ })).not.toHaveAttribute('aria-disabled'));
        expect(mockedApi.updateSettings).not.toHaveBeenCalled();
    });

    it('says, behind the toggle, what Download does', async () => {
        render(<AgentChoice inSettings />);
        await radio(/gaiacpp/);
        fireEvent.click(screen.getByRole('button', { name: 'Compare the two' }));
        expect(screen.getByText("Download gets it first; GAIA switches to it once it's in.")).toBeVisible();
        expect(screen.getByText('A switch applies from the next message in every chat.')).toBeVisible();
    });
});

describe('AgentChoice in setup: a pick is held for Continue', () => {
    it('gaiacpp not on this PC: held with "download", nothing downloads or saves here', async () => {
        mockedApi.getAgentPrograms.mockResolvedValue(withoutGaiacpp());
        const onPending = vi.fn();
        const { rerender } = render(<AgentChoice onPending={onPending} />);
        const cpp = await radio(/gaiacpp/);
        expect(cpp).not.toHaveAttribute('aria-disabled');
        expect(screen.queryByRole('button', { name: /Download/ })).toBeNull();
        fireEvent.click(cpp);
        expect(onPending).toHaveBeenCalledWith({ id: 'gaiacpp', download: true, current: 'gaiapy', sizeBytes: 6_800_000 });
        expect(mockedApi.startAgentDownload).not.toHaveBeenCalled();
        expect(mockedApi.updateSettings).not.toHaveBeenCalled();
        rerender(<AgentChoice pending="gaiacpp" onPending={onPending} />);
        expect(screen.getByRole('radio', { name: /gaiacpp/ })).toHaveAttribute('aria-checked', 'true');
        fireEvent.click(screen.getByRole('button', { name: 'Compare the two' }));
        expect(screen.getByText('If you pick it, it downloads first in the Download step; the models follow.')).toBeVisible();
    });

    it('an installed agent is held too, and picking the one in use clears the hold', async () => {
        const onPending = vi.fn();
        render(<AgentChoice onPending={onPending} />);
        fireEvent.click(await radio(/gaiacpp/));
        expect(onPending).toHaveBeenLastCalledWith({ id: 'gaiacpp', download: false, current: 'gaiapy', sizeBytes: 6_800_000 });
        fireEvent.click(screen.getByRole('radio', { name: /gaiapy/ }));
        expect(onPending).toHaveBeenLastCalledWith(null);
        expect(mockedApi.updateSettings).not.toHaveBeenCalled();
    });
});

describe('AgentChoice: a gaiacpp from another GAIA release', () => {
    const OUTDATED = {
        ...AGENT_PROGRAMS,
        programs: [
            AGENT_PROGRAMS.programs[0],
            { ...AGENT_PROGRAMS.programs[1], can_download: true, update_available: true, version: '0.27.0-rc.8', release_version: '0.27.0-rc.10' },
        ],
    };
    const update = () => screen.findByRole('button', { name: 'Update gaiacpp' });

    beforeEach(() => {
        mockedApi.getAgentPrograms.mockResolvedValue(OUTDATED);
    });

    it.each([[true], [false]])('says it is out of date, with both versions, in view (in Settings: %s)', async (inSettings) => {
        render(<AgentChoice inSettings={inSettings} />);
        const cpp = await radio(/gaiacpp/);
        // Update and the sentence under the row say it; the radio is described by that sentence.
        expect(cpp).not.toHaveTextContent('Out of date');
        expect(cpp).toHaveAccessibleDescription(/from another GAIA release/);
        const note = "This PC's gaiacpp is version 0.27.0-rc.8, from another GAIA release; this GAIA's is 0.27.0-rc.10. Update downloads this release's copy.";
        expect(stripIsolates(screen.getByText(/from another GAIA release/).textContent ?? '')).toBe(note);
        expect(screen.getByText(/from another GAIA release/)).toBeVisible();
        expect(await update()).toBeVisible();
    });

    it('still lets the user pick it: an older copy is not blocked', async () => {
        render(<AgentChoice inSettings />);
        const cpp = await radio(/gaiacpp/);
        expect(cpp).not.toHaveAttribute('aria-disabled');
        fireEvent.click(cpp);
        await waitFor(() => expect(mockedApi.updateSettings).toHaveBeenCalledWith({ flagship_agent: 'gaiacpp' }));
        expect(mockedApi.startAgentDownload).not.toHaveBeenCalled();
    });

    it("Update downloads this release's copy and does not switch agents", async () => {
        mockedApi.startAgentDownload.mockResolvedValue(job({ bytes_done: 2_720_000 }));
        mockedApi.getAgentDownload.mockResolvedValue(job({ state: 'done', bytes_done: 6_800_000 }));
        render(<AgentChoice inSettings />);
        fireEvent.click(await update());
        expect(mockedApi.startAgentDownload).toHaveBeenCalledTimes(1);
        await screen.findByRole('progressbar', { name: /gaiacpp/ });

        mockedApi.getAgentPrograms.mockResolvedValue(AGENT_PROGRAMS);
        await waitFor(() => expect(screen.queryByText(/from another GAIA release/)).toBeNull(), { timeout: 3000 });
        expect(screen.queryByRole('button', { name: 'Update gaiacpp' })).toBeNull();
        expect(mockedApi.updateSettings).not.toHaveBeenCalled();
        expect(screen.getByRole('radio', { name: /gaiapy/ })).toHaveAttribute('aria-checked', 'true');
    });

    it('says so without versions when the copy could not say its own', async () => {
        mockedApi.getAgentPrograms.mockResolvedValue({
            ...OUTDATED, programs: [OUTDATED.programs[0], { ...OUTDATED.programs[1], version: null }],
        });
        render(<AgentChoice inSettings />);
        await radio(/gaiacpp/);
        expect(screen.getByText(/from another GAIA release/)).toHaveTextContent("gaiacpp is from another GAIA release. Update downloads this release's copy.");
    });

    it('shows nothing for a copy that matches, or one this release cannot replace', async () => {
        mockedApi.getAgentPrograms.mockResolvedValue({
            ...OUTDATED, programs: [OUTDATED.programs[0], { ...OUTDATED.programs[1], can_download: false, update_available: false }],
        });
        render(<AgentChoice inSettings />);
        const cpp = await radio(/gaiacpp/);
        expect(cpp).not.toHaveTextContent('Out of date');
        expect(screen.queryByRole('button', { name: 'Update gaiacpp' })).toBeNull();
    });
});
