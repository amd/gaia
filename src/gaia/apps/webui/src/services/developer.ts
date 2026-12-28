// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Developer mode is local to this PC. Keep feedback, diffs and links out of request logs. */

import type {
    DeveloperCorrection, DeveloperFeedback, DeveloperFinding, DeveloperProposals, DeveloperPublish, DeveloperRepair,
    DeveloperRevision, DeveloperSuite,
} from '../types/api.gen';
import { getApiBase } from '../utils/apiBase';
import { UI_HEADER } from './apiFetch';

export type Suite = DeveloperSuite['suite'];
export type Scene = { scene: string; image_id?: string; issues: string[]; width: number; height: number; checked: number; clipped: number; overflow: number };
export type Check = { suite: string; status: string; passed: number; failed: number };
export type Finding = { code: string; task: string; count: number };
export type Run = { test_id: string; suite: Suite; status: string; checks: Check[]; scenes: Scene[]; fix_id?: string };
export type Fix = {
    reason?: 'no_changes' | 'limit' | 'timeout' | 'source_or_privacy';
    needs_reconciliation?: boolean;
    fix_id: string; status: string; finding: string; coder: string; automatic?: boolean; revision?: string;
    changed?: number; attempts?: number; duration_s?: number; checks?: Check[]; scenes?: Scene[]; pr?: string; can_correct?: boolean;
};
export type Patch = { fix_id: string; revision: string; base: string; files: string[]; diff: string };
export type Submission = Patch & {
    approval: string; author: string; email: string; branch: string; target: string; remote: string;
    title: string; body: string;
};
export type Readiness = {
    git: boolean; gaiacpp: boolean; fireworks_configured: boolean; gh: boolean; github_signed_in: boolean | null;
    writable_fork: boolean | null; repair_prerequisites: boolean; publication_prerequisites?: boolean | null;
    missing?: ('git' | 'python' | 'node' | 'cmake' | 'upgrade' | 'native' | 'policy' | 'fireworks' | 'gh' | 'auth' | 'fork')[];
};
export type Workspace = {
    readiness: Readiness; findings: Finding[]; repairs: Fix[]; self_tests: Run[];
    proposals: { enabled: boolean; remaining: number };
    preview: { fix_id: string; revision: string; status: string; stage?: string } | null;
};

function endpoint(path: string) {
    const base = new URL(getApiBase(), window.location.href);
    if (!['localhost', '127.0.0.1', '[::1]'].includes(base.hostname) || !/^https?:$/.test(base.protocol)) {
        throw new Error('Developer controls require the local Agent UI');
    }
    return base.href.replace(/\/$/, '') + '/developer/' + path;
}

// apiFetch logs request bodies. These requests must not leave a second copy
// of a feedback report, a diff or a publication approval in diagnostics.
async function call<T>(path: string, body?: object, signal?: AbortSignal): Promise<T> {
    const response = await fetch(endpoint(path), {
        method: body ? 'POST' : 'GET', cache: 'no-store', redirect: 'error', signal,
        headers: { ...UI_HEADER, 'Content-Type': 'application/json' },
        body: body ? JSON.stringify(body) : undefined,
    });
    if (!response.ok) throw new Error('Developer request failed');
    return response.json();
}

function fixPath(id: string, action: string) {
    return 'repairs/' + encodeURIComponent(id) + '/' + action;
}

export const developer = {
    status: (signal?: AbortSignal) => call<Workspace>('status', undefined, signal),
    doctor: () => call<Readiness>('doctor', {}),
    proposals: (body: DeveloperProposals) => call('proposals', body),
    feedback: (body: DeveloperFeedback) => call<DeveloperFinding>('feedback', body),
    dismiss: (body: DeveloperFinding) => call('dismiss', body),
    selfTest: (body: DeveloperSuite) => call<{test_id: string}>('self-test', body),
    repair: (body: DeveloperRepair) => call<{fix_id: string}>('repair', body),
    review: (id: string) => call<Patch>(fixPath(id, 'review')),
    verify: (id: string, body: DeveloperRevision) => call<Fix>(fixPath(id, 'verify'), body),
    correct: (id: string, body: DeveloperCorrection) => call<Fix>(fixPath(id, 'correct'), body),
    preview: (id: string, body: DeveloperRevision) => call(fixPath(id, 'preview'), body),
    stop: () => call('preview/stop', {}),
    open: async (id: string) => {
        const { url } = await call<{url: string}>(fixPath(id, 'open'), {});
        const link = new URL(url);
        if (!/^[a-f0-9]{32}$/.test(id) || link.hostname !== 'gaia-' + id + '.localhost' ||
            link.protocol !== 'http:' || !link.port || link.username || link.password ||
            link.pathname !== '/' || !/^\?launch=[\w-]{16,128}$/.test(link.search) || link.hash) {
            throw new Error('Invalid preview address');
        }
        return link.href;
    },
    submission: (id: string) => call<Submission>(fixPath(id, 'submission'), {}),
    reconcile: (id: string) => call<Fix>(fixPath(id, 'reconcile'), {}),
    publish: (id: string, body: DeveloperPublish) => call<Fix>(fixPath(id, 'publish'), body),
    screenshot: async (kind: 'repairs' | 'tests', id: string, scene: string, signal: AbortSignal) => {
        const response = await fetch(endpoint('screens/' + [kind, id, scene].map(encodeURIComponent).join('/')), {
            headers: UI_HEADER, signal, cache: 'no-store', redirect: 'error',
        });
        if (!response.ok || response.headers.get('content-type') !== 'image/png') throw new Error('Screen unavailable');
        return URL.createObjectURL(await response.blob());
    },
};
