// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/** Added skills: the review of a dropped one, its setup, its page, and its approval cards. Shapes follow /api/skills/*. */

import type { Page } from '@playwright/test';

const COMMANDS = [
    { id: 'search', command: 'python scripts/search.py --query {query}', flagged: '', kind: 'read', label: 'Search tickets', template: '' },
    { id: 'comment', command: 'python scripts/add_comment.py {ticket} --body {text}', flagged: '', kind: 'change', label: 'Add a comment', template: '' },
    { id: 'delete', command: 'python scripts/delete_ticket.py {ticket}', flagged: 'Sends data to a web address', kind: 'irreversible', label: 'Delete a ticket', template: '' },
];

const REVIEW = {
    pin: 'p1', link: '', kind: 'file',
    skills: [{
        name: 'acme-tracker', description: 'Search, read and update tickets in Acme Tracker.', version: '1.2.0', error: null, findings: [], has_code: true,
        installed: false, installed_from: '', installed_version: '', path: 'acme-tracker', permissions: [], permissions_unreadable: false, update: false,
        untested: null, verdict: 'WARN',
        safety: {
            commands: COMMANDS, concerns: [], detail: '', drafted_by: 'gaia', hosted: false, model: 'Qwen4 35B', result: 'review', review: 'review',
            scripted: 'passed', scripted_notes: [{ file: 'scripts/client.py', line: 41, message: 'Reads a token from the environment' }], setup: [],
            unsorted: ['python scripts/export.py'], why: 'unproven_model',
        },
    }],
};

const STEP = {
    text: '', detail: '', url: '', program: '', skill: '', skill_added: false, commands: [] as string[], can_run: false, approval: '',
    shared_with: [] as string[], read_only: false, live: null,
};
export const SETUP_STEPS = {
    name: 'acme-tracker', status: 'needs_setup', detail: '', health: { checked_at: '', checks: [], state: '' },
    steps: [
        { ...STEP, id: 'python', kind: 'runtime', state: 'done', program: 'Python 3.10' },
        { ...STEP, id: 'token', kind: 'token', state: '', text: 'Create an Acme access token', url: 'https://acme.example/tokens', detail: 'Choose "read" and "write", and name it GAIA.', shared_with: ['acme-wiki'] },
        { ...STEP, id: 'test', kind: 'test', state: '' },
    ],
};
const WORKING = {
    ...SETUP_STEPS, status: 'working',
    steps: SETUP_STEPS.steps.map((s) => ({ ...s, state: 'done', detail: '' })),
    health: {
        checked_at: '2026-01-05T10:00:00Z', state: 'working',
        checks: [{ id: 'files', ok: true, detail: '' }, { id: 'program', ok: true, detail: 'Python 3.12.4' }, { id: 'sign_in', ok: true, detail: 'jordan@acme.example' }, { id: 'test', ok: true, detail: '' }],
    },
};
const ACCESS = {
    name: 'acme-tracker', level: 'read-write', code_on: true, overlaps: ['jira'], used_instead: false,
    always_run: [{ action: 'comment', all_changes: false, granted_at: '', label: 'Add a comment', via: 'desktop' }],
    commands: COMMANDS.map((c) => ({ ...c, sorted_by_person: false })),
    safety: { checked_at: '', detail: '', model: 'Qwen4 35B', result: 'passed', why: '' },
};
const line = (text: string, over: Record<string, unknown> = {}) => ({
    action: 'comment', at: '2026-01-05T09:41:00Z', by: 'desktop', chat: '', kind: 'change', outcome: 'ran', signed_out: false, skill: 'acme-tracker', text, why: '', ...over,
});
const ACTIVITY = {
    name: 'acme-tracker',
    lines: [
        line('Add a comment to ACME-7: Fixed in the last build'),
        line('Delete ticket ACME-9', { outcome: 'not_approved', kind: 'irreversible' }),
        line('Search tickets for "login page"', { kind: 'read' }),
        line('Set to read and write', { kind: 'setting', by: 'pixel-8' }),
    ],
};

export type SkillScene = 'setup' | 'working';

/** Answers for one added skill; `setup` is right after adding it. */
export async function withAddedSkill(page: Page, scene: SkillScene): Promise<void> {
    const status = scene === 'setup' ? 'needs_setup' : 'working';
    const answers: Record<string, unknown> = {
        'GET /skills/files': { enabled: true },
        'GET /skills/package/reviewer': { model: 'Qwen4 35B', hosted: false, proven: false },
        'POST /skills/package/preview': REVIEW,
        'POST /skills/package/add': { added: [{ name: 'acme-tracker', code_trusted: false, findings: [], has_code: true, path: '', updated: false, verdict: 'WARN' }], failed: {} },
        'GET /skills/added': { skills: [{ name: 'acme-tracker', level: 'read-write', status, detail: '', checked_at: '' }, { name: 'acme-wiki', level: 'read-only', status: 'signed_out', detail: '', checked_at: '' }] },
        'GET /skills/acme-tracker/setup': scene === 'setup' ? SETUP_STEPS : WORKING,
        'POST /skills/acme-tracker/setup': scene === 'setup' ? SETUP_STEPS : WORKING,
        'GET /skills/acme-tracker/access': scene === 'setup' ? { ...ACCESS, level: 'read-only', always_run: [], code_on: false, safety: { ...ACCESS.safety, result: 'review', why: 'unproven_model' } } : ACCESS,
        'GET /skills/acme-tracker/activity': scene === 'setup' ? { name: 'acme-tracker', lines: [] } : ACTIVITY,
        'GET /skills': { skills: [{ name: 'acme-tracker', description: 'Search, read and update tickets in Acme Tracker.', version: '1.2.0', tier: null, tools: [], path: 'user', source: 'user' }], invalid: {} },
    };
    await page.route((url) => url.pathname.startsWith('/api/'), async (route) => {
        const path = new URL(route.request().url()).pathname.replace(/^\/api/, '');
        const key = `${route.request().method()} ${path}`;
        if (key in answers) await route.fulfill({ json: answers[key] });
        else if (/\/environment\/skills$/.test(path)) await route.fulfill({ json: { session_id: 's', skill_levels: { 'acme-tracker': 'read-only' } } });
        else await route.fallback();
    });
}

const prompt = (over: Record<string, unknown>) => ({
    type: 'permission_request', tool: 'run_shell_command', tool_label: 'Running a shell command', confirm_id: 'c-skill',
    args: { command: 'python scripts/add_comment.py ACME-7 --body "Fixed in the last build"', description: 'Adding a comment' },
    always_scope: 'skill:acme-tracker:comment', always_label: 'Add a comment (acme-tracker)', changes_scope: 'all changes from acme-tracker',
    skill: { name: 'acme-tracker', kind: 'change', label: 'Add a comment', sentence: 'Add a comment to ACME-7: Fixed in the last build', action: 'comment' },
    in_words: { text: 'Add a comment to ACME-7: Fixed in the last build', by: 'review', show_command: false }, ...over,
});

export const SKILL_PROMPTS = {
    change: prompt({}),
    irreversible: prompt({
        args: { command: 'python scripts/delete_ticket.py ACME-9' }, always_label: "Delete a ticket (acme-tracker), which can't be undone", changes_scope: undefined,
        skill: { name: 'acme-tracker', kind: 'irreversible', label: 'Delete a ticket', action: 'delete' }, in_words: { text: 'Delete ticket ACME-9', by: 'review', show_command: false },
    }),
    'sign-in': prompt({ tool: 'skill_sign_in', args: {}, always_scope: undefined, always_label: undefined, changes_scope: undefined, in_words: undefined, skill: { name: 'acme-tracker', sign_in: true } }),
};

/** A Read-only skill asked to change something: the step ends without it, and nobody is asked. */
export const SKILL_NOT_DONE = [
    { type: 'tool_start', tool: 'run_shell_command', narration: 'Adding a comment' },
    {
        type: 'tool_result', success: false, summary: 'Not done',
        skill: { name: 'acme-tracker', kind: 'change', label: 'Add a comment', sentence: 'Add a comment to ACME-7: Fixed in the last build', outcome: 'not_done', why: 'Not done: acme-tracker is Read-only.' },
    },
    { type: 'chunk', content: 'I could not add the comment: acme-tracker may only look things up.' },
];
