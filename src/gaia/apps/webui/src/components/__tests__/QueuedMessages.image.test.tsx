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

    it('shows just the chip when only a picture was sent', () => {
        show([{ id: 2, text: '![shot.png](/api/files/uploads/shot.png)', state: 'queued' }]);
        expect(screen.getByText('shot.png')).toBeTruthy();
        expect(screen.getByLabelText(/shot\.png/, { selector: 'button' })).toBeTruthy();
    });
});
