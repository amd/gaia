// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Production renderer using controlled, local records. No models, real files
 * or remote services. Any unexpected API call fails the journey. */
import { expect, test, type Page } from '@playwright/test';
import { ANSWER_SESSION, answersLike, MESSAGES, mockApi, NOW, SESSIONS, useLocale, useTheme } from './fixtures';
import type { FileDiff, TurnChanges } from '../src/types/changes';
import type { ActiveRuns } from '../src/types';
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
    active?: ActiveRuns;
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
    await page.route(u => u.pathname === '/api/chat/active', r =>
        r.fulfill({ json: data.active ?? { session_ids: [], queued: [], awaiting_user: {} } }));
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
    await page.route(u => u.pathname === '/api/my-work/chats/search', r =>
        r.fulfill({ json: { results: [], truncated: false, query: r.request().postDataJSON().text } }));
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
    await expect(panel.getByRole('button', { name: 'Follow', exact: true })).toHaveCount(1);
    await expect(panel.getByRole('button', { name: /Follow.*Beta feedback/ })).toBeVisible();
    const project = app.desk.projects[0];
    expect(project.links.filter(l => l.id === chats[1].id)).toEqual([{ kind: 'chat', id: chats[1].id, message_id: 6 }]);
    await panel.locator('.work-book .work-primary').first().click();
    await panel.locator('.work-brief .work-secondary').first().click();
    await panel.locator('.work-brief .work-answer').click();
    const question = panel.locator('.work-brief textarea');
    await expect(question).toBeFocused();
    expect(await question.evaluate((box: HTMLTextAreaElement) =>
        box.selectionStart === box.value.length && box.scrollTop + box.clientHeight >= box.scrollHeight - 1)).toBe(true);
    expect(await question.evaluate((box: HTMLTextAreaElement) => box.scrollHeight <= box.clientHeight + 1)).toBe(true);
    await panel.locator('.work-brief label').first().click();
    await panel.locator('.work-brief .work-primary').click();
    await expect(composer(page)).toHaveValue(/Should we open.*Group feedback.*Invite twelve/s);
    await expect(composer(page)).not.toHaveValue(/hiring plan/);
    await expect(page.locator('.day-link')).toContainText('Orion launch');
    await expect(page.locator('.new-chat-doc')).toContainText('Beta feedback.csv');
    expect(app.issues).toEqual([]);
});

function taskDesk(total: number): WorkDesk {
    const updated = NOW.getTime() - day;
    const project = {
        id: 'studio', name: 'Autumn release', notes: 'Private project notes',
        next_step: '', updated, archived: false, links: [],
    };
    return {
        ...empty(), projects: [project, { ...project, id: 'home', name: 'School trip' }],
        tasks: Array.from({ length: total }, (_, i) => ({
            id: 'todo-' + i, project_id: i < 4 ? 'studio' : 'home',
            title: i ? 'Follow up on request ' + i : 'Confirm speaker notes',
            owner: 'Ravi', notes: '', status: 'open' as const, planned_date: null, due_date: null,
            due_at: i === 0 ? updated : null, created_at: updated, updated, completed_at: null,
        })),
    };
}

test('a project task is planned, completed and reopened in the same agenda', async ({ page }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' });
    const app = await desktop(page, { desk: taskDesk(7), theme: 'dark' });
    await face(page, 'Confirm speaker notes').click();
    const panel = pane(page);
    const rows = panel.locator('.work-task-row');
    await expect(rows.first().locator('.work-main')).toBeFocused();
    await expect(rows.first()).toContainText('Confirm speaker notes');

    await panel.getByRole('button', { name: 'Add with details' }).click();
    const title = panel.getByLabel('Task', { exact: true });
    await expect(title).toBeFocused();
    await title.fill('Book rehearsal room');
    await panel.getByLabel('Plan for', { exact: true }).fill('2026-10-15');
    await panel.getByLabel('Due date').fill('2026-10-20');
    await panel.getByLabel('Due time').fill('14:30');
    await panel.getByText('More details').click();
    await panel.getByLabel('Owner').fill('Alex');
    await panel.getByLabel('Task notes').fill('Private room code');
    await panel.getByRole('combobox', { name: 'Status' }).selectOption('waiting');
    await panel.getByRole('button', { name: 'Save', exact: true }).click();
    const created = rows.filter({ hasText: 'Book rehearsal room' });
    const saved = () => app.desk.tasks?.find(t => t.title === 'Book rehearsal room');
    await expect(created).toContainText('Waiting');
    await expect(created).toContainText('Alex');
    await expect(created).toContainText('Planned');
    expect(saved()).toMatchObject({ project_id: 'studio', status: 'waiting', planned_date: '2026-10-15' });

    const firstCheck = NOW.getTime() + 60_000;
    const finished = firstCheck + 60_000;
    await page.clock.setFixedTime(firstCheck);
    await created.getByRole('checkbox').press('Space');
    const undo = panel.getByRole('button', { name: 'Undo', exact: true });
    await expect(undo).toBeEnabled();
    // The keyboard moves on to the next task, so several can be ticked in a row.
    await expect(rows.getByRole('checkbox').and(page.locator(':focus'))).toHaveCount(1);
    await undo.click();
    await expect(created.getByRole('checkbox')).toBeEnabled();
    await expect(created).toContainText('Waiting');
    await expect(undo).toHaveCount(0);
    expect(saved()).toMatchObject({ status: 'waiting', completed_at: null });

    await page.clock.setFixedTime(finished);
    await created.getByRole('checkbox').press('Space');
    await expect(undo).toBeEnabled();
    await expect(rows.getByRole('checkbox').and(page.locator(':focus'))).toHaveCount(1);
    await page.keyboard.press('Escape');
    await expect(panel).toBeHidden();
    await openWork(page);
    await panel.getByRole('button', { name: 'Tasks', exact: true }).click();
    await expect(rows).toHaveCount(7);
    await expect(rows.filter({ hasText: 'School trip' })).toHaveCount(3);
    await panel.getByRole('button', { name: /Completed\s*1/ }).click();
    await expect(created).toContainText('Completed');
    await expect(created).toContainText('Due');
    expect(saved()?.due_at).toBe(await page.evaluate(() => Date.parse('2026-10-20T14:30')));
    expect(saved()?.completed_at).toBe(finished);

    await created.getByRole('checkbox').click();
    await expect(created).toHaveCount(0);
    await panel.getByRole('button', { name: /^Today/ }).click();
    await expect(created).toBeVisible();
    await page.setViewportSize({ width: 390, height: 780 });
    await created.locator('.work-main').click();
    await panel.getByRole('button', { name: 'Find time' }).click();
    await expect(composer(page)).toHaveValue(/Book rehearsal room/);
    await expect(composer(page)).not.toHaveValue(/Alex|Private|Autumn release/);
    expect(app.desk.tasks).toHaveLength(8);
    expect(saved()).toMatchObject({ status: 'open', completed_at: null });
    expect(app.issues).toEqual([]);
});

test('a crowded project opens the chosen row and a narrow RTL agenda stays searchable', async ({ page }) => {
    const desk = taskDesk(1_000);
    // The first 17 have been dismissed. Their titles are identical on purpose.
    for (const [i, item] of desk.tasks!.entries()) {
        item.project_id = 'studio';
        item.due_at = NOW.getTime() - 5000 + i;
        item.owner = 'صاحب العمل ' + i;
        item.title = 'مراجعة مسودة الاتفاقية ومراجعة تغييرات الجهة الأخرى';
        if (i < 17) desk.dismissed.push('task:' + item.id + ':' + item.updated + ':late');
    }
    await page.emulateMedia({ reducedMotion: 'reduce' });
    const app = await desktop(page, { desk, locale: 'ar', memory: true });
    await page.locator('.day-paper[data-reason=task] .day-face').click();
    const panel = pane(page);
    await expect(panel.locator('.work-task-row:focus-within [data-task]')).toHaveAttribute('data-task', 'todo-17');
    await expect(panel.locator('.work-task-row')).toHaveCount(6);
    await expect.poll(() => app.writes.length).toBe(1);
    await expect(panel.locator('[aria-busy="true"]')).toHaveCount(0);
    await page.keyboard.press('Escape');
    await expect(panel).toBeHidden();

    await page.locator('.sb-nav-item[data-destination="my-work"]').click();
    await panel.locator('.work-tabs button').filter({ hasText: 'المهام' }).click();
    await expect(panel.locator('.work-task-row')).toHaveCount(24);
    await page.setViewportSize({ width: 360, height: 740 });
    await panel.getByRole('searchbox').fill('999');
    await expect(panel.locator('.work-task-row')).toHaveCount(1);
    await expect(panel.locator('.work-task-row [data-task]')).toHaveAttribute('data-task', 'todo-999');
    const body = panel.locator('.work-body');
    expect(await body.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
    await panel.locator('.work-task-row .work-main').click();
    await expect(panel.locator('.work-task-form')).toBeVisible();
    expect(await body.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);

    // Only the Home card preference should change.
    expect(app.writes).toHaveLength(1);
    expect(app.desk.choices).toHaveLength(1);
    expect(app.desk.tasks).toEqual(desk.tasks);
    expect(app.desk.projects).toEqual(desk.projects);
    expect(app.desk.dismissed).toEqual(desk.dismissed);
    expect(app.issues).toEqual([]);
});

test('a useful next question stays out of the draft until accepted', async ({ page }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' });
    const source = chat(0, 'Review release');
    const app = await desktop(page, { chats: [source] });
    await answersLike(page, source.id, { messages: [
        { ...MESSAGES.messages[0], session_id: source.id, content: 'Review PR #721' },
        { id: 2, session_id: source.id, role: 'assistant', content: 'Two tests are missing.', created_at: ago(0), rag_sources: null },
    ], total: 2 });
    await page.locator('.sb-row-title').filter({ hasText: source.title }).click();
    const box = page.locator('.composer-input:visible');
    const suggestion = 'Which changes in PR #721 need a closer look?';
    await expect(box).toHaveAttribute('placeholder', suggestion);
    await page.setViewportSize({ width: 390, height: 780 });
    await expect.poll(() => box.evaluate(el => el.scrollHeight - el.clientHeight)).toBeLessThanOrEqual(1);
    await box.press('Enter');
    await expect(box).toHaveValue('');
    await expect(page.getByRole('button', { name: 'Use suggestion' })).toBeVisible();
    await box.press('ArrowRight');
    await expect(box).toHaveValue(suggestion);
    await box.fill('Just check the mobile view');
    await expect(box).toHaveValue('Just check the mobile view');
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
    await expect(page.locator('.sb-follow')).toHaveCount(0);
    expect(app.issues).toEqual([]);
});

test('an older receipt can move between pages while I keep typing in its chat', async ({ page }) => {
    const receipt = chat(0, 'Alpenglow receipt', 7);
    const chats = Array.from({ length: 200 }, (_, i) => chat(i + 1, 'Client ' + (i + 1)));
    const draft = 'Compare the two receipts';
    const app = await desktop(page, { chats: [...chats, receipt], draft: [receipt.id, draft] });
    await face(page, receipt.title).click();
    const field = page.locator('.composer-input').first();
    await expect(field).toHaveValue(draft);
    await field.focus();
    await field.press('End');
    await field.pressSequentially(' from May');

    // After the first page is read, activity in another window moves
    // the last chat to the front. Page two repeats row 200 instead.
    const lastPage = (url: URL) => url.pathname === '/api/sessions' && url.searchParams.get('offset') === '200';
    await page.route(lastPage, async route => {
        app.chats = [{ ...receipt, updated_at: ago(0) }, ...chats];
        await route.fulfill({ json: { sessions: [chats[199]], total: 201 } });
    }, { times: 1 });
    const nextPage = () => page.waitForResponse(r => lastPage(new URL(r.url())), { timeout: 12_000 });
    await nextPage();
    // The next poll only runs after the previous one has settled.
    await nextPage();
    await expect(field).toBeFocused();
    await expect(field).toHaveValue(draft + ' from May');
    await field.pressSequentially(' first');
    await expect(field).toHaveValue(draft + ' from May first');
    await expect.poll(() => page.evaluate(id => localStorage.getItem('gaia:draft:chat:' + id), receipt.id))
        .toBe(draft + ' from May first');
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

test('a business owner confirms the exact invoice and never silently mixes two files', async ({ page }) => {
    const app = await desktop(page, { docs: [
        file('a', 'May.pdf', 'Stone Mill/Invoices'), file('b', 'May.pdf', 'Fair Farm/Invoices'),
    ] });
    const a = page.locator('.day-face').filter({ hasText: 'Stone Mill' });
    const b = page.locator('.day-face').filter({ hasText: 'Fair Farm' });
    await expect(a).toHaveCount(1);
    await expect(b).toHaveCount(1);
    await b.click();
    const panel = pane(page);
    await expect(panel.locator('.work-brief')).toContainText('C:/Fair Farm/Invoices/May.pdf');
    await panel.locator('textarea').fill('Were the two payments applied?');
    await panel.locator('.work-brief .work-primary').click();
    await expect(composer(page)).toHaveValue('Were the two payments applied?');
    await expect(page.locator('.new-chat-doc')).toContainText('Fair Farm');
    await expect(page.locator('.day-toggle')).toHaveAttribute('aria-expanded', 'false');
    await page.locator('.day-toggle').press('Enter');
    await a.click();
    await panel.locator('.work-brief .work-primary').click();
    await expect(panel.locator('.work-status')).toBeVisible();
    await panel.getByRole('button', { name: 'Close', exact: true }).click();
    await expect(page.locator('.new-chat-doc')).toHaveCount(1);
    await expect(page.locator('.new-chat-doc')).toContainText('Fair Farm');
    await expect(composer(page)).toHaveValue('Were the two payments applied?');
    expect(app.issues).toEqual([]);
});

test('a returning climber can flip, undo a dismissal and opt out without losing work', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 780 });
    await page.emulateMedia({ reducedMotion: 'reduce' });
    const app = await desktop(page, { chats: [chat(0, 'Climbing at Index', 1), chat(1, 'Ski weekend', 2)] });
    const paper = page.locator('.day-paper').filter({ hasText: 'Climbing' });
    const turn = paper.locator('.day-turn');
    await turn.press('Enter');
    await expect(paper.locator('.day-reverse')).toContainText('You worked on this recently');
    await page.keyboard.press('Escape');
    await expect(turn).toBeFocused();
    await turn.click();
    await paper.getByRole('button', { name: 'Dismiss' }).click();
    await expect(paper).toHaveCount(0);
    await page.getByRole('button', { name: 'Undo', exact: true }).click();
    await expect(paper).toBeVisible();
    expect(app.desk.dismissed).toEqual([]);
    await expect(page.locator('.day-desk')).toBeInViewport();
    expect(await page.locator('.day-desk').evaluate(el => el.getAnimations({ subtree: true }).filter((a) => a.timeline instanceof DocumentTimeline).length)).toBe(0);
    await page.locator('.day-heading').getByRole('button', { name: 'Home suggestions' }).click();
    await pane(page).getByText('Examples only').click();
    await expect(page.locator('.day-desk')).toHaveCount(0);
    await pane(page).getByRole('button', { name: 'Close', exact: true }).click();
    await expect(page.locator('.try-chip')).toHaveCount(3);
    expect(app.chats).toHaveLength(2);
    expect(app.issues).toEqual([]);
});

test('current work gets the first hand, even after a summer of old drafts and unread results', async ({ page }) => {
    const current = ['School garden volunteers', 'Which seed supplier?', 'Planting day'].map((name, i) => chat(i + 1, name, i));
    const past = chat(0, 'Spring benefit', 115);
    const old = Array.from({ length: 88 }, (_, i) => ({ ...chat(i + 10, 'Budget ' + i, 116 + i),
        unread: i >= 44, last_run_status: i >= 44 ? 'done' as const : null }));
    await page.addInitScript(ids => {
        for (const id of ids) localStorage.setItem('gaia:draft:chat:' + id, 'Notes from June');
    }, old.slice(0, 44).map(s => s.id));
    const app = await desktop(page, { chats: [...current, past, ...old] });
    await expect(page.locator('.day-title')).toHaveText(current.map(c => c.title));
    await openWork(page);
    const panel = pane(page);
    await panel.getByRole('button', { name: 'Chats', exact: true }).click();
    await panel.getByRole('button', { name: 'Drafts', exact: true }).click();
    await expect(panel.locator('.work-main').first()).toContainText('Budget 0');
    await panel.getByRole('button', { name: 'Unread', exact: true }).click();
    await expect(panel.locator('.work-main').first()).toContainText('Budget 44');
    await page.keyboard.press('Escape');
    await page.route(u => u.pathname === '/api/sessions/' + past.id, r => r.request().method() === 'GET'
        ? r.fulfill({ json: past }) : r.fallback());
    await page.locator('.sb-row-main').filter({ hasText: past.title }).click();
    const input = page.locator('.composer-input:visible').first();
    await expect(composer(page)).toHaveCount(0);
    const draft = 'Ask about the garden tables.';
    await input.fill(draft);
    await page.locator('.sb-nav-label').filter({ hasText: /^New chat$/ }).click();
    await expect(page.locator('.day-title').first()).toHaveText(past.title);
    await page.reload();
    await expect(page.locator('.day-title').first()).toHaveText(past.title);
    await expect(page.locator('.day-desk')).not.toContainText(draft);
    await openWork(page);
    await panel.getByRole('button', { name: 'Chats', exact: true }).click();
    await panel.getByRole('button', { name: 'Drafts', exact: true }).click();
    await expect(panel.locator('.work-main').first()).toContainText(past.title);
    await panel.locator('.work-main').first().click();
    await expect(input).toHaveValue(draft);
    expect(app.issues).toEqual([]);
});

test('a rehearsal returns with two real dates and no invented prompt', async ({ page }) => {
    const name = 'Choir rehearsal notes';
    const chats = [chat(0, name, 7), chat(1, name, 14), chat(2, 'Book the studio', 2)];
    const app = await desktop(page, { chats });
    let reads = 0;
    for (const [i, earlier] of chats.slice(0, 2).entries()) {
        const base = '/api/sessions/' + earlier.id;
        await answersLike(page, earlier.id, { messages: [], total: 0 });
        await page.route(u => u.pathname === base, r => r.request().method() === 'GET'
            ? r.fulfill({ json: earlier }) : r.fallback());
        await page.route(u => u.pathname === base + '/messages', r => {
            reads++;
            return r.fulfill({ json: { messages: [
                { id: 1, role: 'user', session_id: earlier.id, created_at: earlier.updated_at, content: 'Where are we rehearsing this Friday?' },
                { id: 2, role: 'assistant', session_id: earlier.id, created_at: earlier.updated_at,
                    content: i ? 'The church hall.' : 'The blue studio.' },
            ], total: 2 } });
        });
    }
    const draft = 'Check travel times first.';
    await composer(page).fill(draft);
    await expect(page.locator('.day-title')).toHaveText([name, 'Book the studio']);
    const paper = page.locator('.day-paper[data-kind=repeat]');
    const days = [14, 7].map(days => new Date(ago(days)).getDate().toString());
    await expect(paper.locator('[data-print=week] text')).toHaveText(days);
    await expect(paper.locator('.day-label')).toContainText('Continue chat');
    await paper.locator('.day-turn').press('Enter');
    const rows = paper.locator('.day-earlier button');
    await expect(rows).toHaveCount(2);
    await expect(rows.first()).toContainText('Oct ' + days[1]);
    await expect(rows.last()).toContainText('Oct ' + days[0]);
    await expect(paper.getByRole('button', { name: 'Start a draft' })).toHaveCount(0);
    expect(reads).toBe(0);
    expect(app.writes).toEqual([]);
    await paper.getByRole('button', { name: 'Dismiss' }).click();
    await expect(page.locator('.day-title')).toHaveText(['Book the studio']);
    await page.getByRole('button', { name: 'Undo', exact: true }).click();
    await paper.locator('.day-turn').press('Enter');
    await rows.last().press('Enter');
    await expect(page.getByText('The church hall.', { exact: true }).first()).toBeVisible();
    await page.locator('.sb-nav-label').filter({ hasText: /^New chat$/ }).click();
    await expect(composer(page)).toHaveValue(draft);
    await paper.locator('.day-face').press('Enter');
    await expect(page.getByText('The blue studio.', { exact: true }).first()).toBeVisible();
    expect(app.issues).toEqual([]);
});

test('a second window can retire a routine and move a fresh draft to the front without taking focus', async ({ page }) => {
    const name = 'Choir rehearsal notes';
    const old = chat(2, 'Summer show', 118);
    const app = await desktop(page, { chats: [chat(0, name, 7), chat(1, name, 14), old] });
    const history = page.locator('.day-paper [data-print=week]');
    await expect(history).toBeVisible();
    const message = 'My next question';
    await composer(page).fill(message);
    const other = await page.context().newPage();
    await other.route('**/other', route => route.fulfill({ contentType: 'text/html', body: '<title>Other window</title>' }));
    await other.goto(new URL('/other', page.url()).href);
    await page.bringToFront();
    await composer(page).focus();
    const later = NOW.getTime() + 60000;
    await page.clock.setFixedTime(later);
    await other.evaluate(([id, at]) => {
        localStorage.setItem('gaia:draft:chat:' + id, 'Ask about seating.');
        localStorage.setItem('gaia:draft-edited:chat:' + id, at);
    }, [old.id, String(later)]);
    await expect(page.locator('.day-title').first()).toHaveText(old.title);
    await expect(page.locator('.day-desk')).not.toContainText('Ask about seating.');
    app.chats = [{ ...chat(3, name), updated_at: new Date(later).toISOString() }, ...app.chats];
    await expect(page.locator('.sb-row-title').filter({ hasText: name })).toHaveCount(3, { timeout: 13000 });
    await expect(history).toHaveCount(0);
    await expect(composer(page)).toBeFocused();
    await expect(composer(page)).toHaveValue(message);
    await other.close();
    expect(app.writes).toEqual([]);
    expect(app.issues).toEqual([]);
});

test('a rehearsal card closes if a date becomes private or Memory turns off', async ({ page }) => {
    const name = 'Choir rehearsal notes';
    const chats = [chat(0, name, 7), chat(1, name, 14), chat(2, 'Call Jules', 1)];
    const app = await desktop(page, { chats });
    const turn = page.locator('.day-paper[data-kind=repeat] .day-turn');
    const dates = page.locator('.day-earlier button');
    await turn.press('Enter');
    await dates.last().focus();
    app.chats = chats.map((c, i) => i === 1 ? { ...c, private: true } : c);
    await expect(dates).toHaveCount(0, { timeout: 13000 });
    await expect(page.locator('.day-toggle')).toBeFocused();
    await expect(page.locator('.day-title').filter({ hasText: name })).toHaveCount(1);
    app.chats = chats;
    await expect(turn).toBeVisible({ timeout: 13000 });
    await expect(turn).toHaveAttribute('aria-expanded', 'false');
    await turn.press('Enter');
    await expect(dates).toHaveCount(2);
    await page.route(u => u.pathname === '/api/memory/settings', r => r.fulfill({ json: { memory_enabled: false } }));
    await page.evaluate(() => window.dispatchEvent(new Event('focus')));
    await expect(page.locator('.day-desk')).toHaveCount(0);
    await expect(page.locator('.new-chat')).not.toContainText(name);
    expect(app.writes).toEqual([]);
    expect(app.issues).toEqual([]);
});

test('two earlier Fridays take one place and let the owner open the exact earlier chat', async ({ page }) => {
    const chats = [chat(1, 'Mayfair invoices', 7), chat(0, 'Stone Mill invoices', 14),
        chat(2, 'Call Jules', 15), chat(3, 'Update the website', 17)];
    const app = await desktop(page, { chats });
    const base = '/api/sessions/' + chats[1].id;
    let reads = 0;
    await page.route(u => u.pathname === base, r => r.request().method() === 'GET'
        ? r.fulfill({ json: chats[1] }) : r.fallback());
    await page.route(u => u.pathname === base + '/messages', r => {
        reads++;
        return r.fulfill({ json: { messages: [
            { ...MESSAGES.messages[0], id: 1, session_id: chats[1].id, content: 'Review Stone Mill.' },
            { ...MESSAGES.messages[1], id: 2, session_id: chats[1].id, content: 'Delivery was invoiced separately.' },
        ], total: 2 } });
    });
    await expect(page.locator('.day-title')).toHaveText(['Check an invoice', 'Call Jules', 'Update the website']);
    const paper = page.locator('.day-paper[data-kind=repeat]');
    await paper.getByRole('button', { name: /2 chats/ }).press('Enter');
    await expect(paper.locator('.day-earlier button bdi')).toHaveText(['Mayfair invoices', 'Stone Mill invoices']);
    expect(reads).toBe(0);
    expect(app.writes).toEqual([]);
    await paper.getByRole('button', { name: /Open chat · Stone Mill/ }).press('Enter');
    await expect(page.getByText('Delivery was invoiced separately.', { exact: true }).first()).toBeVisible();
    expect(reads).toBeGreaterThan(0);
    expect(app.issues).toEqual([]);
});

test('an owner can decline a routine, restore it and start again without sending', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 780 });
    const chats = [chat(0, 'Mayfair invoices', 7), chat(1, 'Stone Mill invoices', 14)];
    const app = await desktop(page, { chats });
    const paper = page.locator('.day-paper[data-kind=repeat]');
    const question = composer(page);
    await question.fill('Check the tax too.');
    await paper.locator('.day-turn').click();
    await paper.getByRole('button', { name: 'Dismiss' }).click();
    await expect(page.locator('.day-title')).toHaveText(chats.map(c => c.title));
    await page.getByRole('button', { name: 'Undo', exact: true }).click();
    await paper.locator('.day-turn').click();
    await paper.getByRole('button', { name: 'Start a draft' }).click();
    await expect(question).toBeFocused();
    await expect(question).toHaveValue(/^Check the tax too\.\n\nHelp me check an invoice\./);
    await expect(paper.locator('.day-turn')).toHaveAttribute('aria-expanded', 'false');
    await expect.poll(() => app.desk.choices).toEqual(['invoice']);
    expect(app.chats).toEqual(chats);
    expect(app.issues).toEqual([]);
});

test('an earlier chat disappearing while the card is open only moves focus if needed', async ({ page }) => {
    const chats = [chat(0, 'January invoices', 7), chat(1, 'December invoices', 14), chat(2, 'November invoices', 21)];
    const app = await desktop(page, { chats });
    const paper = page.locator('.day-paper[data-kind=repeat]');
    const turn = paper.locator('.day-turn');
    const sources = paper.locator('.day-earlier button');
    await turn.press('Enter');
    await sources.first().focus();
    app.chats = chats.slice(1);
    await expect(sources.locator('bdi')).toHaveText(['December invoices', 'November invoices'], { timeout: 13_000 });
    await expect(turn).toBeFocused();
    const input = composer(page);
    await input.fill('Check sales tax.');
    app.chats = chats;
    await expect(sources.locator('bdi')).toHaveText(['January invoices', 'December invoices'], { timeout: 13_000 });
    await expect(input).toBeFocused();
    await expect(input).toHaveValue('Check sales tax.');
    expect(app.writes).toEqual([]);
    expect(app.issues).toEqual([]);
});

test('both previous Fridays are still available when starting a project', async ({ page }) => {
    const chats = [chat(0, 'Mayfair invoices', 7), chat(1, 'Stone Mill invoices', 14)];
    const app = await desktop(page, { chats });
    await expect(page.locator('.day-title')).toHaveText(['Check an invoice']);
    await openWork(page);
    const sources = pane(page).locator('.work-start-links');
    await expect(sources.getByRole('button')).toHaveCount(2);
    await expect(sources).toContainText('Mayfair invoices');
    await expect(sources).toContainText('Stone Mill invoices');
    expect(app.writes).toEqual([]);
    expect(app.issues).toEqual([]);
});

test('website work gets a website draft without borrowing the weekly code review', async ({ page }) => {
    const chats = [chat(0, 'Bakery website', 7), chat(1, 'PR #148', 14), chat(2, 'Landing page', 21)];
    const app = await desktop(page, { chats });
    const card = page.locator('.day-paper[data-kind=repeat]');
    await expect(card.locator('svg[data-print]')).toHaveAttribute('data-print', 'website');
    await expect(card).toContainText('Update a website');
    await card.locator('.day-turn').press('Enter');
    await expect(card.locator('.day-earlier button bdi')).toHaveText(['Bakery website', 'Landing page']);
    await page.keyboard.press('Escape');
    await card.locator('.day-face').click();
    await expect(composer(page)).toHaveValue(/^Help me plan a website update\./);
    await expect.poll(() => app.desk.choices).toEqual(['code']);
    expect(app.issues).toEqual([]);
});

test('a new user with Memory off can try an example without sending or saving a preference', async ({ page }) => {
    const app = await desktop(page, { memory: false, chats: [chat(0, 'Customer contract')] });
    await expect(composer(page)).toBeFocused();
    await expect(page.locator('.day-desk')).toHaveCount(0);
    await page.locator('.try-chip').first().click();
    await expect(composer(page)).not.toHaveValue('');
    await expect(composer(page)).toBeFocused();
    expect(app.writes).toEqual([]);
    expect(app.issues).toEqual([]);
});

for (const condition of ['return', 'newer', 'removed', 'keep typing'] as const) {
    test('back to a specific board deck and revision after loading older files (' + condition + ')', async ({ page }) => {
        const app = await desktop(page, { chats: [chat(0, 'Board meeting')] });
        const folders = ['Product', 'Sales', 'Operations', 'Finance', 'Legal', 'Research', 'People', 'Design', 'Strategy'];
        const item = (name: string, id: number) => {
            const path = 'C:/Summaries/' + name + '/Board/Q3/Briefing.pptx';
            return { key: path, path, session_id: ANSWER_SESSION, message_id: id, created_at: ago(1) };
        };
        const target = item('Strategy', 19);
        const older = Array.from({ length: 11 }, (_, i) => item('Strategy', 29 - i));
        const pause = gate();
        let opening = true;
        let loadingOlder = false;
        const cursors: (number | null)[] = [];
        let lookups = 0;
        await page.route(u => u.pathname === '/api/my-work/creations/search', async r => {
            const { text, before } = r.request().postDataJSON();
            if (!opening && text === 'Briefing') {
                cursors.push(before);
                if (before) {
                    loadingOlder = true;
                    await pause.wait;
                }
            }
            const recent = folders.map(name => item(name, 80));
            let items = text !== 'Briefing' ? [] : before ? older : recent;
            let next = items.length && !before ? 30 : null;
            if (!opening && condition === 'removed' && before === 30) {
                items = [...older.slice(0, 10), item('Legal', target.message_id)];
                next = 18;
            }
            // A new creation moved the saved revision just past its old page.
            if (!opening && condition === 'newer') {
                if (!before) items = [item('Brand', 90), ...recent];
                if (before === 30) { items = older.slice(0, 10); next = 20; }
                if (before === 20) items = older.slice(10);
            }
            await r.fulfill({ json: { items, before: next, unreadable: 0 } });
        });
        await page.route(u => u.pathname === '/api/my-work/chats/search', r =>
            r.fulfill({ json: { query: r.request().postDataJSON().text, results: [], truncated: false } }));
        await page.route(u => u.pathname === '/api/sessions/' + ANSWER_SESSION + '/outputs', r => {
            lookups++;
            return r.fulfill({ json: { items: [] } });
        });
        await openWork(page);
        const panel = pane(page);
        const search = panel.getByRole('searchbox');
        const files = panel.getByRole('region', { name: 'Creations' });
        await search.fill('Briefing');
        await files.getByRole('button', { name: 'Load earlier results' }).click();
        await expect(files.locator('.work-file-group')).toContainText('Board / Q3');
        await expect(files.locator('.work-file-group')).toContainText('9 files');
        await expect(files.locator('.work-folder-name > bdi')).toHaveText(folders.slice(0, 8));
        await files.getByRole('button', { name: 'Next' }).click();
        await files.getByRole('button', { name: /Briefing.pptx.*Strategy/ }).click();
        const history = files.locator('.work-file-detail');
        await history.getByRole('button', { name: 'Next' }).click();
        const save = history.getByRole('button', { name: 'Save exchange to project' }).last();
        await save.press('Enter');
        await expect(panel).toContainText('Exchange 19');
        opening = false;
        await panel.getByRole('button', { name: 'Back', exact: true }).click();
        try {
            await expect.poll(() => loadingOlder).toBe(true);
            await expect(search).toBeFocused();
            if (condition === 'keep typing') await search.fill('Other work');
        } finally {
            pause.release();
        }
        if (condition === 'return' || condition === 'newer') {
            await expect(save).toBeFocused();
            await expect(save).toBeInViewport();
            await expect(history).toContainText(target.path);
            await expect(history).toContainText('11–12 / 12');
            await expect(files.locator('.work-bookmark')).toHaveCount(1);
            await save.press('Enter');
            await expect(panel).toContainText('Exchange 19');
        } else {
            if (condition === 'removed') {
                await expect(files.getByRole('button', { name: 'Load earlier results' })).toBeVisible();
                expect(cursors).toEqual([null, 30]);
            } else await expect(panel.locator('.work-empty')).toBeVisible();
            await expect(search).toBeFocused();
            await expect(history).toHaveCount(0);
            expect(lookups).toBe(1);
        }
        expect(app.issues).toEqual([]);
    });
}

test('opening the last deck at phone width reveals its history while the file is checked', async ({ page }) => {
    const app = await desktop(page, { chats: [chat(0, 'Board meeting')] });
    const items = Array.from({ length: 8 }, (_, i) => {
        const path = 'C:/Summaries/Department ' + (i + 1) + '/Board/Q3/Briefing.pptx';
        return { key: path, path, session_id: ANSWER_SESSION, message_id: i + 1, created_at: ago(1) };
    });
    await page.route(u => u.pathname === '/api/my-work/creations', r =>
        r.fulfill({ json: { items, before: null, unreadable: 0 } }));
    const disk = gate();
    await page.route(u => u.pathname === '/api/sessions/' + ANSWER_SESSION + '/outputs', async r => {
        await disk.wait;
        await r.fulfill({ json: { items: [] } });
    });
    await openWork(page);
    const panel = pane(page);
    await panel.getByRole('button', { name: 'Creations', exact: true }).click();
    await page.setViewportSize({ width: 390, height: 812 });
    await page.emulateMedia({ reducedMotion: 'reduce' });
    const header = panel.locator('.work-file > button').last();
    const first = panel.locator('.work-record').first();
    try {
        await header.press('Enter');
        await expect(header).toBeFocused();
        await expect(first).toBeInViewport({ ratio: 0.99 });
    } finally {
        disk.release();
    }
    await expect(panel).toContainText('read the original answer');
    await expect(first).toBeInViewport({ ratio: 0.99 });
    await expect(header).toBeInViewport({ ratio: 0.99 });
    expect(app.issues).toEqual([]);
});

test('a slide deck stays in reach beside 29 numbered layers, including after Back', async ({ page }) => {
    const app = await desktop(page, { chats: [chat(0, 'Board meeting')] });
    const items = ['Briefing.pptx', ...Array.from({ length: 29 }, (_, i) => 'Layer-' + (30 - i) + '.svg')].map(name => {
        const path = 'C:/Strategy/' + name;
        return { key: path, path, session_id: ANSWER_SESSION, message_id: 8, created_at: ago(1) };
    });
    await page.route(u => u.pathname === '/api/my-work/creations', r =>
        r.fulfill({ json: { items, before: null, unreadable: 0 } }));
    await page.route(u => u.pathname === '/api/my-work/creations/search', r => {
        const text = r.request().postDataJSON().text;
        return r.fulfill({ json: { items: items.filter(f => f.path.includes(text)), before: null, unreadable: 0 } });
    });
    let loads = 0;
    await page.route(u => u.pathname.endsWith('/outputs'), r => {
        loads++;
        return r.fulfill({ json: { items: [] } });
    });
    await openWork(page);
    const panel = pane(page);
    await panel.getByRole('button', { name: 'Creations', exact: true }).click();
    const series = panel.getByRole('button', { name: /Layer-2.svg.*Layer-30.svg.*29 files/ });
    await expect(panel.locator('.work-file')).toHaveCount(2);
    await expect(panel.getByRole('button', { name: /Briefing.pptx/ })).toBeVisible();
    const base = loads;
    await series.press('Enter');
    const twelve = panel.getByRole('button', { name: 'Layer-12.svg', exact: true });
    const two = panel.getByRole('button', { name: 'Layer-2.svg', exact: true });
    const last = panel.getByRole('button', { name: 'Layer-30.svg', exact: true });
    await page.keyboard.press('Tab');
    await expect(two).toBeFocused();
    await two.press('End');
    await expect(last).toBeFocused();
    await last.press('Home');
    await two.press('ArrowRight');
    await expect(panel.getByRole('button', { name: 'Layer-3.svg', exact: true })).toBeFocused();
    expect(loads).toBe(base);
    await page.setViewportSize({ width: 320, height: 640 });
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await two.press('ArrowDown');
    const down = await panel.locator('.work-numbers button:focus').textContent();
    expect(Number(down)).toBeGreaterThan(2);
    await page.keyboard.press('ArrowUp');
    await expect(two).toBeFocused();
    await page.keyboard.press('Enter');
    await expect(panel.locator('.work-path')).toHaveText('C:/Strategy/Layer-2.svg');
    await expect(two).toBeFocused();
    await expect(two).toBeInViewport({ ratio: 0.99 });
    await expect(panel.locator('.work-path')).toBeInViewport({ ratio: 0.99 });
    await two.press('End');
    await last.press('Enter');
    await expect(last).toBeInViewport({ ratio: 0.99 });
    await expect(panel.locator('.work-path')).toHaveText('C:/Strategy/Layer-30.svg');
    await panel.getByRole('button', { name: '29 files', exact: true }).click();
    await expect(last).toBeFocused();
    await expect(last).toBeInViewport({ ratio: 0.99 });
    await expect(panel.locator('.work-file-detail')).toHaveCount(0);
    await twelve.click();
    await expect(panel.locator('.work-path')).toHaveText('C:/Strategy/Layer-12.svg');
    await expect(panel.locator('.work-file-detail')).toHaveCount(1);
    await expect(twelve).toBeInViewport({ ratio: 0.99 });
    expect(await panel.locator('.work-body').evaluate(n => n.scrollWidth - n.clientWidth)).toBeLessThan(2);
    const save = panel.getByRole('button', { name: 'Save exchange to project' });
    await save.click();
    await expect(panel).toContainText('Exchange 8');
    await panel.getByRole('button', { name: 'Back', exact: true }).click();
    await expect(save).toBeFocused();
    await expect(twelve).toHaveAttribute('aria-expanded', 'true');
    await expect(panel.locator('.work-path')).toHaveText('C:/Strategy/Layer-12.svg');
    await series.click();
    await expect(panel.locator('.work-file-detail, .work-numbers')).toHaveCount(0);
    const search = panel.getByRole('searchbox');
    await search.fill('Layer-');
    await expect(panel.locator('.work-series')).toHaveCount(0);
    await expect(panel.locator('.work-file')).toHaveCount(29);
    await search.fill('Layer-12.svg');
    await expect(panel.locator('.work-file')).toHaveCount(1);
    await panel.getByRole('button', { name: /Layer-12.svg/ }).click();
    await expect(panel.locator('.work-path')).toHaveText('C:/Strategy/Layer-12.svg');
    expect(app.issues).toEqual([]);
});

test('Back in a project reopens the deck at the chosen exchange', async ({ page }) => {
    const desk = empty();
    desk.projects.push({
        id: 'briefing', name: 'Quarterly board meeting', archived: false, updated: NOW.getTime(),
        notes: '', next_step: '', links: [{ kind: 'chat', id: ANSWER_SESSION, message_id: null }],
    });
    const app = await desktop(page, { desk, theme: 'dark', chats: [chat(0, 'Board meeting')] });
    const items = ['Strategy', 'Research'].map(folder => {
        const path = 'C:/Summaries/' + folder + '/Board/Q3/Briefing.pptx';
        return { key: path, path, session_id: ANSWER_SESSION, message_id: 8, created_at: ago(1) };
    });
    await page.route(u => u.pathname === '/api/my-work/creations/search', r =>
        r.fulfill({ json: { items, before: null, unreadable: 0 } }));
    await page.route(u => u.pathname === '/api/sessions/' + ANSWER_SESSION + '/outputs', r =>
        r.fulfill({ json: { items: [] } }));
    await openWork(page);
    const panel = pane(page);
    await panel.locator('.work-folder').first().click();
    await panel.getByRole('button', { name: 'Creations from this project' }).click();
    await panel.getByRole('button', { name: /Briefing.pptx.*Research/ }).click();
    const save = panel.getByRole('button', { name: 'Save exchange to project' });
    await save.click();
    await expect(panel).toContainText('Exchange 8');
    await panel.getByRole('button', { name: 'Back', exact: true }).click();
    await expect(save).toBeFocused();
    await expect(save).toBeInViewport();
    await expect(panel.locator('.work-file-detail')).toContainText('C:/Summaries/Research/Board/Q3/Briefing.pptx');
    expect(app.issues).toEqual([]);
});

test('an executive distinguishes two board reports and returns to the origin even when the file is gone', async ({ page }) => {
    const app = await desktop(page, { chats: [chat(0, 'Board packet'), chat(1, 'Staff meeting')] });
    const make = (folder: string, session_id: string, message_id: number) => ({
        session_id, message_id, created_at: ago(1), path: 'C:/' + folder + '/Q3.pdf', key: folder + '/Q3.pdf',
    });
    const items = [make('Board', ANSWER_SESSION, 2), make('Staff', app.chats[1].id, 3)];
    await page.route(u => u.pathname === '/api/my-work/creations',
        r => r.fulfill({ json: { items, unreadable: 0, before: null } }));
    let loads = 0;
    await page.route(u => u.pathname === '/api/sessions/' + ANSWER_SESSION + '/outputs', r => {
        loads++;
        return r.fulfill({ json: { items: [] } });
    });
    await openWork(page);
    await pane(page).getByRole('button', { name: 'Creations' }).click();
    await expect(pane(page).locator('.work-file')).toHaveCount(2);
    const board = pane(page).locator('.work-file').filter({ hasText: 'Board' });
    const toggle = board.locator(':scope > button[aria-expanded]');
    await toggle.click();
    await expect(board).toContainText('read the original answer');
    await expect(board.getByRole('button', { name: 'Open current file' })).toHaveCount(0);
    await toggle.click();
    await toggle.click();
    await expect(board).toContainText('read the original answer');
    expect(loads).toBe(1);
    await board.getByTitle('Go to source').click();
    await expect(page.getByText('Rainier this weekend:', { exact: true }).first()).toBeVisible();
    expect(app.issues).toEqual([]);
});

test('a writer can cross a line, delete and keep typing without moving the composer', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 800 });
    const app = await desktop(page, { chats: [chat(0, 'Book club notes')] });
    await expect(face(page, 'Book club')).toBeVisible();
    const input = composer(page);
    const y = () => input.evaluate(el => el.getBoundingClientRect().top);
    await input.fill('i'.repeat(79));
    const start = await y();
    await input.press('i');
    await expect(page.locator('.day-toggle')).toHaveAttribute('aria-expanded', 'true');
    expect(Math.abs(await y() - start)).toBeLessThan(1);
    await input.press('Backspace');
    await expect(input).toHaveValue('i'.repeat(79));
    await expect(input).toBeFocused();
    expect(Math.abs(await y() - start)).toBeLessThan(1);
    expect(app.issues).toEqual([]);
});

test('a designer can exit a proposal while feedback is still saving', async ({ page }) => {
    const saving = gate();
    const chats = [chat(0, 'Onboarding', 0, ['a']), chat(1, 'Signup screen', 0, ['a'])];
    const app = await desktop(page, { saveGate: saving.wait, chats, docs: [file('a', 'Iteration.pdf', 'Design')] });
    await page.locator('.day-paper[data-kind=group] .day-face').click();
    const field = pane(page).locator('input[data-focus]');
    await expect(field).toBeEditable();
    await page.keyboard.press('Escape');
    await expect(pane(page)).toHaveCount(0);
    await composer(page).fill('A different question');
    saving.release();
    await expect.poll(() => app.writes.length).toBe(1);
    expect(app.desk.projects).toEqual([]);
    await expect(composer(page)).toHaveValue('A different question');
    expect(app.issues).toEqual([]);
});

for (const kind of ['chat', 'file', 'example'] as const) {
    test('returning mid-click keeps the same ' + kind + ' under the pointer', async ({ page }) => {
        const report = file('fees', 'Fees.pdf', 'Expenses');
        const app = await desktop(page, {
            docs: kind === 'file' ? [report] : [],
            chats: kind === 'chat' ? [chat(0, 'Customer notes')] : [],
        });
        await expect(page.getByRole('button', { name: 'Remember across chats: on' })).toBeVisible();
        const card = kind === 'example' ? page.locator('.try-chip').first() :
            face(page, kind === 'file' ? report.filename : 'Customer notes');
        await expect(card).toBeVisible();
        const wait = gate();
        const started = gate();
        const path = kind === 'file' ? '/api/my-work' : '/api/memory/settings';
        await page.route(u => u.pathname === path, async r => {
            started.release();
            await wait.wait;
            await r.fallback();
        }, { times: 1 });
        // A cold foreground click can straddle the focus event.
        await card.hover();
        const button = await card.elementHandle();
        await page.mouse.down();
        await page.evaluate(() => window.dispatchEvent(new Event('focus')));
        await started.wait;
        await page.evaluate(() => new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
        const stayed = await button.evaluate(node => node.isConnected);
        await page.mouse.up();
        wait.release();
        expect(stayed).toBe(true);
        if (kind === 'chat') await expect(composer(page)).toHaveCount(0);
        if (kind === 'file') await expect(pane(page).locator('textarea')).toBeVisible();
        if (kind === 'example') await expect(composer(page)).not.toHaveValue('');
        expect(app.issues).toEqual([]);
    });
}

test('Send waits when another window may have changed Memory and keeps the draft on a change', async ({ page }) => {
    const app = await desktop(page, { memory: false });
    const text = 'Compare two quotes';
    await composer(page).fill(text);
    await expect(page.getByRole('button', { name: 'Remember across chats: off' })).toBeVisible();
    const hold = gate();
    await page.route(u => u.pathname === '/api/memory/settings', async r => {
        await hold.wait;
        await r.fulfill({ json: { memory_enabled: true } });
    });
    await page.evaluate(() => window.dispatchEvent(new Event('focus')));
    await expect(page.getByRole('button', { name: /Checking whether GAIA/ })).toBeVisible();
    await composer(page).press('Enter');
    await expect(page.locator('.composer-send')).toHaveAttribute('aria-busy', 'true');
    hold.release();
    await expect(page.getByRole('button', { name: 'Remember across chats: on' })).toBeVisible();
    await expect(page.getByText(/Memory is now on/)).toBeVisible();
    await expect(composer(page)).toHaveValue(text);
    await expect(page.getByRole('button', { name: 'Send', exact: true })).toBeEnabled();
    expect(app.issues).toEqual([]);
});

test('restoring a hidden draft checks the previously visible Memory choice before Enter', async ({ page }) => {
    const app = await desktop(page, { memory: false });
    const text = 'Review my tax documents';
    await composer(page).fill(text);
    await expect(page.getByRole('button', { name: 'Remember across chats: off' })).toBeVisible();
    const hold = gate();
    const reading = gate();
    await page.route(u => u.pathname === '/api/memory/settings', async r => {
        reading.release();
        await hold.wait;
        await r.fulfill({ json: { memory_enabled: true } });
    });
    await page.evaluate(() => {
        Object.defineProperty(document, 'hidden', { configurable: true, value: true });
        document.dispatchEvent(new Event('visibilitychange'));
    });
    await expect(page.getByRole('button', { name: 'Remember across chats: off' })).toHaveCount(0);
    await page.evaluate(() => {
        Reflect.deleteProperty(document, 'hidden');
        document.dispatchEvent(new Event('visibilitychange'));
    });
    await reading.wait;
    await composer(page).press('Enter');
    try {
        await expect(page.locator('.composer-send')).toHaveAttribute('aria-busy', 'true', { timeout: 2500 });
        await expect(composer(page)).toHaveValue(text);
    } finally {
        hold.release();
    }
    await expect(page.getByText(/Memory is now on/)).toBeVisible();
    await expect(composer(page)).toHaveValue(text);
    expect(app.issues).toEqual([]);
});

test('a Memory change between pressing and releasing Send still needs review', async ({ page }) => {
    const app = await desktop(page, { memory: false });
    const text = 'Help me organize appointments';
    await composer(page).fill(text);
    await expect(page.getByRole('button', { name: 'Remember across chats: off' })).toBeVisible();
    await page.route(u => u.pathname === '/api/memory/settings', r => r.fulfill({ json: { memory_enabled: true } }));
    const button = page.locator('.composer-send');
    await button.hover();
    await page.mouse.down();
    await page.evaluate(() => window.dispatchEvent(new Event('focus')));
    await expect(page.getByRole('button', { name: 'Remember across chats: on' })).toBeVisible();
    await page.mouse.up();
    await expect(page.getByText(/Memory is now on/)).toBeVisible({ timeout: 3000 });
    await page.getByRole('button', { name: 'Make private', exact: true }).click();
    await expect(page.getByRole('button', { name: 'Memory for this chat: Private' })).toBeVisible();
    await expect(page.locator('.draft-review')).toHaveCount(0);
    await expect(composer(page)).toBeFocused();
    await expect(composer(page)).toHaveValue(text);
    await expect(button).toBeEnabled();
    expect(app.issues).toEqual([]);
});

test('an open routine cannot reveal a renamed source until Memory answers', async ({ page }) => {
    const chats = [chat(0, 'Mayfair invoices', 7), chat(1, 'Stone Mill invoices', 14)];
    const app = await desktop(page, { chats });
    const paper = page.locator('.day-paper[data-kind=repeat]');
    await paper.locator('.day-turn').press('Enter');
    const earlier = paper.locator('.day-earlier');
    await expect(earlier).toContainText(chats[0].title);
    const hold = gate();
    await page.route(u => u.pathname === '/api/memory/settings', async r => {
        await hold.wait;
        await r.fulfill({ json: { memory_enabled: true } });
    });
    const report = { ...file('may', 'May.pdf', 'Suppliers'), sessions_using: 1 };
    app.docs = [report];
    app.desk = { ...empty(), revision: 1, watches: [{ kind: 'document', id: report.id, due: null,
        seen: [report.indexed_at, 'complete', report.file_size].join('/'), note: '', paused: false, shelved: false }] };
    const renamed = 'Counselling invoices';
    app.chats = [{ ...chats[0], document_ids: [report.id], title: renamed }, chats[1]];
    await page.evaluate(() => window.dispatchEvent(new Event('focus')));
    try {
        await expect(page.getByRole('button', { name: /Checking whether GAIA/ })).toBeVisible();
        await expect(page.locator('.sb-row-title').filter({ hasText: renamed })).toBeVisible();
        await expect(page.locator('.new-chat')).not.toContainText(renamed, { timeout: 1400 });
    } finally {
        hold.release();
    }
    await expect(earlier).toContainText(renamed);
    expect(app.writes).toEqual([]);
    expect(app.issues).toEqual([]);
});

test('returning to the foreground keeps the current card until Memory turns off', async ({ page }) => {
    const app = await desktop(page, { chats: [chat(0, 'Customer notes')] });
    await expect(face(page, 'Customer notes')).toBeVisible();
    const response = gate();
    await page.route(u => u.pathname === '/api/memory/settings', async r => {
        await response.wait;
        await r.fulfill({ json: { memory_enabled: false } });
    });
    await page.evaluate(() => { window.dispatchEvent(new Event('focus')); });
    await expect(face(page, 'Customer notes')).toBeVisible();
    response.release();
    await expect(page.getByRole('button', { name: 'Remember across chats: off' })).toBeVisible();
    await expect(page.locator('.day-desk')).toHaveCount(0);
    expect(app.writes).toEqual([]);
    expect(app.issues).toEqual([]);
});

async function openMatchingReceipt(page: Page) {
    const docs = Array.from({ length: 51 }, (_, i) => file('d' + i, 'May.pdf', 'Bills/Client ' + (i + 1)));
    const app = await desktop(page, { docs });
    await page.route(u => u.pathname === '/api/my-work/chats/search', r =>
        r.fulfill({ json: { results: [], truncated: false, query: r.request().postDataJSON().text } }));
    await openWork(page);
    const panel = pane(page);
    const search = panel.getByRole('searchbox');
    await search.fill('May');
    const files = panel.getByRole('region', { name: 'Library files' });
    await expect(files.locator('.work-file-group')).toContainText('51 files');
    await expect(files.locator('.work-folder-name > bdi')).toHaveText(['Client 1', 'Client 2', 'Client 3', 'Client 4',
        'Client 5', 'Client 6', 'Client 7', 'Client 8']);
    await files.getByRole('button', { name: 'Next' }).click();
    const target = files.getByRole('button', { name: 'May.pdf Client 11', exact: true });
    await expect(target).toBeVisible();
    await target.focus();
    await page.keyboard.press('Enter');
    await expect(panel.getByRole('button', { name: 'Back' })).toBeVisible();
    return { app, docs, panel, search, files, target };
}

test('returning to the second page of matching receipts keeps the exact customer', async ({ page }) => {
    const { app, search, files, target } = await openMatchingReceipt(page);
    await page.keyboard.press('Escape');
    await expect(search).toHaveValue('May');
    await expect(files).toContainText('9–16 / 51');
    await expect(target).toBeFocused();
    await expect(files.locator('.work-bookmark')).toHaveCount(1);
    await search.fill('May Client 17');
    await expect(files.locator('.work-bookmark')).toHaveCount(0);
    await expect(files.locator('.work-file-group')).toHaveCount(0);
    await expect(files.locator('.work-main')).toHaveCount(1);
    await expect(files.locator('.work-main')).toContainText('Client 17');
    expect(app.issues).toEqual([]);
});

test('a receipt that moved is marked by identity, and a missing one leaves the search in focus', async ({ page }) => {
    const { app, docs, panel, search, files } = await openMatchingReceipt(page);
    const renamed = file('d10', 'May revised.pdf', 'Bills/Client 11');
    app.docs = [...docs.filter(d => d.id !== renamed.id), renamed];
    await page.evaluate(() => window.dispatchEvent(new Event('focus')));
    await expect(panel.locator('.work-brief-title')).toContainText(renamed.filepath);
    await page.keyboard.press('Escape');
    await expect(search).toHaveValue('May');
    await expect(files).toContainText('49–51 / 51');
    const moved = files.getByRole('button', { name: /May revised.pdf/ }).first();
    await expect(moved).toBeFocused();
    await expect(files.locator('.work-bookmark')).toContainText('May revised.pdf');
    await page.keyboard.press('Enter');
    await expect(panel.locator('.work-brief-title')).toContainText(renamed.filepath);
    app.docs = docs.filter(d => d.id !== renamed.id);
    await page.evaluate(() => window.dispatchEvent(new Event('focus')));
    await expect(panel.locator('.work-brief-title')).toContainText('File unavailable');
    await page.keyboard.press('Escape');
    await expect(search).toBeFocused();
    await expect(files.locator('.work-bookmark')).toHaveCount(0);
    await expect(files).toContainText('1–8 / 50');
    expect(app.issues).toEqual([]);
});

test('files return to their original folder after a delayed ownership check', async ({ page }) => {
    const { app, search, files, target } = await openMatchingReceipt(page);
    const checking = gate();
    const pending = gate();
    await page.route(u => u.pathname === '/api/documents', async r => {
        pending.release();
        await checking.wait;
        await r.fallback();
    });
    await page.evaluate(() => window.dispatchEvent(new Event('focus')));
    await pending.wait;
    try {
        await page.keyboard.press('Escape');
        await expect(search).toBeFocused();
        await expect(files).toHaveCount(0);
    } finally {
        checking.release();
    }
    await expect(target).toBeFocused();
    await expect(files).toContainText('9–16 / 51');
    expect(app.issues).toEqual([]);
});

test('going back to unread work preserves the filter and the control that opened the follow-up', async ({ page }) => {
    const chats = Array.from({ length: 111 }, (_, i) => ({ ...chat(i, 'Estimate ' + (i + 1)), unread: i % 2 === 0 }));
    const app = await desktop(page, { chats });
    await openWork(page);
    const panel = pane(page);
    await panel.getByRole('button', { name: 'Chats', exact: true }).click();
    const unread = panel.getByRole('button', { name: 'Unread', exact: true });
    await unread.click();
    await panel.getByRole('button', { name: 'Next', exact: true }).click();
    const target = panel.getByRole('button', { name: 'Follow · Estimate 83', exact: true });
    await target.click();
    await panel.getByRole('button', { name: 'Back', exact: true }).click();
    await expect(unread).toHaveAttribute('aria-pressed', 'true');
    await expect(target).toBeFocused();
    await expect(target).toBeInViewport();
    expect(app.issues).toEqual([]);
});

for (const next of ['wait', 'type', 'tab', 'fail', 'title'] as const) {
    test('back to a delayed chat match on page two (' + next + ')', async ({ page }) => {
        const chats = Array.from({ length: 8 }, (_, i) =>
            chat(i, next === 'title' && i === 6 ? 'Alpine notes' : 'Trip ' + (i + 1), i));
        const app = await desktop(page, { chats });
        const pause = gate();
        let count = 0;
        await page.route(u => u.pathname === '/api/my-work/chats/search', async r => {
            const query = r.request().postDataJSON().text;
            if (query === 'Alpine' && ++count > 1) {
                await pause.wait;
                if (next === 'fail') return r.fulfill({ status: 503, json: { detail: 'offline' } });
            }
            const results = chats.map(s => ({ session_id: s.id, title: s.title, field: 'message', message_id: 6,
                snippet: { before: 'The ', match: 'Alpine', after: ' hut' } }));
            await r.fulfill({ json: { query, results: query === 'Alpine' ? results : [], truncated: false } });
        });
        await openWork(page);
        const panel = pane(page);
        const search = panel.getByRole('searchbox');
        await search.fill('Alpine');
        const found = panel.getByRole('region', { name: 'Chats' });
        await found.getByRole('button', { name: 'Next' }).click();
        const watch = found.getByRole('button', { name: /Follow.*(Trip 7|Alpine notes)/ });
        await watch.click();
        await panel.getByRole('button', { name: 'Back', exact: true }).click();
        try {
            await expect.poll(() => count).toBe(2);
            await expect(search).toBeFocused();
            if (next === 'type') {
                await search.fill('Trip 4');
                await expect(search).toHaveValue('Trip 4');
            }
            if (next === 'tab') await page.keyboard.press('Tab');
        } finally {
            pause.release();
        }
        if (next === 'type') {
            await expect(found.locator('.work-main')).toHaveCount(1);
            await expect(found).toContainText('Trip 4');
            await expect(search).toBeFocused();
        } else if (next === 'tab') {
            await expect(found).toContainText('1–4 / 8');
            await expect(panel.locator('.work-head button').first()).toBeFocused();
        } else if (next === 'fail') {
            await expect(panel.getByRole('alert')).toBeVisible();
            await expect(search).toBeFocused();
        } else {
            await expect(found).toContainText('5–8 / 8');
            await expect(watch).toBeFocused();
        }
        expect(app.issues).toEqual([]);
    });
}

for (const section of ['Projects', 'Following'] as const) {
    test('Back waits for all matching ' + section + ' while the first project checks its file', async ({ page }) => {
        const doc = file('d', 'Delivery.pdf', 'Documents');
        const projects = Array.from({ length: 5 }, (_, i) => ({
            id: 'p' + i, name: 'Depot ' + (i + 1), updated: NOW.getTime() - i, archived: false, notes: '', next_step: '',
            links: i === 0 ? [{ kind: 'document' as const, id: doc.id, message_id: null }] : [],
        }));
        const watches = projects.map(p => ({
            kind: 'project' as const, id: p.id, seen: '', due: null, paused: false, note: '', shelved: false,
        }));
        const app = await desktop(page, { docs: [doc], desk: { ...empty(), projects, watches } });
        await page.route(u => u.pathname === '/api/my-work/chats/search', r =>
            r.fulfill({ json: { results: [], truncated: false, query: r.request().postDataJSON().text } }));
        await openWork(page);
        const panel = pane(page);
        const search = panel.getByRole('searchbox');
        await search.fill('Depot');
        const results = panel.getByRole('region', { name: section });
        await results.getByRole('button', { name: 'Next' }).click();
        const target = results.getByRole('button', { name: /Depot 5/ });
        await target.click();
        const checking = gate();
        const pending = gate();
        await page.route(u => u.pathname === '/api/documents', async r => {
            pending.release();
            await checking.wait;
            await r.fallback();
        });
        await page.evaluate(() => window.dispatchEvent(new Event('focus')));
        await pending.wait;
        try {
            await page.keyboard.press('Escape');
            await expect(search).toBeFocused();
            await expect(results.locator('.work-main')).toHaveCount(4);
        } finally {
            checking.release();
        }
        await expect(target).toBeFocused();
        await expect(results).toContainText('5–5 / 5');
        expect(app.issues).toEqual([]);
    });
}

test('a large library can find a chat beyond the first 4,000 and keep the page small', async ({ page }) => {
    const chats = Array.from({ length: 4200 }, (_, i) => chat(i, 'Estimate ' + (i + 1)));
    const docs = Array.from({ length: 1600 }, (_, i) => file('d' + i, 'Quote.pdf', 'Customers/' + i));
    const app = await desktop(page, { chats, docs, draft: [chats[4199].id, 'Check the discount.'] });
    await expect(face(page, 'Estimate 4200')).toBeVisible({ timeout: 15_000 });
    await openWork(page);
    await pane(page).getByRole('button', { name: 'Chats', exact: true }).click();
    expect(await pane(page).locator('.work-main').count()).toBeLessThanOrEqual(40);
    await pane(page).getByRole('searchbox').fill('Estimate 4200');
    await expect(pane(page).locator('.work-main')).toHaveCount(1);
    await expect(pane(page).locator('.work-main')).toContainText('Estimate 4200');
    await expect(pane(page)).not.toContainText('Check the discount.');
    await pane(page).getByRole('button', { name: 'Drafts', exact: true }).click();
    await expect(pane(page).locator('.work-main')).toHaveCount(1);
    expect(app.issues).toEqual([]);
});

test('a project editor shows a conflicting revision and keeps unsaved edits until explicitly resolved', async ({ page }) => {
    const project = { id: 'p', name: 'Pricing', notes: 'Draft', next_step: 'Pick a rate', archived: false,
        updated: NOW.getTime(), links: [] };
    const app = await desktop(page, { desk: { ...empty(), projects: [project] } });
    await face(page, 'Pricing').click();
    const panel = pane(page);
    await panel.getByRole('button', { name: 'Edit project' }).click();
    await panel.locator('textarea').fill('My edit');
    app.desk = { ...app.desk, revision: app.desk.revision + 1,
        projects: [{ ...project, updated: project.updated + 20, notes: 'Their edit' }] };
    await panel.getByRole('button', { name: 'Save project' }).click();
    await expect(panel.getByRole('alert')).toContainText('Another window');
    await panel.getByRole('button', { name: 'Reload' }).click();
    await expect(panel.locator('textarea')).toHaveValue('My edit');
    await expect(panel.getByRole('alert')).toContainText('Their edit');
    await expect(panel.getByRole('button', { name: 'Save project' })).toBeDisabled();
    await panel.getByRole('button', { name: 'Keep my edits' }).click();
    await panel.getByRole('button', { name: 'Save project' }).click();
    await expect(panel.locator('.work-book')).toBeVisible();
    expect(app.desk.projects[0].notes).toBe('My edit');
    expect(app.issues).toEqual([]);
});

for (const locale of ['en', 'ar']) {
    test('a saved report stays within reach with the session panel closed (' + locale + ')', async ({ page }) => {
        const title = 'Spring benefit';
        const draft = 'Double-check the shift count.';
        const app = await desktop(page, {
            locale, theme: locale === 'ar' ? 'dark' : 'light', chats: [chat(0, title)], draft: [ANSWER_SESSION, draft],
        });
        const base = '/api/sessions/' + ANSWER_SESSION;
        const paths = [
            'C:/Finance/Board/Final/Briefing.pptx', 'C:/Team/Board/Final/Briefing.pptx',
            'C:/Team/' + 'Volunteer hours by department '.repeat(5) + '.xlsx',
        ];
        const files = paths.map(path => ({ path, name: path.split('/').pop()!, openable: true }));
        const resolved = 'C:/Shared/Current/Briefing.pptx';
        const messages = [
            { ...MESSAGES.messages[0], content: 'Prepare both decks and a copy of the attendance workbook.' },
            { ...MESSAGES.messages[1], content: 'The two decks share the figures in the workbook.',
                library_notices: [], agent_steps: [], turn_summary: { pages: [], documents: [], files, sites: [], cost: { kind: 'local' } } },
        ];
        await page.route(u => u.pathname === base + '/messages', r => r.fulfill({ json: { messages, total: messages.length } }));
        await page.route(u => u.pathname === base + '/outputs', r => r.fulfill({ json: {
            session_id: ANSWER_SESSION, items: files.map((f, i) => ({
                ...f, id: String(i), kind: 'export', message_id: 2, state: 'present', revealable: true,
                ...(i === 1 ? { path: resolved, aliases: [f.path] } : {}),
            })),
        } }));
        const opened: unknown[] = [];
        await page.route(u => u.pathname === '/api/files/open', r => {
            opened.push(r.request().postDataJSON());
            return r.fulfill({ json: { status: 'ok' } });
        });
        await page.locator('.sb-row-main').filter({ hasText: title }).click();
        const stack = page.locator('.saved-files');
        const count = stack.locator('.saved-sheet-count');
        const cards = stack.locator('.saved-sheet-open');
        await expect(cards).toHaveCount(1);
        await expect(cards.first()).toContainText('Finance / Board / Final');
        await expect(page.locator('.session-panel')).toHaveCount(0);
        await count.press('Enter');
        await expect(cards).toHaveCount(3);
        await expect(cards.nth(1)).toContainText('Team / Board / Final');
        for (const width of [1152, 390, 320]) {
            await page.setViewportSize({ width, height: 800 });
            expect(await stack.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
        }
        await cards.nth(1).press('Enter');
        await expect.poll(() => opened).toEqual([{ path: resolved, session_id: ANSWER_SESSION, launch: true }]);
        await cards.nth(1).press('Escape');
        await expect(count).toBeFocused();
        await expect(cards).toHaveCount(1);
        await expect(page.locator('.composer-input:visible').first()).toHaveValue(draft);
        expect(app.issues).toEqual([]);
    });

    test('a command leaves three reports and one explanation (' + locale + ')', async ({ page }) => {
        const title = 'Volunteer shifts';
        const draft = 'Please double-check the totals.';
        const app = await desktop(page, {
            locale, theme: locale === 'ar' ? 'dark' : 'light', chats: [chat(0, title)], draft: [ANSWER_SESSION, draft],
        });
        const paths = ['Weekly report.docx', 'Shift totals.xlsx', 'Brief.pdf'].map(f => 'C:/Benefit/' + f);
        const base = '/api/sessions/' + ANSWER_SESSION;
        const messages = [
            { ...MESSAGES.messages[0], content: 'Make a report, a workbook and a one-page brief.' },
            { ...MESSAGES.messages[1], content: 'The team filled 318 shifts.', library_notices: [], agent_steps: [],
                turn_summary: { files: [], pages: [], documents: [], sites: [], cost: { kind: 'local' } } },
        ];
        const turn: TurnChanges = {
            turn_id: 'weekly', session_id: ANSWER_SESSION, message_id: messages[1].id,
            started_at: ago(1), finished_at: ago(0), restored_at: null, incomplete: true, files: [],
            untracked: [{ kind: 'shell', detail: 'python weekly.py', paths }],
        };
        let reads = 0;
        let checks = 0;
        await page.route(u => u.pathname === base + '/messages', r => r.fulfill({ json: { messages, total: 2 } }));
        await page.route(u => u.pathname === base + '/changes', r => {
            reads++;
            return r.fulfill({ json: { turns: [turn] } });
        });
        await page.route(u => u.pathname === base + '/outputs', r => {
            checks++;
            return r.fulfill({ json: { session_id: ANSWER_SESSION, items: paths.map((path, i) => ({
                id: String(i), kind: 'export', message_id: turn.message_id, path, name: path.split('/').pop(),
                state: 'present', openable: true, revealable: true, observed_only: true, created_at: ago(0),
            })) } });
        });
        const opened: unknown[] = [];
        await page.route(u => u.pathname === '/api/files/open', r => {
            opened.push(r.request().postDataJSON());
            return r.fulfill({ json: { status: 'ok' } });
        });
        await page.locator('.sb-row-main').filter({ hasText: title }).click();
        const stack = page.locator('.saved-files');
        const count = stack.locator('.saved-sheet-count');
        const cards = stack.locator('.saved-sheet-open');
        const confirm = stack.locator('.saved-sheet-confirm');
        await expect(cards).toHaveCount(1);
        await expect(cards.first()).toContainText('Weekly report.docx');
        await expect(stack.locator('.saved-group-note')).toHaveCount(1);
        await count.press('Enter');
        await expect(cards).toHaveCount(3);
        expect(reads).toBe(1);
        expect(checks).toBe(0);
        await page.setViewportSize({ width: 320, height: 690 });
        expect(await stack.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
        await cards.nth(1).press('Enter');
        await expect(confirm).toHaveCount(1);
        await cards.last().press('Enter');
        await expect(stack.locator('.saved-sheet').last().locator('.saved-sheet-confirm')).toHaveCount(1);
        await expect(confirm).toHaveCount(1);
        expect(opened).toEqual([]);
        await confirm.press('Enter');
        await expect.poll(() => opened).toEqual([{ path: paths[2], session_id: ANSWER_SESSION, launch: true }]);
        await expect(cards.last()).toBeFocused();
        await cards.last().press('Escape');
        await expect(count).toBeFocused();
        await expect(count).toBeInViewport();
        await expect(page.locator('.composer-input:visible').first()).toHaveValue(draft);
        expect(app.issues).toEqual([]);
    });
}

test('an engineer checks a diff then jumps to its answer in a long chat with a draft', async ({ page }) => {
    const messages = Array.from({ length: 210 }, (_, i) => ({
        ...MESSAGES.messages[i % 2], id: i + 1,
        content: i === 5 ? 'Keep the old API until the migration finishes.' : 'Migration discussion ' + (i + 1),
    }));
    const draft = 'Run the compatibility suite before pushing.';
    const app = await desktop(page, {
        theme: 'dark', chats: [{ ...chat(0, 'PR #402 checkout'), message_count: messages.length }],
        draft: [ANSWER_SESSION, draft],
    });
    const path = 'C:/src/web/checkout.ts';
    const creation = { key: path, path, session_id: ANSWER_SESSION, message_id: 6, created_at: ago(2) };
    const base = '/api/sessions/' + ANSWER_SESSION;
    await page.route(u => u.pathname === base + '/messages', r => r.fulfill({ json: { messages, total: messages.length } }));
    await page.route(u => u.pathname === '/api/my-work/creations', r =>
        r.fulfill({ json: { items: [creation], before: null, unreadable: 0 } }));
    // The disk check can be slow or offline. Recorded changes are
    // independent and must accept Enter immediately after expanding.
    const disk = gate();
    await page.route(u => u.pathname === base + '/outputs', async r => {
        await disk.wait;
        await r.fulfill({ json: { items: [{
            path, change: 'edited', state: 'present', revealable: true, openable: true,
        }] } });
    });
    await page.route(u => u.pathname === '/api/files/preview', r => r.fulfill({ json: {
        is_text: true, total_lines: 6, preview_lines: ['function checkout() {', '  return compatible()', '}'],
    } }));
    await page.route(u => u.pathname === base + '/changes', r =>
        r.fulfill({ json: { turns: [{
            turn_id: 'six', session_id: ANSWER_SESSION, message_id: 6,
            files: [{ path: path.replaceAll('/', '\\'), change: 'edited', tool: 'edit_file' }],
            started_at: ago(2), finished_at: ago(2), restored_at: null, untracked: [], incomplete: false,
        } satisfies TurnChanges] } }));
    await page.route(u => u.pathname === base + '/changes/six/diff', r => r.fulfill({ json: {
        turn_id: 'six', files: [{
            path: path.toLowerCase().replaceAll('/', '\\'), unified: '-return next()\n+return compatible()', change: 'edited',
            truncated: false, binary: false, too_large: false, before_size: 13, after_size: 19,
        } satisfies FileDiff],
    } }));
    await openWork(page);
    const panel = pane(page);
    await panel.getByRole('button', { name: 'Creations' }).press('Enter');
    await panel.locator('.work-file [aria-expanded]').press('Enter');
    await panel.getByRole('button', { name: 'See changes' }).press('Enter');
    await expect(panel.locator('.render-diff__line--removed')).toHaveText('-return next()');
    await expect(panel.locator('.render-diff__line--added')).toHaveText('+return compatible()');
    disk.release();
    await expect(panel.getByRole('button', { name: 'Preview current file' })).toBeEnabled();
    await expect(panel.locator('.render-diff__line--added')).toHaveText('+return compatible()');
    await panel.getByRole('button', { name: 'Hide changes' }).press('Enter');
    await expect(panel.locator('.work-comparison')).toHaveCount(0);
    await panel.getByRole('button', { name: 'Preview current file' }).press('Enter');
    await expect(panel.locator('.work-preview')).toHaveText(/return compatible\(\)[\s\S]*…/);
    await panel.getByRole('button', { name: 'Close preview', exact: true }).press('Enter');
    await expect(panel.locator('.work-preview')).toHaveCount(0);
    await panel.getByTitle('Go to source').press('Enter');
    const target = page.getByText('Keep the old API until the migration finishes.').first();
    await expect(target).toBeInViewport({ timeout: 12_000 });
    await expect(page.locator('.composer-input').first()).toHaveValue(draft);
    await expect(target).toBeInViewport();
    expect(app.issues).toEqual([]);
});

test('a replacement at the old report path is identified before previewing it', async ({ page }) => {
    const app = await desktop(page, { chats: [chat(0, 'Sales report')] });
    const path = 'C:/Work/Strategy/Board/Q3/Sales-report.txt';
    const original = { path, key: path, session_id: app.chats[0].id, message_id: 7, created_at: ago(3) };
    await page.route(u => u.pathname === '/api/my-work/creations', r =>
        r.fulfill({ json: { items: [original], before: null, unreadable: 0 } }));
    await page.route(u => u.pathname.endsWith('/outputs'), r => r.fulfill({ json: {
        items: [{ path: path.toLowerCase().replaceAll('/', '\\'), message_id: 19, state: 'present', change: null,
            observed_only: true, revealable: true, openable: true }],
    } }));
    await page.route(u => u.pathname === '/api/files/preview', r =>
        r.fulfill({ json: { is_text: true, preview_lines: ['Revised in another editor'] } }));
    await openWork(page);
    const panel = pane(page);
    await panel.getByRole('button', { name: 'Creations' }).click();
    await panel.locator('.work-file [aria-expanded]').press('Enter');
    await expect(panel.getByText('Another app may have saved this file. Undo leaves it in place.')).toBeVisible();
    for (const name of ['Preview current file', 'Open current file']) {
        await expect(panel.getByRole('button', { name })).toHaveAccessibleDescription(/Another app may have saved/);
    }
    await expect(panel.locator('.work-record')).toHaveCount(1);
    await expect(panel.getByTitle('Go to source')).toContainText('Sales report');
    await page.setViewportSize({ width: 320, height: 580 });
    const label = panel.locator('.work-path');
    await expect(label).toHaveText(path);
    const filename = label.getByText('Sales-report.txt', { exact: true });
    await expect(filename).toBeVisible();
    expect(await filename.evaluate(node => {
        const range = document.createRange();
        range.selectNodeContents(node);
        return range.getClientRects().length;
    })).toBe(1);
    await panel.getByRole('button', { name: 'Preview current file' }).press('Enter');
    await expect(panel.locator('.work-preview')).toHaveText('Revised in another editor');
    expect(app.issues).toEqual([]);
});

test('the same path changes owner while a preview is loading', async ({ page }) => {
    const app = await desktop(page, { chats: [chat(0, 'Work report'), chat(1, 'Club report')] });
    const wait = gate();
    const path = 'C:/Files/report.txt';
    const items = app.chats.map((s, i) => ({
        key: path, path, session_id: s.id, message_id: 7 - i, created_at: ago(i),
    }));
    await page.route(u => u.pathname === '/api/my-work/creations', r =>
        r.fulfill({ json: { items, before: null, unreadable: 0 } }));
    await page.route(u => u.pathname.endsWith('/outputs'), r => r.fulfill({ json: {
        items: r.request().url().includes(ANSWER_SESSION) ? [{ path, state: 'present', revealable: true, openable: true }] : [],
    } }));
    let started = false;
    await page.route(u => u.pathname === '/api/files/preview', async r => {
        started = true;
        await wait.wait;
        await r.fulfill({ json: { is_text: true, preview_lines: ['Hidden report text'] } });
    });
    await openWork(page);
    const panel = pane(page);
    await panel.getByRole('button', { name: 'Creations' }).click();
    await panel.locator('.work-file [aria-expanded]').click();
    await panel.getByRole('button', { name: 'Preview current file' }).click();
    await expect.poll(() => started).toBe(true);
    app.chats[0].private = true;
    await expect(panel.locator('.work-record')).toHaveCount(1, { timeout: 12_000 });
    await expect(panel).toContainText('Club report');
    await expect(panel).not.toContainText('Work report');
    await expect(panel).toContainText('read the original answer');
    const reply = page.waitForResponse(r => r.url().includes('/files/preview'));
    wait.release();
    await reply;
    await page.evaluate(() => new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
    await expect(panel).not.toContainText('Hidden report text');
    await expect(panel.getByRole('button', { name: 'Open current file' })).toHaveCount(0);
    expect(app.issues).toEqual([]);
});

test('a parent puts a reminder away, sees why it returns and finishes it without deleting the chat', async ({ page }) => {
    const title = 'School signup';
    const app = await desktop(page, { chats: [chat(0, title)] });
    const panel = pane(page);
    await page.locator('.day-paper[data-kind=chat] .day-turn').click();
    await page.locator('.day-reverse').getByRole('button', { name: 'Follow' }).click();
    await panel.getByText('On a date I choose').click();
    await panel.locator('input[type=date]').fill('2026-10-19');
    await panel.locator('input[type=checkbox]').check();
    await panel.getByRole('textbox', { name: 'Note to myself' }).fill('Return the signed form.');
    await panel.getByRole('button', { name: 'Save', exact: true }).click();
    await expect(panel).toContainText('Waiting for date');
    await panel.getByRole('button', { name: 'Close', exact: true }).click();
    await expect(face(page, title)).toHaveCount(0);
    await page.clock.setFixedTime(new Date('2026-10-20T15:00:00Z'));
    await page.evaluate(() => { window.dispatchEvent(new Event('focus')); });
    await expect(page.locator('.day-paper[data-reason=due]')).toContainText(title);
    await face(page, title).click();
    await expect(panel.locator('.work-follow-note')).toHaveText('Return the signed form.');
    await expect(panel.getByRole('textbox')).toHaveCount(0);
    await panel.getByRole('button', { name: 'Done', exact: true }).click();
    await expect(panel).toContainText('Reminder completed');
    await expect(panel.getByRole('button', { name: 'Undo' })).toBeVisible();
    expect(app.desk.watches).toEqual([]);
    expect(app.chats[0].title).toBe(title);
    expect(app.issues).toEqual([]);
});

test('an archive in flight blocks a second handoff on the same book', async ({ page }) => {
    const hold = gate();
    const project = { id: 'a', name: 'Studio', notes: '', next_step: 'Get quotes', archived: false,
        updated: NOW.getTime(), links: [] };
    const app = await desktop(page, { saveGate: hold.wait, desk: { ...empty(), projects: [project] } });
    // Open directly so no recommendation feedback precedes the archive.
    await openWork(page);
    const panel = pane(page);
    await panel.locator('.work-folder').first().click();
    await panel.getByRole('button', { name: 'More project actions' }).click();
    await page.getByRole('button', { name: 'Archive', exact: true }).click();
    await expect(panel.locator('.work-book .work-primary')).toBeDisabled();
    await expect(panel.locator('.work-page')).toHaveAttribute('inert', '');
    hold.release();
    await expect.poll(() => app.desk.projects[0].archived).toBe(true);
    await expect(panel.locator('.work-tabs [aria-current]')).toHaveText('Archive');
    expect(app.issues).toEqual([]);
});

test('a proposal survives a failed Memory recheck and returns after retry', async ({ page }) => {
    const chats = [chat(0, 'Print run', 1, ['proof']), chat(1, 'Paper stock', 2, ['proof'])];
    const app = await desktop(page, { chats, docs: [file('proof', 'Proof.pdf', 'Press')] });
    await page.locator('.day-paper[data-kind=group] .day-face').click();
    const panel = pane(page);
    await panel.locator('textarea').fill('Use uncoated stock.');
    let offline = true;
    await page.route(u => u.pathname === '/api/memory/settings', r => offline
        ? r.fulfill({ status: 503, json: { detail: 'offline' } }) : r.fulfill({ json: { memory_enabled: true } }));
    await page.evaluate(() => window.dispatchEvent(new Event('focus')));
    await expect(panel.getByRole('alert')).toContainText('check Memory');
    await expect(panel).not.toContainText('Proof.pdf');
    await expect(panel.locator('textarea')).toHaveCount(0);
    offline = false;
    await panel.getByRole('button', { name: 'Try again' }).click();
    await expect(panel.locator('textarea')).toHaveValue('Use uncoated stock.');
    await expect(panel.locator('.work-selection')).toContainText('Proof.pdf');
    expect(app.desk.projects).toHaveLength(0);
    expect(app.issues).toEqual([]);
});

test('same-time invoice chats lead with the customer and keep the original title and ID searchable', async ({ page }) => {
    const customers = ['Cedar Books', 'Harbor Cafe', 'North Studio', 'Private School'];
    const docs = customers.map((name, i) => ({ ...file('file-' + i, 'May.pdf', name + '/Invoices'), sessions_using: 1 }));
    const chats = customers.map((_, i) => ({ ...chat(i, 'Invoice review', 0, [docs[i].id]),
        unread: true, last_run_status: 'done' as const, private: i === 3 }));
    const app = await desktop(page, { chats, docs });
    const cards = page.locator('.day-desk');
    await expect(cards).toContainText('Your results are ready');
    await expect(cards.locator('.day-title')).toHaveText(customers.slice(0, 3));
    await expect(face(page, 'Invoice review')).toHaveCount(3);
    await expect(cards).not.toContainText('Private School');
    const prints = await cards.locator('.day-face [data-print]').evaluateAll(images => images.map(image => image.getAttribute('data-print')));
    expect(new Set(prints).size).toBe(3);
    await openWork(page);
    const panel = pane(page);
    await panel.getByRole('button', { name: 'Chats', exact: true }).click();
    const query = panel.getByRole('searchbox');
    await query.fill('North Studio');
    await expect(panel.locator('.work-main')).toHaveCount(1);
    await expect(panel.locator('.work-main')).toContainText('North Studio');
    await query.fill('#' + chats[1].id.slice(-6));
    await expect(panel.locator('.work-main')).toHaveCount(1);
    await expect(panel.locator('.work-main')).toContainText('Harbor Cafe');
    await panel.getByRole('button', { name: /Follow.*Harbor Cafe/ }).click();
    await expect(panel.locator('.work-sheet')).toContainText('Harbor Cafe');
    expect(app.writes).toEqual([]);
    expect(app.issues).toEqual([]);
});

for (const locale of ['en', 'ar']) test('read the branch name on three matching cards and in a narrow chat list (' + locale + ')', async ({ page }) => {
    const branches = ['West', 'Central', 'North'].map(s => 'Manchester Independent Books - ' + s);
    const docs = branches.map((name, i) => file('file-' + i, 'May.pdf', name + '/Invoices'));
    const chats = docs.map((doc, i) => ({ ...chat(i, 'Invoice review', 0, [doc.id]), unread: true, last_run_status: 'done' as const }));
    await page.setViewportSize({ width: 1040, height: 740 });
    const app = await desktop(page, { chats, docs, locale });
    const titles = page.locator('.day-title');
    await expect(titles).toHaveText(branches);
    await page.evaluate(() => document.fonts.ready);
    // A text assertion alone passed when all three cards ended in the same ellipsis.
    const fits = (els: Element[]) => els.map(el => el.scrollWidth <= el.clientWidth + 1 && el.scrollHeight <= el.clientHeight + 1);
    await expect.poll(() => titles.evaluateAll(fits)).toEqual([true, true, true]);

    await page.locator('.sb-nav-item').filter({ hasText: locale === 'ar' ? 'أعمالي' : 'My work' }).click();
    const panel = pane(page);
    await panel.locator('.work-tabs button').filter({ hasText: locale === 'ar' ? 'المحادثات' : 'Chats' }).click();
    await page.setViewportSize({ width: 320, height: 720 });
    const rows = panel.locator('.work-row-text > bdi');
    await expect(rows).toHaveText(branches);
    await expect.poll(() => rows.evaluateAll(fits)).toEqual([true, true, true]);
    expect(await panel.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
    expect(app.issues).toEqual([]);
});

test('a customer label disappears when the attachment cannot be verified', async ({ page }) => {
    const docs = [file('a', 'May.pdf', 'Retail/Invoices'), file('b', 'May.pdf', 'Studio/Invoices')];
    const chats = docs.map((doc, i) => ({ ...chat(i, 'Invoice review', 0, [doc.id]), unread: true, last_run_status: 'done' as const }));
    const app = await desktop(page, { chats, docs });
    await expect(face(page, 'Studio')).toBeVisible();
    await openWork(page);
    const panel = pane(page);
    await panel.getByRole('button', { name: 'Chats', exact: true }).click();
    await expect(panel.locator('.work-main').filter({ hasText: 'Studio' })).toHaveCount(1);
    let requests = 0;
    await page.route(u => u.pathname === '/api/documents', r => {
        if (++requests > 2) return r.fallback();
        return r.fulfill({ status: 503, json: { detail: 'offline' } });
    });
    await page.evaluate(() => window.dispatchEvent(new Event('focus')));
    await expect(panel.getByRole('alert')).toBeVisible();
    await expect(panel.locator('.work-row')).toHaveCount(2);
    await expect(panel).not.toContainText('Studio');
    await panel.getByRole('button', { name: 'Close', exact: true }).click();
    await expect(face(page, 'Invoice review')).toHaveCount(2);
    await expect(page.locator('.day-desk')).not.toContainText(/Studio|Retail/);
    // Refocusing with no open My work window or files in the composer
    // must not convert a failed check into a successful one.
    await page.evaluate(() => window.dispatchEvent(new Event('focus')));
    await expect.poll(() => requests).toBe(2);
    await expect(page.locator('.day-desk')).not.toContainText(/Studio|Retail/);
    await page.evaluate(() => window.dispatchEvent(new Event('focus')));
    await expect(face(page, 'Studio')).toBeVisible();
    expect(app.issues).toEqual([]);
});

for (const action of ['wait', 'type'] as const) {
    test('Back to a customer waits for the file list and chat search (' + action + ')', async ({ page }) => {
        const docs = [file('a', 'May.pdf', 'Retail/Invoices'), file('b', 'May.pdf', 'Studio/Invoices')];
        const chats = docs.map((doc, i) => chat(i, 'Invoice review', 0, [doc.id]));
        const app = await desktop(page, { chats, docs });
        await openWork(page);
        const panel = pane(page);
        if (action === 'wait') await panel.getByRole('button', { name: 'Chats', exact: true }).click();
        const search = panel.getByRole('searchbox');
        await search.fill('Studio');
        const watch = panel.getByRole('button', { name: /Follow.*Invoice review.*Studio/ });
        await expect(watch).toBeVisible();
        await watch.click();
        const library = gate();
        const pending = gate();
        await page.route(u => u.pathname === '/api/documents', async r => {
            pending.release();
            await library.wait;
            await r.fallback();
        });
        await page.evaluate(() => window.dispatchEvent(new Event('focus')));
        try {
            await pending.wait;
            const transcript = page.waitForResponse(r => r.url().endsWith('/api/my-work/chats/search'));
            await page.keyboard.press('Escape');
            await transcript;
            await expect(search).toBeFocused();
            await expect(watch).toHaveCount(0);
            if (action === 'type') await search.fill('Retail');
        } finally {
            library.release();
        }
        if (action === 'wait') await expect(watch).toBeFocused();
        else {
            await expect(panel.getByRole('button', { name: /Follow.*Invoice review.*Retail/ })).toBeVisible();
            await expect(search).toBeFocused();
        }
        expect(app.issues).toEqual([]);
    });
}

test('putting a file away also hides its name on suggestions for a same-title chat', async ({ page }) => {
    const docs = [file('a', 'May.pdf', 'Retail/Invoices'), file('b', 'May.pdf', 'Studio/Invoices')];
    const chats = docs.map((doc, i) => chat(i, 'Invoice review', 0, [doc.id]));
    const desk = empty();
    desk.watches.push({ kind: 'document', id: 'b', seen: '', due: NOW.getTime() + day, note: '', paused: false, shelved: true });
    const app = await desktop(page, { chats, docs, desk });
    await expect(face(page, 'Retail')).toHaveCount(2);
    await expect(page.locator('.day-desk')).not.toContainText('Studio');
    await openWork(page);
    await pane(page).getByRole('button', { name: 'Projects', exact: true }).click();
    const preview = pane(page).locator('.work-start-links');
    await expect(preview).toContainText('Invoice review');
    await expect(preview).not.toContainText('Studio');
    expect(app.issues).toEqual([]);
});

test('watching can tell apart two chats and two invoices with the same names', async ({ page }) => {
    const chats = [chat(0, 'Invoice review', 1), chat(1, 'Invoice review', 2)];
    const docs = [file('a', 'May.pdf', 'Retail/Invoices'), file('b', 'May.pdf', 'Studio/Invoices')];
    const watches = docs.map(d => ({ id: d.id, kind: 'document' as const, seen: '', due: NOW.getTime() - 1000,
        note: '', paused: false, shelved: false }));
    const app = await desktop(page, { chats, docs, desk: { ...empty(), watches } });
    await expect(page.getByRole('button', { name: /Back today.*Retail/ })).toHaveCount(1);
    await expect(page.getByRole('button', { name: /Back today.*Studio/ })).toHaveCount(1);
    await openWork(page);
    const panel = pane(page);
    await panel.getByRole('button', { name: /Following/ }).click();
    await expect(panel.getByRole('button', { name: /May.pdf.*Retail/ })).toHaveCount(1);
    await panel.getByRole('button', { name: 'Follow something' }).click();
    const tag = '#' + chats[1].id.slice(-6);
    await panel.getByRole('searchbox').fill(tag);
    await expect(panel.getByRole('button', { name: /Invoice review/ })).toHaveCount(1);
    await panel.getByRole('button', { name: /Invoice review/ }).click();
    await expect(panel.locator('.work-sheet')).toContainText(tag);
    expect(app.issues).toEqual([]);
});

test('two related cards can trade places with no hidden target or accidental open', async ({ page }) => {
    await page.setViewportSize({ width: 1366, height: 850 });
    await page.emulateMedia({ reducedMotion: 'no-preference' });
    const title = 'Climbing at Index';
    const app = await desktop(page, { chats: [chat(0, title, 1), chat(1, 'Ski Crystal', 2)] });
    const buttons = page.locator('.day-face');
    await expect(buttons).toHaveCount(2);
    await expect(page.locator('[data-topic=climb]')).toHaveCount(1);
    await expect(page.locator('[data-topic=ski]')).toHaveCount(1);
    const box = await buttons.first().boundingBox();
    if (!box) throw new Error('Missing first card');
    const x = box.x + box.width / 2;
    const y = box.y + box.height / 2;
    await page.mouse.move(x, y);
    await page.mouse.down();
    await page.mouse.move(x + 2 * box.width, y, { steps: 12 });
    await page.mouse.up();
    await expect(buttons.last()).toContainText(title);
    await expect(buttons.first()).toContainText('Ski Crystal');
    const climbing = page.locator('.day-paper').filter({ hasText: title });
    await climbing.locator('.day-turn').click();
    await climbing.getByRole('button', { name: 'Dismiss' }).click();
    await expect(buttons).toHaveCount(1);
    await page.getByRole('button', { name: 'Undo', exact: true }).click();
    await expect(page.locator('.day-title')).toHaveText(['Ski Crystal', title]);
    await buttons.last().press('Alt+ArrowLeft');
    await expect(buttons.first()).toContainText(title);
    await expect(buttons.first()).toBeFocused();
    await expect(page.locator('.new-chat')).toBeVisible();
    expect(app.writes).toHaveLength(2);
    expect(app.desk.dismissed).toEqual([]);
    expect(app.issues).toEqual([]);
});

test('a permission, a question and a finished run stay distinct while I write', async ({ page }) => {
    await page.setViewportSize({ width: 1366, height: 850 });
    const chats = [chat(0, 'Checkout PR'), chat(1, 'Run compatibility tests', 1), chat(2, 'Write release notes', 2)];
    const active: ActiveRuns = { session_ids: [chats[0].id, chats[1].id], queued: [], awaiting_user: {} };
    const app = await desktop(page, { chats, theme: 'dark', active });
    await page.route(u => u.pathname === '/api/sessions/' + chats[1].id && !u.search,
        r => r.request().method() === 'GET' ? r.fulfill({ json: app.chats[1] }) : r.fallback());
    await expect(page.locator('.day-paper[data-reason=running]')).toHaveCount(2);
    const artwork = page.locator('.day-art svg');
    await expect(artwork).toHaveCount(3);
    expect(await artwork.evaluateAll(rows => rows.map(el => el.getAttribute('data-print'))))
        .toEqual(['patch', 'bench', 'release']);
    const input = composer(page);
    const draft = 'Summarize checkout for release notes.';
    await input.fill(draft);
    await input.press('ArrowLeft');
    const position = await input.boundingBox();
    active.awaiting_user[chats[0].id] = 'permission';
    await expect(page.locator('.day-toggle')).toContainText('needs your permission');
    const checkout = face(page, 'Checkout PR');
    await expect(checkout).toContainText('Needs your OK');
    active.awaiting_user[chats[0].id] = 'question';
    await expect(checkout).toContainText('Has a question');
    await expect(page.locator('.day-toggle')).toContainText('waiting for your answer');
    app.chats = chats.map((c, i) => i === 1 ? { ...c, unread: true, last_run_status: 'done' } : c);
    active.session_ids = [chats[0].id];
    await expect(face(page, 'Run compatibility tests')).toContainText('New result');
    await expect(checkout).toContainText('Has a question');
    await expect(input).toBeFocused();
    await expect(input).toHaveValue(draft);
    expect(await input.evaluate(el => (el as HTMLTextAreaElement).selectionStart)).toBe(draft.length - 1);
    expect(await input.boundingBox()).toEqual(position);
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.setViewportSize({ width: 320, height: 720 });
    await expect(page.locator('.day-art .ink-setting').first()).toBeHidden();
    await expect(artwork).toHaveCount(3);
    for (const drawing of await artwork.all()) {
        const box = await drawing.boundingBox();
        if (!box) throw new Error('Missing thumbnail');
        // An 80-unit radius at the 92-unit viewBox height keeps the whole subject visible.
        expect(box.width / box.height).toBeGreaterThan(160 / 92);
    }
    expect(app.writes).toEqual([]);
    expect(app.issues).toEqual([]);
});

async function holdCard(page: Page, fromIndex: number, toIndex: number) {
    const cards = page.locator('.day-face');
    const from = await cards.nth(fromIndex).boundingBox();
    const to = await cards.nth(toIndex).boundingBox();
    if (!from || !to) throw new Error('Missing card');
    const y = from.y + from.height / 2;
    await page.mouse.move(from.x + from.width / 2, y);
    await page.mouse.down();
    await page.mouse.move(to.x + to.width / 2, y, { steps: 8 });
    await expect(page.locator('.day-paper.is-held')).toHaveCount(1);
}

test('a request on the card I am moving stays with the card and never approves anything', async ({ page }) => {
    await page.setViewportSize({ width: 1366, height: 850 });
    const chats = [chat(0, 'Checkout PR'), chat(1, 'Test the patch', 1), chat(2, 'Release notes', 2)];
    const active: ActiveRuns = { session_ids: [chats[0].id], queued: [], awaiting_user: {} };
    const app = await desktop(page, { chats, active });
    await expect(page.locator('.day-paper[data-reason=running]')).toContainText('Checkout PR');
    await holdCard(page, 0, 2);
    active.awaiting_user[chats[0].id] = 'permission';
    const request = page.locator('.day-paper[data-reason=input]');
    await expect(request).toContainText('Checkout PR');
    await page.mouse.up();
    await expect(page.locator('.day-paper.is-held')).toHaveCount(0);
    await expect(page.locator('.day-title')).toHaveText(['Test the patch', 'Release notes', 'Checkout PR']);
    await expect(request).toContainText('Needs your OK');
    await expect(composer(page)).toBeVisible();
    expect(app.writes).toEqual([]);
    expect(app.issues).toEqual([]);
});

test('with the sidebar closed a question can bring me back from other ideas on my terms', async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 720 });
    await page.emulateMedia({ reducedMotion: 'reduce' });
    const chats = [chat(0, 'Checkout PR'), chat(1, 'Test the patch', 1), chat(2, 'Release notes', 2)];
    const active: ActiveRuns = { session_ids: [chats[0].id], queued: [], awaiting_user: {} };
    const app = await desktop(page, { chats, active });
    await expect(page.locator('.day-paper[data-reason=running]')).toHaveCount(1);
    await page.getByRole('button', { name: 'More ideas' }).click();
    const titles = page.locator('.day-title');
    await expect(titles).toHaveCount(3);
    const ideas = await titles.allTextContents();
    expect(await page.locator('.new-chat-inner').evaluate(el =>
        Array.from(el.children).filter(child => getComputedStyle(child).animationName.startsWith('newChat')).length)).toBe(0);
    const input = composer(page);
    await input.fill('Write it for a first-time user.');
    await input.press('ArrowLeft');
    const position = await input.boundingBox();
    active.awaiting_user[chats[0].id] = 'permission';
    await expect(page.getByRole('button', { name: /See request · Checkout PR/ })).toBeVisible();
    active.awaiting_user[chats[0].id] = 'question';
    const show = page.getByRole('button', { name: /See question · Checkout PR/ });
    await expect(show).toBeVisible();
    await expect(titles).toHaveText(ideas);
    await expect(input).toBeFocused();
    expect(await input.boundingBox()).toEqual(position);
    await page.getByRole('button', { name: 'Fold suggestions' }).click();
    await show.press('Enter');
    await expect(page.locator('.day-toggle')).toBeFocused();
    await expect(face(page, 'Checkout PR')).toContainText('Has a question');
    await expect(input).toHaveValue('Write it for a first-time user.');
    expect(app.writes).toEqual([]);
    expect(app.issues).toEqual([]);
});

test('a request answered elsewhere returns focus only when its shortcut had it', async ({ page }) => {
    const chats = [chat(0, 'Checkout PR')];
    const id = chats[0].id;
    const active: ActiveRuns = { session_ids: [id], queued: [], awaiting_user: { [id]: 'question' } };
    const app = await desktop(page, { chats, active });
    await expect(face(page, chats[0].title)).toContainText('Has a question');
    await page.getByRole('button', { name: 'More ideas' }).click();
    const shortcut = page.locator('.day-recall');
    await shortcut.focus();
    delete active.awaiting_user[id];
    await expect(shortcut).toHaveCount(0);
    await expect(page.locator('.day-toggle')).toBeFocused();
    active.awaiting_user[id] = 'permission';
    const input = composer(page);
    await input.fill('Finish the notes first.');
    await input.press('ArrowLeft');
    await expect(shortcut).toBeVisible();
    delete active.awaiting_user[id];
    await expect(shortcut).toHaveCount(0);
    await expect(input).toBeFocused();
    expect(await input.evaluate(el => (el as HTMLTextAreaElement).selectionStart)).toBe('Finish the notes first'.length);
    expect(app.writes).toEqual([]);
    expect(app.issues).toEqual([]);
});

test('a reminder arriving while I browse examples keeps my place until I ask to see it', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 800 });
    const chats = ['School signup', 'Weekend trip', 'Food shopping', 'Tire appointment'].map((s, i) => chat(i, s, i));
    const watch = { id: chats[0].id, kind: 'chat' as const, note: 'Sign the form.', due: NOW.getTime() + day,
        seen: '2/', paused: false, shelved: true };
    const app = await desktop(page, { chats, desk: { ...empty(), watches: [watch] } });
    const titles = page.locator('.day-title');
    await expect(titles).toHaveText(chats.slice(1).map(c => c.title));
    await page.getByRole('button', { name: 'More ideas' }).click();
    await expect(page.locator('.day-paper[data-kind]')).toHaveCount(0);
    const examples = await titles.allTextContents();
    await page.clock.setFixedTime(new Date(NOW.getTime() + day * 2));
    await page.evaluate(() => window.dispatchEvent(new Event('focus')));
    const show = page.getByRole('button', { name: /See reminder · School signup/ });
    await expect(show).toBeVisible();
    await expect(titles).toHaveText(examples);
    await show.click();
    await expect(page.locator('.day-paper[data-reason=due]')).toContainText('School signup');
    await expect(pane(page)).toHaveCount(0);
    expect(app.writes).toEqual([]);
    expect(app.issues).toEqual([]);
});

test('a new result during a drag cannot move or open the replacement card', async ({ page }) => {
    await page.setViewportSize({ width: 1366, height: 850 });
    const chats = ['Board packet', 'Expense report', 'Family plans', 'Code review'].map((name, i) => chat(i, name, i));
    const app = await desktop(page, { chats });
    const titles = page.locator('.day-title');
    const hold = () => holdCard(page, 2, 0);
    await expect(titles).toHaveText(['Board packet', 'Expense report', 'Family plans']);
    await hold();
    app.chats = chats.map((c, i) => i === 3 ? { ...c, unread: true, last_run_status: 'done' } : c);
    const updated = ['Code review', 'Board packet', 'Expense report'];
    await expect(titles).toHaveText(updated, { timeout: 13_000 });
    await expect(page.locator('.day-paper.is-held, .day-paper[style*="translate"]')).toHaveCount(0);
    await page.mouse.up();
    await expect(titles).toHaveText(updated);
    await hold();
    await page.keyboard.press('Escape');
    await expect(page.locator('.day-paper.is-held')).toHaveCount(0);
    await page.mouse.up();
    await expect(titles).toHaveText(updated);
    await hold();
    await page.mouse.up();
    await expect(titles).toHaveText(['Expense report', 'Code review', 'Board packet']);
    await expect(composer(page)).toBeVisible();
    expect(app.writes).toEqual([]);
    expect(app.issues).toEqual([]);
});

test('one follow-up gets its own space, and a new deal keeps the draft untouched', async ({ page }) => {
    const app = await desktop(page, { chats: [chat(0, 'School pickup')] });
    await expect(page.locator('.day-face')).toHaveCount(1);
    await expect(page.locator('.day-follow')).toBeVisible();
    await composer(page).fill('Pick up before 3');
    await page.getByRole('button', { name: 'More ideas' }).click();
    await expect(page.locator('.day-face')).toHaveCount(3);
    await expect(page.locator('.day-face')).not.toContainText(['School pickup']);
    await page.locator('.day-back').locator('..').click();
    await expect(page.locator('.day-face')).toHaveCount(1);
    await expect(composer(page)).toHaveValue('Pick up before 3');
    await page.locator('.day-follow').click();
    await expect(pane(page).locator('.work-sheet')).toContainText('School pickup');
    expect(app.desk.watches).toEqual([]);
    expect(app.issues).toEqual([]);
});

test('move a due reminder to tomorrow, undo and edit it with a keyboard', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 740 });
    await page.emulateMedia({ reducedMotion: 'reduce' });
    const chats = [chat(0, 'Music lesson')];
    const watch = { id: chats[0].id, kind: 'chat' as const, note: 'Book next week.', due: NOW.getTime() - day,
        seen: '2/', paused: false, shelved: true };
    const app = await desktop(page, { chats, desk: { ...empty(), watches: [watch] } });
    await face(page, chats[0].title).press('Enter');
    const panel = pane(page);
    await expect(panel.locator('.work-follow-note')).toContainText(watch.note);
    expect(await panel.locator('.work-calendar').evaluate((el) => el.getAnimations({ subtree: true }).filter((a) => a.timeline instanceof DocumentTimeline).length)).toBe(0);
    expect(await panel.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
    await panel.getByRole('button', { name: 'Tomorrow', exact: true }).press('Enter');
    await expect(panel.getByRole('heading', { name: 'Back tomorrow' })).toBeFocused();
    const due = app.desk.watches[0].due!;
    expect(due).toBeGreaterThan(NOW.valueOf());
    expect(due).toBeLessThanOrEqual(NOW.valueOf() + 26 * 3600_000);
    await panel.getByRole('button', { name: 'Undo' }).press('Enter');
    await expect(panel.getByRole('button', { name: 'Done', exact: true })).toBeVisible();
    expect(app.desk.watches[0]).toEqual(watch);
    await panel.getByRole('button', { name: 'Edit', exact: true }).click();
    await expect(panel.getByRole('textbox', { name: 'Note to myself' })).toHaveValue(watch.note);
    expect(app.issues).toEqual([]);
});

test('review a changed chat without ending the watch, then undo', async ({ page }) => {
    const chats = [{ ...chat(0, 'Quotes'), message_count: 12, unread: true }];
    const watch = { id: chats[0].id, kind: 'chat' as const, note: 'Has anyone replied?', due: null,
        seen: '10/', paused: false, shelved: true };
    const app = await desktop(page, { chats, desk: { ...empty(), watches: [watch] } });
    await face(page, 'Quotes').click();
    const panel = pane(page);
    await expect(panel).toContainText('2 more messages');
    await expect(panel.getByRole('button', { name: 'Tomorrow' })).toHaveCount(0);
    await panel.getByRole('button', { name: 'Mark reviewed' }).click();
    await expect(panel).toContainText('Still following');
    expect(app.desk.watches).toMatchObject([{ seen: '12/', paused: false, shelved: false }]);
    await panel.getByRole('button', { name: 'Undo' }).click();
    await expect(panel.getByRole('button', { name: 'Mark reviewed' })).toBeVisible();
    expect(app.desk.watches[0]).toEqual(watch);
    expect(app.issues).toEqual([]);
});

test('a fast Done after opening a reminder still lets you undo when the choice saves slowly', async ({ page }) => {
    const hold = gate();
    const chats = [chat(0, 'Summer camp')];
    const watch = { kind: 'chat' as const, id: chats[0].id, note: 'Sign the form', due: NOW.valueOf() - day,
        seen: '2/', paused: false, shelved: true };
    const app = await desktop(page, { chats, desk: { ...empty(), watches: [watch] }, saveGate: hold.wait });
    const panel = pane(page);
    await face(page, chats[0].title).click();
    await panel.getByRole('button', { name: 'Done', exact: true }).click();
    hold.release();
    await expect(panel.getByRole('heading', { name: 'Reminder completed' })).toBeFocused();
    await expect(face(page, chats[0].title)).toHaveCount(0);
    await panel.getByRole('button', { name: 'Undo' }).click();
    await expect(panel.getByRole('button', { name: 'Done', exact: true })).toBeVisible();
    expect(app.desk.watches).toEqual([watch]);
    expect(app.desk.dismissed).toEqual([]);
    expect(app.issues).toEqual([]);
});

test('reviewing a project shows every changed source, holds them through save and restores both on undo', async ({ page }) => {
    const hold = gate();
    const chats = [{ ...chat(0, 'April revenue'), message_count: 4, unread: true }, { ...chat(1, 'New hires'), message_count: 8, unread: true }];
    const project = { id: 'planning', name: 'Quarterly plan', notes: '', next_step: '', updated: NOW.valueOf(), archived: false,
        links: chats.map(c => ({ kind: 'chat' as const, id: c.id, message_id: null })) };
    const watch = { id: project.id, kind: 'project' as const, note: 'Update the slides', due: null,
        seen: JSON.stringify(['2/', '5/']), paused: false, shelved: true };
    const app = await desktop(page, { chats, desk: { ...empty(), projects: [project], watches: [watch] }, saveGate: hold.wait });
    await face(page, project.name).click();
    const panel = pane(page);
    const buttons = panel.locator('.work-follow .work-main');
    await expect(buttons).toHaveText([/April revenue/, /New hires/]);
    await expect(buttons.locator('small')).toHaveText(['2 more messages', '3 more messages']);
    await panel.getByRole('button', { name: 'Mark 2 as reviewed' }).click();
    await expect(buttons.first()).toBeDisabled();
    await expect(buttons.last()).toBeDisabled();
    hold.release();
    await panel.getByRole('button', { name: 'Undo' }).click();
    await expect(buttons).toHaveText([/April revenue/, /New hires/]);
    expect(app.desk.watches).toEqual([watch]);
    expect(app.issues).toEqual([]);
});

test('tomorrow hides a pinned chat even when an active project also uses it', async ({ page }) => {
    const chats = [{ ...chat(0, 'Band rehearsals'), pinned: true }];
    const project = { id: 'p', name: 'Summer concert', notes: '', next_step: '', updated: NOW.valueOf(), archived: false,
        links: [{ kind: 'chat' as const, id: chats[0].id, message_id: null }] };
    const watch = { id: chats[0].id, kind: 'chat' as const, note: 'Pick a start time', due: NOW.valueOf() - day,
        seen: '2/', paused: false, shelved: true };
    const app = await desktop(page, { chats, desk: { ...empty(), projects: [project], watches: [watch] } });
    await face(page, chats[0].title).click();
    const panel = pane(page);
    await panel.getByRole('button', { name: 'Tomorrow', exact: true }).click();
    await expect(panel.getByRole('heading', { name: 'Back tomorrow' })).toBeVisible();
    await panel.getByRole('button', { name: 'Close', exact: true }).click();
    await expect(face(page, project.name)).toBeVisible();
    await expect(face(page, chats[0].title)).toHaveCount(0);
    expect(app.issues).toEqual([]);
});

test('a requested follow-up is reachable while writing even with personal cards off and the sidebar folded', async ({ page }) => {
    const chats = [chat(0, 'Competition signup')];
    const watch = { id: chats[0].id, kind: 'chat' as const, note: 'Get a race number', due: NOW.valueOf() - day,
        seen: '2/', paused: false, shelved: true };
    const app = await desktop(page, { memory: false, chats, desk: { ...empty(), mode: 'hidden', watches: [watch] } });
    const draft = 'Can you draft a packing list?';
    await composer(page).fill(draft);
    await page.getByRole('button', { name: 'Collapse sidebar', exact: true }).click();
    const shortcut = page.getByRole('button', { name: 'Updates to review (1)' });
    await expect(shortcut).toBeVisible();
    await expect(shortcut).toHaveText('1');
    await expect(shortcut).not.toContainText(watch.note);
    await shortcut.press('Enter');
    const panel = pane(page);
    await panel.getByRole('button', { name: /Competition signup/ }).click();
    await expect(panel.locator('.work-follow-note')).toHaveText(watch.note);
    await panel.getByRole('button', { name: 'Done', exact: true }).click();
    await expect(panel).toContainText('Reminder completed');
    await panel.getByRole('button', { name: 'Close', exact: true }).click();
    await expect(composer(page)).toHaveValue(draft);
    await expect(shortcut).toHaveCount(0);
    await expect(composer(page)).toBeFocused();
    expect(app.issues).toEqual([]);
});

test('a library watch checks for a re-index on return without a scheduled job', async ({ page }) => {
    const report = file('monthly', 'Fees.pdf', 'Accounts');
    const watch = { kind: 'document' as const, id: report.id, due: null, seen: [report.indexed_at, 'complete', report.file_size].join('/'),
        note: 'Any update to the fees?', paused: false, shelved: false };
    const app = await desktop(page, { docs: [report], desk: { ...empty(), watches: [watch] } });
    await expect(face(page, report.filename)).toBeVisible();
    await expect(page.locator('.sb-follow')).toHaveCount(0);
    app.docs[0] = { ...report, file_size: 9854 };
    await page.evaluate(() => { window.dispatchEvent(new Event('focus')); });
    await expect(page.locator('.day-paper[data-reason=changed]')).toContainText(report.filename);
    await page.getByRole('button', { name: 'Updates to review (1)' }).click();
    const panel = pane(page);
    await panel.getByRole('button', { name: /Fees.pdf/ }).click();
    await expect(panel).toContainText(watch.note);
    await panel.getByRole('button', { name: 'Mark reviewed' }).click();
    await expect(panel).toContainText('Still following');
    expect(app.desk.watches).toMatchObject([{ seen: [report.indexed_at, 'complete', 9854].join('/') }]);
    expect(app.issues).toEqual([]);
});

test('the brief stays editable when a watched file disappears in another window', async ({ page }) => {
    const report = file('april', 'April.pdf', 'Suppliers');
    const watch = { kind: 'document' as const, id: report.id, due: null, seen: [report.indexed_at, 'complete', report.file_size].join('/'),
        note: '', paused: false, shelved: false };
    const app = await desktop(page, { docs: [report], desk: { ...empty(), watches: [watch] } });
    await face(page, report.filename).click();
    const panel = pane(page);
    const question = 'Are these costs still within the budget?';
    await panel.locator('textarea').fill(question);
    app.docs.splice(0);
    await page.evaluate(() => { window.dispatchEvent(new Event('focus')); });
    await expect(panel.getByRole('button', { name: 'Continue in new chat' })).toBeDisabled();
    await expect(panel.locator('textarea')).toHaveValue(question);
    await panel.getByRole('button', { name: 'Continue without this file' }).click();
    await expect(panel).toContainText('no longer includes a file');
    await panel.getByRole('button', { name: 'Continue in new chat' }).click();
    await expect(composer(page)).toHaveValue(question);
    await expect(page.locator('.new-chat-doc')).toHaveCount(0);
    expect(app.issues).toEqual([]);
});

test('deleting a file elsewhere keeps a removable attachment and blocks the first send', async ({ page }) => {
    const report = file('april', 'April.pdf', 'Suppliers');
    const app = await desktop(page, { docs: [report] });
    await face(page, report.filename).click();
    const question = 'Compare the supplier rates';
    await pane(page).locator('textarea').fill(question);
    await pane(page).getByRole('button', { name: 'Continue in new chat' }).click();
    await expect(composer(page)).toHaveValue(question);
    await expect(page.locator('.new-chat-doc')).toContainText(report.filename);
    app.docs.splice(0);
    await page.evaluate(() => { window.dispatchEvent(new Event('focus')); });
    const send = page.getByRole('button', { name: 'Send', exact: true });
    await expect(send).toBeDisabled();
    await composer(page).press('Enter');
    await expect(composer(page)).toHaveValue(question);
    await expect(page.locator('.new-chat-doc')).toContainText('File unavailable');
    await page.locator('.new-chat-doc-remove').click();
    await expect(send).toBeEnabled();
    await expect(composer(page)).toHaveValue(question);
    expect(app.issues).toEqual([]);
});

test('a changed watch list is checked against the same library on return, with no private file flash', async ({ page }) => {
    const report = file('april', 'April.pdf', 'Suppliers');
    const app = await desktop(page, { docs: [report] });
    await expect(face(page, report.filename)).toBeVisible();
    const hold = gate();
    let refreshing = false;
    const updated = { ...report, file_size: 888 };
    const watch = { kind: 'document' as const, id: report.id, due: null, seen: [report.indexed_at, 'complete', 888].join('/'),
        note: 'Check the balance', paused: false, shelved: false };
    app.desk = { ...empty(), revision: app.desk.revision + 1, watches: [watch] };
    await page.route(u => u.pathname === '/api/documents', async r => {
        refreshing = true;
        await hold.wait;
        await r.fulfill({ json: { documents: [updated, { ...file('hide', 'Sensitive.pdf', 'Private'), sessions_using: 1 }],
            total: 2, total_size_bytes: 2122, total_chunks: 4 } });
    });
    await page.evaluate(() => {
        const leaked = () => document.querySelector('.sb-follow') || document.querySelector('.day-desk')?.textContent?.includes('Sensitive.pdf');
        const check = new MutationObserver(() => {
            if (leaked()) document.body.dataset.flashing = 'yes';
        });
        check.observe(document.body, { subtree: true, childList: true, characterData: true });
        window.dispatchEvent(new Event('focus'));
    });
    await expect.poll(() => refreshing).toBe(true);
    await expect(page.locator('.sb-follow')).toHaveCount(0);
    hold.release();
    await expect(face(page, report.filename)).toBeVisible();
    await expect(page.locator('.day-desk')).not.toContainText('Sensitive.pdf');
    await expect(page.locator('.sb-follow')).toHaveCount(0);
    expect(await page.locator('body').getAttribute('data-flashing')).toBeNull();
    expect(app.issues).toEqual([]);
});

test('a file just added offers a retry even if an older library check was in progress', async ({ page }) => {
    const old = file('prior', 'Old.pdf', 'Expenses');
    const watch = { kind: 'document' as const, id: old.id, due: null, seen: '', note: '', paused: false, shelved: false };
    const app = await desktop(page, { docs: [old], desk: { ...empty(), watches: [watch] } });
    const report = file('fresh', 'Receipt.pdf', 'Expenses');
    const text = 'Check the new receipt';
    await composer(page).fill(text);
    await page.route('**/api/files/browse**', r => r.fulfill({ json: {
        current_path: 'C:/Expenses', parent_path: 'C:/', quick_links: [],
        entries: [{ name: report.filename, path: report.filepath, type: 'file', size: report.file_size,
            extension: '.pdf', modified: report.indexed_at }],
    } }));
    await page.locator('.sb').getByRole('button', { name: /Documents/ }).click();
    await page.getByRole('button', { name: /Browse files/ }).click();
    await page.locator('.fb-entry').first().click();
    let offline = false;
    await page.route(u => u.pathname === '/api/documents/upload-path', r => {
        app.docs.push(report);
        offline = true;
        return r.fulfill({ json: report });
    });
    await page.route(u => u.pathname === '/api/documents', r => offline
        ? r.fulfill({ status: 503, json: { detail: 'offline' } }) : r.fallback());
    const checking = gate();
    const stale = gate();
    await page.route(u => u.pathname === '/api/documents', async r => {
        checking.release();
        await stale.wait;
        await r.fulfill({ json: { documents: [old], total: 1, total_size_bytes: 1234, total_chunks: 2 } });
    }, { times: 1 });
    await page.evaluate(() => window.dispatchEvent(new Event('focus')));
    await checking.wait;
    await page.locator('.fb-action-btn.secondary').click();
    await expect(page.locator('.doc-modal')).toBeVisible();
    stale.release();
    await page.keyboard.press('Escape');
    await expect(composer(page)).toBeVisible();
    const send = page.getByRole('button', { name: 'Send', exact: true });
    await expect(send).toBeDisabled();
    const error = page.locator('.new-chat-error').filter({ hasText: /check your library/ });
    await expect(error).toBeVisible();
    await expect(page.locator('.new-chat-doc')).not.toContainText('File unavailable');
    await expect(page.locator('.new-chat-doc')).toContainText(report.filename, { timeout: 1500 });
    await expect(page.locator('.new-chat-doc-remove')).toHaveAccessibleName(/Receipt.pdf/);
    await expect(page.locator('.try-chip')).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Show suggestions' })).toBeVisible();
    offline = false;
    await error.getByRole('button', { name: 'Try again' }).click();
    await expect(page.locator('.new-chat-doc')).toContainText(report.filename);
    await expect(send).toBeEnabled();
    await expect(composer(page)).toHaveValue(text);
    expect(app.issues).toEqual([]);
});

test('retry a failed library check without sending or losing the selected file or any typing', async ({ page }) => {
    const report = file('march', 'March.pdf', 'Analysis');
    const app = await desktop(page, { docs: [report] });
    await face(page, report.filename).click();
    const draft = 'Check these monthly numbers';
    await pane(page).locator('textarea').fill(draft);
    await pane(page).getByRole('button', { name: 'Continue in new chat' }).click();
    await expect(composer(page)).toHaveValue(draft);
    let offline = true;
    await page.route(u => u.pathname === '/api/documents', r => offline
        ? r.fulfill({ status: 503, json: { detail: 'unavailable' } }) : r.fallback());
    await page.evaluate(() => { window.dispatchEvent(new Event('focus')); });
    const error = page.locator('.new-chat-error').filter({ hasText: /check your library/ });
    await expect(error).toBeVisible();
    const send = page.getByRole('button', { name: 'Send', exact: true });
    await expect(send).toBeDisabled();
    await composer(page).press('End');
    await composer(page).pressSequentially(' and total them.');
    await composer(page).press('Enter');
    offline = false;
    await error.getByRole('button', { name: 'Try again' }).click();
    await expect(send).toBeEnabled();
    await expect(composer(page)).toHaveValue(draft + ' and total them.');
    await expect(page.locator('.new-chat-doc')).toContainText(report.filename);
    expect(app.issues).toEqual([]);
});

for (const route of ['select the project file', 'open the file directly']) {
    test('a file deleted in another window stays out of a project brief when I ' + route, async ({ page }) => {
        const fileOnly = route === 'open the file directly';
        const budget = file('catalog', 'Wholesale.csv', 'Shop');
        const project = { id: 'pricing', name: 'Autumn offers', notes: '', next_step: '', archived: false,
            updated: NOW.valueOf(), links: [{ kind: 'document' as const, id: budget.id, message_id: null }] };
        const app = await desktop(page, { docs: [budget], desk: { ...empty(), projects: [project] } });
        await openWork(page);
        const panel = pane(page);
        await panel.locator('.work-folder').first().click();
        if (fileOnly) await panel.locator('.work-main').filter({ hasText: budget.filename }).click();
        else {
            await panel.locator('.work-book .work-primary').first().click();
            await panel.locator('label').filter({ hasText: budget.filename }).click();
        }
        const draft = 'Compare our wholesale and retail prices.';
        await panel.locator('textarea').fill(draft);
        const prepare = panel.getByRole('button', { name: 'Continue in new chat' });
        await expect(prepare).toBeEnabled();
        app.docs.splice(0);
        await page.evaluate(() => { window.dispatchEvent(new Event('focus')); });
        await expect(prepare).toBeDisabled();
        await expect(panel.locator('textarea')).toHaveValue(draft);
        if (fileOnly) await panel.getByRole('button', { name: 'Continue without this file' }).click();
        else await panel.locator('label').filter({ hasText: /no longer available/i }).click();
        await prepare.click();
        await expect(composer(page)).toHaveValue(draft);
        await expect(page.locator('.new-chat-doc')).toHaveCount(0);
        expect(app.issues).toEqual([]);
    });
}

test('Watching cannot mark an old library version reviewed while verifying a new checkpoint', async ({ page }) => {
    const report = file('may', 'May.pdf', 'Books');
    const app = await desktop(page, { docs: [report] });
    await expect(face(page, report.filename)).toBeVisible();
    const hold = gate();
    const watch = { kind: 'document' as const, id: report.id, due: null, seen: [report.indexed_at, 'complete', 888].join('/'),
        note: 'Check the total', paused: false, shelved: false };
    app.desk = { ...empty(), revision: 1, watches: [watch] };
    let online = false;
    await page.route(u => u.pathname === '/api/documents', async r => {
        await hold.wait;
        if (!online) return r.fulfill({ status: 503, json: { detail: 'unavailable' } });
        await r.fulfill({ json: { documents: [{ ...report, file_size: 888 }], total: 1, total_size_bytes: 888, total_chunks: 2 } });
    });
    const pending = page.waitForRequest(u => new URL(u.url()).pathname === '/api/documents');
    await page.evaluate(() => { window.dispatchEvent(new Event('focus')); });
    await pending;
    await openWork(page);
    const panel = pane(page);
    await panel.getByRole('button', { name: /Following/ }).click();
    const row = panel.locator('.work-row').filter({ hasText: report.filename });
    await expect(row).toContainText('Checking files');
    await row.locator('button').click();
    await expect(panel).not.toContainText('Mark reviewed');
    hold.release();
    await expect(panel).toContainText('Files not checked');
    await expect(panel).not.toContainText('Mark reviewed');
    await panel.getByRole('textbox', { name: 'Note to myself' }).fill('Updated note');
    await expect(panel.getByRole('button', { name: 'Save', exact: true })).toBeDisabled();
    online = true;
    await panel.getByRole('button', { name: 'Try again' }).click();
    await expect(panel.getByRole('button', { name: 'Save', exact: true })).toBeEnabled();
    await expect(panel.getByRole('textbox', { name: 'Note to myself' })).toHaveValue('Updated note');
    await panel.getByRole('button', { name: 'Save', exact: true }).click();
    await expect(row).toContainText('Updated note');
    expect(app.desk.watches[0].seen).toBe(watch.seen);
    expect(app.issues).toEqual([]);
});

test('a denied workspace still checks the selected library file before sending', async ({ page }) => {
    const report = file('quotes', 'Quote.pdf', 'Suppliers');
    const app = await desktop(page, { docs: [report] });
    await face(page, report.filename).click();
    await pane(page).locator('textarea').fill('Review this quote');
    await pane(page).getByRole('button', { name: 'Continue in new chat' }).click();
    const read = gate();
    const hold = gate();
    await page.route(u => u.pathname === '/api/my-work', r =>
        r.fulfill({ status: 403, json: { detail: 'desktop only' } }));
    await page.route(u => u.pathname === '/api/documents', async r => {
        read.release();
        await hold.wait;
        await r.fallback();
    });
    app.docs.splice(0);
    await page.evaluate(() => window.dispatchEvent(new Event('focus')));
    await read.wait;
    await composer(page).press('Enter');
    await expect(page.locator('.composer-send')).toHaveAttribute('aria-busy', 'true');
    hold.release();
    await expect(page.locator('.new-chat-doc')).toContainText('File unavailable');
    await expect(page.getByRole('button', { name: 'Send', exact: true })).toBeDisabled();
    await expect(composer(page)).toHaveValue('Review this quote');
    expect(app.issues).toEqual([]);
});

test('a changed customer folder shows both paths without sending a different invoice', async ({ page }) => {
    const may = file('may', 'May.pdf', 'Fair Farm/Invoices');
    const app = await desktop(page, { docs: [may, file('else', 'May.pdf', 'Stone Mill/Invoices')] });
    await face(page, 'Fair Farm').click();
    const draft = 'Were the two payments applied?';
    await pane(page).locator('textarea').fill(draft);
    await pane(page).getByRole('button', { name: 'Continue in new chat' }).click();
    await page.setViewportSize({ width: 576, height: 585 });
    const send = page.locator('.composer-send');
    const hold = gate();
    const replacement = { ...may, filepath: 'C:/Laurel/Invoices/May.pdf', file_size: 58961 };
    await page.route(u => u.pathname === '/api/documents', async r => {
        await hold.wait;
        app.docs[0] = replacement;
        await r.fallback();
    });
    await send.hover();
    await page.mouse.down();
    await page.evaluate(() => window.dispatchEvent(new Event('focus')));
    await page.mouse.up();
    try {
        await expect(send).toHaveText('Checking…', { timeout: 2500 });
        await expect(send).toBeDisabled();
    } finally {
        hold.release();
    }
    const review = page.locator('.draft-review');
    await expect(review).toContainText(may.filepath);
    await expect(review).toContainText(replacement.filepath);
    await expect(composer(page)).toHaveValue(draft);
    await expect(send).toBeEnabled();
    await page.locator('.new-chat-doc-remove').click();
    await expect(review).toHaveCount(0);
    await expect(composer(page)).toHaveValue(draft);
    expect(app.issues).toEqual([]);
});

test('a foreground click on Send waits for the attachment and submits only once', async ({ page }) => {
    const report = file('summer', 'Sale.pdf', 'Orders');
    const app = await desktop(page, { docs: [report] });
    await face(page, report.filename).click();
    const draft = 'Check this receipt';
    await pane(page).locator('textarea').fill(draft);
    await pane(page).getByRole('button', { name: 'Continue in new chat' }).click();
    const wait = gate();
    const reading = gate();
    let submissions = 0;
    await page.route(u => u.pathname === '/api/documents', async r => {
        reading.release();
        await wait.wait;
        await r.fallback();
    }, { times: 1 });
    await page.route(u => u.pathname === '/api/sessions', r => {
        if (r.request().method() !== 'POST') return r.fallback();
        submissions++;
        // Stop at chat creation, before anything can reach a model.
        return r.fulfill({ status: 503, json: { detail: 'offline' } });
    });
    const send = page.getByRole('button', { name: 'Send', exact: true });
    await send.hover();
    await page.mouse.down();
    await page.evaluate(() => window.dispatchEvent(new Event('focus')));
    await reading.wait;
    await page.mouse.up();
    await expect(page.locator('.composer-send')).toHaveAttribute('aria-busy', 'true');
    expect(submissions).toBe(0);
    wait.release();
    await expect.poll(() => submissions).toBe(1);
    await expect(send).toBeEnabled();
    await expect(composer(page)).toHaveValue(draft);
    await expect(page.locator('.new-chat-doc')).toContainText(report.filename);
    expect(submissions).toBe(1);
    expect(app.issues).toEqual([]);
});

for (const oldFirst of [true, false]) {
    test('leaving a chat cannot restore a removed attachment when its library reply arrives ' +
        (oldFirst ? 'first' : 'last'), async ({ page }) => {
        const bill = file('late', 'Sale.pdf', 'Orders');
        const app = await desktop(page, { docs: [bill], chats: [chat(0, 'Previous conversation')] });
        await expect(face(page, bill.filename)).toBeVisible();
        const hold = gate();
        const started = gate();
        const replied = gate();
        await page.route(u => u.pathname === '/api/documents', async r => {
            started.release();
            await hold.wait;
            try {
                await r.fulfill({ json: { documents: [bill], total: 1, total_size_bytes: 1234, total_chunks: 2 } });
            } finally {
                replied.release();
            }
        }, { times: 1 });
        await page.locator('.sb-row-main').filter({ hasText: 'Previous conversation' }).click();
        await started.wait;
        await page.locator('.sb-nav-label').filter({ hasText: /^New chat$/ }).click();
        await face(page, bill.filename).click();
        const question = 'Was the sale profitable?';
        await pane(page).locator('textarea').fill(question);
        await pane(page).getByRole('button', { name: 'Continue in new chat' }).click();
        const verify = gate();
        const checking = gate();
        app.docs.splice(0);
        await page.route(u => u.pathname === '/api/documents', async r => {
            checking.release();
            await verify.wait;
            await r.fallback();
        });
        const send = page.getByRole('button', { name: 'Send', exact: true });
        await expect(send).toBeEnabled();
        await page.evaluate(() => { window.dispatchEvent(new Event('focus')); });
        await checking.wait;
        await expect(send).toBeEnabled();
        await send.click();
        await expect(page.locator('.composer-send')).toBeDisabled();
        const releaseEarlier = async () => {
            hold.release();
            await replied.wait;
            await page.evaluate(() => new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
        };
        if (oldFirst) await releaseEarlier();
        verify.release();
        await expect(page.locator('.new-chat-doc')).toContainText('File unavailable');
        if (!oldFirst) await releaseEarlier();
        await expect(send).toBeDisabled();
        await expect(composer(page)).toHaveValue(question);
        await expect(page.locator('.new-chat-doc')).toContainText('File unavailable');
        expect(app.issues).toEqual([]);
    });
}

test('show a note inside a long project question without inserting it twice', async ({ page }) => {
    const notes = 'Hold a place for returning customers.';
    const project = { id: 'summer', name: 'Summer camp', notes, next_step: 'Can we fit another session?', archived: false,
        updated: NOW.valueOf(), links: [] };
    const app = await desktop(page, { desk: { ...empty(), projects: [project] } });
    await openWork(page);
    const panel = pane(page);
    await panel.locator('.work-folder').first().click();
    await panel.locator('.work-book .work-primary').click();
    const prompt = panel.locator('textarea');
    const first = await prompt.inputValue();
    await panel.getByRole('button', { name: /Include my notes/ }).click();
    await expect(prompt).toHaveValue(first + '\n\n' + notes);
    const extra = '\n' + 'Additional detail\n'.repeat(30);
    const long = first + '\n\n' + notes + extra;
    await prompt.fill(long);
    await prompt.press('Control+End');
    await panel.getByRole('button', { name: /Show in question/ }).click();
    await expect(prompt).toBeFocused();
    expect(await prompt.evaluate((el: HTMLTextAreaElement) => el.value.slice(el.selectionStart, el.selectionEnd))).toBe(notes);
    await expect(prompt).toHaveValue(long);
    await expect.poll(() => prompt.evaluate((el: HTMLTextAreaElement) => el.scrollTop < el.clientHeight / 2)).toBe(true);
    await prompt.press('Backspace');
    await expect(panel.getByRole('button', { name: /Include my notes/ })).toBeEnabled();
    await expect(prompt).toHaveValue(first + '\n\n' + extra);
    expect(app.issues).toEqual([]);
});

test('a new project cannot save a missing selection and keeps the name after removal', async ({ page }) => {
    const budget = file('camp', 'Deposit.pdf', 'July');
    const app = await desktop(page, { docs: [budget] });
    await openWork(page);
    const panel = pane(page);
    await panel.getByRole('button', { name: 'New project' }).click();
    await panel.locator('input[data-focus]').fill('School play');
    await panel.locator('button.work-forward').filter({ hasText: budget.filename }).click();
    const save = panel.getByRole('button', { name: 'Save project' });
    await expect(save).toBeEnabled();
    app.docs.splice(0);
    await page.evaluate(() => { window.dispatchEvent(new Event('focus')); });
    await expect(panel).toContainText('Remove unavailable files before saving');
    await expect(save).toBeDisabled();
    await panel.getByRole('button', { name: 'Remove unavailable file' }).click();
    await expect(panel.locator('input[data-focus]')).toHaveValue('School play');
    await save.click();
    await expect(panel.locator('.work-book')).toContainText('School play');
    expect(app.desk.projects[0].links).toEqual([]);
    expect(app.issues).toEqual([]);
});

test('adding from a file card waits for verification and keeps earlier project updates unread', async ({ page }) => {
    const bill = file('today', 'Balance.csv', 'Finance');
    const chatA = { ...chat(0, 'Team numbers'), message_count: 8, unread: true };
    const project = { id: 'report', name: 'Quarterly review', notes: '', next_step: '', updated: NOW.valueOf(),
        archived: false, links: [{ kind: 'chat' as const, id: chatA.id, message_id: null }] };
    const watch = { id: project.id, kind: 'project' as const, note: '', due: null, seen: JSON.stringify(['4/']),
        paused: false, shelved: false };
    const app = await desktop(page, { chats: [chatA], docs: [bill], desk: { ...empty(), projects: [project], watches: [watch] } });
    await page.locator('.day-paper[data-kind=document] .day-turn').click();
    await page.locator('.day-reverse').getByRole('button', { name: 'Add to project' }).click();
    const panel = pane(page);
    const choose = panel.getByRole('button', { name: /Quarterly review/ });
    await expect(choose).toBeEnabled();
    const hold = gate();
    const started = gate();
    let failing = true;
    await page.route(u => u.pathname === '/api/documents', async r => {
        started.release();
        await hold.wait;
        if (failing) return r.fulfill({ status: 503, json: { detail: 'unavailable' } });
        return r.fallback();
    });
    await page.evaluate(() => { window.dispatchEvent(new Event('focus')); });
    await started.wait;
    await expect(choose).toBeDisabled();
    hold.release();
    await expect(panel).toContainText('check your library');
    await expect(choose).toBeDisabled();
    expect(app.desk.projects[0].links).toHaveLength(1);
    failing = false;
    await panel.getByRole('button', { name: 'Try again' }).click();
    await choose.click();
    await expect(panel.locator('.work-book')).toBeVisible();
    await expect(panel).toContainText('Activity changed');
    expect(JSON.parse(app.desk.watches[0].seen)).toEqual(['4/', [bill.indexed_at, 'complete', bill.file_size].join('/')]);
    await panel.getByRole('button', { name: 'Close', exact: true }).click();
    await face(page, project.name).click();
    await expect(panel.locator('.work-follow .work-main')).toHaveCount(1);
    await expect(panel.locator('.work-follow')).toContainText(chatA.title);
    await panel.getByRole('button', { name: 'Mark reviewed', exact: true }).click();
    await expect(panel.getByRole('button', { name: 'Undo' })).toBeVisible();
    await panel.getByRole('button', { name: 'Close', exact: true }).click();
    app.docs[0] = { ...bill, file_size: 2000 };
    await page.evaluate(() => { window.dispatchEvent(new Event('focus')); });
    await page.locator('.day-paper[data-reason=changed] .day-face').click();
    await expect(panel.locator('.work-follow .work-main')).toContainText(bill.filename);
    expect(app.issues).toEqual([]);
});

test('a first project starts with exactly the public source I chose, only after review', async ({ page }) => {
    const engineer = chat(0, 'PR #402 checkout');
    const trip = chat(1, 'Ski touring');
    const personal = { ...chat(2, 'Family account'), private: true, document_ids: ['one'] };
    const app = await desktop(page, { chats: [engineer, trip, personal],
        docs: [file('one', 'Bank balance.pdf', 'Home'), file('two', 'Invoice.pdf', 'Store')],
        draft: [engineer.id, 'Check the return type'] });
    await openWork(page);
    const panel = pane(page);
    const links = panel.locator('.work-start-links');
    const pocket = panel.locator('.work-pocket');
    await expect(links.getByRole('button')).toHaveCount(3);
    await expect(links).not.toContainText(/Family account|Bank balance/);
    await expect(pocket).toHaveAttribute('data-print', 'code');
    await links.getByRole('button', { name: /Invoice.pdf/ }).focus();
    await expect(pocket).toHaveAttribute('data-print', 'invoice');
    await page.keyboard.press('Enter');
    await expect(panel.locator('.work-selection')).toContainText('Invoice.pdf');
    await expect(panel.locator('.work-selection')).not.toContainText(engineer.title);
    await expect(panel.locator('input[data-focus]')).toBeFocused();
    await panel.getByRole('button', { name: 'Cancel' }).click();
    expect(app.writes).toHaveLength(0);
    await links.getByRole('button', { name: /PR #402/ }).click();
    await panel.locator('input[data-focus]').fill('Checkout');
    await expect(panel.locator('.work-selection')).toContainText(engineer.title);
    const search = panel.getByRole('searchbox', { name: 'Find chats and library files' });
    await search.fill('No match');
    await expect(panel).toContainText('No matching chats or files');
    await search.fill('Ski');
    await panel.getByRole('button', { name: /Ski touring/ }).click();
    await expect(pocket).toHaveAttribute('data-print', 'ski');
    await panel.getByRole('button', { name: /Unlink Ski touring/ }).click();
    await expect(pocket).toHaveAttribute('data-print', 'code');
    expect(app.writes).toHaveLength(0);
    await panel.getByRole('button', { name: 'Save project' }).click();
    await expect(panel.locator('.work-book')).toContainText('Checkout');
    expect(app.desk.projects[0].links).toEqual([{ kind: 'chat', id: engineer.id, message_id: null }]);
    expect(app.issues).toEqual([]);
});

test('a first project needs no history and makes no suggestions with Memory off', async ({ page }) => {
    const app = await desktop(page, { chats: [chat(0, 'A recent file')], memory: false });
    await openWork(page);
    const panel = pane(page);
    await expect(panel.locator('.work-start')).toBeVisible();
    await expect(panel).not.toContainText('A recent file');
    await expect(panel.locator('.work-start-links')).toHaveCount(0);
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.setViewportSize({ width: 390, height: 760 });
    await expect.poll(() => panel.locator('.work-pocket-sheet').evaluate(el =>
        getComputedStyle(el).animationName)).toBe('none');
    await panel.getByRole('button', { name: 'New project' }).click();
    await panel.locator('input[data-focus]').fill('My first week');
    await panel.getByRole('button', { name: 'Save project' }).click();
    await expect(panel.locator('.work-book')).toBeVisible();
    expect(app.desk.projects[0].links).toEqual([]);
    expect(app.issues).toEqual([]);
});

test('one search finds a project, follow-up, chat, library file and creation without exposing private matches', async ({ page }) => {
    const trip = chat(0, 'Mount Baker rides', 1);
    const chatB = chat(1, 'Cabin reservation', 2);
    const privateTrip = { ...chat(2, 'Baker private chat', 2, ['private']), private: true };
    const project = { id: 'baker', name: 'Ski weekend', notes: 'Mount Baker', next_step: 'Confirm the van by Friday',
        updated: NOW.valueOf(), archived: false, links: [{ kind: 'chat' as const, id: trip.id, message_id: null }] };
    const paid = { id: chatB.id, kind: 'chat' as const, note: 'Pay the Baker cabin deposit', due: NOW.valueOf() + day,
        seen: '', paused: false, shelved: false };
    const app = await desktop(page, {
        chats: [trip, chatB, privateTrip],
        docs: [file('ride', 'Baker shuttle.pdf', 'Ski trips'), file('private', 'Baker private card.pdf', 'Personal')],
        desk: { ...empty(), projects: [project,
            { ...project, id: 'old', name: 'Baker archived', archived: true },
            { ...project, id: 'other', name: 'Baker private file group', archived: true,
                links: [{ kind: 'document', id: 'private', message_id: null }] },
            { ...project, id: 'private', name: 'Baker private notes', links: [{ ...project.links[0], id: privateTrip.id }] }],
            watches: [paid, { ...paid, id: privateTrip.id, note: 'Baker private deposit' }] },
    });
    const record = (path: string, session_id: string) => ({ key: path, path, session_id, message_id: 6, created_at: ago(1) });
    const items = [record('C:/Trips/Baker costs.xlsx', trip.id), record('C:/Trips/Baker private file.docx', privateTrip.id)];
    await page.route(u => u.pathname === '/api/my-work/creations/search', r => r.fulfill({
        json: { items: r.request().postDataJSON().text === 'Baker' ? items : [], unreadable: 0, before: null },
    }));
    await page.route(u => u.pathname === '/api/my-work/chats/search', r => {
        const query = r.request().postDataJSON().text;
        const results = [chatB, privateTrip].map(s => ({ session_id: s.id, title: s.title, field: 'message', message_id: 6,
            snippet: { before: 'The ', match: 'Baker', after: ' cabin sleeps four' } }));
        return r.fulfill({ json: { query, results: query === 'Baker' ? results : [], truncated: false } });
    });
    await openWork(page);
    const panel = pane(page);
    const search = panel.getByRole('searchbox');
    await search.fill('Baker');
    await expect(panel.getByRole('region', { name: 'Projects' })).toContainText('Ski weekend');
    await expect(panel.getByRole('region', { name: 'Following' })).toContainText(paid.note);
    await expect(panel.getByRole('region', { name: 'Chats' })).toContainText('Baker cabin sleeps four');
    await expect(panel.getByRole('region', { name: 'Creations' })).toContainText('Baker costs.xlsx');
    await expect(panel.getByRole('region', { name: 'Library files' })).toContainText('Baker shuttle.pdf');
    await expect(panel).not.toContainText(/private|archived/);
    await expect(panel.getByRole('region', { name: 'Projects' }).locator('mark')).toHaveText('Baker');
    await search.press('ArrowDown');
    await expect(panel.locator('.work-found .work-main').first()).toBeFocused();
    await page.keyboard.press('Enter');
    await expect(panel.locator('.work-book')).toContainText('Ski weekend');
    await page.keyboard.press('Escape');
    await expect(search).toHaveValue('Baker');
    for (const [tab, expected] of [['Projects', 'Ski weekend'], ['Following', paid.note], ['Archive', 'Baker archived']]) {
        await panel.getByRole('button', { name: tab, exact: true }).click();
        await expect(panel).toContainText(expected);
        await expect(panel).not.toContainText('private');
    }
    await panel.getByRole('button', { name: 'Creations', exact: true }).click();
    await expect(search).toHaveAccessibleName('Search in Creations');
    await expect(panel.locator('.work-file')).toHaveCount(1);
    await panel.locator('.work-tabs').getByRole('button', { name: 'All', exact: true }).click();
    await expect(panel.getByRole('region', { name: 'Projects' })).toBeVisible();
    await search.fill('Los Angeles');
    await expect(panel).toContainText('No matches in current work');
    await expect(panel).not.toContainText('Baker');
    expect(app.issues).toEqual([]);
});

test('search keeps a saved project when a linked chat is deleted', async ({ page }) => {
    const project = { id: 'baker', name: 'Winter carpool', notes: '', next_step: 'Check who can drive',
        updated: NOW.valueOf(), archived: false, links: [{ kind: 'chat' as const, id: 'gone', message_id: null }] };
    const watch = { id: project.id, kind: 'project' as const, note: 'Book the van', due: NOW.valueOf() + day,
        seen: '', paused: false, shelved: false };
    const app = await desktop(page, { chats: [chat(0, 'Receipts')], desk: { ...empty(), projects: [project], watches: [watch] } });
    await openWork(page);
    const panel = pane(page);
    await panel.getByRole('searchbox').fill('Winter carpool');
    await expect(panel.getByRole('region', { name: 'Following' })).toContainText(watch.note);
    await panel.getByRole('region', { name: 'Projects' }).getByRole('button', { name: /Winter carpool/ }).click();
    await expect(panel.locator('.work-memo')).toContainText(project.next_step);
    await expect(panel.locator('.work-row')).toContainText('This item is no longer available.');
    expect(app.issues).toEqual([]);
});

test('clearing Chats starts a fresh search, even for the same words after zero hits', async ({ page }) => {
    const source = chat(0, 'Cabin reservation');
    const app = await desktop(page, { chats: [source] });
    let calls = 0;
    await page.route(u => u.pathname === '/api/my-work/chats/search', r =>
        r.fulfill({ json: { query: 'Baker', truncated: false, results: ++calls === 1 ? [] : [{
            session_id: source.id, title: source.title, field: 'message', message_id: 17,
            snippet: { before: 'Meet at ', match: 'Baker', after: ' on Sunday' },
        }] } }));
    await openWork(page);
    const panel = pane(page);
    await panel.getByRole('button', { name: 'Chats', exact: true }).click();
    const search = panel.getByRole('searchbox');
    await search.fill('Baker');
    await expect.poll(() => calls).toBe(1);
    await expect(panel.locator('.work-empty')).toBeVisible();
    await search.fill('');
    await expect(panel).toContainText(source.title);
    app.chats[0].message_count++;
    app.chats[0].title = 'Cabin with friends';
    await expect(panel).toContainText('Cabin with friends', { timeout: 12_000 });
    await search.fill('Baker');
    await expect(panel).toContainText('Meet at Baker on Sunday');
    expect(calls).toBe(2);
    expect(app.issues).toEqual([]);
});

test('a renamed title-only match disappears even if the message count and date stay the same', async ({ page }) => {
    const source = chat(0, 'Baker shuttle');
    const app = await desktop(page, { chats: [source] });
    let calls = 0;
    await page.route(u => u.pathname === '/api/my-work/chats/search', r =>
        r.fulfill({ json: { query: 'Baker', truncated: false, results: ++calls === 1 ? [{
            session_id: source.id, title: 'Baker shuttle', field: 'title', message_id: null,
            snippet: { before: '', match: 'Baker', after: ' shuttle' },
        }] : [] } }));
    await openWork(page);
    const panel = pane(page);
    await panel.getByRole('searchbox').fill('Baker');
    await expect.poll(() => calls).toBe(1);
    await expect(panel.getByRole('region', { name: 'Chats' })).toContainText(source.title);
    app.chats[0].title = 'Airport transfer';
    await expect.poll(() => calls, { timeout: 12_000 }).toBe(2);
    await expect(panel).toContainText('No matches in current work');
    await expect(panel).not.toContainText('Airport transfer');
    expect(app.issues).toEqual([]);
});

test('only a change to a matched chat invalidates its search excerpt and jump target', async ({ page }) => {
    const source = { ...chat(0, 'Travel plans'), message_count: 7 };
    const app = await desktop(page, { chats: [source, chat(1, 'Other')] });
    let calls = 0;
    const hold = gate();
    await page.route(u => u.pathname === '/api/my-work/chats/search', async r => {
        const first = ++calls === 1;
        if (!first) await hold.wait;
        await r.fulfill({ json: { query: 'Baker', truncated: false, results: first ? [{
            session_id: source.id, title: source.title, field: 'message', message_id: 6,
            snippet: { before: 'Cabin in ', match: 'Baker', after: ' sleeps four' },
        }] : [] } });
    });
    await openWork(page);
    const panel = pane(page);
    await panel.getByRole('searchbox').fill('Baker');
    await expect(panel).toContainText('Cabin in Baker');
    app.chats[1].title = 'Baker shuttle';
    await expect(panel).toContainText('Baker shuttle', { timeout: 12_000 });
    await expect(panel).toContainText('Cabin in Baker');
    expect(calls).toBe(1);
    app.chats[0].message_count = 6;
    await expect.poll(() => calls, { timeout: 12_000 }).toBe(2);
    await expect(panel).not.toContainText('Cabin in Baker');
    await expect(panel).not.toContainText('Travel plans');
    hold.release();
    await expect(panel.getByRole('region', { name: 'Chats' }).locator('button.work-main')).toHaveCount(1);
    expect(app.issues).toEqual([]);
});

for (const scope of ['all', 'chats', 'reconnect', 'long question', 'long answer', 'folded code']) {
    test('My work search (' + scope + ') opens the exact exchange in a long chat without losing the draft', async ({ page }) => {
        const messageId = scope === 'all' || scope === 'long question' ? 5 : 6;
        const phrase = 'Reserve a van for the Baker trip';
        const filler = 'Room availability, budget and transport details for the rest of the group.\n\n'.repeat(80);
        let content = scope.startsWith('long') ? filler + phrase + '\n\n' + filler : phrase;
        if (scope === 'folded code') {
            const lines = 'print(0)\n'.repeat(60);
            const fence = '```python\n' + lines;
            content = fence + '```\n\n' + fence + '# ' + 'x'.repeat(250) + ' ' + phrase + '\n' + lines + '```';
        }
        const messages = Array.from({ length: 210 }, (_, i) => ({
            ...MESSAGES.messages[i % 2], id: i + 1,
            content: i + 1 === messageId ? content : 'Travel plans ' + (i + 1),
        }));
        const draft = 'Ask whether they can pick us up at 7.';
        const source = { ...chat(0, 'Winter logistics'), message_count: messages.length };
        const app = await desktop(page, { chats: [source], draft: [source.id, draft] });
        let reads = 0;
        await page.route(u => u.pathname === '/api/sessions/' + source.id + '/messages', r => {
            if (++reads === 1 && scope === 'reconnect') return r.fulfill({ status: 503, json: { detail: 'Offline' } });
            return r.fulfill({ json: { messages, total: messages.length } });
        });
        await page.route(u => u.pathname === '/api/my-work/chats/search', r => {
            expect(r.request().url()).not.toContain('Baker');
            expect(r.request().postDataJSON()).toEqual({ text: 'Baker' });
            return r.fulfill({ json: { query: 'Baker', truncated: false, results: [{
                session_id: source.id, title: source.title, field: 'message', message_id: messageId,
                snippet: { before: 'Reserve a van for the ', match: 'Baker', after: ' trip' },
            }] } });
        });
        await openWork(page);
        const panel = pane(page);
        if (scope === 'chats') await panel.getByRole('button', { name: 'Chats', exact: true }).click();
        await panel.getByRole('searchbox').fill('Baker');
        await panel.locator('button.work-main').filter({ hasText: phrase }).press('Enter');
        const target = page.locator('[data-message-id="' + messageId + '"]');
        await expect(target).toBeInViewport({ timeout: 12_000 });
        await expect.poll(() => page.evaluate(() => {
            const mark = CSS.highlights.get('gaia-found');
            const range = mark?.values().next().value as Range | undefined;
            if (!range) return null;
            const box = range.getBoundingClientRect();
            const clip = range.startContainer.parentElement?.closest('pre')?.getBoundingClientRect();
            if (clip && (box.left < clip.left || box.right > clip.right || box.bottom > clip.bottom)) return null;
            return box.top > 0 && box.bottom < window.innerHeight - 130 ? range.toString() : null;
        })).toBe('Baker');
        await expect(page.locator('.composer-input').first()).toHaveValue(draft);
        await expect(target).toBeInViewport();
        if (scope === 'folded code') {
            const blocks = target.locator('.code-expand-toggle');
            await expect(blocks).toHaveCount(2);
            await expect(blocks.first()).toHaveAttribute('aria-expanded', 'false');
            await expect(blocks.last()).toHaveAttribute('aria-expanded', 'true');
        }
        if (scope === 'long answer') {
            // An offscreen message can change height by several screens as
            // the transcript lays out. The line must stay after the cue fades.
            await expect.poll(() => page.evaluate(() => CSS.highlights.has('gaia-found')), { timeout: 8000 }).toBe(false);
            await expect(page.getByText(phrase, { exact: true }).first()).toBeInViewport();
            await expect(page.locator('.msg-search-hit')).toHaveCount(0);
        }
        if (scope === 'reconnect') expect(reads).toBeGreaterThan(1);
        expect(app.issues).toEqual([]);
    });
}

test('the oldest file in a sparse history surfaces without paging through empty results', async ({ page }) => {
    const source = chat(0, 'Client estimates');
    const app = await desktop(page, { chats: [source] });
    const pause = gate();
    const path = 'C:/Clients/Alpenglow/May.pdf';
    const match = { key: path, path, session_id: source.id, message_id: 20, created_at: ago(350) };
    const seen: (number | null)[] = [];
    await page.route(u => u.pathname === '/api/my-work/creations/search', async r => {
        const { before } = r.request().postDataJSON();
        seen.push(before);
        if (seen.length === 2) await pause.wait;
        const offset = before ?? 100800;
        await r.fulfill({ json: {
            items: offset <= 6000 ? [match] : [],
            unreadable: offset === 94800 ? 1 : 0,
            before: offset <= 6000 ? null : offset - 6000,
        } });
    });
    await openWork(page);
    const panel = pane(page);
    const search = panel.getByRole('searchbox');
    await search.fill('Alpenglow');
    await expect(panel.getByRole('status')).toContainText('Looking through earlier files');
    await expect(search).toBeFocused();
    await expect(panel.locator('.work-search')).toHaveCSS('outline-style', 'solid');
    await expect(panel.locator('.work-search')).toHaveCSS('outline-width', '2px');
    pause.release();
    await expect(panel.locator('.work-file')).toContainText('May.pdf');
    await expect(panel.locator('.work-file mark')).toHaveText('Alpenglow');
    await expect(panel.getByRole('alert')).toContainText('Some file records could not be read');
    await expect(panel.getByRole('button', { name: 'Load earlier results' })).toHaveCount(0);
    expect(seen).toHaveLength(17);
    expect(seen[0]).toBeNull();
    expect(seen[16]).toBe(4800);
    expect(app.issues).toEqual([]);
});

test('Creations offers a manual continuation on a long scan and retries from the same place', async ({ page }) => {
    const source = chat(0, 'Spring invoices');
    const app = await desktop(page, { chats: [source] });
    const path = 'C:/Clients/May.pdf';
    const match = { key: path, path, session_id: source.id, message_id: 20, created_at: ago(365) };
    let calls = 0;
    await page.route(u => u.pathname === '/api/my-work/creations', async r => {
        const offset = Number(new URL(r.request().url()).searchParams.get('before') ?? 21000);
        calls++;
        if (calls === 21) return r.fulfill({ status: 503, json: { detail: 'busy' } });
        await r.fulfill({ json: {
            items: offset === 1000 ? [match] : [], unreadable: 0, before: offset > 1000 ? offset - 1000 : null,
        } });
    });
    await openWork(page);
    const panel = pane(page);
    await panel.getByRole('button', { name: 'Creations', exact: true }).click();
    const more = panel.getByRole('button', { name: 'Load earlier results' });
    await expect(more).toBeVisible();
    expect(calls).toBe(20);
    await more.click();
    await panel.getByRole('alert').getByRole('button').click();
    await expect(panel.locator('.work-file')).toContainText('May.pdf');
    expect(calls).toBe(22);
    await expect(more).toHaveCount(0);
    expect(app.issues).toEqual([]);
});

test('a delayed file match cannot replace a newer search and one failed service leaves local results usable', async ({ page }) => {
    const chatA = chat(0, 'Café renovation');
    const app = await desktop(page, { chats: [chatA], docs: [file('proposal', 'Café estimate.pdf', 'Finances')] });
    const held = gate();
    const started = gate();
    const delivered = gate();
    await page.route(u => u.pathname === '/api/my-work/creations/search', async r => {
        const { text, before } = r.request().postDataJSON();
        if (text === 'kitchen') {
            if (before === null) return r.fulfill({ json: { items: [], unreadable: 0, before: 500 } });
            started.release();
            await held.wait;
        }
        const path = 'C:/Cafe/kitchen.pdf';
        const item = { key: path, path, session_id: chatA.id, message_id: 3, created_at: ago(1) };
        await r.fulfill({ json: { items: text === 'kitchen' ? [item] : [], unreadable: 0, before: null } });
        if (text === 'kitchen') delivered.release();
    });
    await page.route(u => u.pathname === '/api/my-work/chats/search',
        r => r.fulfill({ status: 503, json: { detail: 'offline' } }));
    await openWork(page);
    const panel = pane(page);
    const search = panel.getByRole('searchbox');
    await search.fill('kitchen');
    await started.wait;
    await search.fill('cafe');
    await expect(panel.getByRole('alert')).toContainText('Message search is unavailable');
    await expect(panel.getByRole('region', { name: 'Library files' }).locator('mark')).toHaveText('Café');
    await expect(panel.getByRole('region', { name: 'Chats' })).toContainText(chatA.title);
    held.release();
    await delivered.wait;
    await expect(panel).not.toContainText('kitchen');
    await panel.getByRole('button', { name: /Café estimate.pdf/ }).first().click();
    await expect(panel.locator('.work-brief')).toContainText('Café estimate.pdf');
    await page.keyboard.press('Escape');
    await expect(search).toHaveValue('cafe');
    await expect(panel).not.toContainText('kitchen');
    expect(app.issues).toEqual([]);
});

test('every task filter fits on a phone, and the next step leads its project', async ({ page }) => {
    const at = NOW.valueOf();
    const day = (d: number) => new Date(at + d * 86_400_000).toLocaleDateString('sv');
    const project = { id: 'release', name: 'Autumn release', notes: '', next_step: 'Confirm the date', archived: false, links: [], updated: at };
    const row = (id: string, status: string, due: string) => ({ id, project_id: 'release', title: 'Task ' + id, notes: '', owner: '', status: status as 'open',
        planned_date: null, due_date: due, due_at: null, created_at: at, updated: at, completed_at: status === 'done' ? at : null });
    const app = await desktop(page, { desk: { ...empty(), projects: [project],
        tasks: [...Array.from({ length: 9 }, (_, i) => row('n' + i, 'open', day(0))), row('b', 'open', day(3)), row('c', 'waiting', day(3)), row('d', 'done', day(0))] } });
    await openWork(page);
    await page.setViewportSize({ width: 390, height: 800 });
    const panel = pane(page);
    await panel.locator('.work-tabs button', { hasText: 'Tasks' }).click();
    const filters = panel.locator('.work-task-filters');
    await expect(filters.getByRole('button')).toHaveCount(5);
    expect(await filters.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(0);
    await panel.locator('.work-tabs button', { hasText: 'Projects' }).click();
    await panel.locator('.work-folder', { hasText: 'Autumn release' }).click();
    const top = async (selector: string) => (await panel.locator(selector).boundingBox())!.y;
    expect(await top('.work-memo')).toBeLessThan(await top('.work-tasks'));
    expect(app.issues).toEqual([]);
});

test('an explanation opens by tap and by keyboard, even when its icon was off screen', async ({ page }, info) => {
    const project = { id: 'release', name: 'Autumn release', notes: '', next_step: '', archived: false, updated: NOW.valueOf(),
        links: Array.from({ length: 12 }, (_, i) => ({ kind: 'document' as const, id: 'gone-' + i, message_id: null })) };
    const app = await desktop(page, { desk: { ...empty(), projects: [project] } });
    await openWork(page);
    await page.setViewportSize({ width: 390, height: 430 });
    const panel = pane(page);
    await panel.locator('.work-tabs button', { hasText: 'Projects' }).click();
    await panel.locator('.work-folder', { hasText: 'Autumn release' }).click();
    await panel.getByRole('button', { name: 'Edit project' }).click();
    const help = panel.getByRole('button', { name: 'How this works' });
    await expect(help).not.toBeInViewport();
    await panel.locator('textarea').focus();
    await page.keyboard.press('Tab');
    await expect(help).toBeFocused();
    await expect(help).toBeInViewport();
    const bubble = page.getByRole('tooltip');
    // Long enough for the scroll that focus caused to be reported.
    await page.waitForTimeout(300);
    await expect(bubble).toBeVisible();
    await help.click();
    await expect(bubble).toBeInViewport({ ratio: 1 });
    await page.screenshot({ path: info.outputPath('help.png') });
    // Beside its icon on a wide screen too, not at the far edge of My work.
    await page.setViewportSize({ width: 1920, height: 900 });
    await page.keyboard.press('Escape');
    await expect(bubble).toHaveCount(0);
    await expect(panel).toBeVisible();
    await help.click();
    const [icon, text] = [(await help.boundingBox())!, (await bubble.boundingBox())!];
    expect(text.x - icon.x - icon.width).toBeLessThan(12);
    await page.screenshot({ path: info.outputPath('wide.png') });
    expect(app.issues).toEqual([]);
});
