// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Full access sends a "didn't ask first" status before every call; the timeline shows one chip, not a line each. */

import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { AgentActivity, autoApprovalMode } from '../AgentActivity';
import { useChatStore } from '../../stores/chatStore';
import type { AgentStep } from '../../types';

vi.mock('../../services/api');

afterEach(() => useChatStore.setState({ locale: 'en' }));

const NOTICE = "Full access is on, so GAIA didn't ask first.";

/** n shell calls, each preceded by the status the server sends under Full access. */
function fullAccessTurn(n: number): AgentStep[] {
    const steps: AgentStep[] = [];
    for (let i = 0; i < n; i++) {
        steps.push({ id: i * 2 + 1, type: 'status', label: `${NOTICE} Running command: echo ${i}`, active: false, success: false, timestamp: i * 2 + 1 });
        steps.push({ id: i * 2 + 2, type: 'tool', label: 'Using tool', tool: 'run_shell_command', active: false, success: true, timestamp: i * 2 + 2 });
    }
    return steps;
}

it('folds 107 auto-approved calls into one chip instead of 107 warning lines', () => {
    render(<AgentActivity steps={fullAccessTurn(107)} isActive={false} />);
    expect(screen.queryByText(/didn't ask first/)).toBeNull();
    const chip = screen.getByRole('button', { name: 'Full access: 107 actions ran without asking' });
    expect(chip).toHaveAttribute('title', NOTICE);
    expect(chip).toHaveAttribute('aria-expanded', 'false');
});

it('opens the full notice and every action on click', () => {
    render(<AgentActivity steps={fullAccessTurn(3)} isActive={false} />);
    fireEvent.click(screen.getByRole('button', { name: 'Full access: 3 actions ran without asking' }));
    const note = screen.getByRole('note');
    expect(note).toHaveTextContent(NOTICE);
    expect(note.querySelectorAll('li')).toHaveLength(3);
    expect(note).toHaveTextContent('echo 2');
});

it('keeps the chip when the group is opened, without restoring the per-call lines', () => {
    const steps: AgentStep[] = [
        ...fullAccessTurn(2),
        { id: 50, type: 'tool', label: 'Using tool', tool: 'write_file', active: false, success: true, timestamp: 50 },
    ];
    render(<AgentActivity steps={steps} isActive={false} />);
    const summary = screen.getByRole('button', { name: /wrote file/ });
    expect(summary).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(summary);
    expect(summary).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByRole('button', { name: 'Full access: 2 actions ran without asking' })).toBeInTheDocument();
    expect(screen.queryByText(/didn't ask first/)).toBeNull();
});

it('shows the chip beside a lone call too', () => {
    render(<AgentActivity steps={fullAccessTurn(1)} isActive={false} />);
    expect(screen.getByRole('button', { name: 'Full access: 1 action ran without asking' })).toBeInTheDocument();
});

it('keeps other warnings on their own line', () => {
    const steps: AgentStep[] = [
        ...fullAccessTurn(2),
        { id: 99, type: 'status', label: 'Execution paused', active: false, success: false, timestamp: 99 },
    ];
    render(<AgentActivity steps={steps} isActive={false} />);
    expect(document.querySelectorAll('.flow-warning')).toHaveLength(1);
});

it('reads in Arabic', () => {
    useChatStore.setState({ locale: 'ar' });
    render(<AgentActivity steps={fullAccessTurn(2)} isActive={false} />);
    expect(screen.getByRole('button', { name: /إجراءات نُفّذت دون سؤال بالوصول الكامل: 2/ })).toBeInTheDocument();
});

it('recognises only the two permission-mode notices', () => {
    const status = (label: string): AgentStep => ({ id: 1, type: 'status', label, timestamp: 1 });
    expect(autoApprovalMode(status(`${NOTICE} Writing file: a.txt`))).toBe('full');
    expect(autoApprovalMode(status("Accept edits is on, so GAIA didn't ask first. Writing file: a.txt"))).toBe('edits');
    expect(autoApprovalMode(status('Full access is on'))).toBeNull();
    expect(autoApprovalMode({ ...status(`${NOTICE} x`), type: 'tool' })).toBeNull();
});
