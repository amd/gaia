// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A long turn's live line counts the steps it has finished, so "Thinking" never looks stuck. */

import { render } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AgentActivity } from '../AgentActivity';
import { stripIsolates } from '../../i18n/registry';
import { useChatStore } from '../../stores/chatStore';
import type { AgentStep } from '../../types';

vi.mock('../../services/api');

const now = Date.now();
const tool = (id: number, active = false): AgentStep => ({
    id, type: 'tool', label: 'read_file', tool: 'read_file', active, timestamp: now - 20_000 + id * 1000,
});
const thinking = (id: number): AgentStep => ({ id, type: 'thinking', label: 'Thinking', detail: 'next', active: true, timestamp: now - 1000 });
const count = () => document.querySelector('.flow-live-row .flow-live-count')?.textContent;

afterEach(() => useChatStore.setState({ locale: 'en' }));

describe('the live line step count', () => {
    it('counts finished steps while the model thinks', () => {
        render(<AgentActivity steps={[tool(1), tool(2), tool(3), thinking(4)]} isActive />);
        expect(count()).toBe('3 steps done');
        // The clock still shows, after the count.
        expect(document.querySelector('.flow-live-count + .flow-tool-latency')).not.toBeNull();
    });

    it('says nothing before the first step finishes', () => {
        render(<AgentActivity steps={[tool(1, true)]} isActive />);
        expect(count()).toBeUndefined();
    });

    it('leaves the running step out of the count', () => {
        render(<AgentActivity steps={[tool(1), tool(2, true)]} isActive />);
        expect(count()).toBe('1 step done');
    });

    it('is gone once the turn is over', () => {
        render(<AgentActivity steps={[tool(1), tool(2)]} isActive={false} />);
        expect(count()).toBeUndefined();
    });

    it('is translated', () => {
        useChatStore.setState({ locale: 'ar' });
        render(<AgentActivity steps={[tool(1), tool(2), thinking(3)]} isActive />);
        expect(stripIsolates(count() ?? '')).toContain('الخطوات المنجزة: 2');
    });
});

it('keeps one label through consecutive reads while preserving the current file and step count', () => {
    const reads = [1, 2, 3, 4].map((id) => ({ ...tool(id), detail: id + '.md', narration: 'Reading ' + id + '.md' }));
    const batch = (n: number) => [...reads.slice(0, n - 1), { ...reads[n - 1], active: true }];
    const view = render(<AgentActivity steps={batch(3)} isActive />);
    const stack = document.querySelector('.flow-read-stack');
    expect(stack?.textContent).toBe('Reading files');
    view.rerender(<AgentActivity steps={batch(4)} isActive />);
    expect(document.querySelector('.flow-read-stack')).toBe(stack);
    expect(document.querySelector('.flow-live-row')?.getAttribute('title')).toContain('4.md');
    expect(count()).toBe('3 steps done');
    view.rerender(<AgentActivity steps={batch(4)} toolStatus="Checking access" isActive />);
    expect(document.querySelector('.flow-read-stack')).toBeNull();
    for (const change of [{ success: false }, { tool: 'write_file' }, { modelTitle: true }]) {
        const mixed = batch(4);
        Object.assign(mixed[2], change);
        view.rerender(<AgentActivity steps={mixed} isActive />);
        expect(document.querySelector('.flow-read-stack')).toBeNull();
    }
});
