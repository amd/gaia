// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../apiErrors';
import * as memory from '../memoryApi';

type Sent = { method: string; path: string; body: unknown };

function json(body: unknown, status = 200): Response {
    return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
}

/** The method, path (after `/api`) and JSON body of every request sent so far. */
function sent(): Sent[] {
    return (fetch as ReturnType<typeof vi.fn>).mock.calls.map(([url, init]) => ({
        method: (init as RequestInit).method ?? 'GET',
        path: String(url).replace(/^.*\/api/, ''),
        body: (init as RequestInit).body ? JSON.parse(String((init as RequestInit).body)) : undefined,
    }));
}

describe('memoryApi requests', () => {
    beforeEach(() => vi.stubGlobal('fetch', vi.fn(async () => json({}))));
    afterEach(() => {
        vi.unstubAllGlobals();
        vi.restoreAllMocks();
    });

    it('builds the knowledge query from the set filters only', async () => {
        await memory.getKnowledge({ category: ['fact', 'preference'], search: 'tea & milk', context: '', entity: undefined, about_user: true, limit: 0 });
        expect(sent()[0]).toEqual({
            method: 'GET',
            path: '/memory/knowledge?category=fact&category=preference&search=tea%20%26%20milk&about_user=true&limit=0',
            body: undefined,
        });
    });

    it('passes the caller’s cancellation signal to the unfiltered stats request', async () => {
        const controller = new AbortController();
        await memory.getMemoryStats(controller.signal);
        expect(fetch).toHaveBeenCalledWith(
            expect.stringMatching(/\/memory\/stats$/),
            expect.objectContaining({ signal: controller.signal }),
        );
    });

    it('sends no query string when no filter is set', async () => {
        await memory.getKnowledge();
        await memory.listGoals();
        expect(sent().map((s) => s.path)).toEqual(['/memory/knowledge', '/goals']);
    });

    it('looks up one off-page memory by its encoded ID', async () => {
        await memory.getKnowledgeItem('a/b');
        expect(sent()).toEqual([{ method: 'GET', path: '/memory/knowledge/a%2Fb', body: undefined }]);
    });

    it('confirms one reviewed memory without sending its text or using the ordinary delete', async () => {
        await memory.forgetSuggestion({ id: 'a/b', revision: 'abc', content: 'Review only' });
        expect(sent()).toEqual([
            { method: 'DELETE', path: '/memory/knowledge/a%2Fb/suggestion?revision=abc', body: undefined },
        ]);
    });

    it('keeps an id with a slash or a space inside its path segment', async () => {
        await memory.editKnowledge('a/b c', { content: 'new' });
        await memory.deleteKnowledge('a/b c');
        await memory.getConversationDetail('s/1');
        await memory.approveGoal('g/1');
        expect(sent()).toEqual([
            { method: 'PUT', path: '/memory/knowledge/a%2Fb%20c', body: { content: 'new' } },
            { method: 'DELETE', path: '/memory/knowledge/a%2Fb%20c', body: undefined },
            { method: 'GET', path: '/memory/conversations/s%2F1', body: undefined },
            { method: 'PUT', path: '/goals/g%2F1/approve', body: undefined },
        ]);
    });

    it('escapes a conversation search and keeps the default limits', async () => {
        await memory.searchMemoryConversations('a&b=c');
        await memory.getMemoryConversations();
        await memory.getMemoryActivity();
        await memory.getUpcomingItems();
        expect(sent().map((s) => s.path)).toEqual([
            '/memory/conversations/search?query=a%26b%3Dc&limit=20',
            '/memory/conversations?limit=20',
            '/memory/activity?days=30',
            '/memory/upcoming?days=7',
        ]);
    });

    it.each<[string, () => Promise<unknown>, Sent]>([
        ['stats', () => memory.getMemoryStats(), { method: 'GET', path: '/memory/stats', body: undefined }],
        ['entities', () => memory.getEntities(), { method: 'GET', path: '/memory/entities', body: undefined }],
        ['tool summary', () => memory.getToolSummary(), { method: 'GET', path: '/memory/tools', body: undefined }],
        ['embedding coverage', () => memory.getEmbeddingCoverage(), { method: 'GET', path: '/memory/embedding-coverage', body: undefined }],
        ['a new entry', () => memory.createKnowledge({ content: 'likes tea' }), { method: 'POST', path: '/memory/knowledge', body: { content: 'likes tea' } }],
        ['consolidate', () => memory.consolidateSessions(), { method: 'POST', path: '/memory/consolidate', body: undefined }],
        ['rebuild embeddings', () => memory.rebuildEmbeddings(), { method: 'POST', path: '/memory/rebuild-embeddings', body: undefined }],
        ['reconcile', () => memory.reconcileMemory(), { method: 'POST', path: '/memory/reconcile', body: undefined }],
        ['rebuild search', () => memory.rebuildFts(), { method: 'POST', path: '/memory/rebuild-fts', body: undefined }],
        ['refresh system facts', () => memory.refreshSystemContext(), { method: 'POST', path: '/memory/refresh-system-context', body: undefined }],
        ['settings', () => memory.getMemorySettings(), { method: 'GET', path: '/memory/settings', body: undefined }],
        ['a settings change', () => memory.updateMemorySettings({ memory_enabled: false }), { method: 'PUT', path: '/memory/settings', body: { memory_enabled: false } }],
        ['the embedder', () => memory.getEmbedder(), { method: 'GET', path: '/memory/embedder', body: undefined }],
        ['an embedder choice', () => memory.setEmbedder('npu'), { method: 'PUT', path: '/memory/embedder', body: { device: 'npu' } }],
        ['the embedder default', () => memory.setEmbedder(null), { method: 'PUT', path: '/memory/embedder', body: { device: null } }],
        ['clear all', () => memory.clearAllMemory(), { method: 'DELETE', path: '/memory/all', body: undefined }],
        ['clear history only', () => memory.clearAllMemory(0), { method: 'DELETE', path: '/memory/all?expected_count=0', body: undefined }],
        ['start over', () => memory.reinitializeMemory(), { method: 'POST', path: '/memory/reinitialize', body: undefined }],
        ['found facts', () => memory.commitDiscovery([{ content: 'c', category: 'fact', context: 'pc', confidence: 1 }]), {
            method: 'POST', path: '/memory/commit-discovery', body: { items: [{ content: 'c', category: 'fact', context: 'pc', confidence: 1 }] },
        }],
        ['inferred facts', () => memory.commitInference([{ content: 'c', confidence: 0.5, domain: 'work' }]), {
            method: 'POST', path: '/memory/commit-inference', body: { insights: [{ content: 'c', confidence: 0.5, domain: 'work' }] },
        }],
        ['goal health', () => memory.getGoalStoreHealth(), { method: 'GET', path: '/goals/health', body: undefined }],
        ['a goal list reset', () => memory.resetGoalStore(), { method: 'POST', path: '/goals/store/reset', body: undefined }],
        ['goal stats', () => memory.getGoalStats(), { method: 'GET', path: '/goals/stats', body: undefined }],
        ['a filtered goal list', () => memory.listGoals({ status: 'queued', approved_only: false }), { method: 'GET', path: '/goals?status=queued&approved_only=false', body: undefined }],
        ['a new goal', () => memory.createGoal({ title: 't', description: 'd', priority: 'high' }), { method: 'POST', path: '/goals', body: { title: 't', description: 'd', priority: 'high' } }],
        ['a rejected goal', () => memory.rejectGoal('g1'), { method: 'PUT', path: '/goals/g1/reject', body: undefined }],
        ['a cancelled goal', () => memory.cancelGoal('g1'), { method: 'PUT', path: '/goals/g1/cancel', body: undefined }],
    ])('sends %s to its route', async (_name, call, expected) => {
        await call();
        expect(sent()).toEqual([expected]);
    });
});

describe('getMemoryStore', () => {
    afterEach(() => vi.unstubAllGlobals());

    it('returns the agent the backend names', async () => {
        const store = { agent: 'gaiacpp', supports: { goals: false } };
        vi.stubGlobal('fetch', vi.fn(async () => json(store)));
        await expect(memory.getMemoryStore()).resolves.toEqual(store);
    });

    it.each([
        ['an empty answer', {}],
        ['an agent this app does not know', { agent: 'other', supports: { goals: true } }],
        ['no word on goals', { agent: 'gaiapy', supports: {} }],
    ])('refuses to guess an agent from %s', async (_name, answer) => {
        vi.stubGlobal('fetch', vi.fn(async () => json(answer)));
        await expect(memory.getMemoryStore()).rejects.toBeInstanceOf(memory.MemoryStoreUnknownError);
    });
});

describe('profile streams', () => {
    afterEach(() => vi.unstubAllGlobals());

    it('opens discovery and inference on their own routes', () => {
        const opened: string[] = [];
        vi.stubGlobal('EventSource', class { constructor(url: string) { opened.push(url); } });
        memory.openDiscoveryStream();
        memory.openInferenceStream(true);
        memory.openInferenceStream(false);
        expect(opened.map((u) => u.replace(/^.*\/api/, ''))).toEqual([
            '/memory/stream-discovery',
            '/memory/stream-inference?include_browser=true',
            '/memory/stream-inference?include_browser=false',
        ]);
    });

    it('reports a 403 as a PC-only refusal and drops the stream it opened to ask', async () => {
        const signals: AbortSignal[] = [];
        vi.stubGlobal('fetch', vi.fn(async (_url: string, init: RequestInit) => {
            signals.push(init.signal as AbortSignal);
            return new Response('', { status: 403 });
        }));
        await expect(memory.streamRefusedAsPcOnly('inference', true)).resolves.toBe(true);
        expect(String((fetch as ReturnType<typeof vi.fn>).mock.calls[0][0])).toMatch(/\/memory\/stream-inference\?include_browser=true$/);
        expect(signals[0].aborted).toBe(true);
    });

    it('does not call any other answer, or no answer, a refusal', async () => {
        vi.stubGlobal('fetch', vi.fn(async () => new Response('', { status: 500 })));
        await expect(memory.streamRefusedAsPcOnly('discovery')).resolves.toBe(false);
        vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('Failed to fetch'); }));
        await expect(memory.streamRefusedAsPcOnly('discovery')).resolves.toBe(false);
    });

    it('recognises the PC-only refusal by its status alone', () => {
        expect(memory.isPcOnlyRefusal(new ApiError('no', 403, 'no', null))).toBe(true);
        expect(memory.isPcOnlyRefusal(new ApiError('no', 404, 'no', null))).toBe(false);
        expect(memory.isPcOnlyRefusal(new Error('403'))).toBe(false);
    });
});
