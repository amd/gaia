// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, render } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AgentActivity } from '../AgentActivity';
import { stripIsolates } from '../../i18n/registry';
import { useChatStore } from '../../stores/chatStore';
import type { AgentStep } from '../../types';

vi.mock('../../services/api');

const page = (over: Partial<AgentStep> = {}): AgentStep => ({
    id: 1, type: 'tool', label: 'Using tool', tool: 'fetch_page',
    narration: 'Reading web page: example.com', active: false, success: true, result: 'ok', timestamp: 1, ...over,
});

const row = (step: AgentStep) => stripIsolates(
    render(<AgentActivity steps={[step]} isActive={step.active === true} />).container.querySelector('.flow-tool-label')!.textContent ?? '',
);

afterEach(() => act(() => useChatStore.getState().setLocale('en')));

describe('a web page step', () => {
    it('reads in Arabic, the address kept as sent', () => {
        act(() => useChatStore.getState().setLocale('ar'));
        const text = row(page());
        expect(text).toContain('قرأ صفحة ويب');
        expect(text).toContain('example.com');
        expect(text).not.toMatch(/Fetching/);
    });

    it('says "Read web page" in English once read', () => {
        expect(row(page())).toBe('Read web page: example.com');
    });
});
