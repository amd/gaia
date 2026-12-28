// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Production renderer using controlled, local records. No models, real files
 * or remote services. Any unexpected API call fails the journey. */
import { expect, test, type Page } from '@playwright/test';
import { ANSWER_SESSION, MESSAGES, mockApi, NOW, SESSIONS, useLocale, useTheme } from './fixtures';
import type { WorkDesk } from '../src/types/api.gen';

const day = 86_400_000;
const ago = (days: number) => new Date(NOW.getTime() - days * day).toISOString();
const file = (id: string, name: string, folder: string) => ({
    id, filename: name, filepath: 'C:/' + folder + '/' + name, file_size: 1234, chunk_count: 2,
    indexed_at: ago(0), last_accessed_at: null, indexing_status: 'complete', sessions_using: 0,
});
const chat = (i: number, title: string, days = 0, docs: string[] = []) => ({
    ...SESSIONS[i % SESSIONS.length], title, updated_at: ago(days), document_ids: docs,
    id: i < SESSIONS.length ? SESSIONS[i].id : 'a1b2c3d4-0000-4000-8000-' + String(i + 1).padStart(12, '0'),
    unread: false, last_run_status: null as 'done' | 'failed' | null,
});
function empty(): WorkDesk {
    return { revision: 0, mode: 'personal', projects: [], watches: [], choices: [], dismissed: [] };
}
const openWork = (page: Page) => page.locator('.sb-nav-label').filter({ hasText: /^My work$/ }).click();
const pane = (page: Page) => page.locator('.work-panel');
const composer = (page: Page) => page.locator('.new-chat .composer-input');
const face = (page: Page, text: string) => page.locator('.day-face').filter({ hasText: text });

async function desktop(page: Page, data: {
    chats?: ReturnType<typeof chat>[];
    docs?: ReturnType<typeof file>[];
    desk?: WorkDesk;
    locale?: string;
    theme?: 'light' | 'dark';
    memory?: boolean;
    draft?: [string, string];
    sessionsGate?: Promise<void>;
    saveGate?: Promise<void>;
} = {}) {
    await page.clock.setFixedTime(NOW);
    const issues = await mockApi(page);
    page.on('pageerror', (err) => issues.push(err.message));
    await useLocale(page, data.locale ?? 'en');
    await useTheme(page, data.theme ?? 'light');
    const app = { desk: data.desk ?? empty(), chats: data.chats ?? [], docs: data.docs ?? [], issues, writes: [] as WorkDesk[] };
    await page.route(u => u.pathname === '/api/sessions', async (r) => {
        if (r.request().method() !== 'GET') return r.fallback();
        await data.sessionsGate;
        const params = new URL(r.request().url()).searchParams;
        const offset = Number(params.get('offset'));
        const limit = Number(params.get('limit') || 200);
        await r.fulfill({ json: { sessions: app.chats.slice(offset, offset + limit), total: app.chats.length } });
    });
    await page.route(u => u.pathname === '/api/documents', r => r.fulfill({ json: {
        documents: app.docs, total: app.docs.length, total_size_bytes: app.docs.length * 1234, total_chunks: app.docs.length * 2,
    } }));
    await page.route(u => u.pathname === '/api/my-work', async (r) => {
        if (r.request().method() === 'PUT') {
            const updated = r.request().postDataJSON();
            await data.saveGate;
            if (updated.revision !== app.desk.revision) return r.fulfill({ status: 409, json: { detail: 'stale' } });
            app.desk = { ...updated, revision: app.desk.revision + 1 };
            app.writes.push(app.desk);
        }
        await r.fulfill({ json: app.desk });
    });
    if (data.memory !== undefined) await page.route(u => u.pathname === '/api/memory/settings',
        r => r.fulfill({ json: { memory_enabled: data.memory } }));
    if (data.draft) await page.addInitScript(([id, value]) => localStorage.setItem('gaia:draft:chat:' + id, value), data.draft);
    await page.route(u => u.pathname.startsWith('/api/my-work/creations'), r =>
        r.fulfill({ json: { items: [], before: null, unreadable: 0 } }));
    await page.goto('/');
    await expect(composer(page)).toBeVisible();
    return app;
}

function gate() {
    let release!: () => void;
    const wait = new Promise<void>((resolve) => { release = resolve; });
    return { wait, release };
}

test('a product manager collects only the relevant answer and edits a brief without sending', async ({ page }) => {
    const chats = [chat(0, 'Orion beta notes', 1, ['feedback']), chat(1, 'Orion pricing', 2, ['feedback'])];
    const app = await desktop(page, {
        theme: 'dark', chats, docs: [file('feedback', 'Beta feedback.csv', 'Launch')],
    });
    const answers = [
        { message_id: 8, excerpt: 'A hiring plan for the sales team.' },
        { message_id: 6, excerpt: 'Invite twelve teams. Keep the current price until launch.' },
    ].map(a => ({ ...a, created_at: ago(1), session_id: chats[1].id }));
    await page.route(u => u.pathname === '/api/my-work/exchanges', async r => {
        const ask = r.request().postDataJSON();
        const items = answers.filter(a => ask.chat === a.session_id || ask.selected?.includes(a.message_id));
        await r.fulfill({ json: { items, before: null } });
    });
    // A group preview is a proposal. No assignment is made until Save.
    await page.locator('.day-paper[data-kind=group] .day-face').click();
    const panel = pane(page);
    await expect(panel.locator('.work-picked')).toHaveCount(3);
    await panel.locator('.work-one').last().click();
    await panel.locator('.work-answer').filter({ hasText: 'twelve' }).click();
    await expect(panel.locator('.work-selection')).toContainText('twelve');
    await panel.locator('input[data-focus]').fill('Orion launch');
    await panel.locator('.work-field input').nth(1).fill('Should we open the beta to everyone?');
    await panel.locator('textarea').fill('Group feedback by team.');
    expect(app.desk.projects).toHaveLength(0);
    await panel.getByRole('button', { name: 'Save project' }).click();
    await expect(panel.locator('.work-book')).toBeVisible();
    const project = app.desk.projects[0];
    expect(project.links.filter(l => l.id === chats[1].id)).toEqual([{ kind: 'chat', id: chats[1].id, message_id: 6 }]);
    await panel.locator('.work-book .work-primary').first().click();
    await panel.locator('.work-brief .work-secondary').first().click();
    await panel.locator('.work-brief .work-answer').click();
    await panel.locator('.work-brief label').first().click();
    await panel.locator('.work-brief .work-primary').click();
    await expect(composer(page)).toHaveValue(/Should we open.*Group feedback.*Invite twelve/s);
    await expect(composer(page)).not.toHaveValue(/hiring plan/);
    await expect(page.locator('.day-link')).toContainText('Orion launch');
    await expect(page.locator('.new-chat-doc')).toContainText('Beta feedback.csv');
    expect(app.issues).toEqual([]);
});

test('a family file never flashes while the first chat list is late', async ({ page }) => {
    const sessions = gate();
    const desk = empty();
    desk.watches.push({ kind: 'document', id: 'private', seen: 'old', due: null, paused: false, shelved: false, note: '' });
    const docs = [file('private', 'School forms.pdf', 'Home'), file('open', 'Volunteer list.csv', 'Club')];
    const app = await desktop(page, {
        sessionsGate: sessions.wait, desk, docs,
        chats: [{ ...chat(0, 'Private planning', 1, ['private']), private: true }, chat(1, 'Volunteer roster')],
    });
    await expect(page.locator('.day-library-button')).toBeVisible();
    await expect(page.locator('.day-desk')).toHaveCount(0);
    await expect(composer(page)).toBeFocused();
    sessions.release();
    await expect(face(page, 'Volunteer list')).toBeVisible();
    await expect(page.locator('.day-desk')).not.toContainText(/School forms|Private planning/);
    expect(app.issues).toEqual([]);
});

test('a slow save cannot discard later typing or silently close a project editor', async ({ page }) => {
    const hold = gate();
    const app = await desktop(page, { saveGate: hold.wait });
    await openWork(page);
    const panel = pane(page);
    await panel.getByRole('button', { name: 'New project' }).click();
    await panel.locator('input[data-focus]').fill('Workshop');
    await panel.locator('textarea').fill('Pick a room');
    await page.keyboard.press('Escape');
    await panel.getByRole('button', { name: 'Keep editing' }).click();
    await panel.getByRole('button', { name: 'Save project' }).click();
    await expect(panel.locator('textarea')).toBeDisabled();
    await page.keyboard.press('Escape');
    await expect(panel).toBeVisible();
    hold.release();
    await expect(panel.locator('.work-book')).toBeVisible();
    expect(app.desk.projects[0].notes).toBe('Pick a room');
    expect(app.issues).toEqual([]);
});
