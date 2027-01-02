// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, beforeEach } from 'vitest';
import { draftChoices, restoreDraftChoices, startDocumentRead, useChatStore } from '../chatStore';
import type { AgentStep, Document } from '../../types';

describe('document replies shared by the composer, chat and library', () => {
    const older = [{ id: 'gone' } as Document];

    it('retains only unconfirmed upload labels, outside the saved choices', () => {
        const { addDraftDocuments, removeDraftDocument, clearDraftDocuments, releaseDraftChoices, setDocuments } = useChatStore.getState();
        const names = () => [...useChatStore.getState().draftUploadNames];
        const select = () => addDraftDocuments(['a', 'b'], [{ id: 'a', name: 'A.pdf' }, { id: 'b', name: 'B.pdf' }]);
        setDocuments([]);
        select();
        expect(names()).toEqual([['a', 'A.pdf'], ['b', 'B.pdf']]);
        expect(JSON.stringify(draftChoices())).not.toContain('A.pdf');
        setDocuments([{ id: 'a' } as Document]);
        expect(names()).toEqual([['b', 'B.pdf']]);
        removeDraftDocument('b');
        expect(names()).toEqual([]);
        select();
        clearDraftDocuments();
        expect(names()).toEqual([]);
        select();
        releaseDraftChoices();
        expect(names()).toEqual([]);
        setDocuments([]);
    });

    it('keeps the newer upload and its temporary label together when merging draft choices', () => {
        const { addDraftDocuments, clearDraftDocuments } = useChatStore.getState();
        const older = { ...draftChoices(), draftDocumentIds: ['previous'] };
        addDraftDocuments(['current'], [{ id: 'current', name: 'Estimate.pdf' }]);
        restoreDraftChoices(older, false);
        expect(draftChoices().draftDocumentIds).toEqual(['current']);
        expect([...useChatStore.getState().draftUploadNames]).toEqual([['current', 'Estimate.pdf']]);
        clearDraftDocuments();
        restoreDraftChoices(older, false);
        expect(draftChoices().draftDocumentIds).toEqual(['previous']);
        expect(useChatStore.getState().draftUploadNames.size).toBe(0);
        clearDraftDocuments();
    });

    it('accepts newer results in either response order', () => {
        const { setDocuments } = useChatStore.getState();
        for (const latestFirst of [true, false]) {
            const first = startDocumentRead();
            const last = startDocumentRead();
            if (latestFirst) expect(setDocuments([], last)).toBe(true);
            expect(setDocuments(older, first)).toBe(!latestFirst);
            if (!latestFirst) expect(setDocuments([], last)).toBe(true);
            expect(useChatStore.getState().documents).toEqual([]);
        }
    });

    it('preserves a local deletion when the previous chat finishes loading', () => {
        const { setDocuments } = useChatStore.getState();
        const beforeDelete = startDocumentRead();
        setDocuments([]);
        expect(setDocuments(older, beforeDelete)).toBe(false);
        expect(useChatStore.getState().documents).toEqual([]);
    });
});

const step = (id: number, label: string): AgentStep => ({
    id,
    type: 'thinking',
    label,
    active: true,
    timestamp: id,
});

describe('chatStore streaming state', () => {
    beforeEach(() => {
        // Reset the slice of state these tests touch.
        useChatStore.setState({
            isStreaming: false,
            streamingContent: '',
            agentSteps: [],
        });
    });

    it('resetStreaming clears the streaming flag, content, and steps in one call', () => {
        const s = useChatStore.getState();
        s.setStreaming(true);
        s.setStreamContent('partial answer from previous session');
        s.addAgentStep(step(1, 'analyzing'));

        // Sanity: state is populated as if a stream were in flight.
        expect(useChatStore.getState().isStreaming).toBe(true);
        expect(useChatStore.getState().streamingContent).not.toBe('');
        expect(useChatStore.getState().agentSteps).toHaveLength(1);

        // Switching sessions must wipe all of it so the new view starts clean
        // instead of mirroring the previous session's stream (issue #1580).
        useChatStore.getState().resetStreaming();

        const after = useChatStore.getState();
        expect(after.isStreaming).toBe(false);
        expect(after.streamingContent).toBe('');
        expect(after.agentSteps).toEqual([]);
    });

    it('resetStreaming is a no-op-safe call on already-clean state', () => {
        useChatStore.getState().resetStreaming();
        const after = useChatStore.getState();
        expect(after.isStreaming).toBe(false);
        expect(after.streamingContent).toBe('');
        expect(after.agentSteps).toEqual([]);
    });
});

describe('chatStore sidebar destinations', () => {
    beforeEach(() => {
        useChatStore.setState({ showMemoryDashboard: false, showSchedules: false, showDocLibrary: false, currentSessionId: null });
    });

    const open = {
        memory: () => useChatStore.getState().setShowMemoryDashboard(true),
        schedules: () => useChatStore.getState().setShowSchedules(true),
        documents: () => useChatStore.getState().setShowDocLibrary(true),
    };
    const shown = () => {
        const s = useChatStore.getState();
        return { memory: s.showMemoryDashboard, schedules: s.showSchedules, documents: s.showDocLibrary };
    };

    it.each([
        ['memory', 'documents'], ['schedules', 'documents'],
        ['documents', 'memory'], ['documents', 'schedules'],
    ] as const)('opening %s closes %s', (next, previous) => {
        open[previous]();
        open[next]();
        expect(shown()).toEqual({ memory: false, schedules: false, documents: false, [next]: true });
    });

    it.each([
        ['memory', () => useChatStore.getState().setShowMemoryDashboard(true)],
        ['schedules', () => useChatStore.getState().setShowSchedules(true)],
    ])('selecting a chat leaves the %s view', (_name, open) => {
        open();
        useChatStore.getState().setCurrentSession('session-1');
        const s = useChatStore.getState();
        expect(s.showMemoryDashboard).toBe(false);
        expect(s.showSchedules).toBe(false);
        expect(s.currentSessionId).toBe('session-1');
    });

    it('clearing the chat does not close a view opened right after', () => {
        useChatStore.getState().setCurrentSession(null);
        useChatStore.getState().setShowSchedules(true);
        expect(useChatStore.getState().showSchedules).toBe(true);
        expect(useChatStore.getState().currentSessionId).toBeNull();
    });

    it('memory and schedules are mutually exclusive', () => {
        useChatStore.getState().setShowMemoryDashboard(true);
        useChatStore.getState().setShowSchedules(true);
        expect(useChatStore.getState().showMemoryDashboard).toBe(false);
        expect(useChatStore.getState().showSchedules).toBe(true);
    });
});

describe('chatStore settings dialog', () => {
    it('opens on General by default, on a named section, and closes', () => {
        useChatStore.setState({ lastSettingsSection: 'general' });
        useChatStore.getState().openSettings();
        expect(useChatStore.getState().settingsSection).toBe('general');
        useChatStore.getState().openSettings('permissions');
        expect(useChatStore.getState().settingsSection).toBe('permissions');
        useChatStore.getState().closeSettings();
        expect(useChatStore.getState().settingsSection).toBeNull();
    });

    it('reopens on the section it was closed on', () => {
        useChatStore.getState().openSettings('privacy');
        useChatStore.getState().closeSettings();
        useChatStore.getState().openSettings();
        expect(useChatStore.getState().settingsSection).toBe('privacy');
    });

    it('a jump names its target and where it came from; picking a section clears it', () => {
        useChatStore.getState().jumpToSetting({ section: 'model', target: '#ctx-size', from: 'setup' });
        expect(useChatStore.getState().settingsSection).toBe('model');
        expect(useChatStore.getState().settingsJump).toEqual({ section: 'model', target: '#ctx-size', from: 'setup' });
        useChatStore.getState().openSettings('general');
        expect(useChatStore.getState().settingsJump).toBeNull();
    });
});

describe('chatStore running-sessions registry (#1580)', () => {
    beforeEach(() => {
        useChatStore.setState({ runningSessionIds: [] });
    });

    it('setRunningSessions stores the polled active set', () => {
        useChatStore.getState().setRunningSessions(['a', 'b']);
        expect(useChatStore.getState().runningSessionIds).toEqual(['a', 'b']);
    });

    it('setRunningSessions keeps a stable reference when the set is unchanged', () => {
        useChatStore.getState().setRunningSessions(['a', 'b']);
        const first = useChatStore.getState().runningSessionIds;

        // Same membership (order-insensitive) must not produce a new array, so
        // the 2.6s poll doesn't re-render the sidebar every tick.
        useChatStore.getState().setRunningSessions(['b', 'a']);
        expect(useChatStore.getState().runningSessionIds).toBe(first);
    });

    it('setRunningSessions replaces the array when membership changes', () => {
        useChatStore.getState().setRunningSessions(['a']);
        const first = useChatStore.getState().runningSessionIds;

        useChatStore.getState().setRunningSessions(['a', 'c']);
        const second = useChatStore.getState().runningSessionIds;

        expect(second).not.toBe(first);
        expect(second).toEqual(['a', 'c']);
    });

    it('clears to empty when no runs are active', () => {
        useChatStore.getState().setRunningSessions(['a']);
        useChatStore.getState().setRunningSessions([]);
        expect(useChatStore.getState().runningSessionIds).toEqual([]);
    });
});
