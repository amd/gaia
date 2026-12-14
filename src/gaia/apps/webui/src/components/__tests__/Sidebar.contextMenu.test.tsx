// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Sidebar } from '../Sidebar';
import { useChatStore } from '../../stores/chatStore';
import { flushUndo, resetUndo } from '../../stores/undoStore';
import { useModelStore } from '../../stores/modelStore';
import * as api from '../../services/api';
import type { Session } from '../../types';

vi.mock('../../services/api');

const mockedApi = vi.mocked(api);

const ID_A = 'a1b2c3d4-0000-4000-8000-000000000001';
const ID_B = 'a1b2c3d4-0000-4000-8000-000000000002';

function chat(id: string, title: string, pinned = false): Session {
    const now = new Date().toISOString();
    return {
        id, title, pinned, created_at: now, updated_at: now,
        model: '', system_prompt: null, message_count: 2, document_ids: [], inference_remote: false,
    };
}

const menu = () => screen.getByRole('menu', { name: 'Chat actions' });
const rowButton = (title: string) => screen.getByRole('button', { name: new RegExp(`^${title}(,|$)`) });

let writeText: ReturnType<typeof vi.fn>;

beforeEach(() => {
    resetUndo();
    vi.clearAllMocks();
    writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', {
        configurable: true,
        value: { writeText },
    });
    mockedApi.updateSession.mockResolvedValue(chat(ID_A, 'x'));
    mockedApi.pinSession.mockResolvedValue(undefined as never);
    mockedApi.deleteSession.mockResolvedValue(undefined);
    useModelStore.setState({
        active: { provider: 'local', model: 'Gemma-4-E4B-it-GGUF', label: 'Gemma', remote: false, is_default: true },
    });
    useChatStore.setState({
        sessions: [chat(ID_A, 'Trip plan'), chat(ID_B, 'Tax questions')],
        currentSessionId: null, runningSessionIds: [], pendingDeleteIds: [],
        sidebarOpen: true, sidebarCollapsed: false, messageQueues: {},
    });
});

afterEach(() => {
    vi.restoreAllMocks();
});

describe('Sidebar desktop context menu', () => {
    it('opens on right-click without selecting the chat and highlights the row', () => {
        render(<Sidebar onNewChat={vi.fn()} />);
        const btn = rowButton('Trip plan');
        fireEvent.contextMenu(btn, { clientX: 120, clientY: 200 });

        expect(useChatStore.getState().currentSessionId).toBeNull();
        expect(btn.closest('.sb-row')).toHaveClass('is-menu-open');
        const m = menu();
        expect(within(m).getByRole('menuitem', { name: 'Rename' })).toHaveFocus();
        expect(within(m).getByRole('menuitem', { name: 'Pin' })).toBeInTheDocument();
        expect(within(m).getByRole('menuitem', { name: 'Copy session ID' })).toHaveAttribute('title', ID_A);
        expect(within(m).getByText(ID_A)).toBeInTheDocument();
        expect(within(m).getByRole('menuitem', { name: 'Copy title' })).toBeInTheDocument();
        expect(within(m).getByRole('menuitem', { name: 'Delete' })).toBeInTheDocument();
    });

    it('copies the full session ID and shows confirmation', async () => {
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.contextMenu(rowButton('Trip plan'), { clientX: 80, clientY: 160 });
        fireEvent.click(within(menu()).getByRole('menuitem', { name: 'Copy session ID' }));

        expect(screen.queryByRole('menu')).not.toBeInTheDocument();
        await waitFor(() => expect(writeText).toHaveBeenCalledExactlyOnceWith(ID_A));
        expect(await screen.findByText('Session ID copied')).toBeInTheDocument();
    });

    it('copies the chat title and shows confirmation', async () => {
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.contextMenu(rowButton('Tax questions'), { clientX: 80, clientY: 200 });
        fireEvent.click(within(menu()).getByRole('menuitem', { name: 'Copy title' }));

        expect(screen.queryByRole('menu')).not.toBeInTheDocument();
        await waitFor(() => expect(writeText).toHaveBeenCalledExactlyOnceWith('Tax questions'));
        expect(await screen.findByText('Title copied')).toBeInTheDocument();
    });

    it('surfaces an error alert when copying to the clipboard fails', async () => {
        writeText.mockRejectedValueOnce(new Error('clipboard denied'));
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.contextMenu(rowButton('Trip plan'), { clientX: 80, clientY: 160 });
        fireEvent.click(within(menu()).getByRole('menuitem', { name: 'Copy session ID' }));

        expect(await screen.findByRole('alert')).toHaveTextContent("Couldn't copy: clipboard denied");
        expect(screen.queryByText('Session ID copied')).not.toBeInTheDocument();
    });

    it('starts inline rename from the context menu and saves on Enter', async () => {
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.contextMenu(rowButton('Tax questions'), { clientX: 90, clientY: 180 });
        fireEvent.click(within(menu()).getByRole('menuitem', { name: 'Rename' }));

        expect(screen.queryByRole('menu')).not.toBeInTheDocument();
        const input = screen.getByRole('textbox', { name: 'Rename Tax questions' });
        fireEvent.change(input, { target: { value: 'Taxes 2026' } });
        fireEvent.keyDown(input, { key: 'Enter' });
        await waitFor(() => expect(mockedApi.updateSession).toHaveBeenCalledExactlyOnceWith(
            ID_B, { title: 'Taxes 2026', title_is_custom: true },
        ));
        expect(screen.queryByRole('textbox')).not.toBeInTheDocument();

        // Moving the renamed chat into Pinned remounts its row; it must not re-open the rename input.
        fireEvent.contextMenu(rowButton('Taxes 2026'), { clientX: 90, clientY: 180 });
        fireEvent.click(within(menu()).getByRole('menuitem', { name: 'Pin' }));
        await waitFor(() => expect(mockedApi.pinSession).toHaveBeenCalledWith(ID_B, true));
        expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
    });

    it('leaves native right-click alone while inline renaming a title', () => {
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.click(screen.getByRole('button', { name: 'Rename Trip plan' }));
        const input = screen.getByRole('textbox', { name: 'Rename Trip plan' });
        const notPrevented = fireEvent.contextMenu(input, { clientX: 90, clientY: 180 });
        expect(notPrevented).toBe(true);
        expect(screen.queryByRole('menu')).not.toBeInTheDocument();
    });

    it('pins and unpins from the context menu', async () => {
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.contextMenu(rowButton('Trip plan'), { clientX: 80, clientY: 160 });
        fireEvent.click(within(menu()).getByRole('menuitem', { name: 'Pin' }));
        await waitFor(() => expect(mockedApi.pinSession).toHaveBeenCalledExactlyOnceWith(ID_A, true));
        expect(screen.queryByRole('menu')).not.toBeInTheDocument();

        fireEvent.contextMenu(rowButton('Trip plan'), { clientX: 80, clientY: 160 });
        fireEvent.click(within(menu()).getByRole('menuitem', { name: 'Unpin' }));
        await waitFor(() => expect(mockedApi.pinSession).toHaveBeenLastCalledWith(ID_A, false));
    });

    it('requires a second click to delete and resets confirmation when opening on another row', async () => {
        useChatStore.setState({
            messageQueues: { [ID_A]: [{ id: 'q1', text: 'hi', state: 'queued' }] } as never,
        });
        render(<Sidebar onNewChat={vi.fn()} />);
        fireEvent.contextMenu(rowButton('Trip plan'), { clientX: 80, clientY: 160 });
        fireEvent.click(within(menu()).getByRole('menuitem', { name: 'Delete' }));
        expect(mockedApi.deleteSession).not.toHaveBeenCalled();
        expect(within(menu()).getByRole('menuitem', { name: 'Delete 1 unsent? Click again' })).toBeInTheDocument();

        // Right-clicking a different chat moves the menu there and resets the delete step.
        fireEvent.contextMenu(rowButton('Tax questions'), { clientX: 90, clientY: 210 });
        expect(screen.getAllByRole('menu')).toHaveLength(1);
        expect(within(menu()).getByRole('menuitem', { name: 'Copy session ID' })).toHaveAttribute('title', ID_B);
        expect(within(menu()).getByRole('menuitem', { name: 'Delete' })).toBeInTheDocument();

        fireEvent.click(within(menu()).getByRole('menuitem', { name: 'Delete' }));
        fireEvent.click(within(menu()).getByRole('menuitem', { name: 'Delete? Click again' }));
        act(() => flushUndo());
        await waitFor(() => expect(mockedApi.deleteSession).toHaveBeenCalledExactlyOnceWith(ID_B));
        expect(screen.queryByRole('menu')).not.toBeInTheDocument();
    });

    it('supports arrow-key navigation, closes on Escape back onto the row, and closes on outside click', () => {
        render(<Sidebar onNewChat={vi.fn()} />);
        const btn = rowButton('Trip plan');
        fireEvent.contextMenu(btn, { clientX: 80, clientY: 160 });

        const items = within(menu()).getAllByRole('menuitem');
        expect(items[0]).toHaveFocus();
        fireEvent.keyDown(document, { key: 'ArrowDown' });
        expect(items[1]).toHaveFocus();
        fireEvent.keyDown(document, { key: 'End' });
        expect(items[items.length - 1]).toHaveFocus();
        fireEvent.keyDown(document, { key: 'Home' });
        expect(items[0]).toHaveFocus();
        fireEvent.keyDown(document, { key: 'ArrowUp' });
        expect(items[items.length - 1]).toHaveFocus();

        fireEvent.keyDown(document, { key: 'Escape' });
        expect(screen.queryByRole('menu')).not.toBeInTheDocument();
        expect(btn).toHaveFocus();

        fireEvent.contextMenu(btn, { clientX: 80, clientY: 160 });
        expect(menu()).toBeInTheDocument();
        fireEvent.mouseDown(document.body);
        expect(screen.queryByRole('menu')).not.toBeInTheDocument();
    });
});
