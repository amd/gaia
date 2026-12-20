// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { DesktopDock } from '../DesktopDock';

const dock = vi.fn(async (active: boolean) => active);
const stop = vi.fn();
const step = { id: 1, timestamp: 1, type: 'tool' as const, tool: 'pc_app', label: 'Tool', active: true,
    detail: JSON.stringify({ operation: 'controls', app: 'app:chrome' }) };
const props = { running: true, waiting: false, steps: [step], stopping: false, stop };
beforeEach(() => {
    vi.stubGlobal('gaiaAPI', { computerUse: { dock } });
    HTMLDialogElement.prototype.showModal = function () { this.open = true; };
    HTMLDialogElement.prototype.close = function () { this.open = false; };
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.clearAllMocks(); });

it('keeps the grid context when a second dialog covers the listings', async () => {
    const app = 'app:managedchrome';
    const steps = [
        { ...step, active: false, success: true, detail: JSON.stringify({ app, operation: 'controls', query: 'Scroll' }) },
        { ...step, id: 2, active: false, success: true, detail: JSON.stringify({ app, operation: 'click', control: 'Cancel' }) },
        { ...step, id: 3, detail: JSON.stringify({ app, operation: 'click', control: 'Close dialog' }) },
    ];
    render(<DesktopDock {...props} steps={steps} />);
    expect((await screen.findByRole('status')).textContent).toContain('Checking flights');
});

it('restores the chat for approval and never hides discovery or browser pane tasks', async () => {
    const { rerender } = render(<DesktopDock {...props} />);
    expect((await screen.findByRole('status')).textContent).toContain('Chrome');
    rerender(<DesktopDock {...props} waiting />);
    expect(dock).toHaveBeenLastCalledWith(false);
    rerender(<DesktopDock {...props} steps={[{ ...step, tool: 'browser_click' }]} />);
    rerender(<DesktopDock {...props} steps={[{ ...step, detail: '{"operation":"find"}' }]} />);
    expect(dock).toHaveBeenCalledTimes(2);
});

it('respects manual expansion for the remainder of a turn and restores on completion', async () => {
    const { rerender } = render(<DesktopDock {...props} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Open chat' }));
    expect(dock).toHaveBeenLastCalledWith(false);
    rerender(<DesktopDock {...props} steps={[{ ...step, id: 2 }]} />);
    expect(screen.queryByRole('dialog')).toBeNull();
    rerender(<DesktopDock {...props} running={false} />);
    rerender(<DesktopDock {...props} />);
    await screen.findByRole('dialog');
    rerender(<DesktopDock {...props} running={false} />);
    await waitFor(() => expect(dock).toHaveBeenLastCalledWith(false));
});

it('uses the chat cancellation handler for Stop and Escape', async () => {
    render(<DesktopDock {...props} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Stop' }));
    expect(stop).toHaveBeenCalledTimes(1);
    fireEvent(screen.getByRole('dialog'), new Event('cancel', { cancelable: true }));
    expect(stop).toHaveBeenCalledTimes(2);
});

it('keeps the verified flight window visible after the stream clears its steps', async () => {
    const { rerender } = render(<DesktopDock {...props} />);
    await screen.findByRole('dialog');
    rerender(<DesktopDock {...props} steps={[{ ...step, active: false, success: true, desktopObservation: 'pending' }]} />);
    rerender(<DesktopDock {...props} running={false} steps={[]} />);
    expect(dock).toHaveBeenLastCalledWith(false, true);
});

it('keeps the original position on a manual return to chat after a grid read', async () => {
    render(<DesktopDock {...props} steps={[{ ...step, active: false, success: true, desktopObservation: 'prices' }]} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Open chat' }));
    expect(dock).toHaveBeenLastCalledWith(false);
});

it('names the Settings action without displaying the entered value in the dock', async () => {
    const detail = JSON.stringify({ operation: 'type', app: 'Settings', control: 'Volume [123456abcdef]', value: 'private' });
    render(<DesktopDock {...props} steps={[{ ...step, detail }]} />);
    const status = await screen.findByRole('status');
    expect(status.textContent).toContain('Adjusting volume');
    expect(status.textContent).not.toMatch(/private|123456abcdef/);
});
