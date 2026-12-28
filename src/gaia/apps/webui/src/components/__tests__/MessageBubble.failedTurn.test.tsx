// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { MessageBubble } from '../MessageBubble';
import * as api from '../../services/api';
import { useModelStore } from '../../stores/modelStore';
import { SETTINGS } from '../../test/setupApiMocks';
import { useChatStore } from '../../stores/chatStore';
import { describeFailedTurn, retryWontHelp } from '../../utils/failedTurn';
import type { AgentStep, Message } from '../../types';
import { stripIsolates } from '../../i18n/registry';
import { translator } from '../../i18n/translator';

vi.mock('../../services/api');

const baseMessage: Message = {
    id: 1, session_id: 's', role: 'assistant', content: '',
    created_at: '2026-07-16T00:00:00.000Z', rag_sources: null,
};
const errorStep = (detail: string): AgentStep => (
    { id: 1, type: 'error', label: 'Error', detail, active: false, success: false, timestamp: 1 }
);
const renderFailed = (content: string, props: Partial<Parameters<typeof MessageBubble>[0]> = {}) =>
    render(<MessageBubble message={{ ...baseMessage, content }} agentSteps={[errorStep(content)]} {...props} />);

describe('a provider refusal saved with the failed turn', () => {
    const stats = { model: 'fireworks.gpt-oss-120b', input_tokens: 0, output_tokens: 0, time_to_first_token: 0 };
    const id = 'GF-20261207-102853-eaee';
    const content = "Fireworks AI doesn't offer gpt-oss-120b any more. Pick another model from the model menu next to the Send button."
        + "\n\nThe earlier edits were kept.\n\nA problem report for this was saved on this PC as " + id + "; nothing was sent anywhere.";
    afterEach(() => useChatStore.setState({ locale: 'en' }));

    it.each(['en', 'de', 'es-419', 'pt-BR', 'ar'] as const)('translates all three reasons and the report in %s', (locale) => {
        useChatStore.setState({ locale });
        const t = translator(locale);
        for (const [failure, key] of [
            ['provider_model_missing', 'failedTurn.providerMissing'],
            ['provider_refused', 'failedTurn.providerRefused'],
            ['provider_rate_limited', 'failedTurn.providerRate'],
        ] as const) {
            const { container, unmount } = render(<MessageBubble message={{ ...baseMessage, failed: true, stats, failure, content }} />);
            const text = stripIsolates(container.querySelector('.msg-failed-lead')!.textContent!);
            expect(text).toContain(stripIsolates(t(key, { provider: 'Fireworks AI', model: 'gpt-oss-120b' })));
            expect(text).toContain('The earlier edits were kept.');
            expect(text).toContain(stripIsolates(t('chatError.savedReport', { id })));
            expect(text).not.toContain('the Send button');
            expect(container.textContent?.includes(t('failedTurn.modelUnavailable.title'))).toBe(failure === 'provider_model_missing');
            unmount();
        }
    });

    it('never translates an answer quoting the same words, or invents a provider from a missing id', () => {
        useChatStore.setState({ locale: 'de' });
        for (const extra of [{ failed: false, stats }, { failed: true }]) {
            const { container, unmount } = render(<MessageBubble message={{ ...baseMessage, content, failure: 'provider_model_missing', ...extra }} />);
            expect(container.textContent).toContain("Fireworks AI doesn't offer");
            unmount();
        }
    });
});

const RAW = "Failed to start the query run: Failed to preload Lemonade model 'no-such-model-xyz-123' with ctx_size=65536 "
    + "on idle server at http://localhost:64679/api/v1: Failed to auto-download 'no-such-model-xyz-123': Download failed: "
    + 'When registering a new model, the model name must include the `user` namespace, for example `user.Phi-4-Mini-GGUF`. '
    + 'Received: no-such-model-xyz-123\nTo recover manually: stop the running server, then restart it (GAIA starts its '
    + 'Lemonade Server when it needs it. To start it now, run: gaia lemonade embedded start) and re-run your GAIA command.';

const WORDED = 'There is no model called `no-such-model-xyz-123` to download: the model server doesn\'t list it. Check the '
    + 'name for a typo. Pick another model from the model menu next to the Send button. If you typed this model ID yourself, '
    + 'clear it under Settings > Advanced > Custom model ID.';

afterEach(() => {
    useChatStore.setState({ settingsSection: null, settingsProvider: null, settingsJump: null });
});

describe('a turn that failed on a model the server does not have', () => {
    it('is headed with the cause, in plain words, with the server error under Details', () => {
        const { container } = renderFailed(RAW);
        expect(screen.getByText("This model isn't available")).toBeInTheDocument();
        expect(screen.queryByText('Something went wrong')).toBeNull();
        expect(container.querySelector('.msg-failed-lead')?.textContent).toContain('Choose another model');
        const details = container.querySelector('details.msg-failed-details') as HTMLDetailsElement;
        expect(details.open).toBe(false);
        expect(details.textContent).toContain('must include the');
        // Outside Details nothing tells the user to run a command.
        const outside = container.cloneNode(true) as HTMLElement;
        outside.querySelector('details')?.remove();
        expect(outside.textContent).not.toMatch(/gaia lemonade|re-run your/);
    });

    it('keeps a named provider remedy next to the model picker', () => {
        const content = 'Reconnect Fireworks AI under Settings > Models > Model provider, or pick another model.';
        render(<MessageBubble message={{ ...baseMessage, content, failed: true, failure: 'model_unavailable' }} />);
        expect(screen.getByRole('button', { name: 'Choose a model' })).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Open Settings › Model provider' }));
        expect(useChatStore.getState().settingsSection).toBe('model');
    });

    it('shows the server\'s plain sentence as written, with a button for each tab it names', () => {
        const { container } = renderFailed(WORDED);
        expect(screen.getByText("This model isn't available")).toBeInTheDocument();
        expect(container.querySelector('details.msg-failed-details')).toBeNull();
        expect(container.textContent).toContain('Check the name for a typo');
        expect(screen.getByRole('button', { name: 'Choose a model' })).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Open Settings › Advanced' }));
        expect(useChatStore.getState().settingsSection).toBe('advanced');
    });

    it('reads the tab by its new name and its old one', () => {
        expect(describeFailedTurn('Pick a smaller model in Settings › Agent & model.').sections).toEqual(['model']);
        expect(describeFailedTurn('Pick a smaller model in Settings > Models > Model provider.').sections).toEqual(['model']);
        expect(describeFailedTurn('Pick a smaller model in Settings › Models › Model provider.').sections).toEqual(['model']);
        expect(describeFailedTurn('Unpin it in Settings → General → Updates.').sections).toEqual(['general']);
    });

    it('lands on the setting the sentence names, with no way "back" to a Settings tab it never came from', () => {
        renderFailed(WORDED);
        fireEvent.click(screen.getByRole('button', { name: 'Open Settings › Advanced' }));
        expect(useChatStore.getState().settingsJump).toEqual({ section: 'advanced', target: '[data-settings-target="custom-model"]' });
    });

});

describe('links from a failed turn to desktop browser settings', () => {
    afterEach(() => { vi.unstubAllGlobals(); });
    const message = 'Check Settings › Abilities › Browser or Settings › Advanced.';

    it('keeps the failure and other actions on the web', () => {
        renderFailed(message);
        expect(screen.queryByRole('button', { name: 'Open Settings › Browser' })).toBeNull();
        expect(screen.getByRole('button', { name: 'Open Settings › Advanced' })).toBeInTheDocument();
    });

    it('opens the Browser page when the desktop browser pane is available', () => {
        vi.stubGlobal('gaiaBrowserPane', {});
        renderFailed(message);
        fireEvent.click(screen.getByRole('button', { name: 'Open Settings › Browser' }));
        expect(useChatStore.getState().settingsSection).toBe('browser');
    });
});

describe('describeFailedTurn', () => {
    it('keeps a plain failure as the answer', () => {
        const memory = 'Not enough free memory to load Gemma-4-E4B-it-GGUF with a 32,768-token window: needs about 7.8 GB '
            + 'and only 6.0 GB is free. Close apps that use a lot of memory, then try again.';
        expect(describeFailedTurn(memory)).toEqual({ kind: 'unknown', raw: false, sections: [], targets: {} });
        expect(describeFailedTurn(`Failed to start the query run: ${memory}`).raw).toBe(false);
    });

    it('does not call an assistant that failed to load a model problem', () => {
        for (const text of [
            "GAIA's assistant failed to load: the package is missing. Open Settings > Models > Setup and press Run setup again, then try again.",
            "I couldn't load the agent for this chat.",
        ]) {
            expect(describeFailedTurn(text).kind).toBe('unknown');
            expect(describeFailedTurn(text).sections).not.toContain('model');
        }
        expect(describeFailedTurn("The model `x` couldn't load: out of memory.").kind).toBe('modelLoad');
    });

    it('finds a tab by the label it shows, including one that differs from its id', () => {
        const text = 'Turn it on under Settings > Models > Read aloud, then check Settings > Abilities > Automations and Settings > General.';
        expect(describeFailedTurn(text).sections).toEqual(['voice', 'automations', 'general']);
    });

    it('finds the Developer tab, where dynamic tools now live', () => {
        expect(describeFailedTurn('Turn it off under Settings › Advanced › Dynamic tools.').sections).toEqual(['developer']);
    });

    it('puts an exception dump under Details', () => {
        expect(describeFailedTurn('RuntimeError: boom').raw).toBe(true);
        expect(describeFailedTurn('RuntimeError: boom').kind).toBe('unknown');
    });

    it('does not hide a long answer that only mentions a command', () => {
        const answer = `${'Here is how the tool works. '.repeat(80)}Then run: gaia chat`;
        expect(describeFailedTurn(answer).raw).toBe(false);
    });
});

describe('a turn that failed because the memory file is damaged', () => {
    const SAID = "GAIA's memory file is damaged: C:\\Users\\you\\.gaia\\memory.db. Nothing was changed. "
        + 'Open Memory and press Repair memory to set it aside and keep the memories that can still be read.';
    afterEach(() => useChatStore.setState({ locale: 'en', showMemoryDashboard: false }));

    it('says so in one sentence and opens Memory, where the repair is', () => {
        const { container } = renderFailed(SAID, { onTryAgain: () => {} });
        expect(screen.getByText("GAIA's memory file is damaged")).toBeInTheDocument();
        expect(screen.queryByText('Something went wrong')).toBeNull();
        expect(container.querySelector('.msg-failed-lead')?.textContent).toContain('press Repair memory');
        expect((container.querySelector('details.msg-failed-details') as HTMLDetailsElement).open).toBe(false);
        expect(screen.queryByRole('button', { name: 'Model server log' })).toBeNull();
        expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument();

        fireEvent.click(screen.getByRole('button', { name: 'Open Memory' }));
        expect(useChatStore.getState().showMemoryDashboard).toBe(true);
    });

    it('reads in the UI language', () => {
        useChatStore.setState({ locale: 'de' });
        const { container } = renderFailed(SAID);
        expect(container.querySelector('.error-banner')?.textContent).toContain('beschädigt');
        expect(container.querySelector('.msg-failed-lead')?.textContent).toContain('Erinnerungen reparieren');
    });

    it('is not claimed for an answer about memory', () => {
        expect(describeFailedTurn('The memory module in your server is damaged.').kind).toBe('unknown');
    });
});

describe('a failure on a local model that its server log cannot explain', () => {
    const DAMAGED = "GAIA's memory file is damaged: C:\\Users\\you\\.gaia\\memory.db. Nothing was changed. "
        + 'Open Memory and press Repair memory to set it aside and keep the memories that can still be read.';
    const FULL = "The disk is full (C:), so GAIA couldn't save this; free some space on it and you can carry on.";
    const local = { model: { remote: false } } as Message['turnSummary'];
    const buttons = (container: HTMLElement) => [...container.querySelectorAll('.msg-try-again')].map((b) => b.textContent);
    const renderLocal = (content: string, failure?: string) => render(
        <MessageBubble message={{ ...baseMessage, content, failed: true, failure, turnSummary: local }} onTryAgain={() => {}} />,
    ).container;
    afterEach(() => useChatStore.setState({ locale: 'en' }));

    it('offers Try again alone when the disk is full, also in another language', () => {
        const english = renderLocal(FULL, 'disk_full');
        expect(buttons(english)).toEqual(['Try again']);
        expect(english.textContent).toContain(FULL);
        useChatStore.setState({ locale: 'de' });
        const said = 'Der Datenträger ist voll (C:), daher konnte GAIA das nicht speichern.';
        expect(buttons(renderLocal(said, 'disk_full'))).toEqual(['Erneut versuchen']);
    });

    it('offers Try again and Open Memory when the memory file is damaged', () => {
        const container = renderLocal(DAMAGED);
        expect(buttons(container)).toEqual(['Try again', 'Open Memory']);
        expect(container.textContent).toContain("GAIA's memory file is damaged");
        expect(container.textContent).not.toContain('The disk is full');
    });

    it('still offers the server log for a model failure', () => {
        expect(buttons(renderLocal('Something odd happened.'))).toContain('Model server log');
    });
});

describe('a turn that failed because the model server is down', () => {
    afterEach(() => useChatStore.setState({ locale: 'en' }));

    it('reads in the UI language, in the card and its error step', () => {
        const english = "The model server isn't answering, so GAIA can't reply yet. It normally starts again on its own, "
            + 'so send your message again in a moment. If it keeps happening, open Settings > Models > Setup and press Run setup again.';
        useChatStore.setState({ locale: 'ar' });
        const { container } = render(
            <MessageBubble message={{ ...baseMessage, content: english, failed: true }} agentSteps={[errorStep(english)]} />,
        );
        expect(container.textContent).toContain('خادم النماذج لا يستجيب، لذلك لا يستطيع GAIA الرد بعد.');
        // Arabic glosses a label with its English in brackets, so the sentence is only ever that gloss.
        expect(container.textContent).toContain(`(${english})`);
        expect(container.textContent?.split("isn't answering").length).toBe(2);
    });

    it('words a model-server-down reply in the UI language, address and note kept', () => {
        const reply = 'The model call failed at step 1, so this request is unfinished. '
            + "The local model server at 127.0.0.1:13305 isn't answering, so the message never reached Fireworks AI."
            + '\n\nNothing had run yet.\n\nStart the model server, then send the message again.'
            + '\n\nA problem report for this was saved on this PC as GF-123; nothing was sent anywhere.';
        useChatStore.setState({ locale: 'ar' });
        const { container } = render(
            <MessageBubble message={{ ...baseMessage, content: reply, failed: true, failure: 'model_server_down' }} />,
        );
        const text = stripIsolates(container.textContent ?? '');
        expect(text).toContain('فشل استدعاء النموذج عند الخطوة 1، لذلك هذا الطلب غير مكتمل.');
        expect(text).toContain('خادم النماذج المحلي على 127.0.0.1:13305 لا يستجيب');
        expect(container.textContent).toContain('\u2068127.0.0.1:13305\u2069');
        expect(text).toContain('لم يعمل شيء بعد.');
        expect(text).toContain('A problem report for this was saved on this PC as GF-123; nothing was sent anywhere.');
    });

    it('keeps the backend reply word for word in English', () => {
        const reply = "The local model server at 127.0.0.1:13305 isn't answering. "
            + 'Start the model server, then send the message again.';
        const { container } = render(
            <MessageBubble message={{ ...baseMessage, content: reply, failed: true, failure: 'model_server_down' }} />,
        );
        expect(container.textContent).toContain(reply);
    });

    it('leaves the same reply as sent when no cause names the server down', () => {
        const reply = "The local model server at 127.0.0.1:13305 isn't answering. "
            + 'Start the model server, then send the message again.';
        useChatStore.setState({ locale: 'ar' });
        const { container } = render(
            <MessageBubble message={{ ...baseMessage, content: reply, failed: true }} />,
        );
        expect(container.textContent).not.toContain('خادم النماذج المحلي على');
        expect(container.textContent).toContain(reply);
    });
});

describe('retryWontHelp', () => {
    it('recognises a model that cannot be reached by asking again', () => {
        expect(retryWontHelp("`fireworks.nope` isn't available on Fireworks AI (HTTP 404): it isn't deployed there. Trying again won't help.")).toBe(true);
        expect(retryWontHelp(WORDED)).toBe(true);
        expect(retryWontHelp('Model \'nope\' was not found.')).toBe(true);
        expect(retryWontHelp("Fireworks AI doesn't offer gpt-oss-120b any more. Pick another model from the model menu next to the Send button.")).toBe(true);
        expect(retryWontHelp("Fireworks AI refused this request for flux-pro: your account may not have access to it, or its content filter blocked the message. Resending it is refused again; reword the message if it may have been filtered.")).toBe(true);
        expect(describeFailedTurn("Fireworks AI doesn't offer gpt-oss-120b any more.").kind).toBe('modelUnavailable');
    });

    it('keeps Try again for a fixable failure, whose fix is named in its text', () => {
        expect(retryWontHelp("Sending the message again won't help until it is repaired.")).toBe(false);
        expect(retryWontHelp("Your cloud provider refused the request: the account may be out of credit. Retrying won't help, check billing in the provider's console, then send the message again.")).toBe(false);
        expect(retryWontHelp('Cloud authentication or access was denied (HTTP 401): check the key configured as LEMONADE_API_KEY in Settings.')).toBe(false);
    });

    it('keeps Try again for a transient failure, including after partial output', () => {
        expect(retryWontHelp('The model service is busy (HTTP 429). Send the message again once the service is back.')).toBe(false);
        expect(retryWontHelp('Fireworks AI is over its rate limit for gpt-oss-120b, so try again shortly.')).toBe(false);
        expect(retryWontHelp('Here is a partial answer.\n\nThe model stopped responding at step 2, so this request is unfinished. Send the message again once the service is back.')).toBe(false);
        expect(retryWontHelp('Not enough free memory to load Gemma-4-E4B-it-GGUF with a 32,768-token window: needs about 7.8 GB and only 6.0 GB is free. Close apps that use a lot of memory, then try again.')).toBe(false);
    });
});

describe('clearing the custom ID of a failed model', () => {
    const id = 'fireworks.no-such-model';
    const active = { model: id, label: id, provider: 'fireworks', remote: true, is_default: false, is_custom: true } as const;
    const stats = { model: id, input_tokens: 0, output_tokens: 0, time_to_first_token: 0 };
    const failed: Message = { ...baseMessage, content: WORDED, stats, failed: true, failure: 'model_unavailable' };
    const clear = () => screen.queryByRole('button', { name: 'Clear custom model ID' });
    const restored = { ...active, model: 'fireworks.picked', is_custom: false };

    afterEach(() => {
        useModelStore.setState({ active: null, queued: null });
        vi.clearAllMocks();
    });

    it('clears only on request, locks the button during the save and refreshes the picker and chats', async () => {
        useModelStore.setState({ active });
        let finish!: () => void;
        vi.mocked(api.updateSettings).mockReturnValueOnce(new Promise(resolve => { finish = () => resolve(SETTINGS); }));
        vi.mocked(api.getActiveModel).mockResolvedValueOnce(restored);
        vi.mocked(api.listSessions).mockResolvedValueOnce({ sessions: [], total: 0 });
        render(<MessageBubble message={{ ...failed, failure: 'provider_model_missing' }} canClearCustomModel />);
        expect(api.updateSettings).not.toHaveBeenCalled();
        act(() => {
            fireEvent.click(clear()!);
            fireEvent.click(clear()!);
        });
        expect(clear()).toBeDisabled();
        expect(api.updateSettings).toHaveBeenCalledExactlyOnceWith({ custom_model: '', expected_custom_model: id });
        await act(async () => finish());
        expect(screen.getByText('Custom model ID cleared.')).toBeVisible();
        expect(clear()).toBeNull();
        expect(useModelStore.getState().active?.model).toBe(restored.model);
        expect(api.listSessions).toHaveBeenCalledOnce();
        expect(api.selectModel).not.toHaveBeenCalled();
    });

    it('never clears another selection, an old row, an unidentified failure or a rate limit', () => {
        useModelStore.setState({ active });
        const { rerender } = render(<MessageBubble message={failed} />);
        expect(clear()).toBeNull();
        for (const message of [{ ...failed, stats: undefined }, { ...failed, failure: 'provider_rate_limited' }]) {
            rerender(<MessageBubble message={message} canClearCustomModel />);
            expect(clear()).toBeNull();
        }
        rerender(<MessageBubble message={failed} canClearCustomModel />);
        expect(clear()).toBeVisible();
        act(() => useModelStore.setState({ queued: 'fireworks.next' }));
        expect(clear()).toBeNull();
        act(() => useModelStore.setState({ queued: null, active: { ...active, is_custom: false } }));
        expect(clear()).toBeNull();
        act(() => useModelStore.setState({ active: { ...active, model: id.toUpperCase() } }));
        expect(clear()).toBeNull();
        expect(api.updateSettings).not.toHaveBeenCalled();
    });

    it('reports a refused save and leaves the button usable', async () => {
        useModelStore.setState({ active });
        vi.mocked(api.updateSettings).mockRejectedValueOnce(new Error('Disk full'));
        render(<MessageBubble message={failed} canClearCustomModel />);
        fireEvent.click(clear()!);
        expect(await screen.findByText(/Disk full/)).toBeVisible();
        expect(clear()).toBeEnabled();
        expect(useModelStore.getState().active).toEqual(active);
        expect(api.listSessions).not.toHaveBeenCalled();
    });

    it('asks for a pick when clearing would keep the broken model', async () => {
        useModelStore.setState({ active });
        vi.mocked(api.updateSettings).mockRejectedValueOnce(Object.assign(new api.ApiError('', 409, '', null), { reason: 'custom_model_needs_pick' }));
        render(<MessageBubble message={failed} canClearCustomModel />);
        fireEvent.click(clear()!);
        expect(await screen.findByText(/Choose another model first/)).toBeVisible();
        expect(screen.queryByText('Custom model ID cleared.')).toBeNull();
        expect(screen.getByRole('button', { name: 'Choose a model' })).toBeEnabled();
        expect(useModelStore.getState().active).toEqual(active);
        expect(api.listSessions).not.toHaveBeenCalled();
    });

    it('refreshes a stale override without retrying a write', async () => {
        useModelStore.setState({ active });
        vi.mocked(api.updateSettings).mockRejectedValueOnce(Object.assign(new api.ApiError('', 409, '', null), { reason: 'custom_model_changed' }));
        vi.mocked(api.getActiveModel).mockResolvedValueOnce(restored);
        vi.mocked(api.listSessions).mockResolvedValueOnce({ sessions: [], total: 0 });
        render(<MessageBubble message={failed} canClearCustomModel />);
        fireEvent.click(clear()!);
        expect(await screen.findByText(/custom model ID has changed/i)).toBeVisible();
        await waitFor(() => expect(clear()).toBeNull());
        expect(api.updateSettings).toHaveBeenCalledOnce();
        expect(useModelStore.getState().active?.model).toBe(restored.model);
    });
});
