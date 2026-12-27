// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { create } from 'zustand';

import type { ActiveRuns } from '@webui/types';
import { chatPhases, type ChatPhase, type ChatPhases } from '@webui/utils/chatAlerts.core';

import type { ChatTurn } from './chatStreams';

/** The PC's list of running chats, with when the phone asked for it. */
export type ListedRuns = ActiveRuns & { askedAt: number };

type Turns = Readonly<Record<string, ChatTurn>>;

interface ChatRunsState {
    /** Every chat with a turn in flight on the PC, whether or not this phone follows it. */
    phases: ChatPhases;
    /** Chats waiting for the model, first to run next first. */
    queued: readonly string[];
    /** The PC's latest list; null until the first one. */
    list: ListedRuns | null;
    /** Chats this phone stopped following, with their phase then: only a list asked for later says what became of them. */
    left: Readonly<Record<string, { at: number; phase: ChatPhase }>>;
}

const EMPTY: ChatRunsState = { phases: {}, queued: [], list: null, left: {} };

export const useChatRunsStore = create<ChatRunsState>(() => EMPTY);

/** Each followed chat's phase: running, or paused on an approval or a question. */
export function turnPhases(turns: Turns): ChatPhases {
    const running: string[] = [];
    const awaiting: Record<string, 'question'> = {};
    const prompting: string[] = [];
    for (const [id, turn] of Object.entries(turns)) {
        if (turn.status === 'idle') continue;
        running.push(id);
        if (turn.pendingQuestion) awaiting[id] = 'question';
        if (turn.pendingPermission) prompting.push(id);
    }
    return chatPhases(running, awaiting, prompting);
}

/** The turns this phone follows are ahead of the list, so they win over it. */
function merge(prev: ChatRunsState, list: ListedRuns | null, followed: ChatPhases, left: ChatRunsState['left']): ChatRunsState {
    const unsettled = Object.entries(left).filter(([id, { at }]) => !(id in followed) && !(list && list.askedAt >= at));
    const phases: ChatPhases = {
        ...(list ? chatPhases(list.session_ids, list.awaiting_user, []) : {}),
        ...Object.fromEntries(unsettled.map(([id, { phase }]) => [id, phase])),
        ...followed,
    };
    const queued = list?.queued ?? [];
    return {
        // The same objects while nothing changed, so a poll re-renders nothing.
        phases: JSON.stringify(phases) === JSON.stringify(prev.phases) ? prev.phases : phases,
        queued: queued.join() === prev.queued.join() ? prev.queued : queued,
        list,
        left: Object.fromEntries(unsettled),
    };
}

export function noteListedRuns(list: ListedRuns, turns: Turns): void {
    useChatRunsStore.setState((state) => merge(state, list, turnPhases(turns), state.left));
}

/** Returns whether this phone stopped following a chat, so the list has to be read again. */
export function noteTurns(turns: Turns, previous: Turns, now: number = Date.now()): boolean {
    const followed = turnPhases(turns);
    const gone = Object.entries(turnPhases(previous)).filter(([id]) => !(id in followed));
    useChatRunsStore.setState((state) =>
        merge(state, state.list, followed, { ...state.left, ...Object.fromEntries(gone.map(([id, phase]) => [id, { at: now, phase }])) }),
    );
    return gone.length > 0;
}

export function resetChatRuns(): void {
    useChatRunsStore.setState(EMPTY, true);
}
