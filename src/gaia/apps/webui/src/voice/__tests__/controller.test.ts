// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { translateBare } from '../../i18n/registry';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { spokenApproval } from '../conversationRules.core';
import { getT } from '../../i18n/useT';
import type { VoiceStatus } from '../../services/voiceApi';
import { useChatStore } from '../../stores/chatStore';
import { useVoiceStore } from '../../stores/voiceStore';
import type { StreamEvent } from '../../types';
import type { ServerEvent } from '../protocol';
import type { VoiceTurnTap } from '../turnTap';

const fx = vi.hoisted(() => {
    const calls: string[] = [];
    const sockets: Array<Record<string, any>> = [];
    const players: Array<Record<string, any>> = [];
    const mics: Array<Record<string, any>> = [];
    return { calls, sockets, players, mics, micError: null as unknown };
});

vi.mock('../socket', () => ({
    VoiceSocket: vi.fn(function (this: Record<string, unknown>, purpose: string, language: string, handlers: unknown) {
        const s = {
            purpose, language, handlers,
            speak: vi.fn(), speakQuestion: vi.fn(), speakEnd: vi.fn(), commit: vi.fn(), close: vi.fn(), sendAudio: vi.fn(), expect: vi.fn(), playback: vi.fn(),
            interrupt: vi.fn(() => fx.calls.push('interrupt')),
        };
        fx.sockets.push(s);
        return s;
    }),
}));

vi.mock('../audio', async (orig) => ({
    ...(await orig<typeof import('../audio')>()),
    micSupported: () => true,
    createVoiceContext: () => ({ resume: vi.fn(async () => undefined), close: vi.fn(async () => undefined) }),
    MicCapture: vi.fn(function () {
        const m = {
            start: vi.fn(async () => { if (fx.micError) throw fx.micError; }),
            pause: vi.fn(), resume: vi.fn(), stop: vi.fn(), level: () => 0,
        };
        fx.mics.push(m);
        return m;
    }),
    SpeechPlayer: vi.fn(function () {
        const p = {
            pushed: 0, played: 0, playing: false, onIdle: () => {},
            push: vi.fn(), end: vi.fn(), close: vi.fn(), level: () => 0,
            flush: vi.fn(() => fx.calls.push('flush')),
            duck: vi.fn((on: boolean) => fx.calls.push(on ? 'duck' : 'unduck')),
            setVolume: vi.fn(),
        };
        fx.players.push(p);
        return p;
    }),
}));

const READY: VoiceStatus = {
    ready: true, error: null, error_code: null, language: 'en', asr_model: 'Moonshine-Tiny-Streaming', tts_model: 'kokoro-v1',
    speaks: true, models: [], turn_taking: 'hands_free', silence_ms: 500, status_updates: true, captions: true,
    wake_word: false, volume: 100, chime: true,
};
const status = vi.hoisted(() => ({ value: null as unknown }));
const saved = vi.hoisted(() => ({
    value: { language: null, asr_model: 'auto', turn_taking: 'hands_free', silence_ms: 500, status_updates: true, captions: true, wake_word: false, volume: 100 },
}));
vi.mock('../../services/voiceApi', () => ({
    getVoiceStatus: vi.fn(async () => status.value),
    downloadVoiceModel: vi.fn(async (model: string) => ({ model, downloaded: true })),
    getVoiceSettings: vi.fn(async () => saved.value),
    updateVoiceSettings: vi.fn(async (change: object) => { saved.value = { ...saved.value, ...change }; return saved.value; }),
}));

import { afterName, afterStopWord, asksForQuiet, closeVoice, FOLLOW_UP_MS, imageIn, toggleMute, openVoice, primaryAction, questionTyped, type VoiceHost } from '../controller';

const state = () => useVoiceStore.getState();
const socket = () => fx.sockets[fx.sockets.length - 1];
const player = () => fx.players[fx.players.length - 1];
const serve = (event: ServerEvent) => (socket().handlers as { onEvent: (e: ServerEvent) => void }).onEvent(event);
const flushAsync = () => new Promise((r) => setTimeout(r, 0));

let tap: VoiceTurnTap | null;
function host(overrides: Partial<VoiceHost> = {}): VoiceHost & { sendTurn: ReturnType<typeof vi.fn>; stopTurn: ReturnType<typeof vi.fn> } {
    return {
        sendTurn: vi.fn((_text: string, t: VoiceTurnTap) => { tap = t; return true; }),
        stopTurn: vi.fn(),
        answerPermission: vi.fn(() => true),
        ...overrides,
    } as never;
}

async function open(h = host(), s: VoiceStatus = READY) {
    status.value = s;
    openVoice('s1', h);
    await flushAsync();
    await flushAsync();
    return h;
}

const chunk = (content: string) => ({ type: 'chunk', content }) as StreamEvent;

beforeEach(() => {
    fx.calls.length = 0;
    fx.sockets.length = 0;
    fx.players.length = 0;
    fx.mics.length = 0;
    fx.micError = null;
    tap = null;
});

afterEach(() => closeVoice());

describe('voice mode turn loop', () => {
    it('warms up, then listens once the socket is ready', async () => {
        status.value = READY;
        openVoice('s1', host());
        expect(state()).toMatchObject({ open: true, sessionId: 's1', phase: 'warming' });
        await flushAsync();
        await flushAsync();
        expect(socket().purpose).toBe('voice');
        expect(socket().language).toBe('en');
        serve({ type: 'ready', speech: true });
        expect(state().phase).toBe('listening');
    });

    it('sends what was said as a chat message, and speaks the spoken block as it streams', async () => {
        const h = await open();
        serve({ type: 'ready', speech: true });
        serve({ type: 'speech_started' });
        serve({ type: 'partial', text: 'find last week' });
        expect(state()).toMatchObject({ heard: 'find last week', heardPartial: true });
        serve({ type: 'speech_stopped' });
        expect(state().phase).toBe('thinking');
        serve({ type: 'final', text: "find last week's invoices" });
        expect(h.sendTurn).toHaveBeenCalledWith("find last week's invoices", expect.anything());
        expect(state().log[0]).toMatchObject({ kind: 'user', text: "find last week's invoices" });

        for (const c of '<spoken>Four invoices.</spoken> Detail') tap!.chunk(chunk(c));
        const said = socket().speak.mock.calls.filter(([, kind]: string[]) => kind === 'spoken').map(([text]: string[]) => text).join('');
        expect(said).toBe('Four invoices.');
        expect(socket().speakEnd).toHaveBeenCalledOnce();

        serve({ type: 'speaking', kind: 'spoken' });
        expect(state().phase).toBe('speaking');
        tap!.done({ type: 'done' } as StreamEvent);
        serve({ type: 'speaking_done' });
        expect(player().end).toHaveBeenCalled();
        expect(state().phase).toBe('listening');
        expect(state().turnRunning).toBe(false);
    });

    it('a sound over GAIA only lowers her voice; typing never cuts her off', async () => {
        await open();
        serve({ type: 'ready', speech: true });
        serve({ type: 'final', text: 'hello' });
        serve({ type: 'speaking', kind: 'spoken' });
        serve({ type: 'speech_started' });
        serve({ type: 'duck', on: true });
        serve({ type: 'speech_stopped' });
        serve({ type: 'ignored', reason: 'not_voiced' });
        serve({ type: 'duck', on: false });
        expect(fx.calls).toEqual(['duck', 'unduck']);
        expect(state().phase).toBe('speaking');
        expect(state().log.filter((r) => r.kind === 'user')).toHaveLength(1);
    });

    it('a noise while nobody is talking sends nothing and goes back to listening', async () => {
        const h = await open();
        serve({ type: 'ready', speech: true });
        serve({ type: 'speech_started' });
        serve({ type: 'speech_stopped' });
        expect(state().phase).toBe('thinking');
        serve({ type: 'ignored', reason: 'not_words' });
        expect(state().phase).toBe('listening');
        expect(h.sendTurn).not.toHaveBeenCalled();
    });

    it('a trailing half-sentence keeps listening instead of sending', async () => {
        const h = await open();
        serve({ type: 'ready', speech: true });
        serve({ type: 'speech_started' });
        serve({ type: 'speech_stopped' });
        serve({ type: 'holding', text: 'find the invoices and' });
        expect(state()).toMatchObject({ phase: 'listening', heard: 'find the invoices and' });
        expect(h.sendTurn).not.toHaveBeenCalled();
        serve({ type: 'final', text: 'find the invoices and total them' });
        expect(h.sendTurn).toHaveBeenCalledWith('find the invoices and total them', expect.anything());
    });

    it('real speech over GAIA stops her when the server says so', async () => {
        await open();
        serve({ type: 'ready', speech: true });
        serve({ type: 'final', text: 'hello' });
        serve({ type: 'speaking', kind: 'spoken' });
        serve({ type: 'speech_started' });
        serve({ type: 'barge_in' });
        expect(fx.calls).toEqual(['flush']);
        expect(state().phase).toBe('listening');
        // The agent keeps working; only Stop cancels it.
        expect(state().turnRunning).toBe(true);
    });

    it('speaks the fixed line when the answer has no spoken block', async () => {
        await open();
        serve({ type: 'ready', speech: true });
        serve({ type: 'final', text: 'hello' });
        tap!.chunk(chunk('Just text.'));
        tap!.done({ type: 'done' } as StreamEvent);
        expect(socket().speak).toHaveBeenCalledWith('Done. The details are on screen.', 'spoken');
        expect(socket().speakEnd).toHaveBeenCalled();
    });

    it.each([true, false])('says an answer written beside a last call once, with no tags anywhere (status updates %s)', async (status_updates) => {
        await open(host(), { ...READY, status_updates });
        serve({ type: 'ready', speech: true });
        serve({ type: 'final', text: 'total the invoices' });
        const answer = '<spoken>Four invoices.</spoken>\n\n| a | b |';
        for (const c of answer) tap!.chunk(chunk(c));
        tap!.agentEvent({ type: 'commentary', content: answer } as StreamEvent);
        tap!.agentEvent({ type: 'plan', steps: ['Total them'], stage_statuses: ['completed'] } as unknown as StreamEvent);
        tap!.chunk({ type: 'answer', content: answer } as StreamEvent);
        tap!.done({ type: 'done', message_id: 1, content: answer } as StreamEvent);
        expect(socket().speak.mock.calls.map(([text]: string[]) => text).join('')).toBe('Four invoices.');
        expect(socket().speak.mock.calls.every(([, kind]: string[]) => kind === 'spoken')).toBe(true);
        expect(socket().speakEnd).toHaveBeenCalledOnce();
        expect(state().caption).toMatchObject({ kind: 'spoken', text: 'Four invoices.' });
        expect(state().log.map(({ kind, text }) => [kind, text])).toEqual([['user', 'total the invoices'], ['answer', '| a | b |']]);
    });

    it('shows why a turn was refused, and never says it is done', async () => {
        await open();
        serve({ type: 'ready', speech: true });
        serve({ type: 'final', text: 'hello' });
        const reason = getT()('server.voiceNeedsNewerAgent');
        tap!.agentEvent({ type: 'agent_error', content: reason } as StreamEvent);
        tap!.done({ type: 'done', message_id: 1, content: '', failed: true } as StreamEvent);
        expect(state().caption).toEqual({ kind: 'status', text: reason, lit: Infinity });
        expect(state().log[state().log.length - 1]).toMatchObject({ kind: 'note', text: reason });
        expect(socket().speak).not.toHaveBeenCalled();
    });

    it('keeps the generic line for a failed turn with no reason, and sums up a raw error', async () => {
        await open();
        serve({ type: 'ready', speech: true });
        serve({ type: 'final', text: 'hello' });
        tap!.done({ type: 'done', message_id: 1, content: '', failed: true } as StreamEvent);
        expect(state().caption).toMatchObject({ text: getT()('voice.turnFailed') });

        serve({ type: 'final', text: 'again' });
        tap!.done({ type: 'done', message_id: 2, content: 'RuntimeError: boom', failed: true } as StreamEvent);
        expect(state().caption).toMatchObject({ text: getT()('failedTurn.unknown.body') });
        expect(socket().speak).not.toHaveBeenCalled();
    });

    // What the server's SSE handler sends for `rm old-leaf-list.txt`, in order.
    const command = { command: 'rm old-leaf-list.txt' };
    const send = (event: object) => tap!.agentEvent(event as StreamEvent);
    async function commandAsks() {
        await open();
        serve({ type: 'ready', speech: true });
        serve({ type: 'final', text: 'delete the list' });
        send({ type: 'tool_start', tool: 'run_shell_command', detail: 'Executing a shell command', narration: 'Running a shell command' });
        send({ type: 'tool_args', tool: 'run_shell_command', args: command, detail: 'command: rm old-leaf-list.txt', narration: 'Deleting old-leaf-list.txt' });
        send({ type: 'permission_request', tool: 'run_shell_command', args: command, confirm_id: 'c1' });
    }
    function answer(approved: boolean) {
        send({ type: 'permission_resolved', confirm_id: 'c1', approved });
        send(approved
            ? { type: 'tool_result', tool: 'run_shell_command', title: 'Result', summary: 'Command completed (no output)', success: true, status: 'success' }
            : { type: 'tool_result', tool: 'run_shell_command', title: 'Result', summary: 'denied: declined by the user', success: false, status: 'denied' });
        send({ type: 'tool_end', success: approved });
    }
    const toolRow = () => state().log.find((r) => r.kind === 'tool')!;

    it('a command waiting for an OK is waiting, and running again once allowed', async () => {
        await commandAsks();
        expect(state().waiting).toBe(true);
        expect(toolRow()).toMatchObject({ done: false, label: 'Deleting old-leaf-list.txt' });
        send({ type: 'permission_resolved', confirm_id: 'c1', approved: true });
        expect(state().waiting).toBe(false);
        expect(toolRow()).toMatchObject({ done: false, label: 'Deleting old-leaf-list.txt' });
    });

    it('words a finished command in the past tense, as the chat does', async () => {
        await commandAsks();
        answer(true);
        expect(state().waiting).toBe(false);
        expect(toolRow()).toMatchObject({ done: true, ok: true, label: 'Deleted old-leaf-list.txt' });
    });

    it('never words a denied command as one that ran', async () => {
        await commandAsks();
        answer(false);
        expect(toolRow()).toMatchObject({ done: true, ok: false, label: 'You declined: Deleting old-leaf-list.txt' });
    });

    it('speaks status lines only when that setting is on', async () => {
        await open(host(), { ...READY, status_updates: false });
        serve({ type: 'ready', speech: true });
        serve({ type: 'final', text: 'hello' });
        tap!.agentEvent({ type: 'commentary', content: 'Looking in Downloads.' } as StreamEvent);
        expect(socket().speak).not.toHaveBeenCalledWith('Looking in Downloads.', 'status');
        expect(state().log[state().log.length - 1]).toMatchObject({ kind: 'status', text: 'Looking in Downloads.' });
        closeVoice();

        await open();
        serve({ type: 'ready', speech: true });
        serve({ type: 'final', text: 'hello' });
        tap!.agentEvent({ type: 'commentary', content: 'Looking in Downloads.' } as StreamEvent);
        expect(socket().speak).toHaveBeenCalledWith('Looking in Downloads.', 'status');
    });

    it('in Arabic, shows the spoken summary as a caption and speaks nothing', async () => {
        await open(host(), { ...READY, language: 'ar', speaks: false, captions: false });
        serve({ type: 'ready', speech: false });
        serve({ type: 'final', text: 'ابحث عن الفواتير' });
        tap!.chunk(chunk('<spoken>وجدت أربع فواتير.</spoken> التفاصيل'));
        tap!.done({ type: 'done' } as StreamEvent);
        expect(socket().speak).not.toHaveBeenCalled();
        expect(state().captions).toBe(true);
        expect(state().caption).toEqual({ kind: 'spoken', text: 'وجدت أربع فواتير.', lit: Infinity });
    });

    it('holds what was said while a typed message is still running, and sends it after', async () => {
        const h = await open(host({ sendTurn: vi.fn(() => false) }));
        serve({ type: 'ready', speech: true });
        serve({ type: 'final', text: 'and the total?' });
        expect(state().turnRunning).toBe(false);
        h.sendTurn = vi.fn(() => true);
        const { chatIdle } = await import('../controller');
        chatIdle();
        expect(h.sendTurn).toHaveBeenCalledWith('and the total?', expect.anything());
    });

    it('asks for a permission out loud, and "yes" allows it without stopping the turn', async () => {
        const h = await open(host({ answerPermission: vi.fn(() => true) }));
        serve({ type: 'ready', speech: true });
        serve({ type: 'final', text: 'clean up my downloads' });
        tap!.agentEvent({ type: 'permission_request', tool: 'run_shell_command' } as StreamEvent);
        expect(socket().speakQuestion).toHaveBeenCalledWith('I need your OK for that. Yes or no?');
        expect(socket().speak).not.toHaveBeenCalled();
        expect(socket().expect).toHaveBeenLastCalledWith(true);
        serve({ type: 'final', text: 'Yes, go ahead.', after_speech: true });
        expect(h.answerPermission).toHaveBeenCalledWith(true);
        expect(h.stopTurn).not.toHaveBeenCalled();
        expect(socket().expect).toHaveBeenLastCalledWith(false);
        expect(state().turnRunning).toBe(true);
    });

    it('"no" denies the permission', async () => {
        const h = await open(host({ answerPermission: vi.fn(() => true) }));
        serve({ type: 'ready', speech: true });
        serve({ type: 'final', text: 'clean up my downloads' });
        tap!.agentEvent({ type: 'permission_request', tool: 'run_shell_command' } as StreamEvent);
        serve({ type: 'final', text: "No, don't." });
        expect(h.answerPermission).toHaveBeenCalledWith(false);
        expect(h.stopTurn).not.toHaveBeenCalled();
    });

    it('anything else while waiting for a yes or no asks again and keeps the turn', async () => {
        const h = await open(host({ answerPermission: vi.fn(() => true) }));
        serve({ type: 'ready', speech: true });
        serve({ type: 'final', text: 'clean up my downloads' });
        tap!.agentEvent({ type: 'permission_request', tool: 'run_shell_command' } as StreamEvent);
        serve({ type: 'final', text: 'what was that', after_speech: true });
        expect(h.answerPermission).not.toHaveBeenCalled();
        expect(h.stopTurn).not.toHaveBeenCalled();
        expect(socket().speak).toHaveBeenLastCalledWith('Sorry, was that a yes or a no?', 'status');
    });

    async function asked() {
        const h = await open(host({ answerPermission: vi.fn(() => true) }));
        serve({ type: 'ready', speech: true });
        serve({ type: 'final', text: 'clean up my downloads' });
        tap!.agentEvent({ type: 'permission_request', tool: 'run_shell_command' } as StreamEvent);
        socket().speak.mockClear();
        return h;
    }

    it.each<[string, string, boolean | undefined]>([
        ["the question's first sentence", 'I need your OK for that.', true],
        ['words of the question', 'OK for that, yes.', true],
        ['the whole question', 'I need your OK for that. Yes or no?', true],
        ['the follow-up line', 'Sorry, was that a yes or a no?', true],
        ['words of the follow-up', 'Was that a yes?', true],
        ['a yes begun while she spoke', 'Yes.', false],
        ['an OK begun while she spoke', 'OK.', false],
        ['anything else begun while she spoke', 'for your', false],
        ['a yes the server did not mark', 'Yes.', undefined],
    ])('%s never allows, and leaves the question open', async (_, text, after_speech) => {
        const h = await asked();
        serve({ type: 'final', text, after_speech });
        expect(h.answerPermission).not.toHaveBeenCalled();
        expect(socket().speak).not.toHaveBeenCalled();
        expect(state().waiting).toBe(true);
        serve({ type: 'final', text: 'Yes.', after_speech: true });
        expect(h.answerPermission).toHaveBeenCalledWith(true);
    });

    it.each(['Yes or no?', 'or no', 'I need your OK for that. Yes or no?', 'Was that a yes or a no?', 'OK for that', 'need your OK'])(
        '"%s" is ignored at any moment',
        async (text) => {
            const h = await asked();
            serve({ type: 'final', text, after_speech: false });
            serve({ type: 'final', text, after_speech: true });
            expect(h.answerPermission).not.toHaveBeenCalled();
            expect(socket().speak).not.toHaveBeenCalled();
            expect(state().waiting).toBe(true);
        },
    );

    it.each(['Not okay.', "I can't allow that.", 'Not sure.', 'Yes, but not that one.'])('"%s" answers nothing, and she asks again', async (text) => {
        const h = await asked();
        serve({ type: 'final', text, after_speech: true });
        expect(h.answerPermission).not.toHaveBeenCalled();
        expect(socket().speak).toHaveBeenLastCalledWith('Sorry, was that a yes or a no?', 'status');
    });

    it.each(['OK', 'Yes please.', 'Yes, OK.'])('"%s" after she finished allows', async (text) => {
        const h = await asked();
        serve({ type: 'final', text, after_speech: true });
        expect(h.answerPermission).toHaveBeenCalledWith(true);
    });

    it.each(['No.', 'No, no.', 'No thanks.', 'Stop.', 'Cancel.', "No, don't."])('"%s" denies even while she speaks', async (text) => {
        const h = await asked();
        serve({ type: 'final', text, after_speech: false });
        expect(h.answerPermission).toHaveBeenCalledWith(false);
    });

    it('words of a question spoken in another language never allow either', () => {
        expect(spokenApproval('OK to delete', true, ['Is it OK to delete that?'])).toBe('ignore');
        expect(spokenApproval('OK', true, ['Is it OK to delete that?'])).toBe(true);
        expect(spokenApproval('أم لا؟', true, ['نعم أم لا؟'])).toBe('ignore');
        expect(spokenApproval('un no', false, ['¿fue un sí o un no?'])).toBe('ignore');
    });

    it('a question card is still answered on screen', async () => {
        await open();
        serve({ type: 'ready', speech: true });
        serve({ type: 'final', text: 'book it' });
        tap!.agentEvent({ type: 'needs_input', request_id: 'q1' } as StreamEvent);
        expect(socket().speak).toHaveBeenCalledWith("I have a question. It's on screen.", 'status');
        expect(socket().speakQuestion).not.toHaveBeenCalled();
        expect(socket().expect).not.toHaveBeenCalled();
    });

    it('asks yes or no for a permission, and announces a question as a question', async () => {
        await open();
        serve({ type: 'ready', speech: true });
        serve({ type: 'final', text: 'book it' });
        tap!.agentEvent({ type: 'permission_request', confirm_id: 'c1', tool: 'run_python' } as StreamEvent);
        expect(socket().speakQuestion).toHaveBeenLastCalledWith(translateBare('en', 'voice.askYesNo'));
        tap!.agentEvent({ type: 'needs_input', request_id: 'q1' } as StreamEvent);
        expect(socket().speak).toHaveBeenLastCalledWith(translateBare('en', 'voice.question'), 'status');
    });

    it('a turn still streaming after voice mode closes writes nothing to the next session', async () => {
        await open();
        serve({ type: 'ready', speech: true });
        serve({ type: 'final', text: 'hello' });
        const oldTap = tap!;
        const oldSocket = socket();
        closeVoice();
        await open();
        oldTap.agentEvent({ type: 'commentary', content: 'Looking.' } as StreamEvent);
        oldTap.chunk(chunk('<spoken>Done.</spoken>'));
        oldTap.done({ type: 'done' } as StreamEvent);
        expect(state().log).toEqual([]);
        expect(state().turnRunning).toBe(false);
        expect(oldSocket.speak).not.toHaveBeenCalled();
    });

    it('"wait" while GAIA is thinking stops that turn, and what follows is sent next', async () => {
        const h = await open();
        serve({ type: 'ready', speech: true });
        serve({ type: 'final', text: 'check my calendar' });
        expect(h.sendTurn).toHaveBeenCalledTimes(1);
        serve({ type: 'final', text: 'actually, check my email' });
        expect(h.stopTurn).toHaveBeenCalledOnce();
        // The stopped turn ends; what was said goes next, with no "stopped" notice.
        tap!.done({ type: 'done', cancelled: true } as StreamEvent);
        expect(h.sendTurn).toHaveBeenCalledTimes(2);
        expect(h.sendTurn.mock.calls[1][0]).toBe('check my email');
        expect(state().log.some((r) => r.kind === 'note')).toBe(false);
    });

    it('talk in the room while GAIA works never cancels the work; it is sent after', async () => {
        const h = await open();
        serve({ type: 'ready', speech: true });
        serve({ type: 'final', text: 'draw a heron' });
        tap!.agentEvent({ type: 'tool_start', tool: 'generate_image' } as StreamEvent);
        serve({ type: 'final', text: 'she is making a picture for you' });
        expect(h.stopTurn).not.toHaveBeenCalled();
        expect(state().turnRunning).toBe(true);
        tap!.done({ type: 'done' } as StreamEvent);
        expect(h.sendTurn).toHaveBeenCalledTimes(2);
        expect(h.sendTurn.mock.calls[1][0]).toBe('she is making a picture for you');
    });

    it('"we are not talking to you" quiets GAIA until someone says her name', async () => {
        const h = await open();
        serve({ type: 'ready', speech: true });
        serve({ type: 'final', text: "Don't respond, we're talking to each other, okay?" });
        expect(h.sendTurn).not.toHaveBeenCalled();
        expect(state().standby).toBe(true);
        expect(socket().speak).toHaveBeenLastCalledWith("Okay. Say 'Hey GAIA' when you want me.", 'status');
        serve({ type: 'final', text: 'I see the vision, this is impressive.' });
        serve({ type: 'final', text: 'Thank you.' });
        expect(h.sendTurn).not.toHaveBeenCalled();
        expect(state().log.filter((r) => r.kind === 'user')).toHaveLength(1);
        serve({ type: 'final', text: 'Hey, Gaia. Can you change your voice?' });
        expect(state().standby).toBe(false);
        expect(h.sendTurn).toHaveBeenCalledWith('Can you change your voice?', expect.anything());
    });

    it('"GAIA, go to sleep" sends her back to waiting, and saying it twice changes nothing', async () => {
        const h = await open();
        serve({ type: 'ready', speech: true });
        serve({ type: 'final', text: 'Gaia, go to sleep.' });
        expect(state().standby).toBe(true);
        const spoken = socket().speak.mock.calls.length;
        serve({ type: 'final', text: 'Hey GAIA, good night.' });
        expect(state().standby).toBe(true);
        expect(socket().speak.mock.calls.length).toBe(spoken);
        expect(h.sendTurn).not.toHaveBeenCalled();
    });

    it('her name alone wakes her and she says she is listening', async () => {
        const h = await open();
        serve({ type: 'ready', speech: true });
        serve({ type: 'final', text: 'Be quiet for a minute.' });
        serve({ type: 'final', text: 'Hey Gaia.' });
        expect(state().standby).toBe(false);
        expect(socket().speak).toHaveBeenLastCalledWith("I'm listening.", 'status');
        expect(h.sendTurn).not.toHaveBeenCalled();
    });

    it('tells a request for quiet from ordinary talk', () => {
        expect(asksForQuiet("We're not talking to you.")).toBe(true);
        expect(asksForQuiet('Just avoid speaking.')).toBe(true);
        expect(asksForQuiet('Stop listening.')).toBe(true);
        expect(asksForQuiet('Did Anna respond to my email?')).toBe(false);
        expect(asksForQuiet('Stop the music.')).toBe(false);
        expect(asksForQuiet("Thanks GAIA, that's all for now.")).toBe(true);
        expect(asksForQuiet('Go back to sleep.')).toBe(true);
        expect(asksForQuiet('How do I get a good sleep?')).toBe(false);
        expect(afterName('okay Gaia, what time is it')).toBe('what time is it');
        expect(afterName('what a gala')).toBeNull();
        // How recognizers have actually written it.
        expect(afterName('Hegaya, what time is it?')).toBe('what time is it?');
        expect(afterName('hey Gaia what time is it')).toBe('what time is it');
        expect(afterName('Hey, Gaya. Stop.')).toBe('Stop.');
        expect(afterName('he gave it away')).toBeNull();
    });

    describe('wake word', () => {
        const WAKE: VoiceStatus = { ...READY, wake_word: true };
        afterEach(() => vi.useRealTimers());

        it('opening voice mode has her attention; after a quiet while only her name does', async () => {
            const h = await open(host(), WAKE);
            vi.useFakeTimers();
            serve({ type: 'ready', speech: true });
            expect(state().standby).toBe(false);
            vi.advanceTimersByTime(FOLLOW_UP_MS + 1);
            expect(state().standby).toBe(true);
            serve({ type: 'final', text: 'I just did not upload them into the folder.' });
            expect(h.sendTurn).not.toHaveBeenCalled();
            serve({ type: 'final', text: 'Hey GAIA, what time is it?' });
            expect(h.sendTurn).toHaveBeenCalledWith('what time is it?', expect.anything());
            expect(state().standby).toBe(false);
        });

        it('a reply right after she speaks needs no name, and her work never times out', async () => {
            const h = await open(host(), WAKE);
            vi.useFakeTimers();
            serve({ type: 'ready', speech: true });
            serve({ type: 'final', text: 'draw a heron' });
            vi.advanceTimersByTime(FOLLOW_UP_MS * 5);
            expect(state().standby).toBe(false);
            tap!.done({ type: 'done' } as StreamEvent);
            vi.advanceTimersByTime(FOLLOW_UP_MS - 500);
            serve({ type: 'final', text: 'make it blue' });
            expect(h.sendTurn).toHaveBeenCalledTimes(2);
        });

        it('push-to-talk never waits for a name', async () => {
            const h = await open(host(), { ...WAKE, turn_taking: 'push_to_talk' });
            vi.useFakeTimers();
            serve({ type: 'ready', speech: true });
            vi.advanceTimersByTime(FOLLOW_UP_MS * 3);
            serve({ type: 'final', text: 'what time is it' });
            expect(h.sendTurn).toHaveBeenCalledOnce();
        });
    });

    it('mute turns the microphone off and on without stopping GAIA', async () => {
        const h = await open();
        serve({ type: 'ready', speech: true });
        serve({ type: 'final', text: 'draw a heron' });
        toggleMute();
        expect(state().muted).toBe(true);
        expect(fx.mics[fx.mics.length - 1].pause).toHaveBeenCalled();
        expect(h.stopTurn).not.toHaveBeenCalled();
        expect(state().turnRunning).toBe(true);
        toggleMute();
        expect(state().muted).toBe(false);
        expect(fx.mics[fx.mics.length - 1].resume).toHaveBeenCalled();
    });

    it('a setting saved elsewhere during a turn takes effect before she answers', async () => {
        await open();
        serve({ type: 'ready', speech: true });
        serve({ type: 'final', text: 'what is on today' });
        tap!.agentEvent({ type: 'tool_start', tool: 'read_file' } as StreamEvent);
        saved.value = { ...saved.value, volume: 40, captions: false };
        tap!.agentEvent({ type: 'tool_result', summary: 'notes.txt', success: true } as StreamEvent);
        await flushAsync();
        expect(player().setVolume).toHaveBeenLastCalledWith(0.4);
        expect(state().captions).toBe(false);
        saved.value = { ...saved.value, volume: 100, captions: true };
    });

    it('tells the server while her speech is still playing here, and when it ends', async () => {
        await open();
        serve({ type: 'ready', speech: true });
        (socket().handlers as { onAudio: (b: ArrayBuffer) => void }).onAudio(new ArrayBuffer(4));
        expect(socket().playback).toHaveBeenLastCalledWith(true);
        player().onIdle();
        expect(socket().playback).toHaveBeenLastCalledWith(false);
    });

    it('a new request stops the end of the last answer before it starts', async () => {
        const h = await open();
        serve({ type: 'ready', speech: true });
        player().playing = true;
        serve({ type: 'final', text: 'no, the other one' });
        expect(fx.calls).toEqual(['flush', 'interrupt']);
        expect(h.sendTurn).toHaveBeenCalledOnce();
    });

    it('speech without her name on standby says why nothing happened', async () => {
        const h = await open();
        serve({ type: 'ready', speech: true });
        serve({ type: 'final', text: 'Be quiet for a minute.' });
        serve({ type: 'final', text: 'what time is it' });
        expect(h.sendTurn).not.toHaveBeenCalled();
        expect(state().caption?.text).toContain('Hey GAIA');
    });

    it('a bare "stop" only stops', async () => {
        const h = await open();
        serve({ type: 'ready', speech: true });
        serve({ type: 'final', text: 'draw a heron' });
        serve({ type: 'final', text: 'No, wait, stop.' });
        expect(h.stopTurn).toHaveBeenCalledOnce();
        tap!.done({ type: 'done', cancelled: true } as StreamEvent);
        expect(h.sendTurn).toHaveBeenCalledTimes(1);
    });

    it('a picture a tool made is shown under its row', async () => {
        await open();
        serve({ type: 'ready', speech: true });
        serve({ type: 'final', text: 'draw a heron' });
        tap!.agentEvent({ type: 'tool_start', tool: 'generate_image' } as StreamEvent);
        tap!.agentEvent({ type: 'tool_result', summary: 'Saved C:\\Users\\me\\.gaia\\cache\\sd\\images\\A teal heron_1.png', success: true } as StreamEvent);
        const row = state().log.find((r) => r.kind === 'tool');
        expect(row?.image).toBe('C:\\Users\\me\\.gaia\\cache\\sd\\images\\A teal heron_1.png');
    });

    it('a failed tool or a result without a picture shows none', async () => {
        expect(imageIn('3 events found')).toBeUndefined();
        expect(imageIn('Saved /home/me/.gaia/cache/sd/images/heron.webp')).toBe('/home/me/.gaia/cache/sd/images/heron.webp');
        expect(afterStopWord('nowhere near done')).toBeNull();
        expect(afterStopWord('Actually, make it a cat')).toBe('make it a cat');
    });

    it('"mm-hm" while GAIA is thinking changes nothing', async () => {
        const h = await open();
        serve({ type: 'ready', speech: true });
        serve({ type: 'final', text: 'check my calendar' });
        serve({ type: 'final', text: 'Mm-hmm.' });
        expect(h.stopTurn).not.toHaveBeenCalled();
        expect(state().log.filter((r) => r.kind === 'user')).toHaveLength(1);
    });

    it('the big button stops a running turn the normal way', async () => {
        const h = await open();
        serve({ type: 'ready', speech: true });
        serve({ type: 'final', text: 'hello' });
        expect(state().phase).toBe('thinking');
        primaryAction();
        expect(h.stopTurn).toHaveBeenCalledOnce();
    });

    it('the big button pauses and resumes listening', async () => {
        await open();
        serve({ type: 'ready', speech: true });
        primaryAction();
        expect(state().phase).toBe('paused');
        expect(fx.mics[fx.mics.length - 1].pause).toHaveBeenCalled();
        primaryAction();
        expect(state().phase).toBe('listening');
        expect(fx.mics[fx.mics.length - 1].resume).toHaveBeenCalled();
    });
});

describe('voice mode failures', () => {
    it('a missing speech model is model_missing, naming it, with no socket opened', async () => {
        await open(host(), {
            ...READY, ready: false, error_code: 'model_missing', error: 'Voice needs speech models: kokoro-v1',
            models: [{ id: 'Moonshine-Tiny-Streaming', purpose: 'transcription', downloaded: true, size_gb: 0.1 }, { id: 'kokoro-v1', purpose: 'tts', downloaded: false, size_gb: 0.3 }],
        });
        expect(state().error).toEqual({ code: 'model_missing', detail: 'kokoro-v1' });
        expect(fx.sockets).toHaveLength(0);
    });

    it('a refused microphone is mic_denied', async () => {
        fx.micError = new DOMException('Permission denied', 'NotAllowedError');
        await open();
        expect(state().error?.code).toBe('mic_denied');
    });

    it('a microphone held by another app is mic_busy', async () => {
        fx.micError = new DOMException('Could not start audio source', 'NotReadableError');
        await open();
        expect(state().error?.code).toBe('mic_busy');
    });

    it('the server unreachable is lemonade_unreachable', async () => {
        await open(host(), { ...READY, ready: false, error_code: 'lemonade_unreachable', error: 'Lemonade not reachable' });
        expect(state().error).toEqual({ code: 'lemonade_unreachable', detail: 'Lemonade not reachable' });
    });

    it('a voice status without its volume, chime and wake word shows settings_invalid naming them', async () => {
        const { volume, chime, wake_word, ...old } = READY;
        await open(host(), old as VoiceStatus);
        expect(state().error).toEqual({ code: 'settings_invalid', detail: 'chime, volume, wake_word' });
        expect(fx.sockets).toHaveLength(0);
    });

    it('a dropped socket stops the mic and shows session_lost', async () => {
        await open();
        (socket().handlers as { onFailure: (f: unknown) => void }).onFailure({ code: 'session_lost', detail: 'closed with code 1006' });
        expect(state().error?.code).toBe('session_lost');
        expect(fx.mics[fx.mics.length - 1].stop).toHaveBeenCalled();
    });
});

describe('voice mode: a question left unanswered', () => {
    const LINE = "I'm still waiting for your answer. It's on screen.";
    let next = 0;
    let id = '';
    const said = () => socket().speak.mock.calls.filter(([text]: string[]) => text === LINE).length;
    const noted = () => state().log.filter((r) => r.text === LINE).length;
    const wait = (seconds: number) => vi.advanceTimersByTimeAsync(seconds * 1000);
    const ask = (timeout: number | null = 300, sessionId = 's1') => {
        id = `remind-${++next}`;
        useChatStore.getState().openQuestion(id, sessionId, timeout);
    };
    const start = async (s: VoiceStatus = READY) => {
        await open(host(), s);
        serve({ type: 'ready', speech: true });
        vi.useFakeTimers();
    };

    beforeEach(() => useChatStore.setState({ liveQuestions: {}, questionAnswers: {} }));
    afterEach(() => { vi.useRealTimers(); });

    it('says so once after 60 seconds, with its line in what GAIA did', async () => {
        await start();
        ask();
        await wait(59);
        expect(said()).toBe(0);
        await wait(1);
        expect(said()).toBe(1);
        expect(noted()).toBe(1);
        await wait(200);
        expect(said()).toBe(1);
    });

    it('counts a question already open when voice mode opens, and never repeats it after reopening', async () => {
        const reopen = async () => {
            status.value = READY;
            openVoice('s1', host());
            await wait(1);
            serve({ type: 'ready', speech: true });
        };
        vi.useFakeTimers();
        ask();
        await reopen();
        await wait(60);
        expect(said()).toBe(1);
        closeVoice();
        await reopen();
        await wait(120);
        expect(said()).toBe(0);
    });

    it('captions it where there is no voice', async () => {
        await start({ ...READY, speaks: false });
        ask();
        await wait(60);
        expect(said()).toBe(0);
        expect(state().caption).toMatchObject({ text: LINE });
        expect(noted()).toBe(1);
    });

    it.each([
        ['with under 20 seconds of its wait left', () => {}, 75],
        ['once answered', () => useChatStore.getState().recordAnswer(id, 'Garden'), 300],
        ['once expired', () => useChatStore.getState().closeQuestion(id), 300],
        ['once its turn is stopped', () => useChatStore.getState().closeSessionQuestions('s1'), 300],
        ['once voice mode is closed', () => closeVoice(), 300],
    ])('says nothing %s', async (_, end, timeout) => {
        await start();
        ask(timeout);
        await wait(30);
        end();
        await wait(300);
        expect(said()).toBe(0);
        expect(noted()).toBe(0);
    });

    it('says nothing about a question of another chat, or for a permission', async () => {
        await start();
        ask(300, 's2');
        serve({ type: 'final', text: 'hello' });
        tap!.agentEvent({ type: 'permission_request', confirm_id: 'c1', tool: 'run_python' } as StreamEvent);
        await wait(200);
        expect(said()).toBe(0);
    });

    it('holds it while a yes or no is being asked', async () => {
        await start();
        ask();
        serve({ type: 'final', text: 'hello' });
        tap!.agentEvent({ type: 'permission_request', confirm_id: 'c1', tool: 'run_python' } as StreamEvent);
        await wait(200);
        expect(said()).toBe(0);
    });

    it('waits while the person speaks, until 20 seconds after their last word', async () => {
        await start();
        ask();
        await wait(55);
        serve({ type: 'speech_started' });
        await wait(30);
        expect(said()).toBe(0);
        serve({ type: 'speech_stopped' });
        serve({ type: 'final', text: 'mm-hm' });
        await wait(19);
        expect(said()).toBe(0);
        await wait(20);
        expect(said()).toBe(1);
    });

    it('waits 20 seconds after the last key', async () => {
        await start();
        ask();
        await wait(50);
        questionTyped(id, false);
        await wait(19);
        expect(said()).toBe(0);
        await wait(1);
        expect(said()).toBe(1);
    });

    it('says nothing while text is in the field', async () => {
        await start();
        ask();
        questionTyped(id, true);
        await wait(150);
        expect(said()).toBe(0);
        questionTyped(id, false);
        await wait(40);
        expect(said()).toBe(1);
    });

    it('does not happen when the person is busy until the wait is nearly over', async () => {
        await start();
        ask(100);
        questionTyped(id, true);
        await wait(85);
        questionTyped(id, false);
        await wait(100);
        expect(said()).toBe(0);
    });
});
