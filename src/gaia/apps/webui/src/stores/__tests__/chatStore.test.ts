// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, beforeEach } from 'vitest';
import { useChatStore } from '../chatStore';
import type { AgentStep } from '../../types';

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

    it('asks for the section list only on a plain open, or on the way back to it (#11260)', () => {
        const list = () => useChatStore.getState().settingsList;
        useChatStore.getState().openSettings();
        expect(list()).toBe(true);
        useChatStore.getState().openSettings('privacy');
        expect(list()).toBe(false);
        useChatStore.getState().showSettingsList();
        expect(list()).toBe(true);
        expect(useChatStore.getState().settingsSection).toBe('privacy');
        useChatStore.getState().jumpToSetting({ section: 'model', target: '#ctx-size' });
        expect(list()).toBe(false);
        useChatStore.getState().openSettings();
        useChatStore.getState().openConnectorSettings('google');
        expect(list()).toBe(false);
        useChatStore.getState().openSettings();
        useChatStore.getState().closeSettings();
        expect(list()).toBe(false);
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
