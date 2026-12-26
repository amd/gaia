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
