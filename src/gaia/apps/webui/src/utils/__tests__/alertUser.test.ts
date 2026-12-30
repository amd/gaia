// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach, expect, it, vi } from 'vitest';
import { useChatStore } from '../../stores/chatStore';
import { onLeaveWork, useWorkStore } from '../../stores/workStore';
import { showBanner } from '../alertUser';

const shown: { onclick?: () => void }[] = [];
vi.stubGlobal('Notification', class { static permission = 'granted'; onclick?: () => void; constructor() { shown.push(this); } });
window.focus = vi.fn();
afterEach(() => { shown.length = 0; useWorkStore.setState({ request: null }); });

it('a browser notification leaves My work for its chat', () => {
    useChatStore.setState({ currentSessionId: null });
    useWorkStore.setState({ request: { tab: 'tasks' } });
    showBanner('chat-1', 'Done', 'Your answer is ready');
    shown[0].onclick!();
    expect(useWorkStore.getState().request).toBeNull();
    expect(useChatStore.getState().currentSessionId).toBe('chat-1');
});

it('asks first when something in My work is being edited', () => {
    useChatStore.setState({ currentSessionId: null });
    useWorkStore.setState({ request: { tab: 'tasks' } });
    const ask = vi.fn();
    const off = onLeaveWork(ask);
    showBanner('chat-1', 'Done', 'Your answer is ready');
    shown[0].onclick!();
    off();
    expect(ask).toHaveBeenCalledOnce();
    expect(useChatStore.getState().currentSessionId).toBeNull();
});
