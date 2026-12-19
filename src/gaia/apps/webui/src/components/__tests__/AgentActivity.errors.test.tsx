// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { AgentActivity, consolidateSteps, stepsSummary } from '../AgentActivity';
import type { AgentStep } from '../../types';

vi.mock('../../services/api');

const failure = "GAIA couldn't start its agent. Send your message again.";

it('shows a failed turn\'s error without a click', () => {
    const steps: AgentStep[] = [
        { id: 1, type: 'error', label: 'Error', detail: failure, active: false, success: false, timestamp: 1 },
    ];
    render(<AgentActivity steps={[...steps, { ...steps[0], id: 2, type: 'thinking', detail: 'Retrying.' }]} isActive={false} />);

    // A failed turn stays open: no summary line stands between the user and the error.
    expect(document.querySelector('.flow-steps-summary')).toBeNull();
    expect(screen.getByText(failure)).toBeVisible();
});

it('lets the error text pick its own direction so English keeps its punctuation in Arabic', () => {
    const steps: AgentStep[] = [
        { id: 1, type: 'error', label: 'Error', detail: failure, active: false, success: false, timestamp: 1 },
    ];
    render(<AgentActivity steps={steps} isActive={false} />);

    expect(screen.getByText(failure)).toHaveAttribute('dir', 'auto');
});

it('keeps steps whose only failure is a tool result folded', () => {
    const steps: AgentStep[] = [
        { id: 1, type: 'tool', label: 'Using tool', tool: 'read_file', active: false, success: false, timestamp: 1 },
        { id: 2, type: 'tool', label: 'Using tool', tool: 'read_file', detail: 'b', active: false, success: true, timestamp: 2 },
    ];
    render(<AgentActivity steps={steps} isActive={false} />);

    expect(screen.getByRole('button', { name: /Read 2 files/ })).toHaveAttribute('aria-expanded', 'false');
});

it('keeps a turn with a policy block open, and names the block in a summary', () => {
    const steps: AgentStep[] = [
        { id: 1, type: 'policy_alert', label: 'Policy blocked run_shell_command', tool: 'run_shell_command', decision: 'BLOCK', reason: 'Not allowed here.', ruleIds: [], active: false, success: false, timestamp: 1 },
        { id: 2, type: 'thinking', label: 'Thinking', detail: 'Try another way.', active: false, timestamp: 2 },
    ];
    render(<AgentActivity steps={steps} isActive={false} />);

    expect(document.querySelector('.flow-steps-summary')).toBeNull();
    expect(screen.getByText('Not allowed here.')).toBeVisible();
    expect(stepsSummary(consolidateSteps(steps, false))).toBe('Blocked by policy');
});

it('does not head a run whose only memory call failed "Saved to memory"', () => {
    const steps: AgentStep[] = [
        { id: 1, type: 'thinking', label: 'Thinking', detail: 'Store it as sensitive.', active: false, timestamp: 1 },
        { id: 2, type: 'tool', label: 'Using remember', tool: 'remember', active: false, success: false, result: 'Invalid category', timestamp: 2 },
        { id: 3, type: 'thinking', label: 'Thinking', detail: 'Use another category.', active: false, timestamp: 3 },
    ];
    render(<AgentActivity steps={steps} isActive={false} />);

    // The turn went on and answered, so the line says it calmly; the row still says it failed.
    expect(screen.getByRole('button', { name: /^Tried saving to memory/ })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Saved to memory/ })).toBeNull();
});

it('says a blocked page fetch in plain words inside the step and keeps the site name on the row', () => {
    const steps: AgentStep[] = [
        {
            id: 1, type: 'tool', label: 'Using fetch_page', tool: 'fetch_page', active: false, success: false, timestamp: 1,
            narration: 'Fetching page: accuweather.com/…/paris/623',
            result: 'Error fetching page: 403 Client Error: Forbidden for url: https://www.accuweather.com/en/fr/paris/623',
        },
    ];
    const { container } = render(<AgentActivity steps={steps} isActive={false} />);
    fireEvent.click(screen.getAllByRole('button')[0]);

    expect(screen.getByText('Site blocked it (403)')).toHaveClass('flow-io-reason');
    expect(screen.getByText('Fetching page: accuweather.com/…/paris/623')).toBeVisible();
    expect(container.querySelector('.flow-tool-failure')).toHaveTextContent(/^failed$/);
});

it('shows the friendly fetch-failed label on gaiacpp web_fetch failures and keeps the detail inside', () => {
    const detail = 'Could not look up nonexistent.invalid. Check the host name and network connection.';
    const steps: AgentStep[] = [
        {
            id: 1, type: 'tool', label: 'Using fetch_page', tool: 'fetch_page', active: false, success: false, timestamp: 1,
            narration: 'Fetching page: nonexistent.invalid/demo',
            result: detail,
        },
    ];
    const { container } = render(<AgentActivity steps={steps} isActive={false} />);
    fireEvent.click(screen.getAllByRole('button')[0]);

    expect(container.querySelector('.flow-tool-failure')).toHaveTextContent(/^failed$/);
    expect(container.querySelector('.flow-io-reason')).toHaveTextContent("Couldn't be loaded");
    expect(screen.getByText(detail)).toBeVisible();
});

it('recognizes HTTP 403 from gaiacpp web_fetch as site blocked', () => {
    const steps: AgentStep[] = [
        {
            id: 1, type: 'tool', label: 'Using fetch_page', tool: 'fetch_page', active: false, success: false, timestamp: 1,
            narration: 'Fetching page: example.com/private',
            result: 'GET https://example.com/private returned HTTP 403: Forbidden',
        },
    ];
    const { container } = render(<AgentActivity steps={steps} isActive={false} />);
    fireEvent.click(screen.getAllByRole('button')[0]);

    expect(container.querySelector('.flow-io-reason')).toHaveTextContent('Site blocked it (403)');
});
