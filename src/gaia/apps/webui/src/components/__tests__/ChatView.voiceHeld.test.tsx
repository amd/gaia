// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * In voice mode, what the user says while GAIA works waits until she is done,
 * then goes as the next message: the real chat view, store and voice controller,
 * with only the network and the recognizer faked.
 */

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ChatView } from '../ChatView';
import { useChatStore } from '../../stores/chatStore';
import { useVoiceStore } from '../../stores/voiceStore';
import { useNotificationStore } from '../../stores/notificationStore';
import { closeVoice } from '../../voice/controller';
import type { ServerEvent } from '../../voice/protocol';
import type { Session, StreamEvent, SystemStatus } from '../../types';
import * as api from '../../services/api';

const fx = vi.hoisted(() => ({ sockets: [] as Array<Record<string, any>> }));

vi.mock('../../services/api');
vi.mock('../../voice/socket', () => ({
    VoiceSocket: vi.fn(function (this: Record<string, unknown>, purpose: string, language: string, handlers: unknown) {
        const s = {
            purpose, language, handlers,
            speak: vi.fn(), speakQuestion: vi.fn(), speakEnd: vi.fn(), commit: vi.fn(), close: vi.fn(),
            sendAudio: vi.fn(), expect: vi.fn(), playback: vi.fn(), interrupt: vi.fn(),
        };
        fx.sockets.push(s);
        return s;
    }),
}));
vi.mock('../../voice/audio', async (orig) => ({
    ...(await orig<typeof import('../../voice/audio')>()),
    micSupported: () => true,
    createVoiceContext: () => ({ resume: vi.fn(async () => undefined), close: vi.fn(async () => undefined) }),
    MicCapture: vi.fn(function () {
        return { start: vi.fn(async () => undefined), pause: vi.fn(), resume: vi.fn(), stop: vi.fn(), level: () => 0 };
    }),
    SpeechPlayer: vi.fn(function () {
        return {
            pushed: 0, played: 0, playing: false, onIdle: () => {},
            push: vi.fn(), end: vi.fn(), close: vi.fn(), level: () => 0, flush: vi.fn(), duck: vi.fn(), setVolume: vi.fn(),
        };
    }),
}));
vi.mock('../../services/voiceApi', () => ({
    getVoiceStatus: vi.fn(async () => ({
        ready: true, error: null, error_code: null, language: 'en', asr_model: 'Moonshine-Tiny-Streaming', tts_model: 'kokoro-v1',
        speaks: true, models: [], turn_taking: 'hands_free', silence_ms: 500, status_updates: true, captions: true,
        wake_word: false, volume: 100, chime: true,
    })),
    downloadVoiceModel: vi.fn(),
    getVoiceSettings: vi.fn(async () => ({
        language: null, asr_model: 'auto', turn_taking: 'hands_free', silence_ms: 500, status_updates: true,
        captions: true, wake_word: false, volume: 100,
    })),
    updateVoiceSettings: vi.fn(async () => ({})),
}));
vi.mock('../../services/speechApi', () => ({
    getSpeechSettings: vi.fn(async () => ({ voice: 'af_bella', speed: 100, auto: false, min_speed: 50, max_speed: 200, voices: [] })),
    updateSpeechSettings: vi.fn(async () => ({})),
}));

const mockedApi = vi.mocked(api);

const SESSION: Session = {
    id: 'session-1', title: 'Garden', created_at: '2026-06-10T00:00:00Z', updated_at: '2026-06-10T00:00:00Z',
    model: 'qwen', system_prompt: null, message_count: 0, document_ids: [], agent_type: 'gaia',
};
const READY = { lemonade_running: true, initialized: true, init_state: 'ready', init_tasks: [] } as unknown as SystemStatus;
const FIRST = 'Please read the garden list file in my documents folder.';
const HELD = 'What should I do first?';

let streams: Array<{ message: string; callbacks: api.StreamCallbacks }> = [];

const serve = (event: ServerEvent) => act(() => {
    (fx.sockets[fx.sockets.length - 1].handlers as { onEvent: (e: ServerEvent) => void }).onEvent(event);
});
const sent = () => streams.map((s) => s.message);
const finish = (index: number, event: Partial<StreamEvent> = {}) => act(async () => {
    streams[index].callbacks.onDone({ type: 'done', message_id: 10 + index, content: '<spoken>Here it is.</spoken> The list.', ...event } as StreamEvent);
});

async function openVoiceMode() {
    render(<ChatView sessionId={SESSION.id} />);
    const button = await screen.findByRole('button', { name: 'Voice mode' });
    await waitFor(() => expect(button).not.toBeDisabled());
    fireEvent.click(button);
    await waitFor(() => expect(fx.sockets).toHaveLength(1));
    serve({ type: 'ready', speech: true });
    expect(useVoiceStore.getState().phase).toBe('listening');
}

/** The first request goes out, and the second sentence arrives while GAIA works on it. */
async function speakDuringTurn(second: string) {
    serve({ type: 'final', text: FIRST });
    await waitFor(() => expect(sent()).toEqual([FIRST]));
    serve({ type: 'final', text: second });
    expect(sent()).toEqual([FIRST]);
}

beforeEach(() => {
    vi.clearAllMocks();
    fx.sockets.length = 0;
    streams = [];
    mockedApi.getMessages.mockResolvedValue({ messages: [], total: 0 });
    mockedApi.getMessageCount.mockResolvedValue(0);
    mockedApi.getActiveRuns.mockResolvedValue({ session_ids: [], queued: [], awaiting_user: {} });
    mockedApi.getContextUsage.mockResolvedValue({ available: false, reason: 'No answer yet.' });
    mockedApi.getPermissions.mockResolvedValue({ session_id: 'session', mode: 'ask', grants: [] });
    mockedApi.listDocuments.mockResolvedValue({ documents: [], total: 0, total_size_bytes: 0, total_chunks: 0 });
    mockedApi.getSystemStatus.mockResolvedValue(READY);
    mockedApi.cancelStream.mockResolvedValue(undefined as never);
    mockedApi.sendMessageStream.mockImplementation((_sid, message, cbs) => {
        streams.push({ message, callbacks: cbs as api.StreamCallbacks });
        return new AbortController();
    });
    Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: vi.fn() });
    useChatStore.setState({
        sessions: [SESSION], currentSessionId: SESSION.id, messages: [], documents: [],
        isStreaming: false, streamingContent: '', agentSteps: [], cards: [], isLoadingMessages: false,
        pendingPrompt: null, systemStatus: READY, backendConnected: true, awaitingStatus: false,
        messageQueues: {}, pendingDeleteIds: [], runningSessionIds: [], locale: 'en',
    });
});

afterEach(() => act(() => closeVoice()));

describe('voice mode: a sentence said while GAIA works', () => {
    it('is sent once, as the next message, when her turn ends', async () => {
        await openVoiceMode();
        await speakDuringTurn(HELD);

        await finish(0);

        await waitFor(() => expect(sent()).toEqual([FIRST, HELD]));
        expect(mockedApi.sendMessageStream.mock.calls[1][7]).toBe('voice');
        expect(useVoiceStore.getState().turnRunning).toBe(true);
        expect(useVoiceStore.getState().log.some((r) => r.kind === 'note')).toBe(false);

        await finish(1);
        await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
        expect(sent()).toEqual([FIRST, HELD]);
        expect(useVoiceStore.getState().turnRunning).toBe(false);
    });

    it('follows "stop" with what came after it, once the work is cancelled', async () => {
        await openVoiceMode();
        await speakDuringTurn('Wait, read the shopping list instead.');
        await waitFor(() => expect(mockedApi.cancelStream).toHaveBeenCalled());

        await finish(0, { cancelled: true, message_id: undefined, content: '' });

        await waitFor(() => expect(sent()).toEqual([FIRST, 'read the shopping list instead.']));
    });

    it('is dropped when the user leaves voice mode before she is done', async () => {
        await openVoiceMode();
        await speakDuringTurn(HELD);

        act(() => closeVoice());
        await finish(0);
        await act(async () => { await new Promise((r) => setTimeout(r, 0)); });

        expect(sent()).toEqual([FIRST]);
    });
});

const ask = (extra: object = {}) => act(() => {
    streams[0].callbacks.onAgentEvent({
        type: 'needs_input', request_id: 'req-1', question: 'Which list should I use?',
        options: [{ value: 'garden', label: 'Garden list', description: '' }],
        allow_free_text: true, sensitive: false, ...extra,
    } as unknown as StreamEvent);
});
const voice = () => within(screen.getByRole('dialog', { name: 'Voice mode' }));
// The composer offers no voice button mid-turn, so the screen is reopened through its store.
const reopen = () => act(() => useVoiceStore.setState({ open: true, sessionId: SESSION.id }));
const cards = () => document.querySelectorAll('.render-needs-input');
const voiceCards = () => document.querySelectorAll('.voice-screen .render-needs-input');

async function askDuringVoiceTurn(extra: object = {}) {
    await openVoiceMode();
    serve({ type: 'final', text: FIRST });
    await waitFor(() => expect(sent()).toEqual([FIRST]));
    ask(extra);
}

describe('voice mode: a question GAIA asks mid-turn', () => {
    beforeEach(() => {
        useChatStore.setState({ liveQuestions: {}, questionAnswers: {} });
        mockedApi.respondToInput.mockResolvedValue({ status: 'ok', request_id: 'req-1' });
    });

    it('shows the one answerable card on the voice screen, and sends a picked option once', async () => {
        await askDuringVoiceTurn();
        expect(cards()).toHaveLength(1);

        await act(async () => { fireEvent.click(voice().getByRole('button', { name: 'Garden list' })); });

        expect(mockedApi.respondToInput.mock.calls).toEqual([[SESSION.id, 'req-1', 'garden']]);
        expect(voice().queryByText('Which list should I use?')).toBeNull();

        act(() => closeVoice());
        expect(cards()).toHaveLength(1);
        expect(screen.getByText('You answered: Garden list')).toBeInTheDocument();
    });

    it('takes free text in its own field', async () => {
        await askDuringVoiceTurn({ options: [] });
        fireEvent.change(voice().getByRole('textbox', { name: 'Answer GAIA\'s question' }), { target: { value: 'the shed list' } });
        await act(async () => { fireEvent.click(voice().getByRole('button', { name: 'Send' })); });
        expect(mockedApi.respondToInput.mock.calls).toEqual([[SESSION.id, 'req-1', 'the shed list']]);
    });

    it('hints briefly in its field, and keeps the full name for screen readers', async () => {
        await askDuringVoiceTurn();
        expect(voice().getByRole('textbox', { name: 'Answer GAIA\'s question' })).toHaveAttribute('placeholder', 'Type your answer');
    });

    it('keeps a sensitive answer hidden', async () => {
        await askDuringVoiceTurn({ options: [], sensitive: true });
        const field = document.querySelector('.voice-screen input[type="password"]') as HTMLInputElement;
        fireEvent.change(field, { target: { value: 'hunter2' } });
        await act(async () => { fireEvent.click(voice().getByRole('button', { name: 'Send' })); });
        expect(mockedApi.respondToInput.mock.calls).toEqual([[SESSION.id, 'req-1', 'hunter2']]);
        act(() => closeVoice());
        expect(screen.getByText('You answered (hidden).')).toBeInTheDocument();
    });

    it('drops the card when the question expires, and does not bring it back', async () => {
        await askDuringVoiceTurn();
        act(() => useChatStore.getState().closeQuestion('req-1'));
        expect(voice().queryByText('Which list should I use?')).toBeNull();

        act(() => closeVoice());
        expect(screen.getByText(/no longer waiting for an answer/)).toBeInTheDocument();
        reopen();
        expect(voice().queryByText('Which list should I use?')).toBeNull();
    });

    it('drops the card when the turn stops', async () => {
        await askDuringVoiceTurn();
        await act(async () => { fireEvent.click(voice().getByRole('button', { name: 'Stop' })); });
        expect(voice().queryByText('Which list should I use?')).toBeNull();
    });

    it('shows a question that was already open when voice mode opens', async () => {
        await openVoiceMode();
        serve({ type: 'final', text: FIRST });
        await waitFor(() => expect(sent()).toEqual([FIRST]));
        act(() => closeVoice());
        ask();
        reopen();
        expect(voice().getByRole('button', { name: 'Garden list' })).toBeInTheDocument();
        expect(cards()).toHaveLength(1);
    });

    it('never shows a question from another chat', async () => {
        await askDuringVoiceTurn();
        act(() => useChatStore.setState((s) => ({ liveQuestions: { 'req-1': { ...s.liveQuestions['req-1'], sessionId: 'session-2' } } })));
        expect(voice().queryByText('Which list should I use?')).toBeNull();
    });
});

const box = () => document.querySelector('.composer-input') as HTMLTextAreaElement;
const typeOnCard = (text: string) =>
    fireEvent.change(voice().getByRole('textbox', { name: 'Answer GAIA\'s question' }), { target: { value: text } });

describe('voice mode: an answer left half-typed on the card', () => {
    beforeEach(() => {
        useChatStore.setState({ liveQuestions: {}, questionAnswers: {} });
        localStorage.clear();
        sessionStorage.clear();
    });

    it('moves to the message box when voice mode closes, and is not sent', async () => {
        await askDuringVoiceTurn();
        typeOnCard('the shed');
        act(() => closeVoice());
        expect(box().value).toBe('the shed');
        expect(mockedApi.respondToInput).not.toHaveBeenCalled();
        expect(sent()).toEqual([FIRST]);
    });

    it('is dropped, and never stored, for a hidden question', async () => {
        await askDuringVoiceTurn({ options: [], sensitive: true });
        const field = document.querySelector('.voice-screen input[type="password"]') as HTMLInputElement;
        fireEvent.change(field, { target: { value: 'hunter2' } });
        act(() => closeVoice());
        expect(box().value).toBe('');
        expect(JSON.stringify([{ ...localStorage }, { ...sessionStorage }])).not.toContain('hunter2');
        expect(document.body.innerHTML).not.toContain('hunter2');
    });

    it('is dropped once the question is no longer open', async () => {
        await askDuringVoiceTurn();
        typeOnCard('the shed');
        act(() => useChatStore.getState().closeQuestion('req-1'));
        act(() => closeVoice());
        expect(box().value).toBe('');
    });

    it('never overwrites what is already in the message box', async () => {
        await askDuringVoiceTurn();
        typeOnCard('the shed');
        fireEvent.change(box(), { target: { value: 'my own words' } });
        act(() => closeVoice());
        expect(box().value).toBe('my own words');
    });

    const send = () => act(async () => { fireEvent.click(voice().getByRole('button', { name: 'Send' })); });

    it('stays out of the box while that text is being sent', async () => {
        mockedApi.respondToInput.mockReturnValue(new Promise(() => {}));
        await askDuringVoiceTurn();
        typeOnCard('the shed');
        await send();
        act(() => closeVoice());
        expect(box().value).toBe('');
    });

    it('moves to the box after all when sending failed and the card is still there', async () => {
        mockedApi.respondToInput.mockRejectedValue(new Error('offline'));
        await askDuringVoiceTurn();
        typeOnCard('the shed');
        await send();
        act(() => closeVoice());
        expect(box().value).toBe('the shed');
    });

    it('stays out of the box when sending fails after voice mode has closed', async () => {
        let fail: (err: Error) => void = () => {};
        mockedApi.respondToInput.mockReturnValue(new Promise((_resolve, reject) => { fail = reject; }));
        await askDuringVoiceTurn();
        typeOnCard('the shed');
        await send();
        act(() => closeVoice());
        await act(async () => { fail(new Error('offline')); });
        expect(box().value).toBe('');
        // The card that sent it is gone, so nothing is kept for a later close either.
        reopen();
        act(() => closeVoice());
        expect(box().value).toBe('');
    });

    it('stays out of the box when the question belongs to another chat', async () => {
        await askDuringVoiceTurn();
        typeOnCard('the shed');
        act(() => useChatStore.setState((s) => ({ liveQuestions: { 'req-1': { ...s.liveQuestions['req-1'], sessionId: 'session-2' } } })));
        act(() => closeVoice());
        expect(box().value).toBe('');
    });
});

describe('voice mode: typing on the card holds the reminder back', () => {
    beforeEach(() => {
        useChatStore.setState({ liveQuestions: {}, questionAnswers: {} });
    });
    afterEach(() => { vi.useRealTimers(); });

    const LINE = "I'm still waiting for your answer on screen.";

    it.each([
        ['a text', {}, 'textbox'],
        ['a hidden', { sensitive: true }, 'password'],
    ])('while %s answer sits in the field', async (_, extra, kind) => {
        await openVoiceMode();
        serve({ type: 'final', text: FIRST });
        await waitFor(() => expect(sent()).toEqual([FIRST]));
        vi.useFakeTimers();
        ask({ request_id: `req-typing-${kind}`, timeout_seconds: 300, ...extra });
        const field = document.querySelector('.voice-screen .render-needs-input__free-text-input') as HTMLInputElement;
        fireEvent.change(field, { target: { value: 'half' } });
        await act(() => vi.advanceTimersByTimeAsync(120_000));
        expect(useVoiceStore.getState().log.filter((r) => r.text === LINE)).toHaveLength(0);
        fireEvent.change(field, { target: { value: '' } });
        await act(() => vi.advanceTimersByTimeAsync(40_000));
        expect(useVoiceStore.getState().log.filter((r) => r.text === LINE)).toHaveLength(1);
    });
});

describe('voice mode: the state after a question is answered', () => {
    beforeEach(() => {
        useChatStore.setState({ liveQuestions: {}, questionAnswers: {} });
        useNotificationStore.setState({ notifications: [] });
        mockedApi.respondToInput.mockResolvedValue({ status: 'ok', request_id: 'req-1' });
    });

    const pick = () => act(async () => { fireEvent.click(voice().getByRole('button', { name: 'Garden list' })); });
    const state = () => document.querySelector('.voice-screen .vs-state');

    it('stops waiting as soon as the answer is accepted, and the next event does no harm', async () => {
        await askDuringVoiceTurn();
        expect(state()).toHaveTextContent('Waiting for you');
        await pick();
        expect(state()).toHaveTextContent('Thinking');
        act(() => streams[0].callbacks.onAgentEvent({ type: 'tool_end', success: true } as StreamEvent));
        expect(state()).toHaveTextContent('Thinking');
    });

    it('keeps waiting, with the card, when sending fails', async () => {
        mockedApi.respondToInput.mockRejectedValue(new Error('offline'));
        await askDuringVoiceTurn();
        await pick();
        expect(state()).toHaveTextContent('Waiting for you');
        expect(voice().getByRole('button', { name: 'Garden list' })).toBeInTheDocument();
    });

    it('keeps waiting while a permission is still open', async () => {
        await askDuringVoiceTurn();
        act(() => streams[0].callbacks.onAgentEvent(
            { type: 'permission_request', confirm_id: 'c1', tool: 'run_python', args: {} } as unknown as StreamEvent,
        ));
        // Answered from somewhere else: this screen's card is held behind the permission.
        act(() => { useChatStore.getState().recordAnswer('req-1', 'Garden list'); useChatStore.getState().closeQuestion('req-1'); });
        expect(state()).toHaveTextContent('Waiting for you');
    });

    it('stops waiting when the question expires', async () => {
        await askDuringVoiceTurn({ timeout_seconds: 0.05 });
        expect(state()).toHaveTextContent('Waiting for you');
        await waitFor(() => expect(voiceCards()).toHaveLength(0));
        expect(state()).toHaveTextContent('Thinking');
    });

    it('keeps waiting when a question expires and another is still open', async () => {
        await askDuringVoiceTurn({ timeout_seconds: 0.05 });
        ask({ request_id: 'q2', timeout_seconds: 300 });
        await waitFor(() => expect(voiceCards()).toHaveLength(1));
        expect(state()).toHaveTextContent('Waiting for you');
    });

    it('keeps waiting when a question expires under an open permission', async () => {
        await askDuringVoiceTurn({ timeout_seconds: 0.05 });
        act(() => streams[0].callbacks.onAgentEvent(
            { type: 'permission_request', confirm_id: 'c1', tool: 'run_python', args: {} } as unknown as StreamEvent,
        ));
        await waitFor(() => expect(voice().queryByRole('button', { name: 'Garden list' })).toBeNull());
        expect(state()).toHaveTextContent('Waiting for you');
    });
});

describe('voice mode: the question card layout', () => {
    it('pins the answer row below what scrolls, on the voice screen only', async () => {
        useChatStore.setState({ liveQuestions: {}, questionAnswers: {} });
        await askDuringVoiceTurn();
        const field = voice().getByRole('textbox', { name: 'Answer GAIA\'s question' });
        expect(field.closest('.render-needs-input__foot')).not.toBeNull();
        expect(voice().getByRole('button', { name: 'Garden list' }).closest('.render-needs-input__scroll')).not.toBeNull();
        act(() => closeVoice());
        expect(document.querySelector('.render-needs-input__scroll')).toBeNull();
    });
});

describe('voice mode: the question stays in view in the chat', () => {
    const scroll = () => HTMLElement.prototype.scrollIntoView as ReturnType<typeof vi.fn>;
    const settle = () => act(() => new Promise<void>((resolve) => setTimeout(resolve, 250)));
    const readFurtherUp = () => {
        const list = document.querySelector('.messages-scroll') as HTMLElement;
        Object.defineProperty(list, 'scrollHeight', { configurable: true, value: 2000 });
        Object.defineProperty(list, 'clientHeight', { configurable: true, value: 500 });
        fireEvent.wheel(list, { deltaY: -100 });
    };
    beforeEach(() => {
        useChatStore.setState({ liveQuestions: {}, questionAnswers: {} });
    });

    it('follows to the end when voice mode closes and hands the card back', async () => {
        await askDuringVoiceTurn();
        await settle();
        scroll().mockClear();
        act(() => closeVoice());
        await settle();
        expect(scroll()).toHaveBeenCalled();
    });

    it('follows when the question turns into its note', async () => {
        await askDuringVoiceTurn();
        act(() => closeVoice());
        await settle();
        scroll().mockClear();
        act(() => useChatStore.getState().closeQuestion('req-1'));
        await settle();
        expect(scroll()).toHaveBeenCalled();
    });

    it('leaves someone reading further up where they are', async () => {
        await askDuringVoiceTurn();
        await settle();
        readFurtherUp();
        scroll().mockClear();
        act(() => closeVoice());
        act(() => useChatStore.getState().closeQuestion('req-1'));
        await settle();
        expect(scroll()).not.toHaveBeenCalled();
    });
});

describe('voice mode: a permission card is shown on its own', () => {
    const NEXT = 'GAIA has a question after this';
    const QUESTION_LINE = "I have a question for you on screen.";
    const STILL = "I'm still waiting for your answer on screen.";
    const held = () => document.querySelector('.voice-screen .vs-held') as HTMLElement;
    const field = () => document.querySelector('.voice-screen .render-needs-input__free-text-input') as HTMLInputElement;
    const noted = (line: string) => useVoiceStore.getState().log.filter((r) => r.text === line).length;
    const heard = () => document.querySelector('.vs-heard')?.textContent ?? '';
    const shownLine = () => document.querySelector('.vs-after-line')?.textContent ?? '';
    const event = (data: object) => act(() => streams[0].callbacks.onAgentEvent(data as unknown as StreamEvent));
    const permission = () => event({ type: 'permission_request', confirm_id: 'c1', tool: 'run_python', args: {} });
    const allow = () => event({ type: 'permission_resolved', confirm_id: 'c1', approved: true });
    const pick = () => act(async () => { fireEvent.click(voice().getByRole('button', { name: 'Garden list' })); });
    const state = () => document.querySelector('.voice-screen .vs-state');

    beforeEach(() => {
        useChatStore.setState({ liveQuestions: {}, questionAnswers: {} });
        useNotificationStore.setState({ notifications: [] });
        mockedApi.respondToInput.mockResolvedValue({ status: 'ok', request_id: 'req-1' });
    });
    afterEach(() => { vi.useRealTimers(); });

    it('sets an open question aside, and returns it with its typed text', async () => {
        await askDuringVoiceTurn();
        fireEvent.change(field(), { target: { value: 'the shed li' } });
        permission();
        expect(held()).toHaveAttribute('inert');
        expect(held()).toHaveClass('is-aside');
        allow();
        expect(held()).not.toHaveClass('is-aside');
        await waitFor(() => expect(held()).not.toHaveAttribute('inert'));
        expect(field()).toHaveValue('the shed li');
        expect(state()).toHaveTextContent('Waiting for you');
    });

    it('returns an answer that is still being sent as it was', async () => {
        mockedApi.respondToInput.mockReturnValue(new Promise(() => {}));
        await askDuringVoiceTurn();
        await pick();
        permission();
        allow();
        expect(voice().getByRole('button', { name: 'Garden list' })).toBeDisabled();
    });

    it('holds a question that arrives during a permission, and announces it only when it appears', async () => {
        await openVoiceMode();
        serve({ type: 'final', text: FIRST });
        await waitFor(() => expect(sent()).toEqual([FIRST]));
        permission();
        ask();
        expect(held()).toHaveAttribute('inert');
        expect(noted(QUESTION_LINE)).toBe(0);
        allow();
        expect(held()).not.toHaveClass('is-aside');
        expect(noted(QUESTION_LINE)).toBe(1);
    });

    it.each([
        ['answered', () => { useChatStore.getState().recordAnswer('req-1', 'Garden list'); useChatStore.getState().closeQuestion('req-1'); }],
        ['withdrawn', () => useChatStore.getState().closeSessionQuestions(SESSION.id)],
    ])('does not bring back a question %s while it waited', async (_, end) => {
        await openVoiceMode();
        serve({ type: 'final', text: FIRST });
        await waitFor(() => expect(sent()).toEqual([FIRST]));
        permission();
        ask();
        act(() => end());
        allow();
        expect(voiceCards()).toHaveLength(0);
        expect(noted(QUESTION_LINE)).toBe(0);
    });

    it.each([
        ['GAIA says something next', () => act(() => streams[0].callbacks.onChunk({ type: 'chunk', content: '<spoken>Moving on.</spoken>' } as StreamEvent))],
        ['the turn ends', () => finish(0)],
    ])('shows the timed-out note after the permission, until %s', async (_, next) => {
        await askDuringVoiceTurn({ timeout_seconds: 0.05 });
        permission();
        await waitFor(() => expect(useVoiceStore.getState().lapsed).toEqual(['req-1']));
        expect(held()).toHaveAttribute('inert');
        allow();
        expect(held()).not.toHaveClass('is-aside');
        expect(held()).toHaveTextContent('no longer waiting for an answer');
        expect(held().querySelector('button, input')).toBeNull();
        expect(state()).not.toHaveTextContent('Waiting for you');
        await next();
        await waitFor(() => expect(voiceCards()).toHaveLength(0));
    });

    it('shows the note for a question that arrived and timed out behind a permission', async () => {
        await openVoiceMode();
        serve({ type: 'final', text: FIRST });
        await waitFor(() => expect(sent()).toEqual([FIRST]));
        permission();
        ask({ timeout_seconds: 0.05 });
        await waitFor(() => expect(useChatStore.getState().liveQuestions).toEqual({}));
        allow();
        expect(held()).toHaveTextContent('no longer waiting for an answer');
    });

    it('sends what is said to the permission only, never to the question', async () => {
        await askDuringVoiceTurn();
        permission();
        serve({ type: 'final', text: 'Garden list' });
        serve({ type: 'final', text: 'yes' });
        await act(async () => {});
        expect(mockedApi.respondToInput).not.toHaveBeenCalled();
    });

    it('takes focus off the question, and gives none back', async () => {
        await askDuringVoiceTurn();
        field().focus();
        permission();
        expect(document.activeElement).toBe(document.querySelector('.voice-screen .perm-card'));
        const stop = voice().getByRole('button', { name: 'Stop' });
        allow();
        stop.focus();
        expect(document.activeElement).toBe(stop);
    });

    it('keeps a returned question out of reach for half a second, without looking different', async () => {
        await askDuringVoiceTurn();
        vi.useFakeTimers();
        permission();
        allow();
        expect(held()).toHaveAttribute('inert');
        expect(held()).not.toHaveClass('is-aside');
        await act(() => vi.advanceTimersByTimeAsync(499));
        expect(held()).toHaveAttribute('inert');
        await act(() => vi.advanceTimersByTimeAsync(1));
        expect(held()).not.toHaveAttribute('inert');
    });

    it('starts the hold again when another permission opens within it', async () => {
        await askDuringVoiceTurn();
        vi.useFakeTimers();
        permission();
        allow();
        await act(() => vi.advanceTimersByTimeAsync(300));
        event({ type: 'permission_request', confirm_id: 'c2', tool: 'run_python', args: {} });
        await act(() => vi.advanceTimersByTimeAsync(1_000));
        expect(held()).toHaveAttribute('inert');
        event({ type: 'permission_resolved', confirm_id: 'c2', approved: true });
        await act(() => vi.advanceTimersByTimeAsync(499));
        expect(held()).toHaveAttribute('inert');
        await act(() => vi.advanceTimersByTimeAsync(1));
        expect(held()).not.toHaveAttribute('inert');
    });

    it('never delays a question that was not behind a permission', async () => {
        await openVoiceMode();
        serve({ type: 'final', text: FIRST });
        await waitFor(() => expect(sent()).toEqual([FIRST]));
        permission();
        allow();
        ask();
        expect(held()).not.toHaveAttribute('inert');
    });

    it('fades the returned question in over the length of the hold', async () => {
        await askDuringVoiceTurn();
        expect(held().style.getPropertyValue('--duration-hold')).toBe('500ms');
    });

    it('ignores a repeated Enter or Space on the choices, Send and Enter in the field', async () => {
        await askDuringVoiceTurn();
        const choice = voice().getByRole('button', { name: 'Garden list' });
        const send = voice().getByRole('button', { name: 'Send' });
        for (const key of ['Enter', ' ']) {
            expect(fireEvent.keyDown(choice, { key, repeat: true })).toBe(false);
            expect(fireEvent.keyDown(send, { key, repeat: true })).toBe(false);
            expect(fireEvent.keyDown(choice, { key })).toBe(true);
        }
        expect(fireEvent.keyDown(field(), { key: 'Enter', repeat: true })).toBe(false);
        expect(fireEvent.keyDown(field(), { key: ' ', repeat: true })).toBe(true);
    });

    it('keeps the hover look off until the pointer really moves', async () => {
        const pointer = (type: string, x: number) => act(() => {
            window.dispatchEvent(new MouseEvent(type, { clientX: x, clientY: 20 }));
        });
        await askDuringVoiceTurn();
        expect(held()).not.toHaveClass('is-still');
        permission();
        pointer('pointerdown', 10);
        allow();
        pointer('pointermove', 10);
        expect(held()).toHaveClass('is-still');
        pointer('pointermove', 12);
        expect(held()).not.toHaveClass('is-still');
    });

    it('says a question comes next, with its time left, while it waits', async () => {
        await askDuringVoiceTurn({ timeout_seconds: 300 });
        expect(document.querySelector('.vs-after')).toBeNull();
        vi.useFakeTimers();
        permission();
        ask({ timeout_seconds: 300 });
        expect(shownLine()).toBe(`${NEXT} (5 min left).`);
        const first = heard();
        expect(first).toContain(NEXT);
        await act(() => vi.advanceTimersByTimeAsync(100_000));
        expect(shownLine()).toBe(`${NEXT} (4 min left).`);
        expect(heard()).toBe(first);
        act(() => useChatStore.getState().closeQuestion('req-1'));
        expect(shownLine()).toBe('');
        allow();
        expect(document.querySelector('.vs-after')).toBeNull();
    });

    it('leaves the time out for a question with no limit', async () => {
        await askDuringVoiceTurn();
        permission();
        expect(shownLine()).toBe(`${NEXT}.`);
    });

    it('never reminds during a permission, waits 20 seconds after it, and reminds once', async () => {
        await openVoiceMode();
        serve({ type: 'final', text: FIRST });
        await waitFor(() => expect(sent()).toEqual([FIRST]));
        vi.useFakeTimers();
        ask({ request_id: 'req-behind', timeout_seconds: 600 });
        permission();
        await act(() => vi.advanceTimersByTimeAsync(200_000));
        expect(noted(STILL)).toBe(0);
        allow();
        await act(() => vi.advanceTimersByTimeAsync(19_000));
        expect(noted(STILL)).toBe(0);
        await act(() => vi.advanceTimersByTimeAsync(21_000));
        expect(noted(STILL)).toBe(1);
        await act(() => vi.advanceTimersByTimeAsync(200_000));
        expect(noted(STILL)).toBe(1);
    });
});
