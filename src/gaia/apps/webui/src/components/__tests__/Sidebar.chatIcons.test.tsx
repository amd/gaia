// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The icon at the start of a chat's row: what shows, when it arrives, and how to change it. */

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Sidebar } from '../Sidebar';
import { GeneralSettings } from '../settings/GeneralSettings';
import { useChatStore } from '../../stores/chatStore';
import * as api from '../../services/api';
import { CHAT_ICON_NAMES } from '../../utils/chatIcons';
import type { Session } from '../../types';

vi.mock('../../services/api');
const mockedApi = vi.mocked(api);

let next = 0;
function chat(title: string, over: Partial<Session> = {}): Session {
    const now = new Date().toISOString();
    return {
        id: `chat-${++next}`, title, pinned: false, created_at: now, updated_at: now,
        model: '', system_prompt: null, message_count: 2, document_ids: [], inference_remote: false,
        icon: 'chat', icon_hue: 'neutral', icon_is_custom: false, ...over,
    } as Session;
}

function show(...sessions: Session[]) {
    useChatStore.setState({ sessions });
    return render(<Sidebar onNewChat={vi.fn()} />);
}

const row = (title: string) => screen.getByTitle(title).closest('li')!;
const icon = (title: string) => row(title).querySelector<HTMLElement>('.chat-icon');
const update = (id: string, fields: Partial<Session>) => act(() => useChatStore.getState().updateSessionInList(id, fields));

function reducedMotion(on: boolean) {
    vi.stubGlobal('matchMedia', (query: string) => ({
        matches: on && query.includes('prefers-reduced-motion'), media: query,
        addEventListener: vi.fn(), removeEventListener: vi.fn(),
    }));
}

beforeEach(() => {
    vi.clearAllMocks();
    reducedMotion(false);
    useChatStore.setState({
        currentSessionId: null, runningSessionIds: [], queuedSessionIds: [], pendingDeleteIds: [],
        sidebarOpen: true, sidebarCollapsed: false, messageQueues: {}, chatIcons: true,
    });
});
afterEach(() => vi.unstubAllGlobals());

describe('a chat row', () => {
    it('draws the icon in its hue and keeps it out of the name', () => {
        show(chat('Lisbon trip', { icon: 'travel', icon_hue: 'moss' }));
        expect(icon('Lisbon trip')).toHaveAttribute('data-icon', 'travel');
        expect(icon('Lisbon trip')).toHaveAttribute('aria-hidden', 'true');
        expect(icon('Lisbon trip')!.querySelector('svg')).toHaveAttribute('data-hue', 'moss');
        expect(screen.getByTitle('Lisbon trip')).toHaveAccessibleName('Lisbon trip');
    });

    it('draws the plain chat icon for a name this version does not know', () => {
        show(chat('From the future', { icon: 'hologram', icon_hue: 'gold' }));
        expect(icon('From the future')).toHaveAttribute('data-icon', 'chat');
    });

    it.each([
        ['running', { runningSessionIds: ['x'] }, {}],
        ['queued', { queuedSessionIds: ['x'], runningSessionIds: ['x'] }, {}],
        ['failed', {}, { last_run_status: 'failed' }],
        ['done', {}, { last_run_status: 'done', unread: true }],
    ])('gives its place to the %s mark', (status, live, fields) => {
        useChatStore.setState(live);
        show(chat('Busy', { id: 'x', icon: 'travel', icon_hue: 'moss', ...fields } as Partial<Session>));
        expect(row('Busy')).toHaveAttribute('data-status', status);
        expect(row('Busy').querySelector('.sb-row-lead > :is(.status-ring, .status-eyes)')).toBeInTheDocument();
        expect(icon('Busy')).toBeNull();
    });

    it('keeps the private, pinned and unread marks', () => {
        show(chat('Quiet', { private: true, pinned: true, unread: true, icon: 'health', icon_hue: 'rose' } as Partial<Session>));
        expect(within(row('Quiet')).getByLabelText('Private chat')).toBeInTheDocument();
        expect(row('Quiet')).toHaveClass('is-unread');
        expect(screen.getByRole('heading', { name: 'Pinned' })).toBeInTheDocument();
        expect(icon('Quiet')).toHaveAttribute('data-icon', 'health');
    });
});

describe('the arrival', () => {
    const arriving = (title: string) => !!row(title).querySelector('.chat-icon.is-arriving');

    it('plays once, with the title, for the chat being named', () => {
        const s = chat('How do I get around Lisbon');
        show(s, chat('Old one', { icon: 'food', icon_hue: 'coral' }));
        expect(arriving(s.title)).toBe(false);
        update(s.id, { title: 'Lisbon transport', icon: 'travel', icon_hue: 'moss' });
        expect(arriving('Lisbon transport')).toBe(true);
        expect(row('Lisbon transport')).toHaveClass('is-arriving');
        expect(arriving('Old one')).toBe(false);

        // jsdom has no AnimationEvent, so React listens for the prefixed name here.
        const glyph = icon('Lisbon transport')!.querySelector('svg')!;
        for (const name of ['animationend', 'webkitAnimationEnd']) fireEvent(glyph, new Event(name, { bubbles: true }));
        expect(arriving('Lisbon transport')).toBe(false);
        update(s.id, { icon: 'food', icon_hue: 'coral' });
        expect(arriving('Lisbon transport')).toBe(false);
    });

    it('waits for the working mark to leave, without moving the title again', () => {
        const s = chat('How do I get around Lisbon');
        useChatStore.setState({ runningSessionIds: [s.id] });
        show(s);
        update(s.id, { title: 'Lisbon transport', icon: 'travel', icon_hue: 'moss' });
        expect(icon('Lisbon transport')).toBeNull();
        act(() => useChatStore.setState({ runningSessionIds: [] }));
        expect(arriving('Lisbon transport')).toBe(true);
        expect(row('Lisbon transport')).not.toHaveClass('is-arriving');
    });

    it('never plays when the list loads or a row comes back', () => {
        const s = chat('Lisbon transport', { icon: 'travel', icon_hue: 'moss' });
        show(s).unmount();
        show(s);
        expect(arriving('Lisbon transport')).toBe(false);
    });

    it('is skipped under reduced motion', () => {
        reducedMotion(true);
        const s = chat('How do I get around Lisbon');
        show(s);
        update(s.id, { icon: 'travel', icon_hue: 'moss' });
        expect(icon(s.title)).toHaveAttribute('data-icon', 'travel');
        expect(arriving(s.title)).toBe(false);
    });
});

describe('the picker', () => {
    const open = (title: string) => {
        fireEvent.contextMenu(screen.getByTitle(title), { clientX: 40, clientY: 40 });
        fireEvent.click(screen.getByRole('menuitem', { name: 'Change icon' }));
        return screen.getByRole('dialog', { name: 'Chat icon' });
    };
    const icons = (dialog: HTMLElement) => within(within(dialog).getByRole('radiogroup', { name: 'Icon' })).getAllByRole('radio');

    it('names every icon and colour, and starts on the current ones', () => {
        show(chat('Lisbon trip', { icon: 'travel', icon_hue: 'moss' }));
        const dialog = open('Lisbon trip');
        expect(icons(dialog)).toHaveLength(CHAT_ICON_NAMES.length);
        expect(within(dialog).getByRole('radio', { name: 'Travel' })).toBeChecked();
        expect(within(dialog).getByRole('radio', { name: 'Travel' })).toHaveFocus();
        expect(within(dialog).getByRole('radio', { name: 'Green' })).toBeChecked();
        expect(within(dialog).queryByRole('button', { name: 'Let GAIA pick' })).toBeNull();
    });

    it('moves with the arrows without picking, and Escape goes back to the row', () => {
        show(chat('Lisbon trip', { icon: 'travel', icon_hue: 'moss' }));
        const dialog = open('Lisbon trip');
        fireEvent.keyDown(document.activeElement!, { key: 'ArrowRight' });
        expect(document.activeElement).toHaveAccessibleName('Car');
        expect(mockedApi.updateSession).not.toHaveBeenCalled();
        fireEvent.keyDown(document.activeElement!, { key: 'Escape' });
        expect(dialog).not.toBeInTheDocument();
        expect(screen.getByTitle('Lisbon trip')).toHaveFocus();
    });

    it('saves an icon and then a colour, and the row shows them at once', async () => {
        const s = chat('Lisbon trip', { icon: 'travel', icon_hue: 'moss' });
        mockedApi.updateSession.mockImplementation(async (_id, f) => ({ ...s, ...f, icon_hue: f.icon_hue ?? 'rose', icon_is_custom: true }) as Session);
        show(s);
        const dialog = open('Lisbon trip');
        fireEvent.click(within(dialog).getByRole('radio', { name: 'Music' }));
        expect(icon('Lisbon trip')).toHaveAttribute('data-icon', 'music');
        expect(icon('Lisbon trip')).not.toHaveClass('is-arriving');
        await waitFor(() => expect(mockedApi.updateSession).toHaveBeenLastCalledWith(s.id, { icon: 'music', icon_hue: undefined }));
        fireEvent.click(within(dialog).getByRole('radio', { name: 'Teal' }));
        await waitFor(() => expect(mockedApi.updateSession).toHaveBeenLastCalledWith(s.id, { icon: 'music', icon_hue: 'teal' }));
        expect(icon('Lisbon trip')!.querySelector('svg')).toHaveAttribute('data-hue', 'teal');
    });

    it('hands the choice back to GAIA', async () => {
        const s = chat('Lisbon trip', { icon: 'music', icon_hue: 'teal', icon_is_custom: true });
        mockedApi.updateSession.mockResolvedValue({ ...s, icon: 'travel', icon_hue: 'moss', icon_is_custom: false });
        show(s);
        fireEvent.click(within(open('Lisbon trip')).getByRole('button', { name: 'Let GAIA pick' }));
        await waitFor(() => expect(icon('Lisbon trip')).toHaveAttribute('data-icon', 'travel'));
        expect(mockedApi.updateSession).toHaveBeenCalledWith(s.id, { icon: 'auto', icon_hue: undefined });
        expect(screen.queryByRole('dialog', { name: 'Chat icon' })).toBeNull();
    });

    it('puts the old icon back and says so when saving fails', async () => {
        mockedApi.updateSession.mockRejectedValue(new Error('no server'));
        show(chat('Lisbon trip', { icon: 'travel', icon_hue: 'moss' }));
        fireEvent.click(within(open('Lisbon trip')).getByRole('radio', { name: 'Music' }));
        expect(await screen.findByText(/Couldn't change the icon/)).toBeInTheDocument();
        expect(icon('Lisbon trip')).toHaveAttribute('data-icon', 'travel');
    });
});

describe('turning icons off', () => {
    it('hides the ones GAIA picked and keeps the ones you picked', () => {
        localStorage.removeItem('gaia-chat-icons');
        const settings = render(<GeneralSettings />);
        const toggle = settings.getByRole('checkbox', { name: 'Chat icons' });
        expect(toggle).toBeChecked();
        fireEvent.click(toggle);
        expect(localStorage.getItem('gaia-chat-icons')).toBe('false');
        settings.unmount();

        show(chat('Auto', { icon: 'travel', icon_hue: 'moss' }), chat('Mine', { icon: 'music', icon_hue: 'rose', icon_is_custom: true }));
        expect(icon('Auto')).toBeNull();
        expect(icon('Mine')).toHaveAttribute('data-icon', 'music');
        localStorage.removeItem('gaia-chat-icons');
    });
});
