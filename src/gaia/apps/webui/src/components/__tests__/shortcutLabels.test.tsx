// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Sidebar } from '../Sidebar';
import { GeneralSettings } from '../settings/GeneralSettings';
import { useChatStore } from '../../stores/chatStore';

vi.mock('../../services/api');

function onPlatform(platform: string) {
    vi.spyOn(navigator, 'platform', 'get').mockReturnValue(platform);
}

beforeEach(() => {
    useChatStore.setState({
        sessions: [], currentSessionId: null, runningSessionIds: [], pendingDeleteIds: [],
        sidebarOpen: true, sidebarCollapsed: false, settingsSection: null,
        showMemoryDashboard: false, showSchedules: false, messageQueues: {},
    });
});

afterEach(() => {
    vi.restoreAllMocks();
    delete window.gaiaAPI;
});

function shortcutList(): string[] {
    return Array.from(document.querySelectorAll('.shortcut-list kbd')).map((k) => k.textContent ?? '');
}

describe('shortcut labels', () => {
    it('show ⌘ on macOS', () => {
        onPlatform('MacIntel');
        render(<GeneralSettings />);
        expect(shortcutList()).toEqual(['⇧⌘O', '⌘K', '⌘B', '⌘,', '⌘/', 'F1', 'Enter', '⇧Enter', '↑', 'Esc']);
    });

    it('show Ctrl on Windows and Linux', () => {
        onPlatform('Win32');
        render(<GeneralSettings />);
        expect(shortcutList()).toEqual(['Ctrl+Shift+O', 'Ctrl+K', 'Ctrl+B', 'Ctrl+,', 'Ctrl+/', 'F1', 'Enter', 'Shift+Enter', '↑', 'Esc']);
    });

    it('show ⌘N / Ctrl+N for New chat in the desktop app', () => {
        window.gaiaAPI = {} as typeof window.gaiaAPI;
        onPlatform('MacIntel');
        const { unmount } = render(<GeneralSettings />);
        expect(shortcutList()[0]).toBe('⌘N');
        unmount();

        onPlatform('Win32');
        render(<GeneralSettings />);
        expect(shortcutList()[0]).toBe('Ctrl+N');
    });

    it('marks every shortcut keycap dir="ltr" so RTL does not reverse key order', () => {
        onPlatform('MacIntel');
        render(<GeneralSettings />);
        const kbds = Array.from(document.querySelectorAll('.shortcut-list kbd'));
        expect(kbds.length).toBeGreaterThan(0);
        for (const kbd of kbds) {
            expect(kbd).toHaveAttribute('dir', 'ltr');
        }
    });

    it('match the platform in sidebar tooltips', () => {
        onPlatform('MacIntel');
        const { unmount } = render(<Sidebar onNewChat={vi.fn()} />);
        expect(screen.getByTitle('New chat (⇧⌘O)')).toBeInTheDocument();
        expect(screen.getByTitle('Settings (⌘,)')).toBeInTheDocument();
        expect(screen.getByTitle('Collapse sidebar (⌘B)')).toBeInTheDocument();
        expect(screen.getByLabelText('Search chats (⌘K)')).toBeInTheDocument();
        unmount();

        onPlatform('Linux x86_64');
        const { unmount: unmountLinux } = render(<Sidebar onNewChat={vi.fn()} />);
        expect(screen.getByTitle('New chat (Ctrl+Shift+O)')).toBeInTheDocument();
        expect(screen.getByTitle('Settings (Ctrl+,)')).toBeInTheDocument();
        unmountLinux();

        window.gaiaAPI = {} as typeof window.gaiaAPI;
        onPlatform('MacIntel');
        const { unmount: unmountMacDesktop } = render(<Sidebar onNewChat={vi.fn()} />);
        const macNewChat = screen.getByTitle('New chat (⌘N)');
        expect(macNewChat).toBeInTheDocument();
        expect(macNewChat.querySelector('.sb-nav-kbd')).toHaveTextContent('⌘N');
        expect(macNewChat.querySelector('.sb-nav-kbd')).toHaveAttribute('dir', 'ltr');
        unmountMacDesktop();

        onPlatform('Win32');
        render(<Sidebar onNewChat={vi.fn()} />);
        const winNewChat = screen.getByTitle('New chat (Ctrl+N)');
        expect(winNewChat).toBeInTheDocument();
        expect(winNewChat.querySelector('.sb-nav-kbd')).toHaveTextContent('Ctrl+N');
    });
});
