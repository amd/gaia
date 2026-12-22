import { expect, test, type Page } from '@playwright/test';
import { ANSWER_SESSION, MESSAGES, NOW, SESSIONS, MODEL_LIST, mockApi, runModes, useLocale, useTheme, withConnectors, withMemory, withSettingsPanes } from './fixtures';
import { GROUP_DOCUMENTS, withDocument, withDocumentGroup } from './document-scenes';
import { SETUP_SCENES, withSetup } from './setup-scenes';
const OUT = process.env.SHOT_OUT!;
const TITLES = ['Plan the autumn trail workday', 'Fix the flaky upload test before the release', 'Weekly report', 'Banana bread for eight', 'Order cedar posts for the ridge trail'];
const CHATS = SESSIONS.map((s, i) => ({ ...s, title: i === 0 ? s.title : TITLES[i], icon: [undefined, 'bug', 'chart', 'food', 'cart'][i], unread: i === 1 || i === 4, last_run_status: i === 4 ? 'failed' : 'done' }));
const TABLE = '\n\n## Who does what\n\n| Task | Owner | Due |\n| --- | --- | --- |\n| Order cedar posts | Maya | 3 Oct |\n| Mark the ridge trail | Devon | 10 Oct |\n| Brief the volunteers | Priya | 12 Oct |\n';
async function open(page: Page, theme: 'light' | 'dark', hash = '', before?: (p: Page) => Promise<unknown>) {
    await page.clock.setFixedTime(NOW);
    await mockApi(page);
    await page.route((u) => u.pathname === '/api/sessions', (r) => (r.request().method() === 'GET' ? r.fulfill({ json: { sessions: CHATS, total: CHATS.length } }) : r.fallback()));
    await before?.(page);
    await useTheme(page, theme); await useLocale(page, 'en');
    await page.emulateMedia({ reducedMotion: 'reduce', colorScheme: theme });
    await page.goto(`/${hash}`);
    await page.evaluate(() => document.fonts.ready);
}
function stream(events: unknown[]) {
    const real = window.fetch.bind(window);
    window.fetch = (input, init) => (String(input).includes('/chat/send')
        ? Promise.resolve(new Response(new ReadableStream({ start(c) { for (const e of events) c.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(e)}\n\n`)); } }), { headers: { 'Content-Type': 'text/event-stream' } }))
        : real(input, init));
}
const active = (self: Record<string, unknown> | null) => async (p: Page) => {
    const id = (i: number) => (CHATS[i] as any).id;
    const live: Record<string, unknown> = { [id(1)]: { elapsed_ms: 64000, step: { kind: 'tool', tool: 'read_file', narration: 'Reading file: upload-log.txt', detail: 'upload-log.txt' } }, [id(2)]: { elapsed_ms: 90000, ask: { tool: 'write_file', narration: 'Writing file: report.md' } }, [id(3)]: { elapsed_ms: 4000 } };
    if (self) live[ANSWER_SESSION] = self;
    await p.route('**/api/chat/active', (r) => r.fulfill({ json: { session_ids: Object.keys(live), queued: [id(3)], awaiting_user: { [id(2)]: 'permission', ...((self as any)?.ask ? { [ANSWER_SESSION]: 'permission' } : {}) }, activity: live } }));
};
const collapse = async (page: Page) => { await page.getByRole('button', { name: /Collapse sidebar|Hide sidebar|Close sidebar/ }).first().click(); await page.waitForTimeout(500); };
const steps = ['Read the crew minutes', 'Check the weather for the weekend', 'Write the plan'];
const plan = (s: string[]) => ({ type: 'plan', steps, step_narrations: steps, stage_statuses: s });
const WORK = [plan(['in_progress', 'pending', 'pending']), { type: 'tool_start', tool: 'read_file', narration: 'Reading crew-minutes.md' }, { type: 'tool_end', success: true }, plan(['completed', 'in_progress', 'pending']), { type: 'tool_start', tool: 'fetch_page', narration: 'Reading web page: weather.gov' }];
const ASK = [...WORK.slice(0, 3), { type: 'permission_request', tool: 'write_file', tool_label: 'writing file', confirm_id: 'c1', args: { file_path: 'C:\\Users\\me\\Documents\\reports\\plan.md', content: '# Trail workday\n\n- Meet at 8:00\n- Bring gloves\n' } }];
const F = 'C:\\Users\\me\\Documents\\reports';
const ASK8 = [...WORK.slice(0, 3), { type: 'permission_request', tool: 'write_files', tool_label: 'writing files', confirm_id: 'c1', summary: '8 new files', always_scope: `new files in ${F}`, changes_scope: `changes to files in ${F}`, args: { folder: F, files: ['trail-plan', 'crew-rota', 'supplies', 'safety-brief', 'budget', 'signs', 'volunteers', 'follow-ups'].map((n) => ({ path: `${F}\\${n}.md`, content: `# ${n}\n\n- Meet at 8:00\n` })), _risk_note: "This is outside this chat's folders. Allowing it once covers only what is shown here, and reading it back." } }];
const say = async (page: Page, text: string) => { const b = page.locator('textarea').first(); await b.fill(text); await b.press('Enter'); };
const menu = async (page: Page) => { const m = page.getByRole('button', { name: /Open sidebar/ }); if (await m.isVisible()) await m.click(); };
const nav = (name: string | RegExp) => async (page: Page) => { await menu(page); await page.locator('.sb').getByRole('button', { name }).first().click(); await page.waitForTimeout(600); };
const withTable = async (p: Page) => {
    await withDocumentGroup(p, GROUP_DOCUMENTS);
    await p.route((u) => u.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, async (r) => {
        const paths = GROUP_DOCUMENTS.map(([n]) => 'C:\\Users\\me\\Documents\\' + n);
        const sum = (path: string) => ({ path, name: path.split('\\').pop(), openable: true, change: 'created' });
        await r.fulfill({ json: { ...MESSAGES, messages: (MESSAGES.messages as any[]).map((m) => (m.role === 'assistant' ? { ...m, content: m.content + TABLE, turn_summary: { pages: [], documents: [], sites: [], cost: { kind: 'local' }, files: paths.map(sum) } } : m)) } });
    });
};
const settings = (label: string, link?: string) => async (page: Page) => {
    await menu(page);
    await page.locator('.sb').getByRole('button', { name: 'Settings', exact: true }).click();
    const d = page.getByRole('dialog'); await expect(d).toBeVisible(); await page.waitForTimeout(300);
    const b = d.locator('.settings-nav button').filter({ hasText: new RegExp(`^${label}`) }).first();
    if (await d.locator('.settings-back').isVisible().catch(() => false)) await d.locator('.settings-back').click();
    await b.click(); await page.waitForTimeout(500);
    if (link) { await d.locator('[data-link]').filter({ hasText: link }).first().click(); }
    await page.waitForTimeout(700);
};
const models = async (p: Page) => { await withSettingsPanes(p); };
type S = [string, string, ((p: Page) => Promise<unknown>) | undefined, (p: Page) => Promise<unknown>];
const A = `#${ANSWER_SESSION}`;
const NEW = process.env.SHOT_NEW === '1';
const SC: S[] = [
    ['start', '', undefined, async (p) => { await p.waitForTimeout(500); }],
    ['working', A, (p) => p.addInitScript(stream, WORK), async (p) => { await say(p, 'Plan the workday'); await p.waitForTimeout(900); }],
    ['states-working', A, async (p) => { await active({ elapsed_ms: 12000, step: { kind: 'tool', tool: 'fetch_page', narration: 'Reading web page: weather.gov' } })(p); await p.addInitScript(stream, WORK); }, async (p) => { await say(p, 'Plan the workday'); await p.waitForTimeout(1500); }],
    ['states-waiting', A, async (p) => { await active({ elapsed_ms: 12000, ask: { tool: 'write_file', narration: 'Writing file: plan.md' } })(p); await p.addInitScript(stream, NEW ? ASK8 : ASK); }, async (p) => { await say(p, 'Plan the workday'); await p.waitForTimeout(1500); }],
    ['states-collapsed', A, async (p) => { await active({ elapsed_ms: 12000 })(p); await p.addInitScript(stream, WORK); }, async (p) => { await say(p, 'Plan the workday'); if (!(await p.getByRole('button', { name: /Open sidebar/ }).isVisible())) await collapse(p); await p.waitForTimeout(1200); }],
    ['states-list', '', active(null), async (p) => { await menu(p); await p.waitForTimeout(1500); }],
    ['permission', A, (p) => p.addInitScript(stream, NEW ? ASK8 : ASK), async (p) => { await say(p, 'Plan the workday'); await p.waitForTimeout(900); }],
    ['answer', A, withTable, async (p) => { await p.waitForTimeout(900); }],
    ['documents', '', undefined, nav('Documents')],
    ['memory', '', (p) => withMemory(p, {}), nav(/Memory/)],
    ['usage', '', undefined, nav('Usage')],
    ['scheduled', '', undefined, nav('Scheduled')],
    ['connectors', '', (p) => withConnectors(p), nav('Connectors')],
    ...(NEW ? ['General', 'Models', 'Abilities', 'Connect', 'Memory', 'Notifications', 'Safety', 'Advanced'] : ['General', 'Model provider', 'Agent', 'Features', 'Connectors', 'Memory', 'Notifications', 'Permissions', 'Advanced'])
        .map((l): S => [`settings-${l.toLowerCase().replace(/ /g, '-')}`, '', models, settings(l)]),
    ...(NEW ? [['settings-model-provider', '', models, settings('Models', 'Model provider')] as S] : []),
];
for (const theme of ['light', 'dark'] as const) for (const width of [1440, 390]) {
    for (const [name, hash, before, go] of SC) test(`${name} ${theme} ${width}`, async ({ page }) => {
        await page.setViewportSize({ width, height: width === 390 ? 844 : 900 });
        await open(page, theme, hash, before); await go(page);
        await page.screenshot({ path: `${OUT}/${name}-${width}-${theme}.png`, animations: 'disabled', caret: 'hide' });
    });
    for (const s of SETUP_SCENES.filter((x) => ['check-found', 'plan', 'download-running', 'test-running', 'ready'].includes(x.name))) test(`setup-${s.name} ${theme} ${width}`, async ({ page }) => {
        await page.setViewportSize({ width, height: width === 390 ? 844 : 900 });
        await page.emulateMedia({ reducedMotion: 'reduce', colorScheme: theme }); await page.clock.setFixedTime(NOW); await mockApi(page);
        await withSetup(page, s.answers); await useTheme(page, theme); await useLocale(page, 'en'); await page.goto('/'); await s.reach(page); await page.waitForTimeout(400);
        await page.screenshot({ path: `${OUT}/setup-${s.name}-${width}-${theme}.png`, animations: 'disabled' });
    });
}
