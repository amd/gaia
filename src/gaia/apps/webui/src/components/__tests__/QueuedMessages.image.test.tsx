// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A queued message with a picture shows its typed text and a file-name chip, not image markdown. */

import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { QueuedMessages } from '../QueuedMessages';
import type { QueuedMessage } from '../../utils/messageQueue';

function show(items: QueuedMessage[]) {
    render(<QueuedMessages items={items} onRemove={() => {}} onRetry={() => {}} />);
}

describe('a queued message with a picture', () => {
    it('shows the typed text and the file name, never the markdown', () => {
        show([{ id: 1, text: 'What does this picture say?\n\n![pic2.png](/api/files/uploads/pic2.png)', state: 'queued' }]);
        expect(screen.getByText('What does this picture say?')).toBeTruthy();
        expect(screen.getByText('pic2.png')).toBeTruthy();
        expect(document.body.textContent).not.toContain('![');
        expect(document.body.textContent).not.toContain('/api/files/uploads');
    });

    it('shows document names and keeps a large batch behind its count, with no upload URLs', () => {
        const links = ['notes.txt', 'invoice.pdf', 'data.csv', 'photo.png'].map((name) =>
            (name.endsWith('.png') ? '!' : '') + '[' + name + '](/api/files/uploads/' + name + ')');
        show([{ id: 1, text: 'Compare them\n\n' + links.join('\n'), state: 'queued' }]);
        expect(screen.getByText('Compare them')).toBeVisible();
        const group = screen.getByText('4 files').closest('details')!;
        expect(group.open).toBe(false);
        expect(document.body.textContent).not.toContain('/api/files/uploads');
        group.open = true;
        expect(screen.getByText('invoice.pdf')).toBeVisible();
        expect(screen.getByText('photo.png')).toBeVisible();
    });

    it('mounts one preview for 300 waiting messages and immediately reveals a failure', () => {
        const attempts: QueuedMessage[] = Array.from({ length: 300 }, (_, id) =>
            ({ id, text: id ? 'message ' + id : '[summary.pdf](/api/files/uploads/summary.pdf)', state: 'queued' }));
        const actions = { onRemove: () => {}, onRetry: () => {} };
        const view = render(<QueuedMessages items={attempts} {...actions} />);
        expect(screen.getByRole('button', { name: '300 queued summary.pdf' })).toBeVisible();
        expect(view.container.querySelectorAll('.queued-message')).toHaveLength(0);
        expect(view.container.textContent).not.toContain('/api/files/uploads');
        const failed: QueuedMessage = { ...attempts[2], state: 'failed', error: 'offline' };
        view.rerender(<QueuedMessages items={[attempts[0], attempts[1], failed]} {...actions} />);
        expect(screen.getByRole('button', { name: 'Send again: message 2' })).toBeVisible();
        expect(screen.getByText('Not sent. offline')).toBeVisible();
    });

    it('shows just the chip when only a picture was sent', () => {
        show([{ id: 2, text: '![shot.png](/api/files/uploads/shot.png)', state: 'queued' }]);
        expect(screen.getByText('shot.png')).toBeTruthy();
        expect(screen.getByLabelText(/shot\.png/, { selector: 'button' })).toBeTruthy();
    });
});
