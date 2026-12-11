// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ShortcutsDialog, visibleShortcuts } from '../ShortcutsDialog';

afterEach(() => {
    vi.restoreAllMocks();
    delete window.gaiaAPI;
});

describe('ShortcutsDialog', () => {
    it('lists every shortcut with its keys', () => {
        render(<ShortcutsDialog onClose={vi.fn()} />);
        const dialog = screen.getByRole('dialog', { name: 'Keyboard shortcuts' });
        expect(dialog.querySelectorAll('.shortcuts-row')).toHaveLength(visibleShortcuts().length);
        expect(dialog).toHaveTextContent('New chat');
        expect(dialog).toHaveTextContent('Search chats');
        expect(dialog).toHaveTextContent('Stop the answer');
        expect(dialog).toHaveTextContent('Shift+Enter');
        // Up-arrow works in an empty message box, so the list has to say so (#7709).
        expect(dialog).toHaveTextContent('Edit your last message');
    });

    it('shows ⌘N for New chat in the macOS desktop app', () => {
        window.gaiaAPI = {} as typeof window.gaiaAPI;
        vi.spyOn(navigator, 'platform', 'get').mockReturnValue('MacIntel');
        render(<ShortcutsDialog onClose={vi.fn()} />);
        const dialog = screen.getByRole('dialog', { name: 'Keyboard shortcuts' });
        expect(dialog.querySelector('.shortcuts-row kbd')).toHaveTextContent('⌘N');
    });

    it('closes on Escape and on its close button', () => {
        const onClose = vi.fn();
        render(<ShortcutsDialog onClose={onClose} />);
        fireEvent.keyDown(document, { key: 'Escape' });
        fireEvent.click(screen.getByRole('button', { name: 'Close keyboard shortcuts' }));
        expect(onClose).toHaveBeenCalledTimes(2);
    });
});
