// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/**
 * The set-up app while its model server is slow, hung or gone: every screen opens
 * and finishes loading within a limit, and a window nobody can see still sends
 * the message it was holding.
 *
 * Real backend and fake Lemonade (`slowFake`); no answer is mocked in the browser. The
 * screens come from the app's own list of settings pages, so a new page is covered
 * the day it is added.
 */

import type { Locator, Page } from '@playwright/test';

import type { MessageKey } from '../src/i18n/registry';
import { SETTINGS_GROUPS, hasOwnPage } from '../src/components/settings/settingsGroups';
import { expect, newChat, openSetUp, pastChecks, stepTitle, test, type Say } from './harness';

/** The longest any screen may take. At 2 s an answer it allows about seven in a row; the slowest page needs four. */
const LIMIT_MS = 15_000;
const SLOW_SECONDS = 2;
const HUNG_SECONDS = 600;

/** Each sidebar page's button and the title it opens on. */
const SIDEBAR: Array<[MessageKey, MessageKey]> = [
    ['sidebar.memory', 'mem.title'],
    ['sidebar.usage', 'usage.title'],
    ['sidebar.schedules', 'schedules.title'],
    ['sidebar.documents', 'docs.title'],
];

/** What is still loading: every spinner and placeholder on show, and any bare "Loading…". */
async function loading(screen: Locator, say: Say): Promise<string[]> {
    if (!(await screen.isVisible())) return [];
    return screen.evaluate((root, words) => {
        const marks = '.spin, [class*="spinner"], [class*="skeleton"], [aria-busy="true"]';
        const shown = (e: Element) => (e as HTMLElement).checkVisibility();
        const where = (e: Element) => `${e.getAttribute('class') ?? e.tagName}: ${(e.parentElement?.textContent ?? '').trim().slice(0, 80)}`;
        return Array.from(root.querySelectorAll('*'))
            .filter((e) => shown(e) && (e.matches(marks) || (e.childElementCount === 0 && words.includes(e.textContent?.trim() ?? ''))))
            .map(where);
    }, [say('settings.loading')]);
}

/** Open each screen and time it; every slow one is named, not just the first. */
class Watch {
    readonly late: string[] = [];
    readonly times: string[] = [];

    constructor(private readonly page: Page, private readonly say: Say) {}

    async screen(name: string, open: () => Promise<void>, screen: Locator, content: Locator, mayLoad = false): Promise<void> {
        const from = Date.now();
        const took = () => ((Date.now() - from) / 1000).toFixed(1);
        await open();
        try {
            await expect(content).toBeVisible({ timeout: LIMIT_MS });
            if (!mayLoad) await expect.poll(() => loading(screen, this.say), { timeout: Math.max(1, LIMIT_MS - (Date.now() - from)), intervals: [100] }).toEqual([]);
            this.times.push(`${name} ${took()} s`);
        } catch {
            const left = await loading(screen, this.say);
            this.late.push(`${name}: not ready after ${took()} s${left.length ? `, still loading [${left.join(' | ')}]` : ', its title never showed'}`);
        }
    }
}

async function openEveryScreen(page: Page, say: Say, shot: (name: string) => Promise<void>, mayLoad = false): Promise<void> {
    const watch = new Watch(page, say);
    await watch.screen('new chat', async () => void (await page.reload()), newChat(page, say), newChat(page, say).getByRole('textbox'), mayLoad);
    await shot('new-chat');
    for (const [button, heading] of SIDEBAR) {
        const title = page.getByRole('heading', { name: say(heading) }).first();
        await watch.screen(button, () => page.getByRole('button', { name: say(button), exact: true }).first().click(), page.locator('body'), title, mayLoad);
        await shot(button.replace('.', '-'));
        await page.keyboard.press('Escape');
        await expect(title).toHaveCount(0);
    }

    const settings = page.getByRole('dialog', { name: say('sidebar.settings') });
    await page.getByRole('button', { name: say('sidebar.settings') }).first().click();
    for (const group of SETTINGS_GROUPS) {
        const tab = () => settings.locator(`.settings-nav [data-section="${group.shown[0]}"]`).click();
        const title = settings.locator('.settings-page-title');
        await watch.screen(`settings/${group.id}`, tab, settings, title.getByText(say(group.label), { exact: true }), mayLoad);
        await shot(`settings-${group.id}`);
        // One row per page of its own; the others only scroll to a setting on it.
        const pages = new Map(group.links.flatMap((g) => g.links).filter((l) => hasOwnPage(l.section) && !l.needs).map((l) => [l.section, l]));
        for (const [section, link] of pages) {
            const row = () => settings.locator(`[data-link="${link.label}"]`).click();
            await watch.screen(`settings/${section}`, row, settings, settings.locator('.settings-back'), mayLoad);
            await shot(`settings-${section}`);
            await tab();
        }
    }
    console.log(watch.times.join('\n'));
    expect(watch.late, `screens over ${LIMIT_MS / 1000} s`).toEqual([]);
}

test('every screen loads in time while the model server is slow to answer', async ({ page, journey, say, shot, open }) => {
    await openSetUp(journey, open, page, say);
    journey.slowFake(SLOW_SECONDS);
    await openEveryScreen(page, say, shot);
});

// Opens only: the pages that ask the server something say "Loading…" until GAIA gives up on it.
test('every screen opens in time while the model server hangs', async ({ page, journey, say, shot, open }) => {
    await openSetUp(journey, open, page, say);
    journey.slowFake(HUNG_SECONDS);
    await openEveryScreen(page, say, shot, true);
});

test('every screen loads in time while no model server runs', async ({ page, journey, say, shot, open }) => {
    await openSetUp(journey, open, page, say);
    await journey.stopFake();
    await openEveryScreen(page, say, shot);
});

test("setup's Customize loads in time while the model server is slow to answer", async ({ page, journey, say, shot, open }) => {
    await journey.startFake();
    await journey.startBackend();
    await open();
    await pastChecks(page, say);
    journey.slowFake(SLOW_SECONDS);
    const watch = new Watch(page, say);
    const setup = page.locator('main.setup');
    await watch.screen('customize', () => page.getByRole('button', { name: say('setup.plan.customize') }).click(), setup, stepTitle(page).getByText(say('setup.models.title'), { exact: true }));
    await shot('customize');
    expect(watch.late, `screens over ${LIMIT_MS / 1000} s`).toEqual([]);
});

// GAIA reloads its own window after a page crash, and the user may have switched away by then.
test('a message waiting for GAIA is sent when the window reloads out of sight', async ({ page, journey, say, shot, open }) => {
    // Playwright cannot cover a window, so the page is told it is hidden, as Chromium tells one that is.
    await page.addInitScript(() => {
        if (!window.localStorage.getItem('e2e-hidden')) return;
        Object.defineProperty(document, 'visibilityState', { get: () => 'hidden' });
        Object.defineProperty(document, 'hidden', { get: () => true });
    });
    await openSetUp(journey, open, page, say);
    // GAIA still starting: the window has yet to hear that it is up, so it holds the message.
    const status = '**/api/system/status*';
    await page.route(status, () => undefined);
    await page.reload();
    await newChat(page, say).getByRole('textbox').fill('Hello');
    await page.keyboard.press('Enter');
    await expect(page.getByText(say('queue.starting')).first()).toBeVisible();
    await shot('waiting');

    await page.evaluate(() => window.localStorage.setItem('e2e-hidden', '1'));
    await page.unroute(status);
    await page.reload();
    expect(await page.evaluate(() => document.visibilityState)).toBe('hidden');
    await expect(page.getByText('Hello from the fake model server').first()).toBeVisible({ timeout: 60_000 });
    await shot('answered');
});
