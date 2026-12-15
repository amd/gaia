// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A screenshot a step returned opens in the app's own viewer: the browser has no Agent UI token and shows a 401. */

import { fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { AgentActivity } from '../AgentActivity';
import { useChatStore } from '../../stores/chatStore';
import type { AgentStep } from '../../types';

vi.mock('../../services/api');

afterEach(() => useChatStore.setState({ locale: 'en' }));

const SHOT = '/api/files/uploads/tool-1797365009650-1.png';

const steps: AgentStep[] = [
    {
        id: 1,
        type: 'tool',
        label: 'Using tool',
        tool: 'mcp_cua-driver_get_window_state',
        active: false,
        success: true,
        timestamp: 1,
        images: [SHOT],
    } as AgentStep,
];

/** Renders the turn and opens its step list, where the step's row shows the screenshot. */
function showRow() {
    const { container } = render(<AgentActivity steps={steps} isActive={true} />);
    fireEvent.click(container.querySelector('button[aria-expanded="false"]')!);
}

it('shows the screenshot as a button, never a link the browser would open', () => {
    showRow();
    const tile = screen.getByRole('button', { name: 'Open tool-1797365009650-1.png full size' });
    expect(tile.querySelector('img')).toHaveAttribute('src', SHOT);
    expect(document.querySelector(`a[href="${SHOT}"]`)).toBeNull();
});

it('opens the screenshot full size inside the app, and Escape closes it', () => {
    showRow();
    fireEvent.click(screen.getByRole('button', { name: 'Open tool-1797365009650-1.png full size' }));
    const viewer = screen.getByRole('dialog');
    expect(within(viewer).getByRole('img')).toHaveAttribute('src', SHOT);
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).toBeNull();
});
