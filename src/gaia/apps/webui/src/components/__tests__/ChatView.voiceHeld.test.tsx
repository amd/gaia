// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * In voice mode, what the user says while GAIA works waits until she is done,
 * then goes as the next message: the real chat view, store and voice controller,
 * with only the network and the recognizer faked.
 */

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ChatView } from '../ChatView';
import { useChatStore } from '../../stores/chatStore';
import { useVoiceStore } from '../../stores/voiceStore';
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
