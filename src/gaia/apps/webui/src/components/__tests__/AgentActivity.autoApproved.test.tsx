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
    const summary = screen.getByRole('button', { name: /wrote 1 file/ });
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

it('recognises only the three permission-mode notices', () => {
    const status = (label: string): AgentStep => ({ id: 1, type: 'status', label, timestamp: 1 });
    expect(autoApprovalMode(status(`${NOTICE} Writing file: a.txt`))).toBe('full');
    expect(autoApprovalMode(status("Accept edits is on, so GAIA didn't ask first. Writing file: a.txt"))).toBe('edits');
    expect(autoApprovalMode(status("Workspace access is on, so GAIA didn't ask first. Writing file: a.txt"))).toBe('workspace');
    expect(autoApprovalMode(status('Full access is on'))).toBeNull();
    expect(autoApprovalMode({ ...status(`${NOTICE} x`), type: 'tool' })).toBeNull();
});

const AUTO_NOTICE = "Auto mode is on, so GAIA didn't ask first.";

it('folds the calls Auto ran into their own chip, apart from Full access', () => {
    const steps: AgentStep[] = [
        { id: 1, type: 'status', label: `${AUTO_NOTICE} Running command: pytest -q`, active: false, success: true, timestamp: 1 },
        { id: 2, type: 'tool', label: 'Using tool', tool: 'run_shell_command', active: false, success: true, timestamp: 2 },
        { id: 3, type: 'status', label: `${AUTO_NOTICE} Running command: git status`, active: false, success: true, timestamp: 3 },
        { id: 4, type: 'tool', label: 'Using tool', tool: 'run_shell_command', active: false, success: true, timestamp: 4 },
    ];
    render(<AgentActivity steps={steps} isActive={false} />);
    expect(screen.queryByText(/didn't ask first/)).toBeNull();
    const chip = screen.getByRole('button', { name: 'Auto: 2 actions ran without asking' });
    expect(chip).toHaveAttribute('title', AUTO_NOTICE);
    expect(screen.queryByRole('button', { name: /Full access:/ })).toBeNull();
    fireEvent.click(chip);
    expect(screen.getByRole('note')).toHaveTextContent('pytest -q');
});

it('reads the Auto notice as its mode', () => {
    expect(autoApprovalMode({ id: 1, type: 'status', label: `${AUTO_NOTICE} Running command: ls`, active: false, success: true, timestamp: 1 })).toBe('auto');
});

const WORKSPACE_NOTICE = "Workspace access is on, so GAIA didn't ask first.";

it('folds the calls Workspace ran into their own chip, so they are not lost from the record', () => {
    const steps: AgentStep[] = [
        { id: 1, type: 'status', label: `${WORKSPACE_NOTICE} Running command: npm test`, active: false, success: false, timestamp: 1 },
        { id: 2, type: 'tool', label: 'Using tool', tool: 'run_shell_command', active: false, success: true, timestamp: 2 },
        { id: 3, type: 'status', label: `${AUTO_NOTICE} Running command: git status`, active: false, success: true, timestamp: 3 },
        { id: 4, type: 'tool', label: 'Using tool', tool: 'run_shell_command', active: false, success: true, timestamp: 4 },
    ];
    render(<AgentActivity steps={steps} isActive={false} />);
    expect(screen.queryByText(/didn't ask first/)).toBeNull();
    const chip = screen.getByRole('button', { name: 'Workspace: 1 action ran without asking' });
    expect(chip).toHaveAttribute('title', WORKSPACE_NOTICE);
    expect(screen.getByRole('button', { name: 'Auto: 1 action ran without asking' })).toBeInTheDocument();
    fireEvent.click(chip);
    expect(screen.getByRole('note')).toHaveTextContent('npm test');
});
