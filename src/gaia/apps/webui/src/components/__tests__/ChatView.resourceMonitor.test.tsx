// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The resource strip is off until turned on, stays as last set, and one click brings it back. */

import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ChatView } from '../ChatView';
import { GeneralSettings } from '../settings/GeneralSettings';
import { useChatStore } from '../../stores/chatStore';
import { useResourceMonitorStore } from '../../stores/resourceMonitorStore';
import type { ResourceUsage, Session } from '../../types';

const session: Session = {
    id: 'res-1', title: 'Notes', model: 'qwen', agent_type: 'gaia',
    created_at: '2026-10-01T00:00:00Z', updated_at: '2026-10-01T00:00:00Z',
    system_prompt: null, message_count: 0, document_ids: [],
};

const USAGE: ResourceUsage = {
    interval_ms: 1000,
    ready: true,
    cpu: { percent: 20, ghz: 4.7, history: [20] },
    memory: { used_bytes: 1, total_bytes: 2, percent: 50, history: [50] },
    devices: [],
};

/** GET /api/chat/performance for a chat with no answer yet, its model loaded on the GPU. */
const PERFORMANCE = {
    latest_message_id: null,
    turns: [],
    totals: {
        turns: 0, wall_seconds: null, model_seconds: null, gaia_seconds: null, tokens_in: null, tokens_cached: null,
        tokens_out: null, tool_calls: null, loads: 0, load_seconds: null, usd: null, unpriced_turns: 0,
    },
    now: {
        model: 'Qwen3.6-35B-A3B-GGUF', provider: 'local', loaded: true, device: 'gpu', backend: 'metal', ctx_size: 65536,
        weights_gb: 23.3, kv_cache_gb: 1.3, free_gb: 12, error: null,
    },
};

let resourceReads = 0;

function turnOn() {
    window.localStorage.setItem('gaia.resourceMonitor.visible', '1');
    useResourceMonitorStore.getState().reload();
}

function renderChat() {
    useChatStore.setState({
        agents: [], sessions: [session], currentSessionId: session.id,
        messages: [], documents: [], isStreaming: false, streamingContent: '', agentSteps: [],
        isLoadingMessages: false, pendingPrompt: null, systemStatus: null, runningSessionIds: [],
    });
    return render(<ChatView sessionId={session.id} />);
}

beforeEach(() => {
    window.localStorage.clear();
    useResourceMonitorStore.getState().reload();
    resourceReads = 0;
    Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: vi.fn() });
    vi.stubGlobal('fetch', vi.fn(async (input: string) => {
        const url = new URL(input, 'http://localhost');
        let body: unknown;
        if (url.pathname === '/api/system/resources') {
            resourceReads += 1;
            body = USAGE;
        } else if (url.pathname === `/api/sessions/${session.id}/messages`) {
            body = { messages: [], total: 0 };
        } else if (url.pathname.startsWith('/api/chat/permissions/')) {
            body = { session_id: session.id, mode: 'ask', grants: [] };
        } else if (url.pathname === '/api/chat/active') {
            body = { session_ids: [] };
        } else if (url.pathname === `/api/chat/performance/${session.id}`) {
            body = PERFORMANCE;
        } else if (url.pathname === `/api/chat/context/${session.id}`) {
            body = {
                available: true, window: 65536, reply_reserve: 4096, system: 5200, tools: 4100, documents: 0, history: 2800,
                query: 300, used: 12400, history_budget: 40000, history_used: 2800, turns_in_view: 4, turns_hidden: 0,
                at_risk: [], at_risk_tokens: 0,
            };
        } else if (url.pathname === '/api/documents') {
            body = { documents: [], total: 0, total_size_bytes: 0, total_chunks: 0 };
        } else {
            throw new Error(`Unexpected request: ${url}`);
        }
        return new Response(JSON.stringify(body), { headers: { 'content-type': 'application/json' } });
    }));
});

afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
});

describe('resource usage in a chat', () => {
    it('is off on a fresh profile and reads nothing', async () => {
        renderChat();
        const toggle = await screen.findByRole('button', { name: 'Resource usage' });
        expect(toggle).toHaveAttribute('aria-pressed', 'false');
        expect(toggle).toHaveAttribute('title', 'Show resource usage');
        expect(screen.queryByRole('region', { name: 'Resource usage on this PC' })).toBeNull();
        expect(screen.queryByText(/pulse icon/)).toBeNull();
        await new Promise((r) => setTimeout(r, 1200));
        expect(resourceReads).toBe(0);
        expect(window.localStorage.getItem('gaia.resourceMonitor.visible')).toBeNull();
    });

    it('turns on from the header toggle and stays on', async () => {
        const { unmount } = renderChat();
        fireEvent.click(await screen.findByRole('button', { name: 'Resource usage' }));
        const region = await screen.findByRole('region', { name: 'Resource usage on this PC' });
        expect(region.previousElementSibling?.tagName).toBe('HEADER');
        await screen.findByText('4.70 GHz');
        expect(window.localStorage.getItem('gaia.resourceMonitor.visible')).toBe('1');

        unmount();
        useResourceMonitorStore.getState().reload();
        renderChat();
        expect(await screen.findByRole('region', { name: 'Resource usage on this PC' })).toBeInTheDocument();
    });

    it("shows the open chat's model and context window after this PC's tiles", async () => {
        turnOn();
        renderChat();
        const region = await screen.findByRole('region', { name: 'Resource usage on this PC' });
        await screen.findByText('12K/64K');
        const labels = [...region.querySelectorAll('.resource-label')].map((el) => el.firstChild?.textContent);
        expect(labels.slice(-3)).toEqual(['Model', 'Tokens/s', 'Context']);
        expect(screen.getByText('Qwen3.6-35B-A3B-GGUF', { selector: '.resource-detail' })).toBeInTheDocument();
        expect(screen.getByText('No answer yet')).toBeInTheDocument();
    });

    it('once turned on, sits under the header with a pressed toggle', async () => {
        turnOn();
        renderChat();
        const region = await screen.findByRole('region', { name: 'Resource usage on this PC' });
        expect(region.previousElementSibling?.tagName).toBe('HEADER');
        await screen.findByText('4.70 GHz');
        const toggle = screen.getByRole('button', { name: 'Resource usage' });
        expect(toggle).toHaveAttribute('aria-pressed', 'true');
        expect(toggle).toHaveAttribute('title', 'Hide resource usage');
    });

    it('closes with the ✕, keeps focus on the toggle, stops polling, and stays closed', async () => {
        turnOn();
        const { unmount } = renderChat();
        await screen.findByText('4.70 GHz');
        fireEvent.click(screen.getByRole('button', { name: 'Hide resource usage' }));

        expect(screen.queryByRole('region', { name: 'Resource usage on this PC' })).toBeNull();
        const toggle = screen.getByRole('button', { name: 'Resource usage' });
        expect(toggle).toHaveAttribute('aria-pressed', 'false');
        expect(toggle).toHaveAttribute('title', 'Show resource usage');
        expect(document.activeElement).toBe(toggle);
        expect(window.localStorage.getItem('gaia.resourceMonitor.visible')).toBe('0');

        const reads = resourceReads;
        await new Promise((r) => setTimeout(r, 1200));
        expect(resourceReads).toBe(reads);

        unmount();
        useResourceMonitorStore.getState().reload();
        renderChat();
        await screen.findByRole('button', { name: 'Resource usage' });
        expect(screen.queryByRole('region', { name: 'Resource usage on this PC' })).toBeNull();
    });

    it('says how to bring it back after the ✕, and brings it back from the note', async () => {
        turnOn();
        renderChat();
        await screen.findByText('4.70 GHz');
        expect(screen.queryByText(/pulse icon/)).toBeNull();
        fireEvent.click(screen.getByRole('button', { name: 'Hide resource usage' }));

        const note = screen.getByText(/pulse icon at the top of a chat brings it back/);
        expect(note.closest('[role="status"]')).not.toBeNull();
        expect(note).toHaveTextContent('Settings › General');
        fireEvent.click(screen.getByRole('button', { name: 'Show resource usage' }));
        expect(await screen.findByRole('region', { name: 'Resource usage on this PC' })).toBeInTheDocument();
        expect(screen.queryByText(/pulse icon/)).toBeNull();
    });

    it('says nothing when the header toggle hides it', async () => {
        turnOn();
        renderChat();
        await screen.findByText('4.70 GHz');
        fireEvent.click(screen.getByRole('button', { name: 'Resource usage' }));
        expect(screen.queryByRole('region', { name: 'Resource usage on this PC' })).toBeNull();
        expect(screen.queryByText(/pulse icon/)).toBeNull();
    });

    it('comes back from the header toggle', async () => {
        turnOn();
        renderChat();
        await screen.findByText('4.70 GHz');
        fireEvent.click(screen.getByRole('button', { name: 'Hide resource usage' }));
        fireEvent.click(screen.getByRole('button', { name: 'Resource usage' }));
        expect(await screen.findByRole('region', { name: 'Resource usage on this PC' })).toBeInTheDocument();
        expect(window.localStorage.getItem('gaia.resourceMonitor.visible')).toBe('1');
    });

    it('can be turned on and off in Settings › General', () => {
        render(<GeneralSettings />);
        const box = screen.getByRole('checkbox', { name: 'Show resource usage in chats' });
        expect(box).not.toBeChecked();
        fireEvent.click(box);
        expect(useResourceMonitorStore.getState().visible).toBe(true);
        expect(window.localStorage.getItem('gaia.resourceMonitor.visible')).toBe('1');
        fireEvent.click(box);
        expect(useResourceMonitorStore.getState().visible).toBe(false);
        expect(window.localStorage.getItem('gaia.resourceMonitor.visible')).toBe('0');
    });

    it('keeps a closed strip closed', () => {
        window.localStorage.setItem('gaia.resourceMonitor.visible', '0');
        useResourceMonitorStore.getState().reload();
        expect(useResourceMonitorStore.getState().visible).toBe(false);
    });

    it('starts hidden, and says why, when the browser blocks storage', () => {
        window.localStorage.setItem('gaia.resourceMonitor.visible', '1');
        const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
        vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('blocked'); });
        useResourceMonitorStore.getState().reload();
        expect(useResourceMonitorStore.getState().visible).toBe(false);
        expect(warn.mock.calls.flat().join(' ')).toContain('Resource usage setting unavailable; hiding it');
    });
});
