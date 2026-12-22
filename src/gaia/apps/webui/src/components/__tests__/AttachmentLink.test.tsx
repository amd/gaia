// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A sent message shows an attachment by the shortened name its composer chip used, title carrying the whole name (#7713). */

import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { AttachmentLink } from '../AttachmentLink';
import attachmentCss from '../AttachmentLink.css?raw';
import { middleTruncate } from '../../utils/format';

const LONG = 'a-very-long-meeting-recording-from-the-planning-session-with-dana-and-the-whole-team.wav';

describe('AttachmentLink', () => {
    it('shows a long file name shortened as the composer chip shortens it, with the whole name in the title', () => {
        render(<AttachmentLink href="/api/files/uploads/recording.wav">{LONG}</AttachmentLink>);

        const button = screen.getByRole('button');
        expect(button).toHaveTextContent(middleTruncate(LONG));
        expect(button.textContent).not.toBe(LONG);
        expect(button).toHaveAttribute('title', LONG);
        // The shortened text is not the whole name, so the full name is the accessible name.
        expect(button).toHaveAttribute('aria-label', LONG);
        expect(screen.getByRole('button', { name: LONG })).toBe(button);
    });

    it('shows a short file name whole, with no aria-label to override it', () => {
        render(<AttachmentLink href="/api/files/uploads/notes.txt">notes.txt</AttachmentLink>);

        const button = screen.getByRole('button', { name: 'notes.txt' });
        expect(button).toHaveTextContent('notes.txt');
        expect(button).not.toHaveAttribute('aria-label');
    });

    it('does not wrap the name mid-word', () => {
        const rule = attachmentCss.match(/\.attachment-link\s*\{([^}]*)\}/)?.[1] ?? '';
        expect(rule).toMatch(/white-space:\s*nowrap/);
        expect(rule).toMatch(/overflow:\s*hidden/);
    });
});
