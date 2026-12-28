// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A working row's clock keeps time with the chat's own, and stops with the turn. */

import { act, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AgentActivity } from '../AgentActivity';
import { Sidebar } from '../Sidebar';
import { startActiveRunsPoll } from '../../services/activeRuns';
import * as api from '../../services/api';
import { useChatStore } from '../../stores/chatStore';
import type { AgentStep, Session } from '../../types';
import type { ActiveRunStep } from '../../types/api.gen';

vi.mock('../../services/api');
const mockedApi = vi.mocked(api);

const NOON = new Date(2026, 8, 29, 12).getTime();
const at = new Date(NOON).toISOString();
const CHAT: Session = {
    id: 'a', title: 'What a tide table is', created_at: at, updated_at: at, model: '', system_prompt: null,
    message_count: 2, document_ids: [], inference_remote: false, kind: 'chat',
};

/** The steps of one turn, by the second each begins. */
const STEPS: [number, ActiveRunStep][] = [
    [0, { kind: 'thinking' }],
    [3, { kind: 'tool', tool: 'web_search', narration: 'Searching web: tide table' }],
    [7, { kind: 'tool', tool: 'read_file', narration: 'Reading file: tides.txt' }],
    [11, { kind: 'thinking' }],
    [14, { kind: 'writing' }],
];

let stop: () => void;
let visibility: DocumentVisibilityState;
let replyMs: number;

const seconds = (el: Element | null) => Number(/\d+/.exec(el?.textContent ?? '')?.[0] ?? NaN);
const rowClock = () => seconds(document.querySelector('.sb-row-elapsed'));
const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

function Header() {
    const start = useChatStore((s) => s.turnStarts.a);
    const step: AgentStep = { id: 1, type: 'thinking', label: 'Thinking', active: true, timestamp: NOON };
    return <AgentActivity steps={[step]} isActive startedAt={start ?? NOON} />;
}

beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(NOON);
    visibility = 'visible';
    replyMs = 20;
    vi.spyOn(document, 'visibilityState', 'get').mockImplementation(() => visibility);
    mockedApi.getSession.mockResolvedValue(CHAT);
    // The server reads the clock when it answers, however long the request waited.
    mockedApi.getActiveRuns.mockImplementation(() => new Promise((resolve) => {
        setTimeout(() => {
            const elapsed = Date.now() - NOON;
            const step = [...STEPS].reverse().find(([from]) => elapsed >= from * 1_000)![1];
            resolve({ session_ids: ['a'], queued: [], awaiting_user: {}, activity: { a: { elapsed_ms: elapsed, step } } });
        }, replyMs);
    }));
    useChatStore.setState({
        sessions: [CHAT], currentSessionId: 'a', runningSessionIds: [], queuedSessionIds: [], awaitingBySession: {},
        activityBySession: {}, agentSteps: [], turnStarts: {}, turnEnds: {}, isStreaming: false, activeRunsAt: 0,
        pendingDeleteIds: [], sidebarOpen: true, sidebarCollapsed: false, settingsSection: null,
    });
});

afterEach(async () => {
    stop?.();
    // Let the poll in flight answer, or the next test would wait on it for ever.
    await advance(5_000);
    vi.restoreAllMocks();
    vi.useRealTimers();
});

describe('a working row\'s clock', () => {
    it.each([
        ['in a window in front', 'visible', 20, true],
        ['in a window behind another', 'hidden', 20, true],
        ['while GAIA answers slowly', 'visible', 4_000, true],
        ['for a turn started elsewhere', 'visible', 1_500, false],
    ] as const)('keeps time with the chat through every step, %s', async (_name, shown, reply, sentHere) => {
        visibility = shown;
        replyMs = reply;
        if (sentHere) useChatStore.getState().setTurnStart('a', NOON);
        render(<><Sidebar onNewChat={vi.fn()} /><Header /></>);
        stop = startActiveRunsPoll();
        await advance(reply + 100);
        const off: string[] = [];
        const words = new Set<string>();
        while (Date.now() - NOON < 16_000) {
            await advance(500);
            const [row, header] = [rowClock(), seconds(document.querySelector('.flow-tool-latency')) || 0];
            words.add(document.querySelector('.sb-row-status .status-word')?.textContent ?? '');
            if (!(Math.abs(row - header) <= 1)) off.push(`${(Date.now() - NOON) / 1_000}s: row ${row}, chat ${header}`);
        }
        expect(off).toEqual([]);
        expect(words.size).toBeGreaterThanOrEqual(3);
    });

    it('stops with the turn, though a poll sent before the end still calls it running', async () => {
        useChatStore.getState().setTurnStart('a', NOON);
        render(<Sidebar onNewChat={vi.fn()} />);
        stop = startActiveRunsPoll();
        await advance(3_000);
        replyMs = 4_000;
        await advance(2_000);
        expect(rowClock()).toBeGreaterThanOrEqual(4);

        act(() => useChatStore.getState().endRun('a'));
        for (let i = 0; i < 6; i++) {
            expect(document.querySelector('.sb-row-elapsed')).toBeNull();
            if (i === 1) mockedApi.getActiveRuns.mockResolvedValue({ session_ids: [], queued: [], awaiting_user: {}, activity: {} });
            await advance(1_000);
        }
    });
});
