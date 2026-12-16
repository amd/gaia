// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Sidebar } from '../Sidebar';
import { PrivacySettings } from '../settings/PrivacySettings';
import { useChatStore } from '../../stores/chatStore';
import { useModelStore } from '../../stores/modelStore';
import { stripIsolates } from '../../i18n/registry';
import * as api from '../../services/api';
import type { Session } from '../../types';

vi.mock('../../services/api');
vi.mock('../settings/UndoHistorySettings', () => ({ UndoHistorySettings: () => null }));
vi.mock('../settings/ChatRetentionSettings', () => ({ ChatRetentionSettings: () => null }));
vi.mock('../settings/SavedChatsSettings', () => ({ SavedChatsSettings: () => null }));

const EN_NOTE = 'This also removes it from Memory. What GAIA learned about you stays in About you.';
const AR_NOTE = 'يزيلها هذا من الذاكرة أيضًا. يبقى ما تعلّمه GAIA عنك في «About you».';
const EN_ALL = 'Deletes every chat and its messages, and removes them from Memory. Documents are kept, and what GAIA learned about you stays in About you.';
const AR_ALL = 'يحذف كل محادثة ورسائلها ويزيلها من الذاكرة. تبقى المستندات، ويبقى ما تعلّمه GAIA عنك في «About you».';

function chat(id: string, title: string): Session {
    const now = new Date().toISOString();
    return {
        id, title, created_at: now, updated_at: now,
        model: '', system_prompt: null, message_count: 2, document_ids: [], inference_remote: false,
    };
}

function setPhone(phone: boolean) {
    Object.defineProperty(window, 'matchMedia', {
        configurable: true,
        value: (query: string) => ({
            matches: phone && query === '(max-width: 768px)',
            media: query,
            addEventListener: vi.fn(),
            removeEventListener: vi.fn(),
        }),
    });
}

const plain = (text: string | null | undefined) => stripIsolates(text ?? '');

beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.deleteSession).mockResolvedValue(undefined);
    vi.mocked(api.getSettings).mockResolvedValue({ network_policy: 'cloud_allowed' } as never);
    useModelStore.setState({
        active: { provider: 'local', model: 'Gemma-4-E4B-it-GGUF', label: 'Gemma', remote: false, is_default: true },
    });
    useChatStore.setState({
        sessions: [chat('a', 'Trip plan')], currentSessionId: null, runningSessionIds: [], pendingDeleteIds: [],
        sidebarOpen: true, sidebarCollapsed: false, messageQueues: {}, systemStatus: null,
    });
});

afterEach(() => {
    act(() => useChatStore.getState().setLocale('en'));
    delete (window as { matchMedia?: unknown }).matchMedia;
});

describe('deleting a chat says what happens to Memory', () => {
    it('puts the Memory line on the desktop delete button, where the click starts the pending delete', () => {
        render(<Sidebar onNewChat={vi.fn()} />);
        const del = screen.getByRole('button', { name: 'Delete Trip plan' });
        expect(plain(del.getAttribute('title'))).toBe(`Delete\n${EN_NOTE}`);
        fireEvent.click(del);
        expect(screen.queryByText('Trip plan')).not.toBeInTheDocument();
        expect(screen.getByText('Chat deleted')).toBeInTheDocument();
        expect(api.deleteSession).not.toHaveBeenCalled();
    });

    it('keeps the Memory line on the button when the chat also holds unsent messages', () => {
        useChatStore.setState({ messageQueues: { a: [{ id: 'q1', text: 'hi', state: 'queued' }] } as never });
        render(<Sidebar onNewChat={vi.fn()} />);
        const title = plain(screen.getByRole('button', { name: 'Delete Trip plan' }).getAttribute('title'));
        expect(title).toBe(`Delete\n${EN_NOTE}`);
    });

    it('shows the Memory line in the phone menu, and deletes on one tap', () => {
        setPhone(true);
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.click(screen.getByRole('button', { name: 'More actions for Trip plan' }));
        const menu = screen.getByRole('dialog', { name: 'Chat actions' });
        expect(within(menu).getByText(EN_NOTE)).toBeInTheDocument();
        fireEvent.click(within(menu).getByRole('button', { name: 'Delete' }));
        expect(screen.queryByText('Trip plan')).not.toBeInTheDocument();
        expect(screen.getByText('Chat deleted')).toBeInTheDocument();
        expect(api.deleteSession).not.toHaveBeenCalled();
    });

    it('shows the Memory line in the right-click menu too', () => {
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.contextMenu(screen.getByRole('button', { name: 'Trip plan' }), { clientX: 80, clientY: 160 });
        const menu = screen.getByRole('menu', { name: 'Chat actions' });
        expect(within(menu).getByText(EN_NOTE)).toBeInTheDocument();
    });

    it('shows the Memory line in the phone menu in Arabic', () => {
        setPhone(true);
        act(() => useChatStore.getState().setLocale('ar'));
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.click(document.querySelector('.sb-row-more')!);
        const menu = screen.getByRole('dialog');
        expect(within(menu).getByText(new RegExp(AR_NOTE.slice(0, 12)))).toBeInTheDocument();
    });

    it('says it in Arabic, with the English after it', () => {
        act(() => useChatStore.getState().setLocale('ar'));
        render(<Sidebar onNewChat={vi.fn()} />);
        const del = document.querySelector('.sb-row-delete')!;
        const title = plain(del.getAttribute('title'));
        expect(title).toContain(AR_NOTE);
        expect(title).toContain(`(${EN_NOTE})`);
        fireEvent.click(del);
        expect(screen.getByText(/حُذفت المحادثة/)).toBeInTheDocument();
    });

    it('says it in the Settings > Privacy delete-all warning, in both languages', () => {
        const { unmount } = render(<PrivacySettings />);
        expect(plain(document.querySelector('.danger-warning')?.textContent)).toBe(EN_ALL);
        unmount();

        act(() => useChatStore.getState().setLocale('ar'));
        render(<PrivacySettings />);
        const warning = plain(document.querySelector('.danger-warning')?.textContent);
        expect(warning).toContain(AR_ALL);
        expect(warning).toContain(`(${EN_ALL})`);
    });
});
