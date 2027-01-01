// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/**
 * How long each click in the app takes to show its result: every sidebar page,
 * settings page, menu and dialog, a new chat, sending a message, theme and language. Each is done twice, because the first open can cost more
 * than the next. Per interaction:
 *
 * - paint: from the click to the first frame that shows the result
 * - done: until the result stops changing and nothing in it is still loading
 * - busy: main-thread time in tasks over 50 ms
 * - requests: /api calls it made
 *
 * `perf.bench.ts` covers a heavy profile (long chats, 400 chats). Every /api call
 * answers after PERF_API_MS (default 0), so a wait on requests one after another shows.
 *
 *   npm run perf -- interactions
 */

import * as fs from 'node:fs';
import * as path from 'node:path';
import { test, type Page } from '@playwright/test';

import { ANSWER_SESSION, mockApi, useLocale, useTheme } from './fixtures';

const API_MS = Number(process.env.PERF_API_MS ?? 0);
const LABEL = process.env.PERF_LABEL ?? 'run';
const ROUNDS = Number(process.env.PERF_ROUNDS ?? 3);
const OUT_DIR = path.join(import.meta.dirname, 'perf-results');
const QUIET_MS = 700;

interface Interaction {
    name: string;
    /** What the click shows; `text` narrows it when the element is there before. */
    shows: string;
    text?: string;
    /** Get to where the click is possible. */
    before?: (page: Page) => Promise<void>;
    act: (page: Page) => Promise<void>;
    after?: (page: Page) => Promise<void>;
}

const escape = async (page: Page) => { await page.keyboard.press('Escape'); await page.waitForTimeout(250); };
const openSettings = async (page: Page) => { await page.locator('.sb-icon-btn[aria-label^="Settings"]').click(); await page.waitForTimeout(400); };
const openGeneral = async (page: Page) => { await openSettings(page); await page.locator('.settings-nav [data-section="general"]').click(); await page.waitForTimeout(250); };
const openChat = async (page: Page) => { await page.locator('.sb-row-main').first().click(); await page.waitForTimeout(400); };

const nav = (label: string, shows: string): Interaction => ({
    name: `Sidebar: ${label}`, shows,
    before: async (page) => {
        // Bench the destination itself on builds both with and without the disclosure.
        const tools = page.locator('.sb-tools-toggle[aria-expanded="false"]');
        if (['Usage', 'Scheduled', 'Connectors', 'Skills'].includes(label) && await tools.isVisible()) await tools.click();
    },
    act: (page) => page.locator('.sb-nav-item', { hasText: label }).first().click(),
    after: async (page) => { await escape(page); await openChat(page); },
});
const settings = (section: string): Interaction => ({
    name: `Settings: ${section}`, shows: `.settings-nav [data-section="${section}"][aria-current], .settings-nav [data-section="${section}"][aria-selected="true"], .settings-nav [data-section="${section}"].is-active`,
    before: openSettings,
    act: (page) => page.locator(`.settings-nav [data-section="${section}"]`).click(),
    after: escape,
});

let sends = 0;
const INTERACTIONS: Interaction[] = [
    nav('New chat', '.composer-input'),
    nav('Memory', '.memory-dashboard-page'),
    nav('Usage', '.usage-page'),
    nav('Scheduled', '[role="dialog"]'),
    nav('Connectors', '[role="dialog"]'),
    nav('Documents', '[role="dialog"]'),
    nav('Skills', '[role="dialog"]'),
    { name: 'Open settings', shows: '[role="dialog"]', act: (page) => page.locator('.sb-icon-btn[aria-label^="Settings"]').click(), after: escape },
    { name: 'Customize', shows: '.run-mode-card', act: async (page) => {
        await page.locator('.run-mode-customize').click();
        const customize = page.locator('.composer-options button').first();
        if (await customize.isVisible()) await customize.click();
    }, after: escape },
    ...['agent', 'features', 'connectors', 'memory', 'notifications', 'permissions', 'advanced'].map(settings),
    { name: 'Model menu', shows: '.run-mode-menu [role="option"]', act: (page) => page.locator('.run-mode-chip-wrap > button').first().click(), after: escape },
    { name: 'Permission menu', shows: '.composer-chip-permission[aria-expanded="true"]', act: (page) => page.locator('.composer-chip-permission').click(), after: escape },
    { name: 'Attach menu', shows: '.composer-add[aria-expanded="true"]', act: (page) => page.locator('.composer-add').click(), after: escape },
    { name: 'Notifications', shows: '[aria-label="Notifications"][aria-expanded="true"]', act: (page) => page.locator('.sb-icon-btn[aria-label^="Notifications"]').click(), after: escape },
    { name: 'Mobile access', shows: '[role="dialog"]', act: (page) => page.locator('.sb-icon-btn[aria-label="Mobile access"]').click(), after: escape },
    { name: 'Browse files', shows: '[role="dialog"]', act: (page) => page.locator('[aria-label="Browse files on this PC"]').click(), after: escape },
    { name: 'Session panel', shows: '[aria-label="Hide session panel"]', act: (page) => page.locator('.sp-toggle').first().click(), after: async (page) => { await page.locator('[aria-label="Hide session panel"]').first().click(); } },
    { name: 'Expand steps', shows: '.flow-steps-summary[aria-expanded="true"]', act: (page) => page.locator('.flow-steps-summary').first().click(), after: async (page) => { await page.locator('.flow-steps-summary').first().click(); } },
    { name: 'Keyboard shortcuts', shows: '[role="dialog"]', act: (page) => page.keyboard.press('Control+/'), after: escape },
    { name: 'Collapse sidebar', shows: '[aria-label="Expand sidebar"]', act: (page) => page.locator('[aria-label="Collapse sidebar"]').first().click(), after: async (page) => { await page.locator('[aria-label="Expand sidebar"]').first().click(); } },
    { name: 'Theme', shows: 'html[data-theme="dark"]', before: openGeneral, act: (page) => page.getByRole('radio', { name: 'Dark', exact: true }).click(), after: async (page) => { await page.getByRole('radio', { name: 'Light', exact: true }).click(); await escape(page); } },
    { name: 'Language', shows: 'html[lang="de"]', before: async (page) => { await openGeneral(page); await page.locator('#ui-language').focus(); }, act: async (page) => { await page.keyboard.press('Shift'); await page.locator('#ui-language').selectOption('de'); }, after: async (page) => { await page.locator('#ui-language').selectOption('en'); await escape(page); } },
    {
        name: 'Send a message', shows: '.messages-scroll [data-message-id], .messages-scroll', get text() { return `Perf message ${sends}`; },
        before: async (page) => { sends += 1; await page.locator('.composer-input').fill(`Perf message ${sends}`); },
        act: (page) => page.keyboard.press('Enter'),
    },
];

interface Sample { paint: number; done: number; busy: number; requests: number }

/** In the page: note when the click landed, when its result was on screen, and the last change after it. */
function arm([shows, text]: readonly [string, string]): void {
    const w = window as unknown as { __i?: { stop: () => void } };
    w.__i?.stop();
    const s = { t0: 0, paint: 0, change: 0, busy: 0, stop: () => {} };
    const input = (e: Event) => { if (!s.t0) s.t0 = e.timeStamp; };
    window.addEventListener('pointerdown', input, true);
    window.addEventListener('keydown', input, true);
    const seen = () => [...document.querySelectorAll(shows)].some((el) => (el.textContent ?? '').includes(text));
    let raf = 0;
    const tick = () => {
        if (s.t0 && !s.paint && seen()) requestAnimationFrame((t) => { s.paint = t; });
        else if (!s.paint) raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    const mutations = new MutationObserver(() => { if (s.t0) s.change = performance.now(); });
    mutations.observe(document.body, { subtree: true, childList: true, characterData: true });
    const tasks = new PerformanceObserver((list) => {
        for (const e of list.getEntries()) if (s.t0 && e.startTime + e.duration >= s.t0) s.busy += e.duration;
    });
    tasks.observe({ type: 'longtask' });
    s.stop = () => {
        cancelAnimationFrame(raf); mutations.disconnect(); tasks.disconnect();
        window.removeEventListener('pointerdown', input, true); window.removeEventListener('keydown', input, true);
    };
    w.__i = s;
}

async function measure(page: Page, it: Interaction, requests: () => number): Promise<Sample> {
    await it.before?.(page);
    await page.waitForTimeout(500);
    await page.evaluate(arm, [it.shows, it.text ?? ''] as const);
    const sent = requests();
    await it.act(page);
    await page.waitForFunction((quiet) => {
        const s = (window as unknown as { __i: { paint: number; change: number } }).__i;
        const loading = document.querySelector('[role="dialog"] .spin, [role="dialog"] .skeleton, .view-loading');
        return s.paint > 0 && !loading && performance.now() - Math.max(s.change, s.paint) > quiet;
    }, QUIET_MS, { timeout: 20_000 });
    const s = await page.evaluate(() => {
        const i = (window as unknown as { __i: { t0: number; paint: number; change: number; busy: number; stop: () => void } }).__i;
        i.stop();
        return { paint: Math.round(i.paint - i.t0), done: Math.round(Math.max(i.change, i.paint) - i.t0), busy: Math.round(i.busy) };
    });
    const made = requests() - sent;
    await it.after?.(page);
    await page.waitForTimeout(250);
    return { ...s, requests: made };
}

const median = (xs: number[]) => [...xs].sort((a, b) => a - b)[Math.floor(xs.length / 2)];
const medians = (all: Sample[]): Sample => ({
    paint: median(all.map((s) => s.paint)), done: median(all.map((s) => s.done)),
    busy: median(all.map((s) => s.busy)), requests: median(all.map((s) => s.requests)),
});

test('every click, first time and again', async ({ browser }) => {
    test.setTimeout(30 * 60_000);
    const got = new Map<string, { first: Sample[]; again: Sample[] }>();
    for (let round = 0; round < ROUNDS; round++) {
        // A new context each round, so "first" is the first since the app started.
        const context = await browser.newContext({ baseURL: test.info().project.use.baseURL, viewport: { width: 1440, height: 900 }, serviceWorkers: 'block' });
        const page = await context.newPage();
        page.setDefaultTimeout(15_000);
        let sent = 0;
        await mockApi(page);
        await page.route('**/api/**', async (route) => {
            sent += 1;
            if (API_MS) await new Promise((r) => setTimeout(r, API_MS));
            await route.fallback();
        });
        await page.route('**/api/chat/send', (route) => route.fulfill({
            contentType: 'text/event-stream',
            body: ['{"type":"chunk","content":"Done."}', '{"type":"done","content":"Done."}'].map((e) => `data: ${e}\n\n`).join(''),
        }));
        await useTheme(page, 'light');
        await useLocale(page, 'en');
        await page.goto(`/#${ANSWER_SESSION}`);
        await page.locator('.composer-input').waitFor({ timeout: 30_000 });
        await page.waitForTimeout(3000);
        for (const it of INTERACTIONS) {
            const row = got.get(it.name) ?? { first: [], again: [] };
            got.set(it.name, row);
            try {
                row.first.push(await measure(page, it, () => sent));
                row.again.push(await measure(page, it, () => sent));
            } catch (err) {
                console.log(`${it.name}: ${String(err).split('\n')[0]}`);
                await escape(page); await escape(page); await openChat(page);
            }
        }
        await context.close();
    }
    const rows = [...got].filter(([, r]) => r.again.length > 0)
        .map(([name, r]) => ({ name, first: medians(r.first), again: medians(r.again) }))
        .sort((a, b) => b.first.done - a.first.done);
    fs.mkdirSync(OUT_DIR, { recursive: true });
    fs.writeFileSync(path.join(OUT_DIR, `${LABEL}-interactions.json`), JSON.stringify({ label: LABEL, apiMs: API_MS, rounds: ROUNDS, rows }, null, 2));
    console.log('| Interaction | first paint | first done | busy | requests | again paint | again done |');
    for (const { name, first, again } of rows) {
        console.log(`| ${name} | ${first.paint} | ${first.done} | ${first.busy} | ${first.requests} | ${again.paint} | ${again.done} |`);
    }
});
