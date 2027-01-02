// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/**
 * Layout rules for a right-to-left language, checked on the real DOM, and the
 * same rules in English, where an Arabic name must not flip its row.
 *
 * These read geometry, not pixels, so they need no baseline and run on any OS.
 * A pass doesn't replace looking at the screen: see the `reviewing-agent-ui` skill.
 *
 *   npm run test:rtl
 */

import { readFileSync } from 'node:fs';

import { expect, test, type Locator, type Page } from '@playwright/test';

import { ANSWER_SESSION, AUTOMATIONS, CHAT_CONTEXT_FIT, CHAT_PERFORMANCE, DEVICE_STATES, DISCORD_STATES, MESSAGES, MODEL_LIST, MODEL_THINKING, NOW, RESOURCES, SESSIONS, SETTINGS, SYSTEM_STATUS, TOOL_STATUS, USAGE_REPORT, holdOnToolStatus, mockApi, shownText, useLocale, useTheme, withAutomations, withConnectors, withCrashedBackend, withDesktopBridges, withDevices, withDiscord, withMemory, withModelPage, runModes, withSettingsPanes, withoutFlagship, answersLike, withAgentPrograms, withResourceStrip, harness, withHarness, AUTO_LIGHT_16GB, AGENT_DOWNLOADING, AGENT_DOWNLOAD_FAILED, type AgentProgramsAnswers, type MemoryState } from './fixtures';
import { ARABIC_DOCUMENT_TEXT, DOCUMENT_PATH, DOCUMENT_TEXT, GROUP_DOCUMENTS, WRAPPED_DOCUMENT_TEXT, declineDraft, holdOnDraft, withDocument, withDocumentGroup } from './document-scenes';
import { ENGINE_FAILED, NARROW_SCENES, PLAN_COLD, SETUP_SCENES, scene, withSetup } from './setup-scenes';
import { CHAT_ICONS, type ChatIconName } from '../src/utils/chatIcons';
import * as R from './reading-scenes';
import { SETTINGS_GROUPS, groupOf, hasOwnPage } from '../src/components/settings/settingsGroups';
import { stripIsolates, translateBare } from '../src/i18n/registry';
import type { SettingsSection } from '../src/stores/chatStore';

test.use({ viewport: { width: 1400, height: 900 } });

/** Arabic names in the session panel's Environment list. */
const ARABIC_FOLDER = '/home/you/projects/تقارير';
const ARABIC_FILE = '/home/you/projects/gaia/ملاحظات الاجتماع.md';

async function withArabicEnvironment(page: Page): Promise<void> {
    await page.route(`**/api/sessions/${ANSWER_SESSION}/environment`, (route) =>
        route.fulfill({
            json: {
                session_id: ANSWER_SESSION,
                folders: [
                    { path: '/home/you/projects/gaia', kind: 'folder', source: 'working_folder', removable: false },
                    { path: ARABIC_FOLDER, kind: 'folder', source: 'added', removable: true },
                    { path: ARABIC_FILE, kind: 'file', source: 'approved', removable: true },
                ],
                removed: [], internet: true, enforced: true,
            },
        }),
    );
}

/** The model server is reported up but still can't embed, so the auto-retry leaves the row waiting. */
async function failReindex(page: Page): Promise<void> {
    await page.route('**/api/documents/*/reindex', (route) =>
        route.fulfill({ status: 500, json: { detail: 'Reindex failed; see server logs for details' } }));
}

/** Open a Settings section as a person does: its group in the menu, then its row where it has a page of its own. */
async function openSection(dialog: Locator, section: SettingsSection): Promise<void> {
    const home = dialog.locator(`.settings-nav [data-section="${groupOf(section).shown[0]}"]`);
    const back = dialog.locator('.settings-back');
    await expect(home.or(back).first()).toBeVisible();
    while (!(await home.isVisible())) await back.click();
    await home.click();
    if (hasOwnPage(section)) {
        const rows = SETTINGS_GROUPS.flatMap((g) => g.links).flatMap((g) => g.links).filter((l) => l.section === section);
        await dialog.locator(`[data-link="${(rows.find((l) => !l.target) ?? rows[0]).label}"]`).click();
    }
    // The page's title is there at once; its sections load after it.
    await expect(dialog.locator(`[data-pane="${section}"] .settings-pane`)).toBeVisible();
    if (!hasOwnPage(section) && section !== groupOf(section).shown[0]) await dialog.locator(`[data-pane="${section}"]`).scrollIntoViewIfNeeded();
}

/** The heading of the page that is open: its group's, or its section's where it has a page to itself. */
const PAGE_TITLE = '.settings-page-title, .settings-page.is-own .settings-pane-title';

let unhandled: string[] = [];

/** A 501 from mockApi that reached the screen; the screen shows a fixture gap, not the app. */
async function expectNoFixtureGap(page: Page): Promise<void> {
    await expect(page.locator('body'), 'a screen shows a missing fixture').not.toContainText('no fixture for');
}

test.afterEach(async ({ page }) => {
    const seen = unhandled;
    unhandled = [];
    expect(seen, 'add a fixture to visual/fixtures.ts ROUTES for each call').toEqual([]);
    await expectNoFixtureGap(page);
});

type BeforeOpen = (page: Page) => Promise<void> | ReturnType<Page['route']>;

async function open(page: Page, hash = '', locale = 'ar', before?: BeforeOpen, theme: 'light' | 'dark' = 'light'): Promise<void> {
    await page.clock.setFixedTime(NOW);
    unhandled = await mockApi(page);
    await before?.(page);
    await useTheme(page, theme);
    await useLocale(page, locale);
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.goto(`/${hash}`);
    await page.evaluate(() => document.fonts.ready);
}

/** Opens the sidebar where the window is too narrow to keep it open. */
async function showSidebar(page: Page): Promise<void> {
    // isVisible doesn't wait, so on a busy PC it could answer before the app was drawn.
    await page.locator('.sb').waitFor({ state: 'attached' });
    const opener = page.locator('.sidebar-toggle');
    if (await opener.isVisible()) await opener.click();
}

for (const [locale, width] of [['en', 1366], ['ar', 1024], ['en', 390]] as const) {
    test(`a browser request waits in the right chat while a new draft stays editable (${locale}, ${width}px)`, async ({ page }) => {
        await page.setViewportSize({ width, height: width < 500 ? 680 : 768 });
        let release!: () => void;
        const waiting = new Promise<void>((resolve) => { release = resolve; });
        let creating = false;
        await open(page, '', locale, async (p) => {
            await withBrowserPane(p);
            await p.route('**/api/sessions', async (route) => {
                if (route.request().method() !== 'POST') return route.fallback();
                creating = true;
                await waiting;
                await route.fulfill({ json: { ...SESSIONS[0], id: 'pending-page', title: 'Review the checkout page', message_count: 0 } });
            });
            await p.route('**/api/chat/permissions/pending-page', (route) =>
                route.fulfill({ json: { session_id: 'pending-page', mode: 'ask', grants: [] } }));
        }, width === 1366 ? 'dark' : 'light');
        const box = page.locator('.new-chat .composer-input');
        await box.fill('/browser Review the checkout page');
        await page.locator('.composer-send').click();
        await expect.poll(() => creating).toBe(true);
        await page.keyboard.press('Control+Shift+o');
        await expect(page.locator('.new-chat .composer-chip-permission')).toBeEnabled();
        const draft = locale === 'ar' ? 'خطط لرحلة قصيرة' : 'Help me plan a weekend away';
        await box.fill(draft);
        release();
        const notice = page.locator('.page-return[role="status"]');
        await expect(notice).toBeVisible();
        await expect(box).toBeFocused();
        await expect(box).toHaveValue(draft);
        if (width === 1366) {
            // Centered and narrower than the chat column, with the card's own entrance off (Presence supplies the one).
            const card = await notice.boundingBox();
            const column = await page.locator('.main-content').boundingBox();
            expect(card!.width).toBeLessThan(column!.width - 40);
            expect(Math.abs(card!.x + card!.width / 2 - (column!.x + column!.width / 2))).toBeLessThanOrEqual(2);
            expect(await notice.evaluate((el) => getComputedStyle(el).animationName)).toBe('none');
            await shot(page, 'page-return-desktop');
        }
        await expect(notice.locator('.link-btn')).toBeInViewport({ ratio: 1 });
        await expect(notice.locator('.app-notice-close')).toBeInViewport({ ratio: 1 });
        if (width < 500) await page.locator('.sidebar-toggle').click({ trial: true });
        expect(await page.evaluate(() => localStorage.getItem('gaia-chat-message-queues') ?? '')).not.toContain('Review the checkout page');
        // The closed mobile sidebar lives off screen.
        expect((await audit(page)).filter((p) => width > 480 || /page-return|notice|composer|scrolls sideways/.test(p))).toEqual([]);
        await notice.locator('.app-notice-close').click();
        await expect(notice).toHaveCount(0);
        await expect(box).toHaveValue(draft);
    });
}

for (const locale of ['en', 'ar']) {
    test(`Full access belongs to the first chat even when it opens late (${locale})`, async ({ page }) => {
        let release!: () => void;
        const waiting = new Promise<void>((resolve) => { release = resolve; });
        const modes: unknown[] = [];
        let requests = 0;
        await open(page, '', locale, async (p) => {
            await p.route('**/api/sessions', async (route) => {
                if (route.request().method() !== 'POST') return route.fallback();
                requests++;
                await waiting;
                await route.fulfill({ json: { ...SESSIONS[0], id: 'pending-first', title: 'Earlier work', message_count: 0 } });
            });
            await p.route('**/api/chat/permissions/pending-first', async (route) => {
                if (route.request().method() === 'PUT') modes.push(route.request().postDataJSON());
                await route.fulfill({ json: { session_id: 'pending-first', mode: 'full_access', grants: [] } });
            });
        });
        const box = page.locator('.new-chat .composer-input');
        const chip = page.locator('.new-chat .composer-chip-permission');
        const ask = locale === 'ar' ? 'اسأل' : 'Ask';
        await expect(chip).toContainText(ask);
        await chip.click();
        const menu = page.locator('.permission-mode-popover');
        await menu.locator('.popover-item').last().click();
        await menu.locator('[role="alert"] button').click();
        await expect(chip).toHaveClass(/is-warning/);
        await box.fill('Review my documents');
        await page.locator('.composer-send').click();
        await expect.poll(() => requests).toBe(1);
        await expect(chip).toBeDisabled();
        await page.locator('.sb-actions .sb-nav-item').first().click();
        await expect(box).toHaveValue('');
        await expect(chip).toBeEnabled();
        await expect(chip).toContainText(ask);
        await expect(chip).not.toHaveClass(/is-warning/);
        await box.fill('Plan a day trip');
        release();
        await expect.poll(() => modes).toEqual([{ mode: 'full_access' }]);
        await expect(page.locator('.sb-row-main').filter({ hasText: 'Earlier work' })).toBeVisible();
        await expect(chip).toContainText(ask);
        await expect(box).toHaveValue('Plan a day trip');
        expect(requests).toBe(1);
        expect(await audit(page)).toEqual([]);
    });

    test(`a restored question stays offline through a restart (${locale})`, async ({ page }) => {
        let finish!: () => void;
        const held = new Promise<void>((resolve) => { finish = resolve; });
        let requests = 0;
        await open(page, '', locale, async (p) => {
            await p.route('**/api/sessions', async (route) => {
                if (route.request().method() !== 'POST') return route.fallback();
                requests++;
                await held;
                await route.fulfill({ status: 503, json: { detail: 'Unavailable' } });
            });
        });
        const earlier = 'Use the local figures';
        const box = page.locator('.new-chat .composer-input');
        const chip = page.locator('.composer-chip-internet');
        const recovery = page.locator('.new-chat-unsent');
        const toggle = recovery.locator('button[aria-expanded]');
        const arrow = toggle.locator('svg.lucide-chevron-right');
        // The first column maps the chevron's rightward axis to screen coordinates.
        const direction = () => arrow.evaluate((svg: SVGSVGElement) => {
            const m = svg.getScreenCTM();
            if (!m) return null;
            if (Math.abs(m.a) < 0.001) return m.b > 0 ? 'down' : 'up';
            if (Math.abs(m.b) < 0.001) return m.a < 0 ? 'left' : 'right';
            return 'diagonal';
        });
        await box.fill(earlier);
        await page.locator('.composer-add').click();
        await page.locator('[data-add="internet"]').click();
        await expect(chip).toBeVisible();
        await page.locator('.composer-send').click();
        await expect.poll(() => requests).toBe(1);
        await page.locator('.sb-actions .sb-nav-item').first().click();
        await expect(chip).toHaveCount(0);
        finish();
        for (const draft of [earlier, earlier + ' only']) {
            await expect(recovery).toBeVisible();
            expect(await audit(page)).toEqual([]);
            await expect(box).toHaveValue('');
            await expect(arrow).toBeVisible();
            await expect.poll(direction).toBe(locale === 'ar' ? 'left' : 'right');
            await toggle.click();
            await expect(recovery.locator('blockquote')).toHaveText(draft);
            await expect.poll(direction).toBe('down');
            await recovery.locator('.link-btn').first().click();
            await expect(box).toHaveValue(draft);
            await expect(chip).toBeVisible();
            await expect(recovery).toHaveCount(0);
            expect(requests).toBe(1);
            if (draft === earlier) {
                await box.fill(earlier + ' only');
                await page.reload();
            }
        }
        await box.fill('');
        await page.reload();
        await expect(box).toHaveValue('');
        await expect(recovery).toHaveCount(0);
    });

    test(`a delayed private send failure leaves the next draft alone (${locale})`, async ({ page }) => {
        let release!: () => void;
        const waiting = new Promise<void>((resolve) => { release = resolve; });
        let requests = 0;
        await open(page, '', locale, async (p) => {
            await p.route('**/api/sessions', async (route) => {
                if (route.request().method() !== 'POST') return route.fallback();
                requests++;
                await waiting;
                await route.fulfill({ status: 503, json: { detail: 'Service unavailable' } });
            });
        });
        const box = page.locator('.composer-input');
        const privateChip = page.locator('.composer-chip-memory.is-on');
        const earlier = 'Review my offer letter';
        const later = 'Plan a day trip';
        await box.fill(earlier);
        await page.locator('.composer-chip-memory').first().click();
        await page.locator('.popover-item[aria-pressed="false"]').click();
        await expect(privateChip).toBeVisible();
        await page.locator('.composer-send').click();
        await expect.poll(() => requests).toBe(1);
        await page.locator('.sb-row-main').filter({ hasText: SESSIONS[0].title }).first().click();
        await expect(page.locator('.task-header-private')).toBeVisible();
        await page.locator('.sb-actions .sb-nav-item').first().click();
        await expect(page.locator('.new-chat .composer-input')).toBeVisible();
        await expect(privateChip).toHaveCount(0);
        await box.fill(later);
        release();
        const recovery = page.locator('.new-chat-unsent');
        const restore = recovery.locator('.link-btn').first();
        await expect(recovery).toBeVisible();
        await expect(page.locator('body')).not.toContainText(earlier);
        await expect(box).toHaveValue(later);
        await recovery.locator('button').first().click();
        await expect(recovery.locator('blockquote')).toHaveText(earlier);
        await expect(restore).toBeDisabled();
        await box.fill('');
        await restore.click();
        await expect(privateChip).toBeVisible();
        await expect(box).toHaveValue(earlier);
        await expect(box).toBeFocused();
        await expect(recovery).toHaveCount(0);
        expect(await page.evaluate(() => JSON.stringify(localStorage))).not.toContain(earlier);
        expect(requests).toBe(1);
        expect(await audit(page)).toEqual([]);
    });

    test(`an unsent draft survives Private and a chat switch (${locale})`, async ({ page }) => {
        let privateChat = false;
        await open(page, '#' + ANSWER_SESSION, locale, async (p) => {
            await p.route(`**/api/sessions/${ANSWER_SESSION}/private`, (route) => {
                privateChat = !privateChat;
                return route.fulfill({ json: { ...SESSIONS[0], private: privateChat } });
            });
        });
        const draft = page.locator('.composer-input');
        const saved = () => page.evaluate((id) => localStorage.getItem('gaia:draft:chat:' + id), ANSWER_SESSION);
        const toggle = page.locator('.task-header-private');
        await draft.fill('Summarize the meeting');
        await expect.poll(saved).toBe('Summarize the meeting');
        await toggle.click();
        await expect(toggle).toHaveAttribute('data-private', 'true');
        await expect(draft).toHaveValue('Summarize the meeting');
        await expect.poll(saved).toBeNull();
        await draft.fill('Summarize the meeting in Arabic');
        await page.locator('.sb-actions .sb-nav-item').first().click();
        const row = page.locator('.sb-row-main').filter({ has: page.locator('.sb-draft') });
        await expect(row).toHaveCount(1);
        await expect(row).not.toContainText('Summarize the meeting');
        await expect(row.locator('.sb-draft')).toBeInViewport({ ratio: 1 });
        await row.click();
        await expect(draft).toBeFocused();
        await page.keyboard.type(' please');
        await expect(draft).toHaveValue('Summarize the meeting in Arabic please');
        await toggle.click();
        await expect(toggle).not.toHaveAttribute('data-private', 'true');
        await expect(draft).toHaveValue('Summarize the meeting in Arabic please');
        await expect.poll(saved).toBeNull();
        await draft.fill('');
        await draft.fill('An ordinary follow-up');
        await expect.poll(saved).toBe('An ordinary follow-up');
        expect(await audit(page)).toEqual([]);
    });
}

for (const [width, height] of [[790, 415], [1280, 432]]) {
    test(`opening More tools reveals its first actions in a short window (${width}px)`, async ({ page }) => {
        await page.setViewportSize({ width, height });
        await open(page, '', 'en');
        const toggle = page.locator('.sb-tools-toggle');
        await toggle.click();
        await expect(toggle).toBeInViewport({ ratio: 1 });
        await expect(page.locator('.sb [data-destination="usage"]')).toBeInViewport({ ratio: 1 });
        await toggle.click();
        await expect(page.locator('.sb-actions .sb-nav-item').first()).toBeInViewport({ ratio: 1 });
    });
}

test('quick tour from setup wins over a previously open chat', async ({ page }) => {
    const ready = scene('ready');
    await page.addInitScript((id) => localStorage.setItem('gaia:last-session', id), ANSWER_SESSION);
    await open(page, `#${ANSWER_SESSION}`, 'en', async (p) => {
        await withSetup(p, ready.answers);
        await p.route('**/api/providers/select', (route) => route.fulfill({
            json: { provider: 'local', model: 'Gemma-4-E4B-it-GGUF', label: 'Gemma-4-E4B-it-GGUF · local', remote: false, is_default: true },
        }));
    });
    await ready.reach(page);
    await page.getByRole('button', { name: 'Quick tour' }).click();
    await expect(page.locator('.quick-tour')).toBeVisible();
    await expect(page.locator('.new-chat .composer-input')).toHaveValue('');
    expect(await page.evaluate(() => location.hash)).toBe('');
    await page.keyboard.press('Escape');
    await expect(page.locator('.composer-input')).toBeFocused();
});

for (const locale of ['en', 'de', 'es-419', 'pt-BR', 'ar']) {
    test(`quick tour keeps the draft and controls reachable (${locale})`, async ({ page }) => {
        await open(page, '', locale);
        const box = page.locator('.new-chat .composer-input');
        await page.locator('.tour-open').click();
        const tour = page.locator('.quick-tour');
        await tour.locator('.link-btn').click();
        const draft = await box.inputValue();
        expect(draft.length).toBeGreaterThan(10);
        for (const stop of ['files', 'privacy', 'tools']) {
            await expect(page.locator('.new-chat')).toHaveAttribute('data-tour', stop);
            expect(await audit(page)).toEqual([]);
            await tour.locator('.tour-next').click();
        }
        await expect(box).toBeFocused();
        await expect(box).toHaveValue(draft);
        await page.locator('.run-mode-customize').click();
        const options = page.locator('.composer-options');
        await expect(options.locator('button')).toHaveCount(4);
        await expect(options).toHaveClass(/popover-below/);
        expect(await audit(page)).toEqual([]);
        await page.keyboard.press('Escape');
        await expect(page.locator('.run-mode-customize')).toBeFocused();
        await page.locator('.sb-tools-toggle').click();
        await expect(page.locator('.sb [data-destination="skills"]')).toBeVisible();
        expect(await audit(page)).toEqual([]);
    });
}

for (const locale of ['en', 'ar']) {
    test(`Advanced opens the shortcuts and returns to the same draft (${locale})`, async ({ page }) => {
        await open(page, '', locale, withSettingsPanes);
        const draft = page.locator('.composer-input');
        await draft.fill('Keep this text');
        const advanced = page.locator('.run-mode-customize');
        await advanced.click();
        const choices = page.locator('.composer-options button');
        await expect(choices.first()).toBeFocused();
        await page.keyboard.press('End');
        await expect(choices.last()).toBeFocused();
        await page.keyboard.press('ArrowUp');
        await expect(choices.nth(2)).toBeFocused();
        await page.keyboard.press('Enter');
        const shortcuts = page.locator('details[data-settings-target="shortcuts"]');
        await expect(shortcuts).toHaveAttribute('open', '');
        await expect(shortcuts.locator('summary')).toBeInViewport();
        await page.keyboard.press('Escape');
        await expect(advanced).toBeFocused();
        await expect(draft).toHaveValue('Keep this text');
    });
}

for (const [width, height] of [[360, 510], [820, 424], [1024, 640]]) {
    test(`quick tour leaves room for the greeting at ${width}x${height}`, async ({ page }) => {
        await page.setViewportSize({ width, height });
        await open(page, '', 'en', undefined, 'dark');
        await page.locator('.tour-open').click();
        await expect(page.locator('.tour-next')).toBeInViewport({ ratio: 1 });
        await expect(page.locator('.start-eyes')).toBeInViewport({ ratio: 1 });
        await expect(page.locator('.composer-input')).toBeInViewport({ ratio: 1 });
        // The phone's closed sidebar lives off screen. Check the visible controls.
        await expect(page.locator('.tour-close')).toBeInViewport({ ratio: 1 });
        expect((await audit(page)).filter((p) => width > 480 || /tour-|new-chat|composer|scrolls sideways/.test(p))).toEqual([]);
    });
}

/** Every rule break on the page, as readable lines. */
// A cut text's fade follows a scroll timeline, which picks up new text on the next frame.
const nextFrames = (page: Page) =>
    page.evaluate(() => new Promise<void>((done) => requestAnimationFrame(() => requestAnimationFrame(() => done()))));

// At phone width the button stays above the chat header, and only an overlapping menu can cover it.
async function expectMenuAboveSidebarButton(menu: Locator) {
    await expect.poll(() => menu.evaluate((el) => {
        const toggle = document.querySelector('.sidebar-toggle');
        if (!toggle) return 'missing sidebar button';
        const b = toggle.getBoundingClientRect();
        const m = el.getBoundingClientRect();
        const x = (b.left + b.right) / 2;
        const y = (b.top + b.bottom) / 2;
        if (x < m.left || x > m.right || y < m.top || y > m.bottom) {
            if (!toggle.contains(document.elementFromPoint(x, y))) return 'sidebar button is hidden';
        }
        // Probe the overlap even when it only covers part of the button.
        const left = Math.max(b.left, m.left);
        const right = Math.min(b.right, m.right);
        const top = Math.max(b.top, m.top);
        const bottom = Math.min(b.bottom, m.bottom);
        if (right - left > 12 && bottom - top > 12
            && !el.contains(document.elementFromPoint((left + right) / 2, (top + bottom) / 2))) {
            return 'sidebar button covers the menu';
        }
        return 'clear';
    })).toBe('clear');
}

/** Gives a cut title's fade a second to appear: a busy browser starts it a few frames late. */
const audit = async (page: Page): Promise<string[]> => {
    let problems = await auditOnce(page);
    for (let n = 0; n < 10 && problems.some((p) => p.startsWith('cut off with no fade')); n++) {
        await page.waitForTimeout(100);
        problems = await auditOnce(page);
    }
    return problems;
};

const auditOnce = async (page: Page): Promise<string[]> => {
    await nextFrames(page);
    // A state that just landed (a fetch resolving) is mid-transition, and an inherited
    // colour starts a second one on the child; audit where they all end.
    // Bounded by time, not frames: a page still loading on a busy CI runner starts a few in a row.
    await page.evaluate(async () => {
        const deadline = performance.now() + 3_000;
        // A transition in an off-screen content-visibility row waits until it scrolls into view.
        const shown = (a: Animation) => {
            const el = (a.effect as KeyframeEffect | null)?.target;
            return !el || el.checkVisibility({ contentVisibilityAuto: true });
        };
        const running = () => document.getAnimations().filter((a) => a instanceof CSSTransition && shown(a));
        while (performance.now() < deadline) {
            const moving = running();
            if (!moving.length) return;
            await Promise.all(moving.map((a) => a.finished.catch(() => undefined)));
            await new Promise((done) => requestAnimationFrame(done));
        }
        const moving = running();
        if (!moving.length) return;
        const names = moving.map((a) => {
            const el = (a.effect as KeyframeEffect | null)?.target;
            return `${el?.tagName.toLowerCase()}.${el?.className} ${(a as CSSTransition).transitionProperty}`;
        });
        throw new Error(`audit: CSS transitions still starting after 3 s: ${names.join(', ')}`);
    });
    return page.evaluate(() => {
        const problems: string[] = [];
        const label = (el: Element) =>
            `<${el.tagName.toLowerCase()} class="${String(el.className).slice(0, 40)}"> "${(el.textContent ?? '').trim().slice(0, 40)}"`;
        const shown = (el: Element) => {
            // Announced-only setup guidance is intentionally clipped from the visual layout.
            if (el.closest('.setup-a11y-alert')) return false;
            const box = el.getBoundingClientRect();
            return box.width > 0 && box.height > 0 && el.checkVisibility();
        };
        // A row that scrolls sideways by design, like the setup rail on a phone.
        const inSideScroller = (el: Element) => {
            for (let at = el.parentElement; at && at !== document.body; at = at.parentElement) {
                if (['auto', 'scroll'].includes(getComputedStyle(at).overflowX) && at.scrollWidth > at.clientWidth) return true;
            }
            return false;
        };
        const latin = /[A-Za-z]/;
        const arabic = /[\u0600-\u06ff]/;

        if (document.documentElement.scrollWidth > innerWidth) problems.push('the page scrolls sideways');

        // An <option> holds plain text, so the English hint in brackets can't be
        // styled quietly there and its brackets scramble in rtl; use t.bare.
        // Language pickers (options tagged with lang) name each language in English on purpose.
        for (const option of document.querySelectorAll('option:not([lang])')) {
            const text = option.textContent ?? '';
            if (arabic.test(text) && /\([^)]*[A-Za-z]{3,}[^)]*\)/.test(text)) {
                problems.push(`an <option> carries the English hint: "${text.trim().slice(0, 50)}"`);
            }
        }

        // Something that opens over the page has to be on top of it; only another such layer may cover it.
        const floating = '.popover, .info-bubble, .modal, [role="menu"], [role="listbox"], [role="dialog"], [role="alertdialog"], [role="tooltip"]';
        for (const el of document.querySelectorAll<HTMLElement>(floating)) {
            const style = getComputedStyle(el);
            if (!shown(el) || !['absolute', 'fixed'].includes(style.position) || style.pointerEvents === 'none' || style.opacity === '0') continue;
            const box = el.getBoundingClientRect();
            const hidden = [box.left + 10, (box.left + box.right) / 2, box.right - 10].flatMap((x) => [box.top + 10, (box.top + box.bottom) / 2, box.bottom - 10].map((y) => document.elementFromPoint(x, y)))
                .find((top) => top && !el.contains(top) && !top.contains(el) && !top.closest(floating));
            if (hidden) problems.push(`opens behind ${label(hidden)}: ${label(el)}`);
        }

        for (const el of document.querySelectorAll('body *')) {
            if (!shown(el)) continue;
            const box = el.getBoundingClientRect();
            const style = getComputedStyle(el);
            // Screen-reader-only text is clipped to 1px, so its unwrapped overflow is never seen;
            // xterm parks its input box and font ruler off screen the same way.
            const srOnly = el.closest('.visually-hidden, .xterm-helpers');
            if ((box.right > innerWidth + 1 || box.left < -1) && style.position !== 'fixed' && !el.closest('svg') && !srOnly && !inSideScroller(el)) {
                problems.push(`off screen: ${label(el)}`);
            }

            // A flex row can squeeze an icon to a speck when its neighbours are long.
            if (el.tagName.toLowerCase() === 'svg' && box.width < 8 && el.closest('.composer-attachment')) {
                problems.push(`icon squeezed to ${box.width.toFixed(1)}px: ${label(el.parentElement!)}`);
            }

            // A clamped block puts its "…" at the end of its own direction, so that must be its words' direction.
            if (style.getPropertyValue('-webkit-line-clamp') !== 'none' && el.scrollHeight > el.clientHeight + 1) {
                const first = (el.textContent ?? '').match(/[A-Za-z؀-ۿ]/)?.[0];
                const want = first && (arabic.test(first) ? 'rtl' : 'ltr');
                if (want && style.direction !== want) problems.push(`clamped ${want} text is cut at the wrong end: ${label(el)}`);
                // Aligned to its end, the last line's "…" lands past the edge and is clipped: "preparation a."
                const toEnd = style.textAlign === 'end' || style.textAlign === (style.direction === 'rtl' ? 'left' : 'right');
                if (toEnd) problems.push(`clamped text aligned to its end hides its "…": ${label(el)}`);
                // A fade down the block is taller than one line, so a one-line clamp would dim all of it.
                const mask = style.maskImage || style.getPropertyValue('-webkit-mask-image');
                const oneLine = el.clientHeight < 2 * (parseFloat(style.lineHeight) || parseFloat(style.fontSize) * 1.2);
                if (oneLine && mask !== 'none' && !/to (left|right)/.test(mask)) problems.push(`one-line clamp faded top to bottom: ${label(el)}`);
            }

            const text = el.textContent?.trim() ?? '';
            if (el.querySelector(':scope > :not(i18n-label)') || !text) continue;

            // Cut text fades out at its end; a "…" is the old look, and a hard cut hides that more exists.
            const faded = (style.maskImage || style.getPropertyValue('-webkit-mask-image')) !== 'none';
            const cut = !srOnly && box.width > 2 && style.whiteSpace === 'nowrap' && style.overflowX === 'hidden'
                && el.scrollWidth > el.clientWidth + 1;
            if (style.textOverflow === 'ellipsis') problems.push(`ends in "…" instead of fading: ${label(el)}`);
            else if (cut && !faded) problems.push(`cut off with no fade: ${label(el)}`);

            // A long name that shrinks to nothing tells the reader nothing.
            if (cut && box.width < 40) {
                problems.push(`text squeezed to ${Math.round(box.width)}px: ${label(el)}`);
            }

            // An English name cut off in rtl keeps its end and loses its start.
            if (cut && style.direction === 'rtl' && latin.test(text) && !arabic.test(text)) {
                problems.push(`Latin text truncates from its start: ${label(el)}`);
            }

            // dir="auto" turns a block ltr, and start then means the far edge of the row.
            const block = style.display === 'block' || style.display === 'flex';
            if (block && style.direction === 'ltr' && document.documentElement.dir === 'rtl'
                && (style.textAlign === 'start' || style.textAlign === 'left')) {
                const range = document.createRange();
                range.selectNodeContents(el);
                const gap = box.right - range.getBoundingClientRect().right;
                if (gap > 24 && !el.closest('pre, code, input, textarea, .md-content, .doc-page')) {
                    problems.push(`Latin text sits ${Math.round(gap)}px off the right edge: ${label(el)}`);
                }
            }

            // The mirror in an ltr UI: an Arabic name with dir="auto" turns rtl, and
            // start then means the right edge of a row that reads from the left.
            if (block && style.direction === 'rtl' && document.documentElement.dir !== 'rtl'
                && (style.textAlign === 'start' || style.textAlign === 'right')) {
                const range = document.createRange();
                range.selectNodeContents(el);
                const gap = range.getBoundingClientRect().left - box.left;
                if (gap > 24 && !el.closest('pre, code, input, textarea, .md-content, .doc-page')) {
                    problems.push(`Arabic text sits ${Math.round(gap)}px off the left edge: ${label(el)}`);
                }
            }

            // Bare "<number> MB" inside an rtl run renders as "MB <number>".
            if (style.direction === 'rtl' && /^[\d.,]+ (B|KB|MB|GB)$/.test(text) && el.tagName !== 'BDI') {
                problems.push(`a size needs <bdi>: ${label(el)}`);
            }
        }

        // Arabic letters join: a monospace face or added tracking pulls a word apart into
        // separate letters. Only the stack's Arabic fallback matters; Latin may stay mono.
        const ARABIC_FACE = /Segoe UI|Noto Sans Arabic|Noto Naskh Arabic|Tahoma|Arial|Helvetica|sans-serif|serif|system-ui|-apple-system/i;
        const textWalker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
        const seen = new Set<string>();
        for (let node = textWalker.nextNode(); node; node = textWalker.nextNode()) {
            const el = node.parentElement;
            if (!el || !arabic.test(node.textContent ?? '') || !shown(el) || seen.has(label(el))) continue;
            const style = getComputedStyle(el);
            const families = style.fontFamily.split(',').map((f) => f.trim().replace(/^["']|["']$/g, ''));
            const fallback = families.find((f) => f === 'monospace' || ARABIC_FACE.test(f));
            if (fallback === 'monospace') problems.push(`Arabic in a monospace font: ${label(el)}`);
            if (style.letterSpacing !== 'normal' && parseFloat(style.letterSpacing) !== 0) problems.push(`Arabic letter-spaced ${style.letterSpacing}: ${label(el)}`);
            seen.add(label(el));
        }

        // index.css mirrors direction arrows once, by class. A second flip points them backwards.
        for (const arrow of document.querySelectorAll('svg:is(.lucide-chevron-right, .lucide-chevron-left, .lucide-arrow-left, .lucide-arrow-right):dir(rtl)')) {
            const { scale, transform, rotate } = getComputedStyle(arrow);
            if (scale.startsWith('-1') && (rotate === '180deg' || transform.startsWith('matrix(-1'))) problems.push(`arrow mirrored twice: ${label(arrow.parentElement!)}`);
        }

        // The English of a label is quieter than its translation, and still readable.
        const paint = document.createElement('canvas').getContext('2d', { willReadFrequently: true })!;
        const rgb = (color: string): number[] => {
            paint.clearRect(0, 0, 1, 1);
            paint.fillStyle = color;
            paint.fillRect(0, 0, 1, 1);
            return [...paint.getImageData(0, 0, 1, 1).data];
        };
        const luminance = (c: number[]) => {
            const [r, g, b] = c.slice(0, 3).map((v) => {
                const s = v / 255;
                return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
            });
            return 0.2126 * r + 0.7152 * g + 0.0722 * b;
        };
        const backdrop = (el: Element) => {
            for (let at: Element | null = el; at; at = at.parentElement) {
                const color = rgb(getComputedStyle(at).backgroundColor);
                if (color[3] === 255) return color;
            }
            return [255, 255, 255, 255];
        };
        const contrast = (a: number[], b: number[]) => {
            const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
            return (hi + 0.05) / (lo + 0.05);
        };
        for (const step of document.querySelectorAll('.setup-rail-step[aria-current="step"] .setup-rail-label')) {
            if (!shown(step)) continue;
            const ratio = contrast(rgb(getComputedStyle(step).color), backdrop(step));
            if (ratio < 4.5) problems.push(`current setup step reads at ${ratio.toFixed(2)}:1: ${label(step)}`);
        }
        for (const gloss of document.querySelectorAll('.i18n-gloss')) {
            if (!shown(gloss)) continue;
            const style = getComputedStyle(gloss);
            const parent = getComputedStyle(gloss.parentElement!);
            const ratio = contrast(rgb(style.color), backdrop(gloss));
            if (ratio < 4.5) problems.push(`gloss reads at ${ratio.toFixed(2)}:1: ${label(gloss)}`);
            if (parseFloat(style.fontSize) > parseFloat(parent.fontSize)) problems.push(`gloss is larger than its label: ${label(gloss)}`);
            if (parseFloat(style.fontSize) >= parseFloat(parent.fontSize) && parseFloat(parent.fontSize) > 13.75) {
                problems.push(`gloss is as large as its label: ${label(gloss)}`);
            }
            if (Number(style.fontWeight) > 400) problems.push(`gloss is bold: ${label(gloss)}`);
            // An LTR English gloss clipped inside a one-line RTL composer chip loses its opening edge: "chats: on)".
            const chipLabel = gloss.closest('.composer-chip-label');
            if (chipLabel) {
                const chipStyle = getComputedStyle(chipLabel);
                if (chipStyle.overflowX === 'hidden' && chipStyle.direction === 'rtl' && chipLabel.scrollWidth > chipLabel.clientWidth + 1
                    && gloss.getBoundingClientRect().left < chipLabel.getBoundingClientRect().left - 1) {
                    problems.push(`English gloss clipped at its start in RTL: ${label(gloss)}`);
                }
            }
        }

        // A button cut off by the window's edge can't be read or pressed; one in
        // a strip that scrolls sideways is reached by scrolling it.
        const inScroller = (el: Element) => {
            for (let p = el.parentElement; p; p = p.parentElement) {
                const x = getComputedStyle(p).overflowX;
                // A strip: it scrolls sideways and has nothing to scroll down to.
                const strip = p.scrollWidth > p.clientWidth && p.scrollHeight <= p.clientHeight + 1;
                if ((x === 'auto' || x === 'scroll') && strip) return true;
            }
            return false;
        };
        // The part of a button's text a person sees: each text node clipped by every box that hides
        // its overflow up to the button, so an ellipsis-cut label isn't measured at full length.
        const visibleTextBox = (button: Element) => {
            let left = Infinity;
            let right = -Infinity;
            const walker = document.createTreeWalker(button, NodeFilter.SHOW_TEXT);
            for (let node = walker.nextNode(); node; node = walker.nextNode()) {
                if (!node.textContent?.trim()) continue;
                const clips: DOMRect[] = [];
                for (let at = node.parentElement; at; at = at.parentElement) {
                    if (getComputedStyle(at).overflowX !== 'visible') clips.push(at.getBoundingClientRect());
                    if (at === button) break;
                }
                const range = document.createRange();
                range.selectNodeContents(node);
                for (const rect of range.getClientRects()) {
                    const l = Math.max(rect.left, ...clips.map((c) => c.left));
                    const rr = Math.min(rect.right, ...clips.map((c) => c.right));
                    if (rr <= l) continue;
                    left = Math.min(left, l);
                    right = Math.max(right, rr);
                }
            }
            return right > left ? { left, right } : null;
        };
        for (const button of document.querySelectorAll('button')) {
            if (!shown(button) || inScroller(button)) continue;
            const r = button.getBoundingClientRect();
            if (r.left < -1 || r.right > window.innerWidth + 1) problems.push(`button runs off the window: ${label(button)}`);
            if (button.scrollWidth > button.clientWidth + 1) problems.push(`label spills out of its button: ${label(button)}`);
            // A label that wraps inside a fixed-height button spills out above and below it.
            if (button.scrollHeight > button.clientHeight + 1) problems.push(`label spills out of its button's height: ${label(button)}`);
            // A filled button whose words reach its edge reads as text spilling out of a pill.
            if (button.textContent?.trim() && rgb(getComputedStyle(button).backgroundColor)[3] > 0) {
                const text = visibleTextBox(button);
                if (text && Math.min(text.left - r.left, r.right - text.right) < 3) problems.push(`label touches its button's edge: ${label(button)}`);
            }
        }

        // The floating update chip must never cover a button, such as setup's Try again.
        for (const chip of document.querySelectorAll('.update-chip')) {
            if (!shown(chip)) continue;
            const c = chip.getBoundingClientRect();
            for (const button of document.querySelectorAll('button')) {
                if (chip.contains(button) || !shown(button)) continue;
                const b = button.getBoundingClientRect();
                if (b.left < c.right && b.right > c.left && b.top < c.bottom && b.bottom > c.top) {
                    problems.push(`update chip covers a button: ${label(button)}`);
                }
            }
        }

        // An icon drawn over a field must sit in its padding, not on the text, in either direction.
        for (const input of document.querySelectorAll('input:not([type="checkbox"]):not([type="radio"])')) {
            if (!shown(input)) continue;
            const box = input.getBoundingClientRect();
            const s = getComputedStyle(input);
            const textLeft = box.left + parseFloat(s.borderLeftWidth) + parseFloat(s.paddingLeft);
            const textRight = box.right - parseFloat(s.borderRightWidth) - parseFloat(s.paddingRight);
            for (const icon of input.parentElement?.querySelectorAll(':scope > svg, :scope > .search-icon') ?? []) {
                const r = icon.getBoundingClientRect();
                if (getComputedStyle(icon).position !== 'absolute' || !shown(icon)) continue;
                if (r.right > textLeft + 1 && r.left < textRight - 1 && r.bottom > box.top && r.top < box.bottom) {
                    problems.push(`icon sits on a field's text: ${label(input)}`);
                }
            }
        }

        // A one-line field's hint is read whole: cut mid-word it says something else, or nothing.
        for (const input of document.querySelectorAll<HTMLInputElement>('input[placeholder]')) {
            if (!shown(input) || input.value) continue;
            const hint = getComputedStyle(input, '::placeholder');
            paint.font = `${hint.fontStyle} ${hint.fontWeight} ${hint.fontSize} ${hint.fontFamily}`;
            const s = getComputedStyle(input);
            const room = input.clientWidth - parseFloat(s.paddingLeft) - parseFloat(s.paddingRight);
            const need = paint.measureText(input.placeholder.replace(/[⁦-⁩]/g, '')).width;
            if (need > room + 1) problems.push(`placeholder cut off (${Math.round(need)}px in ${Math.round(room)}px): "${input.placeholder.slice(0, 40)}"`);
        }
        // A placeholder mixing Arabic and Latin inside brackets shows them reordered: "(daily-summary (مثل".
        for (const field of document.querySelectorAll<HTMLInputElement | HTMLTextAreaElement>('input[placeholder], textarea[placeholder]')) {
            const own = field.placeholder.split('⁩ ⁦(')[0];
            if (shown(field) && document.documentElement.dir === 'rtl' && arabic.test(own) && /[()]/.test(own)) {
                problems.push(`brackets in an Arabic placeholder: "${own.slice(0, 40)}"`);
            }
        }

        // A failed reply's text keeps clear of its red bar, on whichever side the bar sits.
        for (const reply of document.querySelectorAll('.msg-error')) {
            const body = reply.querySelector('.msg-body');
            if (!body || !shown(reply)) continue;
            const box = reply.getBoundingClientRect();
            const inner = body.getBoundingClientRect();
            const rtl = getComputedStyle(reply).direction === 'rtl';
            const gap = rtl ? box.right - inner.right : inner.left - box.left;
            if (gap < 8) problems.push(`failed reply's text touches its bar (${Math.round(gap)}px): ${label(reply)}`);
        }

        // An answer is read, not scanned: its text stays a comfortable size, and its lines short enough
        // to find the next one. A narrow letter mix runs a little past the 74 characters aimed for.
        for (const block of document.querySelectorAll('.msg:not(.msg-error) .msg-body > .md-content :is(.md-p, .md-li), .dp-page .md-content :is(.md-p, .md-li)')) {
            if (!shown(block) || block.querySelector(':scope > .md-p')) continue;
            const size = parseFloat(getComputedStyle(block).fontSize);
            if (size < 16) problems.push(`answer text is ${size}px: ${label(block)}`);
            let longest = 0;
            let count = 0;
            let bottom = -Infinity;
            const walker = document.createTreeWalker(block, NodeFilter.SHOW_TEXT);
            for (let node = walker.nextNode(); node; node = walker.nextNode()) {
                if (node.parentElement?.closest('.md-p, .md-li') !== block || node.parentElement.closest('math')) continue;
                for (let i = 0; i < (node.textContent ?? '').length; i++) {
                    const range = document.createRange();
                    range.setStart(node, i);
                    range.setEnd(node, i + 1);
                    const r = range.getBoundingClientRect();
                    if (!r.width) continue;
                    if (r.top > bottom - 4) count = 0;
                    bottom = Math.max(bottom, r.bottom);
                    longest = Math.max(longest, ++count);
                }
            }
            if (longest > 84) problems.push(`a line of ${longest} characters: ${label(block)}`);
        }
        for (const text of document.querySelectorAll('.msg-body > .md-content *')) {
            if (!shown(text) || text.closest('math, svg, .i18n-gloss') || ![...text.childNodes].some((n) => n.nodeType === 3 && n.textContent?.trim())) continue;
            const size = parseFloat(getComputedStyle(text).fontSize);
            if (size < 12) problems.push(`text of ${size}px in an answer: ${label(text)}`);
        }

        // An amount with its unit or sign reads as one token; split over two lines it reads as two.
        for (const amount of document.querySelectorAll('.popover bdi[dir="ltr"]')) {
            const text = amount.textContent?.trim() ?? '';
            if (!shown(amount) || text.length > 16 || !/\d/.test(text)) continue;
            const lines = new Set([...amount.getClientRects()].map((r) => Math.round(r.top)));
            if (lines.size > 1) problems.push(`an amount wraps across lines: ${label(amount)}`);
        }

        // A popover that opens scrolled down hides its first lines behind the fold.
        for (const popover of document.querySelectorAll('.popover')) {
            if (shown(popover) && popover.scrollTop > 0) problems.push(`popover opens scrolled past its top: ${label(popover)}`);
        }

        // An icon and its label need space between them, in either direction.
        for (const button of document.querySelectorAll('button')) {
            const icon = button.querySelector(':scope > svg');
            if (!icon || !shown(button) || !button.textContent?.trim()) continue;
            const iconBox = icon.getBoundingClientRect();
            // An element child counts by its own box, so text its overflow clips never reaches the icon.
            const boxes: DOMRect[] = [];
            for (const node of button.childNodes) {
                if (node === icon || node instanceof SVGElement || !node.textContent?.trim()) continue;
                if (node instanceof Element) {
                    if (shown(node)) boxes.push(...node.getClientRects());
                    continue;
                }
                const range = document.createRange();
                range.selectNodeContents(node);
                boxes.push(...range.getClientRects());
            }
            const gaps = boxes
                .filter((r) => r.left >= iconBox.right - 1 || r.right <= iconBox.left + 1)
                .map((r) => Math.max(r.left - iconBox.right, iconBox.left - r.right));
            if (gaps.length && Math.min(...gaps) < 3) problems.push(`icon touches its label: ${label(button)}`);
        }
        return [...new Set(problems)];
    });
};

// APIRequestContext bypasses the page's mocks, as a late fetch can when a page closes.
test('unmocked API requests stay on the fixture server', async ({ request }) => {
    const response = await request.get('/api/fixture-probe');
    expect(response.status()).toBe(501);
    expect(await response.json()).toEqual({ detail: 'Missing Playwright API fixture' });
});

// The icon-gap rule on two probes: a label its own box clips just short of the icon (Linux fonts did this to the
// model pill), which is fine, and a bare label with no gap, which is not.
test('the icon-gap rule ignores text its own box clips and still catches a label touching its icon', async ({ page }) => {
    await open(page, '', 'ar');
    await page.evaluate(() => {
        const host = document.createElement('div');
        host.dir = 'rtl';
        host.style.cssText = 'position:fixed;top:200px;left:40px;z-index:9999;display:flex;flex-direction:column;gap:12px';
        host.innerHTML = `
            <button type="button" class="probe-clipped" style="display:flex;align-items:center;gap:6px;font-size:12px">
                <svg width="13" height="13" aria-hidden="true"></svg>
                <span dir="ltr" style="flex:none;overflow:hidden;white-space:nowrap;text-align:left">Gemma-4-E4B-it-GGUF</span>
            </button>
            <button type="button" class="probe-touching" style="display:flex;align-items:center;gap:0;font-size:12px">
                <svg width="13" height="13" aria-hidden="true"></svg>محلي
            </button>`;
        document.body.append(host);
        const span = host.querySelector('.probe-clipped span') as HTMLElement;
        const range = document.createRange();
        range.selectNodeContents(span);
        // Clip the text 5 px short, so its hidden tail ends 1 px from the icon, inside the 6 px gap.
        span.style.width = `${range.getBoundingClientRect().width - 5}px`;
    });
    const found = (await audit(page)).filter((f) => f.startsWith('icon touches its label') && f.includes('probe-'));
    expect(found).toEqual(['icon touches its label: <button class="probe-touching"> "محلي"']);
});

// A reply that never ends, so the card stays up for the screenshot.
const RECORDING_EVENTS = [
    { type: 'status', status: 'working', message: 'x', phase: 'recording', stage: 0, state: 1 },
    { type: 'status', status: 'working', message: 'x', phase: 'recording', stage: 2, state: 0, percent: 42, eta_seconds: 330 },
];

for (const [title, locale] of [
    ['recording in progress, Arabic', 'ar'],
    ['recording in progress, English', 'en'],
] as const) {
    test(title, async ({ page }, info) => {
        await page.addInitScript((events) => {
            const real = window.fetch;
            window.fetch = (input, init) => {
                if (!String(input).includes('/chat/send')) return real(input, init);
                const body = new ReadableStream({
                    start(controller) {
                        for (const event of events) controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(event)}\n\n`));
                    },
                });
                return Promise.resolve(new Response(body, { headers: { 'Content-Type': 'text/event-stream' } }));
            };
        }, RECORDING_EVENTS);
        await open(page, `#${ANSWER_SESSION}`, locale);
        await expect(page.getByText('Action items from Aug 28')).toBeVisible();
        await page.locator('textarea').first().fill('Transcribe this');
        await page.keyboard.press('Enter');
        await expect(page.locator('.recording-progress-track')).toBeVisible();
        expect(await audit(page)).toEqual([]);
        const fill = page.locator('.recording-progress-fill');
        const track = page.locator('.recording-progress-track');
        const [fillBox, trackBox] = [await fill.boundingBox(), await track.boundingBox()];
        expect(fillBox!.width / trackBox!.width).toBeCloseTo(0.42, 1);
        const startsAtStart = locale === 'ar'
            ? Math.abs(fillBox!.x + fillBox!.width - (trackBox!.x + trackBox!.width))
            : Math.abs(fillBox!.x - trackBox!.x);
        expect(startsAtStart).toBeLessThan(1);
        await page.screenshot({ path: info.outputPath(`recording-progress-${locale}.png`) });
    });
}

// Sections read so far while the rest are analyzed, one in each script.
const FOUND_EVENTS = [
    { type: 'status', status: 'working', message: 'x', phase: 'recording', stage: 5, state: 0, percent: 67, eta_seconds: 40 },
    {
        type: 'status', status: 'working', message: 'x', phase: 'recording_found',
        section: 1, sections: 3, start: '00:00', end: '03:31',
        summary: 'The speaker introduces the talk and begins his first story about dropping out of college.',
        items: [{ title: 'Introduction and three stories', start: '00:21', seconds: 21 }, { title: 'Story 1: connecting the dots', start: '00:55', seconds: 55 }],
    },
    {
        type: 'status', status: 'working', message: 'x', phase: 'recording_found',
        section: 2, sections: 3, start: '02:06', end: '1:08:54',
        summary: 'يتحدث عن تركه الجامعة وعن دروس الخط العربي.',
        items: [{ title: 'ترك الجامعة واتباع الفضول', start: '02:06', seconds: 126 }],
    },
];

for (const [title, locale] of [
    ['recording found so far, Arabic', 'ar'],
    ['recording found so far, English', 'en'],
] as const) {
    test(title, async ({ page }, info) => {
        await page.addInitScript((events) => {
            const real = window.fetch;
            window.fetch = (input, init) => {
                if (!String(input).includes('/chat/send')) return real(input, init);
                const body = new ReadableStream({
                    start(controller) {
                        for (const event of events) controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(event)}\n\n`));
                    },
                });
                return Promise.resolve(new Response(body, { headers: { 'Content-Type': 'text/event-stream' } }));
            };
        }, FOUND_EVENTS);
        await open(page, `#${ANSWER_SESSION}`, locale);
        await expect(page.getByText('Action items from Aug 28')).toBeVisible();
        await page.locator('textarea').first().fill('Transcribe this');
        await page.keyboard.press('Enter');
        const found = page.locator('.recording-found');
        await expect(found.locator('.recording-found-section')).toHaveCount(2);
        expect(await audit(page)).toEqual([]);
        // Times read left to right in both directions, and sit at the start edge.
        const span = found.locator('.recording-found-span .recording-found-time').nth(1);
        await expect(span).toHaveText('02:06–1:08:54');
        await expect(span).toHaveAttribute('dir', 'ltr');
        const row = found.locator('.recording-found-items li').first();
        const [time, rowBox] = [await row.locator('.recording-found-time').boundingBox(), await row.boundingBox()];
        const atStart = locale === 'ar'
            ? Math.abs(time!.x + time!.width - (rowBox!.x + rowBox!.width))
            : Math.abs(time!.x - rowBox!.x);
        expect(atStart).toBeLessThan(1);
        await found.screenshot({ path: info.outputPath(`recording-found-${locale}.png`) });
    });
}

for (const locale of ['en', 'ar']) {
    test(`a batch with the last file refused stays usable in a narrow window (${locale})`, async ({ page }) => {
        await page.setViewportSize({ width: 390, height: 680 });
        await open(page, '', locale);
        await page.route('**/api/files/upload', (route) => route.request().postData()?.includes('last.xyz')
            ? route.fulfill({ status: 400, json: { detail: 'File type .xyz is not supported.' } })
            : route.fulfill({ json: { filename: 'ok.pdf', original_name: 'ok.pdf', url: '/api/files/uploads/ok.pdf', size: 4, is_image: false } }));
        const draft = page.locator('.composer-input');
        await draft.fill('Compare the terms of these contracts.');
        await page.locator('.composer input[type=file]').first().setInputFiles(
            Array.from({ length: 24 }, (_, i) => ({
                name: i === 23 ? 'last.xyz' : `contract-${i}.pdf`, mimeType: 'application/octet-stream', buffer: Buffer.from('data'),
            })));
        const batch = page.locator('.composer-batch');
        const removeFailed = page.locator('.composer-remove-failed');
        await expect(batch).toHaveAttribute('aria-expanded', 'false');
        await expect(removeFailed).toBeInViewport({ ratio: 1 });
        await expect(page.locator('.composer-attachment.has-error')).toBeInViewport({ ratio: 1 });
        const send = page.locator('.composer-send');
        await expect(send).toBeDisabled();
        await removeFailed.click();
        await expect(send).toBeEnabled();
        await batch.click();
        await expect(page.locator('.composer-attachment')).toHaveCount(23);
        await expect(send).toBeInViewport({ ratio: 1 });
        await expect(draft).toHaveValue('Compare the terms of these contracts.');
        expect(await composerOverlaps(page)).toEqual([]);
    });
}

test('retry repairs an interrupted attachment and recording without resending good or unsupported files', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 720 });
    await open(page, '', 'en');
    const calls = new Map<string, number>();
    await page.route('**/api/files/upload*', (route) => {
        const req = route.request();
        const name = new URL(req.url()).searchParams.get('name') ?? req.postData()?.match(/filename="([^"]+)"/)?.[1] ?? '';
        const attempt = (calls.get(name) ?? 0) + 1;
        calls.set(name, attempt);
        if (name === 'bad.xyz') return route.fulfill({ status: 400, json: { detail: 'Unsupported file' } });
        if (attempt === 1 && name === 'notes.pdf') return route.fulfill({ json: { filename: name } });
        if (attempt === 1 && name === 'talk.wav') return route.fulfill({ status: 200, body: '{"url":' });
        return route.fulfill({ json: { filename: name, original_name: name, url: '/api/files/uploads/' + name, size: 4, is_image: false } });
    });
    const draft = page.locator('.composer-input');
    const send = page.locator('.composer-send');
    await draft.fill('Compare the transcript with these notes.');
    await page.locator('.composer input[type=file]').first().setInputFiles(['notes.pdf', 'good.pdf', 'talk.wav', 'bad.xyz'].map((name) => ({
        name, mimeType: name.endsWith('.wav') ? 'audio/wav' : 'application/octet-stream', buffer: Buffer.from('data'),
    })));
    const retry = page.getByRole('button', { name: 'Retry uploads (2)' });
    await expect(page.locator('.composer-batch')).toContainText('1 ready');
    await expect(retry).toBeInViewport({ ratio: 1 });
    await expect(send).toBeDisabled();
    await retry.click();
    await expect(draft).toBeFocused();
    await expect(page.locator('.composer-attachment.has-error')).toHaveCount(1);
    await expect(page.locator('.composer-attachment.has-error')).toContainText('bad.xyz');
    await expect(retry).toHaveCount(0);
    await expect(send).toBeDisabled();
    await page.getByRole('button', { name: 'Remove bad.xyz' }).click();
    await expect(send).toBeEnabled();
    await expect(draft).toBeFocused();
    await expect(draft).toHaveValue('Compare the transcript with these notes.');
    expect(Object.fromEntries(calls)).toEqual({ 'notes.pdf': 2, 'good.pdf': 1, 'talk.wav': 2, 'bad.xyz': 1 });
});

test('a hundred identical upload errors stay compact and the draft survives recovery', async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 640 });
    await open(page, '', 'en');
    await page.route('**/api/files/upload', (route) => route.fulfill({
        status: 413, json: { detail: 'This file is over 50 MB. Try a smaller copy.' },
    }));
    const draft = page.locator('.composer-input');
    const send = page.locator('.composer-send');
    await draft.fill('Compare these expense reports and show the gaps.');
    await page.locator('.composer input[type=file]').first().setInputFiles(
        Array.from({ length: 100 }, (_, i) => ({
            name: `international-travel-expenses-for-November-${i}.pdf`, mimeType: 'application/pdf', buffer: Buffer.from('data'),
        })));
    const clear = page.getByRole('button', { name: 'Remove failed uploads (100)' });
    await expect(clear).toBeInViewport({ ratio: 1 });
    await expect(page.locator('.composer-batch-error')).toBeInViewport({ ratio: 1 });
    await expect(page.locator('.composer-attachment')).toHaveCount(0);
    await expect(send).toBeDisabled();
    await expect(send).toBeInViewport({ ratio: 1 });
    await page.locator('.composer-batch').click();
    await expect(page.locator('.composer-attachment.has-error')).toHaveCount(100);
    await clear.click();
    await expect(draft).toBeFocused();
    await expect(draft).toHaveValue('Compare these expense reports and show the gaps.');
    await expect(send).toBeEnabled();
    expect(await composerOverlaps(page)).toEqual([]);
});

test('a rejected attachment keeps its message whole and leaves the other chips alone', async ({ page }) => {
    await open(page, '', 'en');
    await page.route((url) => url.pathname === '/api/files/upload', async (route) => {
        const body = route.request().postData() ?? '';
        if (body.includes('notes.xyz')) {
            await route.fulfill({ status: 400, json: { detail: "File type '.xyz' is not allowed. Supported types: images (png, jpg, jpeg, gif, webp, bmp, svg) and documents (pdf, pptx, docx, txt, md, csv, json, xlsx, html, code files, etc.)." } });
        } else {
            await route.fulfill({ json: { filename: 'q.txt', original_name: 'Quarterly notes.txt', url: '/api/files/uploads/q.txt', size: 5, content_type: 'text/plain', is_image: false } });
        }
    });
    await page.locator('input[type="file"]').first().setInputFiles([
        { name: 'Quarterly notes.txt', mimeType: 'text/plain', buffer: Buffer.from('notes') },
        { name: 'notes.xyz', mimeType: 'application/octet-stream', buffer: Buffer.from('x') },
    ]);
    const bad = page.locator('.composer-attachment.has-error');
    await expect(bad).toHaveCount(1);
    const message = bad.locator('.composer-attachment-state');
    expect(await message.evaluate((el) => el.scrollHeight <= el.clientHeight + 1)).toBe(true);
    const good = page.locator('.composer-attachment:not(.has-error)').first();
    expect((await good.boundingBox())!.height).toBeLessThan(40);
    await shot(page, 'attachment-rejected');
});

for (const [title, locale, name] of [
    ['recording ready to send', 'ar', 'Quarterly business review recording with a very long file name 2026.mp4'],
    ['recording with an Arabic name, in English', 'en', 'تسجيل مراجعة الأعمال الفصلية.m4a'],
] as const) {
    test(title, async ({ page }, info) => {
        await open(page, '', locale);
        await page.route((url) => url.pathname === '/api/files/upload-media', (route) =>
            route.fulfill({
                json: { filename: 'r.mp4', original_name: name, url: '/api/files/uploads/r.mp4', size: 5, content_type: 'video/mp4', is_image: false },
            }),
        );
        await page.locator('input[type="file"]').first().setInputFiles({ name, mimeType: 'video/mp4', buffer: Buffer.from('media') });
        await expect(page.locator('.composer-attachment-state:not([role="alert"])')).toBeVisible();
        await expect(page.locator('.composer-attachment.has-error')).toHaveCount(0);
        // A long name is cut in the middle, so its extension stays in view.
        await expect(page.locator('.composer-attachment-name')).toHaveText(/\.(mp4|m4a)$/);
        await shot(page, `attachment-name-${locale}`);
        expect(await audit(page)).toEqual([]);
        await page.screenshot({ path: info.outputPath('recording.png') });
    });
}

for (const locale of ['en', 'ar']) {
    test(`a large paste offers to become a text file, and attaching it leaves the question (${locale})`, async ({ page }) => {
        await open(page, '', locale);
        await page.route((url) => url.pathname === '/api/files/upload', (route) =>
            route.fulfill({ json: { filename: 'p.txt', original_name: 'pasted-text-205-lines.txt', url: '/api/files/uploads/p.txt', size: 1800, content_type: 'text/plain', is_image: false } }));
        const box = page.locator('.new-chat textarea').first();
        const pasted = Array.from({ length: 205 }, (_, i) => `2026-12-01 10:${String(i % 60).padStart(2, '0')} INFO worker ${i + 1} finished`).join('\n');
        const question = 'Which workers took longest?';
        await box.focus();
        // A synthetic paste reaches the handler but inserts nothing, so type what the browser would have.
        await box.evaluate((el, text) => {
            const data = new DataTransfer();
            data.setData('text/plain', text);
            el.dispatchEvent(new ClipboardEvent('paste', { clipboardData: data, bubbles: true, cancelable: true }));
        }, pasted);
        await box.fill(`${pasted}\n${question}`);
        const offer = page.locator('.composer-paste-offer');
        await expect(offer).toContainText(translateBare(locale, 'composer.pasteLines', { n: 205 }));
        await shot(page, `paste-offer-${locale}`);
        expect(await audit(page)).toEqual([]);
        await offer.getByRole('button', { name: translateBare(locale, 'composer.pasteAttach') }).click();
        await expect(offer).toHaveCount(0);
        await expect(box).toHaveValue(question);
        await expect.poll(async () => (await box.boundingBox())!.height, { message: 'the box kept the paste height' }).toBeLessThan(80);
        await expect(page.locator('.composer-attachment-name')).toHaveText('pasted-text-205-lines.txt');
        await shot(page, `paste-attached-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

for (const locale of ['en', 'ar']) {
    test(`a browser without the API token is told how to sign in (${locale})`, async ({ page }, info) => {
        await open(page, '', locale, (p) => p.route('**/api/**', (route) =>
            route.fulfill({ status: 401, json: { detail: 'Sign in with the link gaia chat --ui prints.', code: 'ui_token_required' } })));
        const notice = page.getByRole('alert');
        await expect(notice).toContainText(translateBare(locale, 'auth.signIn.title'));
        await expect(notice).toContainText('gaia chat --ui');
        expect(await audit(page)).toEqual([]);
        await page.screenshot({ path: info.outputPath(`sign-in-${locale}.png`) });
    });
}

test('new chat', async ({ page }) => {
    await open(page);
    await expect(page.locator('html')).toHaveAttribute('dir', 'rtl');
    await expect(page.locator('.sb-location-name')).toBeVisible();
    expect(await audit(page)).toEqual([]);
});

for (const locale of ['en', 'ar']) {
    test(`the new-chat message box stays put while typing (${locale})`, async ({ page }) => {
        await open(page, '', locale);
        const box = page.locator('.new-chat textarea').first();
        await expect(box).toBeVisible();
        // The line about library files loads after the box and moves it once.
        await expect(page.locator('.new-chat-note')).toBeVisible();
        const before = (await box.boundingBox())!;
        await box.fill('h');
        await shot(page, `new-chat-typed-${locale}`);
        const after = (await box.boundingBox())!;
        expect(Math.abs(after.y - before.y), 'the box jumped on the first keystroke').toBeLessThan(2);
        // The box grows with its text; an empty one must not size itself from the placeholder.
        expect(Math.abs(after.height - before.height), 'the box changed height on the first keystroke').toBeLessThan(0.5);
        await expect(page.locator('.new-chat-greeting')).toBeVisible();
    });
}

for (const locale of ['en', 'ar']) {
    // The scenes run with reduced motion, which once left the box at its old height.
    test(`the message box shrinks back when a long message is cut down (${locale})`, async ({ page }) => {
        await open(page, '', locale);
        const box = page.locator('.new-chat textarea').first();
        await box.fill(Array.from({ length: 40 }, (_, i) => `line ${i + 1}`).join('\n'));
        await expect.poll(async () => (await box.boundingBox())!.height).toBe(240);
        await box.fill('short');
        await expect.poll(async () => (await box.boundingBox())!.height, { message: 'the box kept its old height' }).toBeLessThan(80);
    });
}

for (const locale of ['en', 'ar']) {
    test(`the empty new-chat message box reads in the interface direction, so its placeholder starts on the right in Arabic (${locale})`, async ({ page }) => {
        await open(page, '', locale);
        const box = page.locator('.new-chat textarea').first();
        await expect(box).toBeVisible();
        expect(await box.evaluate((el) => getComputedStyle(el).direction)).toBe(locale === 'ar' ? 'rtl' : 'ltr');
    });
}

const SKILL_LIST = [
    { name: 'pdf', description: 'Make and edit PDF files. Use when the user asks for a report.', version: '1.0.0', tier: 'verified', tools: [], path: 'agent-bundled', source: 'agent-bundled' },
    { name: 'pptx', description: 'ابنِ عروض الشرائح من ملاحظاتك. استخدمها عند طلب عرض.', version: '1.0.0', tier: 'verified', tools: [], path: 'agent-bundled', source: 'agent-bundled' },
    { name: 'web-research', description: 'Research a topic on the web and cite every source it uses, with a long description that has to be cut short.', version: '1.0.0', tier: 'verified', tools: [], path: 'user', source: 'user' },
];

for (const locale of ['en', 'ar']) {
    test(`typing / lists the skills above the message box (${locale})`, async ({ page }) => {
        await open(page, '', locale, (p) => p.route((url) => url.pathname === '/api/skills', (route) =>
            route.fulfill({ json: { skills: SKILL_LIST, invalid: {} } })));
        const box = page.locator('.new-chat textarea').first();
        await box.fill('/');
        const menu = page.locator('.skill-menu');
        await expect(menu.getByRole('option')).toHaveCount(3);
        await shot(page, `skill-menu-${locale}`);

        const [menuBox, composerBox] = [(await menu.boundingBox())!, (await page.locator('.new-chat .composer').boundingBox())!];
        expect(menuBox.y + menuBox.height, 'the list covers the message box').toBeLessThanOrEqual(composerBox.y + 1);
        expect(menuBox.y, 'the list runs off the top of the window').toBeGreaterThanOrEqual(0);

        // The /name is Latin: it reads left to right and sits on the row's start edge.
        const row = menu.getByRole('option').first();
        const [rowBox, nameBox] = [(await row.boundingBox())!, (await row.locator('.skill-menu-name').boundingBox())!];
        const startGap = locale === 'ar' ? rowBox.x + rowBox.width - (nameBox.x + nameBox.width) : nameBox.x - rowBox.x;
        expect(startGap, 'the skill name is not at the start of its row').toBeLessThan(16);
        await expect(row.locator('.skill-menu-name')).toHaveText('/pdf');

        await box.fill('/pp');
        await expect(menu.getByRole('option')).toHaveCount(1);
        await box.press('Enter');
        await expect(box).toHaveValue('/pptx ');
        await expect(menu).toHaveCount(0);
        expect(await audit(page)).toEqual([]);
    });

    test(`an open skill list follows the message box when something loads above it (${locale})`, async ({ page }) => {
        await page.setViewportSize({ width: 1280, height: 420 });
        const skills = Array.from({ length: 24 }, (_, i) => ({ ...SKILL_LIST[0], name: `skill-${String(i).padStart(2, '0')}` }));
        await open(page, '', locale, (p) => p.route((url) => url.pathname === '/api/skills', (route) =>
            route.fulfill({ json: { skills, invalid: {} } })));
        await page.locator('.new-chat textarea').first().fill('/');
        const menu = page.locator('.skill-menu');
        await expect(menu.getByRole('option')).toHaveCount(24);
        const composer = page.locator('.new-chat .composer');
        const before = (await composer.boundingBox())!.y;
        await page.evaluate(() => {
            const late = document.createElement('div');
            late.style.height = '60px';
            document.querySelector('.new-chat-inner')!.prepend(late);
        });
        await expect.poll(async () => (await composer.boundingBox())!.y, 'the message box did not move').toBeGreaterThan(before + 5);
        await expect.poll(async () => { const m = (await menu.boundingBox())!; return m.y + m.height; }, 'the list runs off the bottom of the window').toBeLessThanOrEqual(420);
        await expect.poll(async () => (await menu.boundingBox())!.y, 'the list runs off the top of the window').toBeGreaterThanOrEqual(0);
    });

    test(`an open skill list follows the message box when it moves without resizing (${locale})`, async ({ page }) => {
        await page.setViewportSize({ width: 1280, height: 420 });
        const skills = Array.from({ length: 24 }, (_, i) => ({ ...SKILL_LIST[0], name: `skill-${String(i).padStart(2, '0')}` }));
        await open(page, '', locale, (p) => p.route((url) => url.pathname === '/api/skills', (route) =>
            route.fulfill({ json: { skills, invalid: {} } })));
        await page.locator('.new-chat textarea').first().fill('/');
        const menu = page.locator('.skill-menu');
        await expect(menu.getByRole('option')).toHaveCount(24);
        const composer = page.locator('.new-chat .composer');
        await nextFrames(page);
        const before = (await composer.boundingBox())!.y;
        const shift = await menu.evaluate((el) => el.classList.contains('is-below') ? 36 : -36);
        await composer.evaluate((el, dy) => { el.style.transform = `translateY(${dy}px)`; }, shift);
        await expect.poll(async () => (await composer.boundingBox())!.y).toBeCloseTo(before + shift, 0);
        await expect.poll(async () => {
            const m = (await menu.boundingBox())!;
            return m.y >= 0 && m.y + m.height <= 420;
        }, 'the list is clipped after a position change').toBe(true);
    });

    for (const [width, height] of [[1280, 800], [390, 844], [390, 420], [1280, 420]]) {
        test(`a long skill list stays inside a ${width}x${height} window (${locale})`, async ({ page }) => {
            await page.setViewportSize({ width, height });
            const skills = Array.from({ length: 24 }, (_, i) => ({ ...SKILL_LIST[0], name: `skill-${String(i).padStart(2, '0')}` }));
            // In a short existing chat the list opens above the composer, into the button's corner.
            const inChat = width === 390 && height === 420;
            await open(page, inChat ? `#${ANSWER_SESSION}` : '', locale, (p) => p.route((url) => url.pathname === '/api/skills', (route) =>
                route.fulfill({ json: { skills, invalid: {} } })));
            if (inChat) await expect(page.locator('.task-header')).toBeVisible();
            const composer = page.locator('.main-content .composer');
            const box = composer.locator('textarea').first();
            await box.fill('/');
            const menu = page.locator('.skill-menu');
            await expect(menu.getByRole('option')).toHaveCount(24);
            await nextFrames(page);
            if (width === 390) await expectMenuAboveSidebarButton(menu);
            await shot(page, `skill-menu-long-${width}x${height}-${locale}`);

            const [menuBox, composerBox] = [(await menu.boundingBox())!, (await composer.boundingBox())!];
            expect(menuBox.y, 'the list runs off the top of the window').toBeGreaterThanOrEqual(0);
            expect(menuBox.y + menuBox.height, 'the list runs off the bottom of the window').toBeLessThanOrEqual(height);
            const clear = menuBox.y + menuBox.height <= composerBox.y + 1 || menuBox.y >= composerBox.y + composerBox.height - 1;
            expect(clear, 'the list covers the message box').toBe(true);
            expect(menuBox.height, 'the list is too short to read a row').toBeGreaterThan(60);

            // Every skill can be reached: the first is in view, and the arrow keys bring the last one in.
            const inView = async (name: string) => {
                const row = (await menu.getByRole('option', { name }).boundingBox())!;
                const now = (await menu.boundingBox())!;
                return row.y >= now.y - 1 && row.y + row.height <= now.y + now.height + 1;
            };
            expect(await inView('/skill-00'), 'the first skill is out of view').toBe(true);
            await box.press('ArrowUp');
            await expect(menu.getByRole('option', { name: '/skill-23' })).toHaveAttribute('aria-selected', 'true');
            // The list scrolls to the selection a frame after it is marked selected.
            // A loaded runner delays that frame; the wait is not the assertion.
            await expect.poll(() => inView('/skill-23'), { message: 'the selected skill is out of view', timeout: 20_000 }).toBe(true);
            // At phone width the closed sidebar sits off screen by design.
            if (width >= 1280) expect(await audit(page)).toEqual([]);
            if (width === 390 && !inChat) {
                // The strip next to the open drawer dismisses it, even with a selectable row underneath.
                const row = (await menu.getByRole('option', { name: '/skill-23' }).boundingBox())!;
                await page.locator('.sidebar-toggle').click();
                const overlay = page.locator('.sidebar-overlay.visible');
                await overlay.click({ position: { x: locale === 'ar' ? 55 : width - 55, y: row.y + row.height / 2 } });
                await expect(overlay).toHaveCount(0);
                await expect(box).toHaveValue('/');
            }
        });
    }
}

test('with reduced motion, a box that asks for no transition changes size at once', async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 420 });
    await open(page, '', 'en', withSkillList);
    await page.locator('.new-chat textarea').first().fill('/');
    const menu = page.locator('.skill-menu');
    await expect(menu.getByRole('option')).toHaveCount(3);
    await nextFrames(page);
    const height = await menu.evaluate((el: HTMLElement) => {
        const before = el.offsetHeight;
        el.style.maxHeight = '40px';
        return { before, after: el.offsetHeight };
    });
    expect(height.before).toBeGreaterThan(40);
    expect(height.after, 'the list is drawn at its old height for a frame, past the edge of a short window').toBe(40);
    // A control that does ask for one keeps it, so whatever waits for its end still hears it.
    expect(await page.locator('.composer').first().evaluate((el) => getComputedStyle(el, '::before').transitionProperty)).toBe('box-shadow');
});

async function withSkillList(p: Page): Promise<void> {
    await p.route((url) => url.pathname === '/api/skills', (route) => route.fulfill({ json: { skills: SKILL_LIST, invalid: {} } }));
}

/** Whether a tip sits wholly above or below the word it describes. */
const clearOf = (tip: { y: number; height: number }, word: { y: number; height: number }) =>
    tip.y + tip.height <= word.y + 1 || tip.y >= word.y + word.height - 1;

/** Everything the marked copy behind the message box must share with it, or its glyphs drift off the caret. */
async function mirrorDrift(page: Page): Promise<string[]> {
    return page.locator('.new-chat .composer-field').first().evaluate((field) => {
        const box = field.querySelector('textarea')!;
        const copy = field.querySelector<HTMLElement>('.composer-mirror')!;
        const [a, b] = [getComputedStyle(box), getComputedStyle(copy)];
        const drift = ['fontFamily', 'fontSize', 'fontWeight', 'lineHeight', 'letterSpacing', 'paddingTop', 'paddingInlineStart', 'paddingInlineEnd', 'whiteSpace', 'overflowWrap', 'direction', 'unicodeBidi']
            .filter((key) => a[key as never] !== b[key as never])
            .map((key) => `${key}: ${a[key as never]} vs ${b[key as never]}`);
        if (box.clientWidth !== copy.clientWidth) drift.push(`width ${box.clientWidth} vs ${copy.clientWidth}`);
        if (box.scrollHeight !== copy.scrollHeight) drift.push(`height ${box.scrollHeight} vs ${copy.scrollHeight}`);
        if (box.scrollTop !== copy.scrollTop) drift.push(`scroll ${box.scrollTop} vs ${copy.scrollTop}`);
        return drift;
    });
}

for (const locale of ['en', 'ar']) {
    const sentence = locale === 'ar'
        ? 'حوّل ملاحظات اجتماع الحديقة المجتمعية إلى تقرير قصير مع /pdf من فضلك، وأضف قائمة بالمهام لكل متطوع في نهايته.'
        : 'Turn the community garden meeting notes into a short report with /pdf please, and add a task list for each volunteer at the end.';
    const at = sentence.indexOf('/pdf');

    test(`a skill named mid-sentence is offered, then marked with its description on hover (${locale})`, async ({ page }) => {
        await open(page, '', locale, withSkillList);
        const box = page.locator('.new-chat textarea').first();
        await box.fill(sentence.slice(0, at + 3));
        const menu = page.locator('.skill-menu');
        await expect(menu.getByRole('option')).toHaveCount(1);
        await expect(menu.getByRole('option')).toHaveText(/^\/pdf/);
        await shot(page, `slash-mid-${locale}`);

        await box.press('Tab');
        await expect(box).toHaveValue(`${sentence.slice(0, at)}/pdf `);
        await box.pressSequentially(sentence.slice(at + 5));
        await expect(box).toHaveValue(sentence);
        await expect(menu).toHaveCount(0);

        // The word that runs is drawn in the accent colour, and the rest as usual, from a copy
        // laid out exactly as the box; the box itself draws only the caret.
        const word = page.locator('.new-chat .composer-mirror .skill-word');
        await expect(word).toHaveText('/pdf');
        expect(await mirrorDrift(page)).toEqual([]);
        expect(await box.evaluate((el) => getComputedStyle(el).color)).toBe('rgba(0, 0, 0, 0)');
        const [wordColor, textColor] = await word.evaluate((el) => [getComputedStyle(el).color, getComputedStyle(el.parentElement!).color]);
        expect(wordColor, 'the skill word looks like the rest of the text').not.toBe(textColor);
        const [wordBox, fieldBox] = [(await word.boundingBox())!, (await page.locator('.new-chat .composer-field').boundingBox())!];
        expect(wordBox.x >= fieldBox.x - 1 && wordBox.x + wordBox.width <= fieldBox.x + fieldBox.width + 1, 'the word sits outside the box').toBe(true);

        await page.mouse.move(wordBox.x + wordBox.width / 2, wordBox.y + wordBox.height / 2);
        const tip = page.getByRole('tooltip');
        await expect(tip).toContainText('/pdf');
        await expect(tip).toContainText('Make and edit PDF files.');
        const tipBox = (await tip.boundingBox())!;
        expect(clearOf(tipBox, wordBox), 'the description covers the word').toBe(true);
        expect(tipBox.x, 'the description runs off the window').toBeGreaterThanOrEqual(0);
        await shot(page, `slash-composer-${locale}`);
        expect(await audit(page)).toEqual([]);

        await page.mouse.move(5, 5);
        await expect(tip).toHaveCount(0);
    });

    test(`a sent message marks the skill it ran, with its description on hover (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await withSkillList(p);
            await p.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) => route.fulfill({
                json: { ...MESSAGES, messages: [{ ...MESSAGES.messages[0], content: sentence }, ...MESSAGES.messages.slice(1)] },
            }));
        });
        const mark = page.locator('.msg-user .skill-mention');
        await expect(mark).toHaveText('/pdf');
        await expect(page.locator('.msg-assistant .skill-mention')).toHaveCount(0);
        await mark.hover();
        const tip = page.getByRole('tooltip');
        await expect(tip).toContainText('Make and edit PDF files.');
        const [tipBox, markBox] = [(await tip.boundingBox())!, (await mark.boundingBox())!];
        expect(clearOf(tipBox, markBox), 'the description covers the word').toBe(true);
        await shot(page, `slash-chat-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

const BIG_LIBRARY = Array.from({ length: 600 }, (_, i) => ({
    id: `lib-${i}`, filename: `meeting-notes-${i}.txt`, filepath: `C:/library/meeting-notes-${i}.txt`, file_size: 512,
    chunk_count: 1, indexing_status: 'complete', indexed_at: NOW.toISOString(), last_accessed_at: null, sessions_using: 0,
}));

for (const locale of ['en', 'ar']) {
    // 600 attached documents drew 600 chips and pushed the message box off the screen.
    test(`a new chat with a whole large library attached keeps the message box on screen (${locale})`, async ({ page }) => {
        await open(page, '', locale, (p) => p.route('**/api/documents', (route) => route.fulfill({
            json: { documents: BIG_LIBRARY, total: 600, total_size_bytes: 307_200, total_chunks: 600 },
        })));
        const box = page.locator('.new-chat textarea').first();
        const onScreen = async (why: string) => {
            const r = (await box.boundingBox())!;
            const vh = page.viewportSize()!.height;
            expect(r.y >= 0 && r.y + r.height <= vh, `${why}: the message box is at y=${r.y}`).toBe(true);
        };
        await page.locator('.new-chat-docs .link-btn').first().click();
        await expect(page.locator('.new-chat-doc')).toHaveCount(5);
        await onScreen('five chips and +595 more');
        await shot(page, `new-chat-600-docs-${locale}`);
        await page.locator('.new-chat-doc-toggle').click();
        await expect(page.locator('.new-chat-doc')).toHaveCount(600);
        await onScreen('the whole list opened');
        await shot(page, `new-chat-600-docs-open-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

for (const locale of ['en', 'ar']) {
    test(`research mode: from the plus menu, as a chip, and in the box's prompt (${locale})`, async ({ page }) => {
        await open(page, '', locale);
        await pickFromAdd(page, 'research');
        const chip = page.locator('.new-chat .composer-chip-research');
        await expect(chip).toHaveAttribute('aria-pressed', 'true');
        await expect(page.locator('.new-chat textarea').first()).toHaveAttribute('placeholder', /research|يبحث/);
        await shot(page, `research-on-new-chat-${locale}`);
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.new-chat .composer-chip-research')).toEqual([]);

        // Another chat is not affected.
        await page.goto(`/#${ANSWER_SESSION}`);
        await expect(page.locator('.task-view .composer-input')).toBeVisible();
        const inChat = page.locator('main .composer-chip-research').first();
        await expect(inChat).toHaveCount(0);
        await pickFromAdd(page, 'research');
        await expect(inChat).toHaveAttribute('aria-pressed', 'true');
        await expect(page.locator('main textarea').first()).toHaveAttribute('placeholder', /research|يبحث/);
        await shot(page, `research-on-chat-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

for (const locale of ['en', 'ar']) {
    test(`the folder control says what it does, not GAIA's own folder name (${locale})`, async ({ page }) => {
        await open(page, '', locale, (p) => p.route('**/api/onboarding/start', (route) => route.fulfill({
            json: { cards: [], working_folder: { path: '/home/you/.gaia/documents', name: 'documents', gaia_folder: true, choosable: true } },
        })));
        await page.locator('.composer-add').click();
        await expect(page.locator('[data-add="folder"]')).toBeVisible();
        await expect(page.locator('.new-chat .composer')).not.toContainText('documents');
        await shot(page, `new-chat-add-folder-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

const GAIACPP_MISSING_START = {
    cards: [],
    working_folder: { path: '/home/you/projects/gaia', name: 'gaia', gaia_folder: false, choosable: false },
    skills_error: "the daemon refused to ensure the 'gaia' sidecar: Cannot start the GAIA agent: gaiacpp is chosen as the agent but it is not installed on this PC",
    agent_problem: {
        code: 'gaiacpp_missing',
        detail: 'gaiacpp is chosen as the agent but it is not installed on this PC (looked in: /home/you/.gaia/bin/gaiacpp).',
    },
};

for (const locale of ['en', 'ar']) {
    for (const gaiacpp of ['downloadable', 'unavailable'] as const) {
        test(`a chosen gaiacpp that isn't here explains how to recover (${gaiacpp}, ${locale})`, async ({ page }) => {
            await open(page, '', locale, async (p) => {
                await p.route('**/api/onboarding/start', (route) => route.fulfill({ json: GAIACPP_MISSING_START }));
                await withAgentPrograms(p, { gaiacpp });
            });
            const panel = page.locator('.agent-recovery');
            await expect(panel).toBeVisible();
            const action = panel.locator('.agent-recovery-actions button');
            await expect(action).toHaveCount(1);
            if (gaiacpp === 'unavailable') {
                await expect(action).toContainText(locale === 'ar' ? 'إعادة المحاولة' : 'Try again');
            }
            await expect(panel.locator('.new-chat-details-text')).toHaveCount(0);
            await shot(page, `new-chat-gaiacpp-missing-${gaiacpp}-${locale}`);
            expect(await audit(page)).toEqual([]);
            await panel.locator('.new-chat-details').click();
            await expect(panel.locator('.new-chat-details-text')).toBeVisible();
            await shot(page, `new-chat-gaiacpp-missing-${gaiacpp}-details-${locale}`);
            expect(await audit(page)).toEqual([]);
        });
    }

    test(`an open chat whose gaiacpp went missing offers a download under the turn (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await p.route('**/api/onboarding/start', (route) => route.fulfill({ json: GAIACPP_MISSING_START }));
            await p.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) => route.fulfill({
                json: { messages: GAIACPP_MISSING_TURN, total: GAIACPP_MISSING_TURN.length },
            }));
            await withAgentPrograms(p, { gaiacpp: 'downloadable' });
        });
        const turn = page.locator('[data-message-id="2"]');
        const panel = turn.locator('.agent-recovery');
        await expect(panel).toBeVisible();
        await expect(panel.locator('.agent-recovery-actions button')).toHaveCount(1);
        await shot(page, `chat-gaiacpp-missing-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}


const GAIACPP_MISSING_TURN = [
    { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'Plan three days in Lisbon.', created_at: NOW.toISOString(), rag_sources: null },
    {
        id: 2, session_id: ANSWER_SESSION, role: 'assistant', content: '', created_at: NOW.toISOString(), rag_sources: null, failed: true,
        agent_steps: [{ id: 1, type: 'error', label: 'Error', detail: "GAIA couldn't start its agent. Send your message again.", active: false, success: false, timestamp: 1 }],
    },
];

for (const locale of ['en', 'ar']) {
    test(`the sidebar waits for saved chats before declaring the list empty (${locale})`, async ({ page }) => {
        let release!: () => void;
        const held = new Promise<void>((resolve) => { release = resolve; });
        try {
            await open(page, '', locale, (p) => p.route((url) => url.pathname === '/api/sessions', async (route) => {
                await held;
                await route.fallback();
            }));
            const list = page.locator('.sb-list');
            await expect(list).toBeVisible();
            await expect(list).not.toContainText(translateBare(locale, 'sidebar.empty'));
            await expect(list.getByRole('status')).toContainText(translateBare(locale, 'app.loading'));
            await shot(page, `sidebar-loading-${locale}`);
        } finally {
            release();
        }
        await expect(page.locator('.sb-row').filter({ hasText: SESSIONS[0].title })).toBeVisible();
    });

    test(`chat titles in the sidebar use the whole row (${locale})`, async ({ page }) => {
        await open(page, '', locale);
        const row = page.locator('.sb-row').filter({ hasText: 'Compare two lease PDFs' });
        await expect(row).toBeVisible();
        const rowBox = (await row.boundingBox())!;
        const titleBox = (await row.locator('.sb-row-title').boundingBox())!;
        // Rename, pin and delete appear over the row on hover, not in space kept beside the title.
        expect(titleBox.width + 54, 'title cut short to leave room for hidden buttons').toBeGreaterThan(rowBox.width * 0.85);
        await row.hover();
        await expect(row.locator('.sb-row-delete')).toBeVisible();
        await shot(page, `sidebar-row-hover-${locale}`);
        expect(await audit(page)).toEqual([]);
        // While renaming, pin and delete sit beside the name box, not over the end of what is typed.
        await row.locator('.sb-row-rename').click();
        // The title gives way to the name box, so find the row by it now.
        const edit = page.locator('.sb-row-edit');
        await expect(edit).toBeFocused();
        const editBox = (await edit.boundingBox())!;
        const actionsBox = (await page.locator('.sb-row:has(.sb-row-edit) .sb-row-actions').boundingBox())!;
        const overlap = Math.min(editBox.x + editBox.width, actionsBox.x + actionsBox.width) - Math.max(editBox.x, actionsBox.x);
        expect(overlap, 'pin and delete cover the name being typed').toBeLessThanOrEqual(0);
    });

    // The sidebar once read as one blob: same size and weight everywhere, a gold unread dot.
    test(`sidebar rows have a type hierarchy, a selection pill and a status for what is unread (${locale})`, async ({ page }) => {
        const unreadTitle = SESSIONS[1].title;
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await p.route((url) => url.pathname === '/api/sessions', (route) => (route.request().method() === 'GET'
                ? route.fulfill({ json: { sessions: SESSIONS.map((s) => (s.title === unreadTitle ? { ...s, unread: true, last_run_status: 'done' } : s)), total: SESSIONS.length } })
                : route.fallback()));
        });
        const active = page.locator('.sb-row.is-active');
        await expect(active).toBeVisible();
        await expect(page.locator('.sb-row.is-unread .status-ring.is-ready')).toBeVisible();
        await page.mouse.move(700, 450);
        await shot(page, `sidebar-hierarchy-${locale}`);
        const m = await page.evaluate(() => {
            const probe = document.createElement('span');
            probe.style.cssText = 'position:absolute;background:var(--bg-selected);color:var(--status-ready)';
            document.body.append(probe);
            const want = getComputedStyle(probe);
            const pill = want.backgroundColor;
            const ready = want.color;
            probe.remove();
            const css = (sel: string) => getComputedStyle(document.querySelector(sel)!);
            const groups = [...document.querySelectorAll('.sb-group')];
            const gaps = groups.slice(1).map((g, i) => g.getBoundingClientRect().top - groups[i].getBoundingClientRect().bottom);
            const row = css('.sb-row.is-active');
            return {
                titleSize: css('.sb-row-title').fontSize, titleWeight: css('.sb-row:not(.is-unread, .is-active) .sb-row-title').fontWeight,
                selectedWeight: css('.sb-row.is-active .sb-row-title').fontWeight,
                navSize: css('.sb-nav-item').fontSize, navWeight: css('.sb-nav-item').fontWeight,
                labelSize: css('.sb-group-label').fontSize,
                word: css('.sb-row.is-unread .status-word').color, ready,
                unreadWeight: css('.sb-row.is-unread .sb-row-title').fontWeight,
                pillFill: row.backgroundColor, pill, pillBorder: row.borderTopWidth,
                gaps,
                kbd: document.querySelectorAll('.sb-nav-kbd').length,
            };
        });
        expect(m.titleSize, 'chat title size').toBe('14px');
        expect(Number(m.titleWeight), 'chat title weight').toBe(400);
        expect(Number(m.unreadWeight), 'an unread chat is no heavier than a read one').toBeGreaterThan(Number(m.titleWeight));
        expect(m.navSize, 'nav label size').toBe('14px');
        expect(Number(m.navWeight), 'nav label weight').toBe(400);
        expect(Number(m.selectedWeight), 'the selected chat is no heavier than the rest').toBeGreaterThan(Number(m.titleWeight));
        expect(m.labelSize, 'group label size').toBe('11px');
        expect(m.word, 'an unread answer does not say Ready in the ready colour').toBe(m.ready);
        expect(m.pillFill, 'selected row is not the selected surface').toBe(m.pill);
        expect(m.pillBorder, 'selected row has a border').toBe('0px');
        for (const gap of m.gaps) expect(gap, 'groups sit too close together').toBeGreaterThanOrEqual(23);
        expect(m.kbd, 'New chat still shows a shortcut box').toBe(0);
        expect(await audit(page)).toEqual([]);

        // A message hit shows a second line: smaller and lighter than the title above it.
        await page.route((url) => url.pathname === '/api/sessions/search', (route) => route.fulfill({ json: {
            query: 'permit', truncated: false,
            results: [{ session_id: ANSWER_SESSION, title: SESSIONS[0].title, field: 'message', snippet: { before: 'Maya: send the trail-', match: 'permit', after: ' renewal to the county by Sep 5.' } }],
        } }));
        await page.locator('.sb-search input').fill('permit');
        const snippet = page.locator('.sb-row-snippet');
        await expect(snippet).toBeVisible();
        await shot(page, `sidebar-hierarchy-snippet-${locale}`);
        const line = await snippet.evaluate((el) => ({ size: getComputedStyle(el).fontSize, weight: getComputedStyle(el).fontWeight }));
        expect(line.size, 'second line size').toBe('12px');
        expect(Number(line.weight), 'second line weight').toBeLessThan(500);
        expect(await audit(page)).toEqual([]);
    });

    test(`the collapsed sidebar keeps its icons centred (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await p.addInitScript(() => window.localStorage.setItem('gaia-chat-sidebar-collapsed', 'true'));
        });
        const sb = page.locator('.sb.is-collapsed');
        await expect(sb).toBeVisible();
        await page.mouse.move(700, 450);
        await shot(page, `sidebar-collapsed-${locale}`);
        const off = await sb.evaluate((el) => {
            const box = el.getBoundingClientRect();
            const mid = box.left + (box.width - 1) / 2;
            return [...el.querySelectorAll('.sb-nav-item svg')].map((svg) => {
                const r = svg.getBoundingClientRect();
                return Math.abs(r.left + r.width / 2 - mid);
            });
        });
        expect(off.length).toBeGreaterThan(0);
        for (const d of off) expect(d, 'a collapsed nav icon is off centre').toBeLessThanOrEqual(2);
        expect(await audit(page)).toEqual([]);
    });

    test(`right-clicking a sidebar chat opens its context menu cleanly (${locale})`, async ({ page }) => {
        await open(page, '', locale);
        const row = page.locator('.sb-row').filter({ hasText: 'Compare two lease PDFs' });
        await expect(row).toBeVisible();
        await row.click({ button: 'right' });
        const menu = page.getByRole('menu');
        await expect(menu).toBeVisible();
        await expect(menu).toHaveCSS('opacity', '1');
        await expect(menu.getByRole('menuitem')).toHaveCount(6);
        const idEl = menu.locator('.sb-row-menu-id');
        await expect(idEl).toHaveAttribute('dir', 'ltr');
        await expect(idEl).toHaveCSS('direction', 'ltr');
        const box = (await menu.boundingBox())!;
        const vp = page.viewportSize()!;
        expect(box.x).toBeGreaterThanOrEqual(0);
        expect(box.y).toBeGreaterThanOrEqual(0);
        expect(box.x + box.width).toBeLessThanOrEqual(vp.width);
        expect(box.y + box.height).toBeLessThanOrEqual(vp.height);
        await shot(page, `sidebar-context-menu-${locale}`);
        expect(await audit(page)).toEqual([]);
    });

    test(`twenty chats of every kind keep their icons and marks in line, and the icon picker fits (${locale})`, async ({ page }) => {
        const chats = [
            ['Weekend in Lisbon', 'travel', { pinned: true }], ['Why the login test fails', 'bug', { last_run_status: 'done', unread: true }],
            ['Rename my scanned receipts', 'tasks', { last_run_status: 'failed' }], ['Sleep and headaches', 'health', { private: true }],
            ['Hello there', 'chat'], ['وصفة حساء العدس', 'food'], ['رحلة إلى عمّان', 'travel', { private: true }], ['Reply to the landlord', 'mail'],
            ['Python script to rename files', 'code'], ['Monthly household budget', 'money'], ['Birthday plan for Maya', 'party'],
            ['Lease agreement questions', 'legal'], ['Quantum tunnelling explained from the very beginning', 'science'], ['New laptop comparison', 'computer'],
            ['Tomato plants turning yellow', 'nature'], ['Team offsite agenda', 'calendar'], ['Guitar practice chords', 'music'],
            ['Investor pitch deck', 'presentation'], ['Half marathon plan', 'sport'], ['An icon from a newer version', 'hologram'],
        ].map(([title, icon, over], i) => ({
            ...SESSIONS[1], id: `icon-${i}`, title, icon, icon_hue: CHAT_ICONS[icon as ChatIconName]?.hue ?? 'gold', icon_is_custom: i === 0,
            updated_at: new Date(NOW.getTime() - i * 9 * 3_600_000).toISOString(), ...(over as object),
        }));
        await open(page, '', locale, (p) => p.route((url) => url.pathname === '/api/sessions',
            (route) => route.fulfill({ json: { sessions: chats, total: chats.length } })));
        await expect(page.locator('.sb-row')).toHaveCount(20);
        await expect(page.locator('.sb-row .chat-icon')).toHaveCount(18);
        await expect(page.locator('.sb-row .status-ring')).toHaveCount(2);
        const starts = await page.locator('.sb-row-lead').evaluateAll((els) => els.map((e) => Math.round(e.getBoundingClientRect().left)));
        expect(new Set(starts).size, 'the icon column is ragged').toBe(1);
        await shot(page, `sidebar-chat-icons-${locale}`);
        expect(await audit(page)).toEqual([]);

        // Its first frame, not only where it settles: it was once drawn outside the window first.
        await page.evaluate(() => new MutationObserver((_, seen) => {
            const el = document.querySelector('.icon-picker');
            if (!el) return;
            document.body.dataset.pickerEdge = String(el.getBoundingClientRect().right);
            seen.disconnect();
        }).observe(document.body, { childList: true }));
        await page.locator('.sb-row').first().click({ button: 'right' });
        await page.getByRole('menuitem').nth(1).click();
        const picker = page.locator('.icon-picker');
        await expect(picker.getByRole('radio', { checked: true })).toHaveCount(2);
        await expect(picker.locator('.icon-picker-auto')).toBeVisible();
        const firstEdge = await page.evaluate(() => Number(document.body.dataset.pickerEdge));
        expect(firstEdge).toBeGreaterThan(0);
        expect(firstEdge, 'the picker opens outside the window').toBeLessThanOrEqual(page.viewportSize()!.width);
        const box = (await picker.boundingBox())!;
        expect(box.x).toBeGreaterThanOrEqual(0);
        expect(box.x + box.width).toBeLessThanOrEqual(page.viewportSize()!.width);
        await shot(page, `sidebar-icon-picker-${locale}`);
        expect(await audit(page)).toEqual([]);
    });

    test(`the chat search box keeps the interface direction whatever script is typed (${locale})`, async ({ page }) => {
        await open(page, '', locale);
        const search = page.getByRole('searchbox');
        const uiDir = locale === 'ar' ? 'rtl' : 'ltr';
        await expect(page.locator('html')).toHaveAttribute('dir', uiDir);
        for (const typed of ['العربية', 'lease']) {
            await search.fill(typed);
            // The box's own direction places its clear button; only the typed text may flip.
            await expect(search, `typing "${typed}" flipped the box`).toHaveCSS('direction', uiDir);
            await expect(search, 'typed text no longer takes its own direction').toHaveCSS('unicode-bidi', 'plaintext');
        }
        await search.fill('العربية');
        await shot(page, `sidebar-search-arabic-typed-${locale}`);
    });
}

for (const locale of ['en', 'ar']) {
    for (const [where, hash] of [['new chat', ''], ['chat', `#${ANSWER_SESSION}`]] as const) {
        for (const width of [1440, 390]) {
            test(`the plus menu names everything a message can take, with what each does, in a ${where} (${locale}, ${width}px)`, async ({ page }) => {
                await page.setViewportSize({ width, height: 844 });
                await open(page, hash, locale);
                await page.locator('.composer-add').click();
                const menu = page.locator('.add-menu');
                await expect(menu.locator('[data-add="files"]')).toBeFocused();
                expect(await menu.locator('[data-add]').evaluateAll((rows) => rows.map((el) => el.getAttribute('data-add'))))
                    .toEqual(expect.arrayContaining(['files', 'skill', 'research', 'private']));
                if (locale === 'ar') expect(await untranslated(page, '.add-menu')).toEqual([]);
                await shot(page, `add-menu-${hash ? 'chat' : 'new-chat'}-${width}-${locale}`);
                const problems = await audit(page);
                expect(width > 480 ? problems : problems.filter((p) => /composer|popover|scrolls sideways/.test(p))).toEqual([]);
                const box = (await menu.boundingBox())!;
                expect(box.x).toBeGreaterThanOrEqual(0);
                expect(box.x + box.width).toBeLessThanOrEqual(width);
                expect(box.y).toBeGreaterThanOrEqual(0);
            });
        }
    }
}

for (const locale of ['en', 'ar']) {
    test(`the keyboard shortcuts sheet (${locale})`, async ({ page }) => {
        await open(page, '', locale, withDesktopBridges);
        await page.locator('textarea').first().focus();
        await page.keyboard.press('Control+/');
        await expect(page.locator('.shortcuts-dialog')).toBeVisible();
        await expect(page.locator('.shortcuts-dialog kbd', { hasText: 'Ctrl++' })).toBeVisible();
        await shot(page, `shortcuts-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

const LONG_TITLES = {
    latin: 'My own typed question Give me a banana bread recipe with walnuts and brown butter',
    arabic: 'سؤالي الذي كتبته بنفسي أعطني وصفة خبز الموز مع الجوز والزبدة البنية',
};

for (const locale of ['ar', 'en']) {
    for (const [script, title] of Object.entries(LONG_TITLES)) {
        // The hover buttons once covered a Latin title's start in Arabic: "ed question Give m…".
        test(`a hovered ${script} chat title keeps its start in view and its "…" at its end (${locale})`, async ({ page }) => {
            await open(page, '', locale, async (p) => {
                await p.route((url) => url.pathname === '/api/sessions', (route) => (route.request().method() === 'GET'
                    ? route.fulfill({ json: { sessions: [{ ...SESSIONS[1], title }], total: 1 } })
                    : route.fallback()));
            });
            const row = page.locator('.sb-row').first();
            await row.hover();
            await expect(row.locator('.sb-row-delete')).toBeVisible();
            await shot(page, `sidebar-row-hover-${script}-${locale}`);
            const m = await row.evaluate((li) => {
                const el = li.querySelector('.sb-row-title')!;
                const box = el.getBoundingClientRect();
                const actions = li.querySelector('.sb-row-actions')!.getBoundingClientRect();
                const range = document.createRange();
                range.setStart(el.firstChild!, 0);
                range.setEnd(el.firstChild!, 1);
                const first = range.getBoundingClientRect();
                return {
                    direction: getComputedStyle(el).direction,
                    cut: el.scrollWidth > el.clientWidth,
                    overlap: Math.min(box.right, actions.right) - Math.max(box.left, actions.left),
                    firstShown: first.left >= box.left - 1 && first.right <= box.right + 1,
                };
            });
            expect(m.direction, 'the title reads in its own direction').toBe(script === 'latin' ? 'ltr' : 'rtl');
            expect(m.cut, 'the title is long enough to be cut').toBe(true);
            expect(m.firstShown, "the title's first letter is in view").toBe(true);
            expect(m.overlap, 'rename, pin and delete cover the title').toBeLessThanOrEqual(0);
        });
    }
}

const NEXT_CHAT = SESSIONS[1];
const NEXT_CHAT_MESSAGES = {
    ...MESSAGES,
    messages: MESSAGES.messages.map((m) => ({ ...m, session_id: NEXT_CHAT.id, content: m.role === 'user' ? 'Draft the volunteer email' : 'Here is a draft for the Kestrel trail crew.' })),
};

for (const locale of ['ar', 'en']) {
    // The open chat was deleted from another window: the view once kept its messages under a "New chat" header (#10931).
    test(`a chat deleted elsewhere leaves the screen for the next chat (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, (p) => answersLike(p, NEXT_CHAT.id, NEXT_CHAT_MESSAGES));
        await expect(page.locator('.msg-assistant').first()).toContainText('Rainier this weekend');
        const remaining = SESSIONS.filter((s) => s.id !== ANSWER_SESSION);
        await page.route((url) => url.pathname === '/api/sessions', (route) => (route.request().method() === 'GET'
            ? route.fulfill({ json: { sessions: remaining, total: remaining.length } })
            : route.fallback()));
        // The chat list is checked every 5 s; the event stream stays quiet in these scenes.
        await expect(page.locator('.sb-row')).toHaveCount(remaining.length, { timeout: 15_000 });
        await expect(page.locator('.task-title')).toContainText(NEXT_CHAT.title);
        await expect(page.locator('.sb-row.is-active .sb-row-title')).toContainText(NEXT_CHAT.title);
        await expect(page.locator('.msg-assistant')).toHaveCount(1);
        await expect(page.locator('.msg-assistant')).toContainText('Kestrel trail crew');
        await shot(page, `chat-deleted-elsewhere-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

const START_TASKS = {
    cards: [
        { skill: 'document-brief', title: 'Ask about your documents', note: '12 indexed documents', prompt: 'Using my indexed documents, give me the key points and anything I should act on.', needs_input: false },
        { skill: 'research-report', title: 'Research a topic', note: 'A cited report from the web', prompt: 'Research and write a short cited report on: ', needs_input: true },
        { skill: 'coding', title: 'Work on code', note: 'In gaia', prompt: 'Look around gaia and tell me what this project does.', needs_input: false },
    ],
    working_folder: { path: '/home/you/projects/gaia', name: 'gaia', gaia_folder: false, choosable: true },
};

for (const locale of ['ar', 'en']) {
    for (const tasks of [false, true]) {
        for (const width of [1200, 390]) {
            test(`new-chat starters fit in ${locale} at ${width}px${tasks ? ", with this PC's tasks" : ''}`, async ({ page }) => {
                await page.setViewportSize({ width, height: 900 });
                await open(page, '', locale, tasks ? (p) => p.route('**/api/onboarding/start', (route) => route.fulfill({ json: START_TASKS })) : undefined);
                const chips = page.locator('.try-chip');
                await expect(chips).toHaveCount(3);
                await expect(chips.first()).toBeVisible();
                if (locale === 'ar') await expect(chips.first()).toContainText(tasks ? 'اسأل عن مستنداتك' : 'وصفة');
                if (tasks) await expect(chips.last()).toContainText(locale === 'ar' ? 'وصفة' : 'Recipe');
                await shot(page, `starters-${locale}-${width}${tasks ? '-tasks' : ''}`);
                if (width >= 1200) {
                    const tops = await chips.evaluateAll((els) => els.map((el) => Math.round(el.getBoundingClientRect().top)));
                    expect(new Set(tops).size, 'the starters sit in one row').toBe(1);
                }
                // The closed sidebar drawer waits off screen at phone width; judge the chips.
                const problems = (await audit(page)).filter((p) => p.includes('try-chip') || p.includes('scrolls sideways'));
                expect(problems).toEqual([]);
                if (width >= 1200 && tasks) {
                    const labels = await chips.allTextContents();
                    const from = (await chips.first().boundingBox())!;
                    const to = (await chips.last().boundingBox())!;
                    await page.mouse.move(from.x + 20, from.y + 20);
                    await page.mouse.down();
                    await page.mouse.move(to.x + 20, to.y + 20, { steps: 8 });
                    await page.mouse.up();
                    await expect(chips).toHaveText([labels[1], labels[2], labels[0]]);
                    const input = page.locator('.composer-input');
                    await expect(input).toHaveValue('');
                    await chips.last().click();
                    await expect(input).not.toHaveValue('');
                }
            });
        }
    }
}

test('finished answer', async ({ page }) => {
    await open(page, `#${ANSWER_SESSION}`);
    await expect(page.getByText('Action items from Aug 28')).toBeVisible();
    await expect(page.locator('.resource-strip')).toHaveCount(0);
    expect(await audit(page)).toEqual([]);
});

test('a finished answer gets the full width until the session panel is asked for', async ({ page }) => {
    await page.setViewportSize({ width: 1200, height: 900 });
    await open(page, `#${ANSWER_SESSION}`, 'en');
    await expect(page.getByText('Action items from Aug 28')).toBeVisible();
    await expect(page.locator('.session-panel')).toHaveCount(0);
    await page.getByRole('button', { name: 'Show session panel' }).click();
    await expect(page.locator('.session-panel.is-docked')).toBeVisible();
    expect(await audit(page)).toEqual([]);
});

test("a reply that makes the chat's first file opens the session panel beside it", async ({ page }) => {
    const path = 'C:\\Users\\me\\Documents\\packing-list.md';
    const summary = { pages: [], documents: [], sites: [], cost: { kind: 'local' }, files: [{ path, name: 'packing-list.md', openable: true }] };
    await page.addInitScript(streamThenWait, [{ type: 'done', content: 'I wrote your packing list.', message_id: 9, turn_summary: summary }]);
    await open(page, `#${ANSWER_SESSION}`, 'en', async (p) => {
        await p.route(`**/api/sessions/${ANSWER_SESSION}/outputs`, json({
            session_id: ANSWER_SESSION,
            items: [{
                id: 'o1', kind: 'file', name: 'packing-list.md', path, detail: null,
                message_id: 9, created_at: null, change: 'created', state: 'present', openable: true, revealable: true,
            }],
        }));
        await p.route('**/api/files/status', json({ files: [{ path, exists: true, mtime: null }] }));
    });
    await expect(page.locator('.session-panel')).toHaveCount(0);
    const box = page.getByRole('textbox').first();
    await box.fill('Write me a packing list');
    await box.press('Enter');
    await expect(page.getByText('I wrote your packing list.')).toBeVisible();
    const panel = page.locator('.session-panel.is-docked');
    await expect(panel.locator('[data-section="outputs"]')).toContainText('packing-list.md');
    await expect(panel.getByText('packing-list.md', { exact: true })).toHaveCount(1);
    expect(await page.evaluate(() => document.activeElement?.closest('.session-panel') ?? null)).toBeNull();
    expect(await audit(page)).toEqual([]);
});

for (const locale of ['en', 'ar'] as const) {
    test(`an output says what it was made from, on its row's own edge (${locale})`, async ({ page }) => {
        await page.setViewportSize({ width: 1200, height: 900 });
        const row = (id: string, kind: string, name: string, detail: string) => ({
            id, kind, name, path: `C:\\Users\\me\\.gaia\\cache\\${name}`, detail,
            message_id: 2, created_at: null, change: null, state: 'present', openable: true, revealable: true,
        });
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await p.route(`**/api/sessions/${ANSWER_SESSION}/outputs`, json({
                session_id: ANSWER_SESSION,
                items: [
                    row('o1', 'audio', 'dictation_notes_20261129_210756_42e510.mp3', 'notes.md'),
                    row('o2', 'image', 'image_1.png', 'قطة على حصيرة عند الغروب'),
                    row('o3', 'audio', 'music_1.wav', 'A slow lo-fi piano loop with soft rain and a warm vinyl crackle, ninety seconds long'),
                ],
            }));
        });
        await page.getByRole('button', { name: /Show session panel|إظهار لوحة الجلسة/ }).click();
        const section = page.locator('.session-panel [data-section="outputs"]');
        const header = section.locator('[aria-expanded]').first();
        if ((await header.getAttribute('aria-expanded')) === 'false') await header.click();
        const details = section.locator('.sp-item-detail');
        await expect(details).toHaveCount(3);
        await expect(details.nth(0)).toHaveText('notes.md');
        // Every detail sits on the row's edge whatever its own script: left in English, right in Arabic.
        const edge = locale === 'ar' ? 'right' : 'left';
        for (let i = 0; i < 3; i++) await expect(details.nth(i)).toHaveCSS('text-align', edge);
        // A long prompt stays one line and fades at the panel's edge rather than spilling past it.
        await expect(details.nth(2)).toHaveCSS('white-space', 'nowrap');
        await shot(page, `outputs-made-from-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

test('a chat at phone width goes straight from the header to the conversation', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await open(page, `#${ANSWER_SESSION}`);
    await expect(page.getByText('Action items from Aug 28')).toBeVisible();
    await expect(page.locator('.resource-strip')).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'استخدام الموارد' })).toHaveAttribute('aria-pressed', 'false');
    await page.screenshot({ path: 'visual/test-results/chat-ar-phone-no-strip.png' });
});

const RECIPE_CARD = {
    kind: 'guide', guideType: 'recipe', title: 'خبز الموز', description: 'رطب وسهل التحضير.',
    notes: 'يحفظ ثلاثة أيام.', servings: 8,
    items: ['2 cups flour', '3 ripe bananas', '1/2 cup sugar', '1 teaspoon baking soda'],
    steps: ['Mix: اخلط المكونات الجافة', 'Bake 60 minutes at 350°F'],
};
const LOAN_CARD = {
    kind: 'calculator', calculator: 'loan', title: '', currency: 'EUR',
    inputs: { amount: 300_000, annualRatePercent: 6.5, years: 30, downPayment: 60_000 },
};

async function withGuideCards(page: Page): Promise<void> {
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                messages: [
                    { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'وصفة خبز الموز وقسط قرض', created_at: NOW.toISOString(), rag_sources: null },
                    {
                        id: 2, session_id: ANSWER_SESSION, role: 'assistant', content: 'بالهناء والشفاء.', created_at: NOW.toISOString(), rag_sources: null,
                        agent_steps: [
                            { id: 1, type: 'tool', tool: 'guides/show_recipe', active: false, success: true, render: 'guide', data: RECIPE_CARD },
                            { id: 2, type: 'tool', tool: 'calculators/show_loan_calculator', active: false, success: true, render: 'calculator', data: LOAN_CARD },
                        ],
                    },
                ],
                total: 2,
            },
        }),
    );
}

for (const locale of ['ar', 'en']) {
    test(`recipe and loan cards lay out in the interface direction (${locale})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withGuideCards);
        await expect(page.locator('.render-guide__title', { hasText: 'خبز الموز' })).toBeVisible();
        await expect(page.locator('.render-calc')).toBeVisible();
        // The card's buttons are its own explanation: no tip banner over them.
        await expect(page.locator('.render-guide [role="note"]')).toHaveCount(0);
        expect(await audit(page)).toEqual([]);
        const boxDrop = await page.locator('.render-calc__field').evaluateAll((fields) =>
            fields.map((f) => Math.round(f.querySelector('.render-calc__box')!.getBoundingClientRect().top - f.getBoundingClientRect().top)));
        expect(new Set(boxDrop).size, `every field puts its box in the same place, got ${boxDrop}`).toBe(1);
        await page.locator('.render-guide').first().screenshot({ path: info.outputPath(`guide-card-${locale}.png`) });
        await page.locator('.render-calc').screenshot({ path: info.outputPath(`loan-card-${locale}.png`) });
    });
}

const PICTURE = '<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="800"><rect width="1200" height="800" fill="#6a8fd8"/><circle cx="880" cy="240" r="110" fill="#ffe08a"/></svg>';

async function withSentImages(page: Page): Promise<void> {
    await page.route('**/api/files/uploads/*', (route) => route.fulfill({ status: 200, contentType: 'image/svg+xml', body: PICTURE }));
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                messages: [{
                    id: 1, session_id: ANSWER_SESSION, role: 'user', created_at: NOW.toISOString(), rag_sources: null,
                    content: 'ما رأيك؟\n\n![a.png](/api/files/uploads/a1.png)\n![b.png](/api/files/uploads/b2.png)\n![c.png](/api/files/uploads/c3.png)',
                }],
                total: 1,
            },
        }),
    );
}

for (const locale of ['ar', 'en']) {
    test(`sent images are small tiles, and the viewer steps the way the page reads (${locale})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withSentImages);
        const tiles = page.locator('.image-thumb');
        await expect(tiles).toHaveCount(3);
        for (const box of await tiles.evaluateAll((els) => els.map((el) => el.getBoundingClientRect().height))) {
            expect(box).toBeLessThanOrEqual(160);
        }
        expect(await audit(page)).toEqual([]);
        await tiles.first().click();
        const dialog = page.getByRole('dialog');
        await expect(dialog).toBeVisible();
        const prev = await dialog.locator('.image-viewer-prev').boundingBox();
        const next = await dialog.locator('.image-viewer-next').boundingBox();
        expect(locale === 'ar' ? prev!.x > next!.x : prev!.x < next!.x, 'previous sits at the start edge').toBe(true);
        const img = await dialog.locator('.image-viewer-img').boundingBox();
        expect(img!.x).toBeGreaterThanOrEqual(0);
        expect(img!.x + img!.width).toBeLessThanOrEqual(1400);
        expect(await audit(page)).toEqual([]);
        await page.screenshot({ path: info.outputPath(`image-viewer-${locale}.png`) });
    });
}

const LONG_ATTACHMENT_NAME = 'a-very-long-meeting-recording-from-the-planning-session-with-dana-and-the-whole-team.wav';

async function withSentLongAttachment(page: Page): Promise<void> {
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                messages: [
                    {
                        id: 1, session_id: ANSWER_SESSION, role: 'user', created_at: NOW.toISOString(), rag_sources: null,
                        content: `Please transcribe this recording.\n\n[${LONG_ATTACHMENT_NAME}](/api/files/uploads/recording.wav)`,
                    },
                    { id: 2, session_id: ANSWER_SESSION, role: 'assistant', created_at: NOW.toISOString(), rag_sources: null, content: 'Done, I transcribed it.' },
                ],
                total: 2,
            },
        }),
    );
}

for (const locale of ['ar', 'en']) for (const width of [390, 1200]) {
    test(`a deleted message offers Undo above the message box (${locale}, ${width}px)`, async ({ page }) => {
        await page.setViewportSize({ width, height: 844 });
        await open(page, `#${ANSWER_SESSION}`, locale);
        const answer = page.locator('.msg-assistant').last();
        await answer.locator('.msg-delete').click();
        const bar = page.locator('.input-column .undo-bar');
        await expect(bar.locator('.undo-bar-btn')).toBeFocused();
        await expect(answer).toHaveCount(0);
        await shot(page, `message-deleted-${locale}-${width}`);
        // The closed sidebar drawer waits off screen on a phone; judge the bar there.
        const problems = (await audit(page)).filter((p) => width > 480 || /undo|scrolls sideways/.test(p));
        expect(problems).toEqual([]);
        const box = (await bar.boundingBox())!;
        expect(box.x >= 0 && box.x + box.width <= width, 'the Undo bar runs off screen').toBe(true);
        await bar.locator('.undo-bar-btn').click();
        await expect(answer).toBeVisible();
    });
}

for (const locale of ['ar', 'en']) {
    test(`a sent message shows a long attachment name shortened, on one line (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withSentLongAttachment);
        const link = page.locator('.msg-user .attachment-link');
        await expect(link).toBeVisible();
        // Shortened as the composer chip shortens it, never the whole name.
        expect((await link.textContent())!.length).toBeLessThanOrEqual(33);
        await link.scrollIntoViewIfNeeded();
        const oneLine = async () => {
            const boxes = await page.evaluate(() => {
                const el = document.querySelector('.msg-user .attachment-link')!;
                const bubble = document.querySelector('.msg-user .msg-body')!;
                const a = el.getBoundingClientRect();
                const b = bubble.getBoundingClientRect();
                return { inside: a.left >= b.left - 1 && a.right <= b.right + 1, oneLine: el.scrollHeight <= el.clientHeight + 1 };
            });
            expect(boxes.oneLine, 'the name stays on one line instead of wrapping mid-word').toBe(true);
            expect(boxes.inside, 'the name stays inside its bubble').toBe(true);
        };
        await oneLine();
        await shot(page, `sent-long-attachment-${locale}`);
        expect(await audit(page)).toEqual([]);
        await page.setViewportSize({ width: 390, height: 844 });
        await link.scrollIntoViewIfNeeded();
        await expect(link).toBeVisible();
        await oneLine();
        // No audit after resizing from desktop: the audit flags the sidebar drawer, which the
        // resize leaves off screen, and phone-width layout has its own scenes.
        await shot(page, `sent-long-attachment-${locale}-narrow`);
    });
}

const REMOTE_PICTURE_HOST = 'https://images.example.com';

async function withReplyImages(page: Page): Promise<string[]> {
    const remoteRequests: string[] = [];
    await page.route(`${REMOTE_PICTURE_HOST}/**`, (route) => {
        remoteRequests.push(route.request().url());
        return route.fulfill({ status: 200, contentType: 'image/svg+xml', body: PICTURE });
    });
    await page.route('**/api/files/uploads/*', (route) => route.fulfill({ status: 200, contentType: 'image/svg+xml', body: PICTURE }));
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                messages: [
                    { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'أرني الرسم البياني', created_at: NOW.toISOString(), rag_sources: null },
                    {
                        id: 2, session_id: ANSWER_SESSION, role: 'assistant', created_at: NOW.toISOString(), rag_sources: null,
                        content: 'هذا هو الرسم البياني:\n\n'
                            + `![مبيعات الربع الثالث](${REMOTE_PICTURE_HOST}/q3.png?notes=private)\n\n`
                            + `Quarterly revenue chart: ![Q3 revenue by region](${REMOTE_PICTURE_HOST}/q3-region.png)\n\n`
                            + 'لقطة الشاشة التي أرسلتها:\n\n![screenshot.png](/api/files/uploads/s1.png)',
                    },
                ],
                total: 2,
            },
        }),
    );
    return remoteRequests;
}

for (const locale of ['ar', 'en']) {
    test(`a reply's remote images are links that load nothing, its uploads still show (${locale})`, async ({ page }, info) => {
        let remote: string[] = [];
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => { remote = await withReplyImages(p); });
        const links = page.locator('a.md-remote-image');
        await expect(links).toHaveCount(2);
        await expect(links.first()).toHaveText('مبيعات الربع الثالث');
        await expect(page.locator('.md-content img[src*="images.example.com"]')).toHaveCount(0);
        const upload = page.locator('img.md-image');
        await expect(upload).toBeVisible();
        expect(await upload.evaluate((el: HTMLImageElement) => el.complete && el.naturalWidth > 0), 'the uploaded image loads').toBe(true);
        expect(await audit(page)).toEqual([]);
        expect(remote, 'no remote image was fetched').toEqual([]);
        await page.screenshot({ path: info.outputPath(`reply-images-${locale}.png`) });
    });
}

const RAW_MODEL_ERROR = "Failed to start the query run: Failed to preload Lemonade model 'no-such-model-xyz-123' with ctx_size=65536 "
    + "on idle server at http://localhost:64679/api/v1: Failed to auto-download 'no-such-model-xyz-123': Download failed: "
    + 'When registering a new model, the model name must include the `user` namespace. Received: no-such-model-xyz-123';

async function withFailedTurn(page: Page): Promise<void> {
    const model = 'no-such-model-xyz-123';
    await page.route('**/api/providers/active', (route) => route.fulfill({
        json: { provider: 'local', model, label: model, remote: false, is_default: false, is_custom: true, restore: { status: 'none', message: null } },
    }));
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                messages: [
                    { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'Say hello.', created_at: NOW.toISOString(), rag_sources: null },
                    {
                        id: 2, session_id: ANSWER_SESSION, role: 'assistant', content: RAW_MODEL_ERROR, created_at: NOW.toISOString(), rag_sources: null,
                        failed: true, retryable: false, stats: { model, seconds: 2 },
                        agent_steps: [{ id: 1, type: 'error', label: 'Error', detail: RAW_MODEL_ERROR, active: false, success: false }],
                    },
                ],
                total: 2,
            },
        }),
    );
}

for (const locale of ['ar', 'en']) {
    test(`a failed turn offers a model choice and clearing the failed ID, with the server error under Details (${locale})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withFailedTurn);
        const reply = page.locator('.msg-error');
        await expect(reply.locator('.msg-failed-lead')).toBeVisible();
        await expect(reply.locator('details.msg-failed-details')).not.toHaveAttribute('open', '');
        // Collapsed, the server's words are not on screen.
        await expect(reply.locator('.msg-failed-details .md-content')).toBeHidden();
        await expect(reply.getByRole('button', { name: /Choose a model|اختيار نموذج/ })).toBeVisible();
        await expect(reply.getByRole('button', { name: /Clear custom model ID|مسح معرّف النموذج المخصص/ })).toBeVisible();
        await expect(reply.locator('.msg-stats')).toHaveCSS('opacity', '1');
        expect(await audit(page)).toEqual([]);
        await reply.screenshot({ path: info.outputPath(`failed-turn-${locale}.png`) });
        await reply.locator('.msg-failed-details summary').click();
        await expect(reply.locator('.msg-failed-details .md-content')).toBeVisible();
        expect(await audit(page)).toEqual([]);
        await reply.screenshot({ path: info.outputPath(`failed-turn-open-${locale}.png`) });
    });

    test(`a turn that failed on damaged memory offers Open Memory (${locale})`, async ({ page }) => {
        const said = "GAIA's memory file is damaged: C:\\Users\\you\\.gaia\\memory.db. Nothing was changed. "
            + 'Open Memory and press Repair memory to set it aside and keep the memories that can still be read.';
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await withMemory(p);
            await p.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) => route.fulfill({ json: {
                messages: [
                    { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'Say hello.', created_at: NOW.toISOString(), rag_sources: null },
                    {
                        id: 2, session_id: ANSWER_SESSION, role: 'assistant', content: said, created_at: NOW.toISOString(), rag_sources: null,
                        agent_steps: [{ id: 1, type: 'error', label: 'Error', detail: said, active: false, success: false }],
                    },
                ],
                total: 2,
            } }));
        });
        const reply = page.locator('.msg-error');
        await expect(reply.locator('.msg-failed-lead')).toBeVisible();
        await shot(page, `chat-memory-damaged-${locale}`);
        expect(await audit(page)).toEqual([]);
        await reply.locator('.msg-try-again', { hasText: 'Open Memory' }).click();
        await expect(page.locator('.memory-dashboard-page')).toBeVisible();
    });

    test(`a failed turn's Settings button lands on the setting it names (${locale})`, async ({ page }) => {
        const worded = "There is no model called `no-such-model-xyz-123` to download: the model server doesn't list it. "
            + 'If you typed this model ID yourself, clear it under Settings > Advanced > Custom model ID.';
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await p.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) => route.fulfill({
                json: {
                    messages: [
                        { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'Say hello.', created_at: NOW.toISOString(), rag_sources: null },
                        { id: 2, session_id: ANSWER_SESSION, role: 'assistant', content: worded, created_at: NOW.toISOString(), rag_sources: null, failed: true },
                    ],
                    total: 2,
                },
            }));
            await p.route('**/api/settings', (route) => route.fulfill({ json: {
                custom_model: 'no-such-model-xyz-123', model_status: { found: false, checked: true, downloaded: false, loaded: false },
                context_size: null, agent_mode: 'goal_driven', dynamic_tools: false, dynamic_tools_locked: false,
                network_policy: 'cloud_allowed', flagship_agent: 'gaiacpp', gaiacpp_available: true,
            } }));
        });
        await page.locator('.msg-error .msg-try-again').filter({ hasText: /Advanced|متقدم/ }).click();
        const custom = page.locator('details[data-settings-target="custom-model"]');
        // Opened and focused, not the top of the tab (#7861).
        await expect(custom).toHaveAttribute('open', '');
        await expect(custom.locator('summary')).toBeFocused();
        await expect(custom.locator('input')).toBeInViewport();
        await expect(page.locator('.settings-back')).toHaveCount(0);
        await shot(page, `failed-turn-to-custom-model-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

/** A new chat whose empty history is still loading when its first message goes out. */
async function withSlowNewChat(page: Page): Promise<void> {
    const created = { ...SESSIONS[0], title: 'New chat', message_count: 0 };
    await page.route((url) => url.pathname === '/api/sessions', (route) =>
        route.request().method() === 'POST' ? route.fulfill({ json: created }) : route.fallback());
    await page.route((url) => url.pathname === `/api/chat/permissions/${ANSWER_SESSION}`, (route) =>
        route.request().method() === 'PUT' || route.request().method() === 'POST'
            ? route.fulfill({ json: { session_id: ANSWER_SESSION, mode: 'ask', grants: [] } })
            : route.fallback());
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, () => { /* never answers */ });
}

for (const locale of ['ar', 'en']) {
    test(`a new chat's first message shows at once, with no skeleton (${locale})`, async ({ page }, info) => {
        await open(page, '', locale, withSlowNewChat);
        await page.locator('textarea').first().fill('Give me three tips for better sleep.');
        await page.keyboard.press('Enter');
        await expect(page.locator('.msg-user')).toHaveText('Give me three tips for better sleep.');
        await expect(page.locator('.skeleton-messages')).toHaveCount(0);
        await expect(page.locator('.streaming-bubble .thinking-indicator')).toBeVisible();
        await expect(page.locator('.task-title')).toHaveText(locale === 'en' ? 'New chat' : /محادثة جديدة/);
        expect(await audit(page)).toEqual([]);
        await page.screenshot({ path: info.outputPath(`first-send-${locale}.png`) });
    });
}

async function withFailedAnswer(page: Page): Promise<void> {
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                messages: [
                    { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'Give me three tips for better sleep.', created_at: NOW.toISOString(), rag_sources: null },
                    {
                        id: 2, session_id: ANSWER_SESSION, role: 'assistant', created_at: NOW.toISOString(), rag_sources: null,
                        content: 'Error: `fireworks.no-such-model` isn\'t available on Fireworks AI (HTTP 404).',
                        inference_stats: { seconds: 2, place: 'via Fireworks AI' },
                    },
                ],
                total: 2,
            },
        }),
    );
}

for (const locale of ['ar', 'en']) {
    test(`a failed answer is footed as failed (${locale})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withFailedAnswer);
        const footer = page.locator('.msg-assistant .msg-stats-summary');
        await expect(footer).toContainText(locale === 'en' ? 'Failed after' : 'فشلت بعد');
        expect(await audit(page)).toEqual([]);
        await page.locator('.msg-assistant').hover();
        await page.locator('.msg-assistant').screenshot({ path: info.outputPath(`failed-answer-${locale}.png`) });
    });
}

async function withUnretryableAnswer(page: Page): Promise<void> {
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                messages: [
                    { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'Say hello.', created_at: NOW.toISOString(), rag_sources: null },
                    {
                        id: 2, session_id: ANSWER_SESSION, role: 'assistant', created_at: NOW.toISOString(), rag_sources: null,
                        content: "`fireworks.no-such-model` isn't available on Fireworks AI (HTTP 404): it isn't deployed there, was renamed, or your account has no access to it. Trying again won't help. Pick another model from the model menu next to the Send button.",
                        failed: true, retryable: false,
                        inference_stats: { seconds: 1, place: 'via Fireworks AI' },
                    },
                ],
                total: 2,
            },
        }),
    );
}

for (const locale of ['ar', 'en']) {
    test(`a failed turn that cannot be retried offers no Try again (${locale})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withUnretryableAnswer);
        const reply = page.locator('.msg-error');
        await reply.hover();
        await expect(reply.getByRole('button', { name: locale === 'en' ? 'Try again' : 'حاول مجددًا' })).toHaveCount(0);
        expect(await audit(page)).toEqual([]);
        await reply.screenshot({ path: info.outputPath(`failed-turn-no-retry-${locale}.png`) });
    });
}

/** Finished turns as gaiacpp sends them: a reminder, a weather look-up, and a page that opened on the second try. */
const EVERYDAY_TURNS = [
    { ask: 'Remind me to call the dentist tomorrow at 9', answer: "Done. I'll remind you tomorrow at 9:00 AM.", line: 'Created automation', steps: [
        ['load_skill', 'Loading skill: automations'], ['search_tools', 'Looking up tools: create reminder'], ['create_automation', 'Creating automation: Call dentist'],
    ] },
    { ask: "What's the weather in Seattle this weekend?", answer: 'Rain on Saturday, drier on Sunday.', line: 'Searched the web 2 times, read 1 web page', steps: [
        ['search_web', 'Searching web: Seattle weekend weather'], ['fetch_page', 'Reading web page: api.weather.gov'], ['fetch_page', 'Reading web page: api.weather.gov/forecast', false],
        ['search_web', 'Searching web: Seattle forecast'], ['fetch_page', 'Reading web page: world-weather.info', false],
    ] },
    { ask: 'Make a to-do list web page and open it', answer: 'The page is open beside this chat.', line: 'Wrote 1 file, opened 1 page', steps: [
        ['write_file', 'Writing file: a-very-long-name-for-a-to-do-list-page-with-no-short-form-at-all.html'], ['browser_open', 'Opening page: file:///todo-list.html', false], ['browser_open', 'Opening page: http://localhost:8931/todo-list.html'],
    ] },
] as const;

for (const [locale, theme] of [['en', 'light'], ['en', 'dark'], ['ar', 'light']] as const) {
    test(`a finished answer says what was done, not how GAIA got there (${locale}, ${theme})`, async ({ page }, info) => {
        const messages = EVERYDAY_TURNS.flatMap(({ ask, answer, steps }, turn) => [
            { ...MESSAGES.messages[0], id: turn * 2 + 1, content: ask },
            { ...MESSAGES.messages[1], id: turn * 2 + 2, content: answer, library_notices: [], agent_steps: steps.map(([tool, narration, success = true], i) => ({
                id: i + 1, type: 'tool', label: 'Using tool', tool, narration, result: 'ok', active: false, success, latencyMs: 900,
            })) },
        ]);
        await open(page, `#${ANSWER_SESSION}`, locale, (p) => p.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) => route.fulfill({ json: { messages, total: messages.length } })), theme);
        const lines = page.locator('.flow-steps-text');
        await expect(lines).toHaveCount(EVERYDAY_TURNS.length);
        if (locale === 'en') await expect(lines).toHaveText(EVERYDAY_TURNS.map((t) => t.line));
        expect(await audit(page)).toEqual([]);
        // Every step, the failed ones too, is one click away.
        await lines.nth(1).click();
        await expect(page.locator('.flow-tool-failure')).toHaveCount(2);
        expect(await audit(page)).toEqual([]);
        await page.locator('.messages-column').screenshot({ path: info.outputPath(`everyday-turns-${locale}-${theme}.png`) });
    });
}

const WINGET_RUNS = [
    { kind: 'shell', detail: 'winget install --id Git.Git --exact', paths: [] },
    { kind: 'shell', detail: 'winget install --id Git.Git --exact --source winget', paths: [] },
];

/** A turn that ran two winget commands Undo cannot reverse, or the given work. */
async function withUntrackedCommands(page: Page, untracked: { kind: string; detail: string; paths: string[] }[] = WINGET_RUNS): Promise<void> {
    await withFailedAnswer(page);
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/changes`, (route) =>
        route.fulfill({
            json: {
                turns: [{
                    turn_id: 't1', session_id: ANSWER_SESSION, message_id: 2, started_at: NOW.toISOString(),
                    finished_at: NOW.toISOString(), restored_at: null, files: [], incomplete: true,
                    untracked,
                }],
            },
        }),
    );
}

for (const locale of ['ar', 'en']) {
    test(`the undo footer says what Undo cannot reverse, in the UI language (${locale})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withUntrackedCommands);
        // A quiet chip by default; the full sentence opens on click.
        const chip = page.locator('.turn-changes-warning .quiet-note-chip');
        await expect(chip).toContainText(locale === 'en' ? "Undo doesn't cover this: Ran 2 commands" : 'التراجع لا يشمل');
        await expect(page.locator('.turn-changes-warning .quiet-note-detail')).toHaveCount(0);
        await page.locator('.msg-assistant .turn-changes').screenshot({ path: info.outputPath(`undo-footer-chip-${locale}.png`) });
        await chip.click();
        const warning = page.locator('.turn-changes');
        await expect(warning).toContainText(locale === 'en' ? 'Undo only restores files GAIA edited itself, so this stays: Ran 2 commands' : 'التراجع يعيد فقط');
        await expect(warning).not.toContainText("can't track");
        expect(await audit(page)).toEqual([]);
        await warning.screenshot({ path: info.outputPath(`undo-footer-${locale}.png`) });
        const dir = process.env.GAIA_VISUAL_SHOTS;
        if (dir) await page.locator('.msg-assistant').screenshot({ path: `${dir}/undo-footer-answer-${locale}.png` });
        if (dir) await warning.screenshot({ path: `${dir}/undo-footer-${locale}.png` });
    });
}

const DRAFT_SAVED = { kind: 'send-email/create_draft', detail: '', paths: [] };
const UNDO_MISSES = {
    draft: { untracked: [DRAFT_SAVED], said: 'Saved a draft in your mailbox' },
    command: { untracked: [WINGET_RUNS[0]], said: 'Ran 1 command' },
    connector: { untracked: [{ kind: 'mcp', detail: 'Slack: send_message', paths: [] }], said: 'Used Slack' },
    both: { untracked: [DRAFT_SAVED, WINGET_RUNS[0]], said: 'Saved a draft in your mailbox, ran 1 command' },
    unsure: {
        untracked: [{ kind: 'browser_click', detail: '', paths: [] }, { kind: 'send-email/send_now', detail: '', paths: [], uncertain: true }],
        said: 'Clicked on page, possibly sent an email',
    },
    unnamed: {
        untracked: ['acme/push_widget', 'frobnicate_widget'].map((kind) => ({ kind, detail: '', paths: [] })),
        said: 'Used a skill, used another tool',
    },
    'memory-and-reminders': {
        untracked: ['browser_click', 'create_automation', 'forget_everything', 'pause_automation', 'remember'].map((kind) => ({ kind, detail: '', paths: [] })),
        said: 'Erased all memory, clicked on page, created automation and 2 more',
    },
};

for (const [name, { untracked, said }] of Object.entries(UNDO_MISSES)) {
    for (const [locale, theme] of [['en', 'light'], ['en', 'dark'], ['de', 'light'], ['es-419', 'light'], ['pt-BR', 'light'], ['ar', 'light']] as const) {
        test(`the undo line names what the person knows (${name}, ${locale}, ${theme})`, async ({ page }, info) => {
            await open(page, `#${ANSWER_SESSION}`, locale, (p) => withUntrackedCommands(p, untracked), theme);
            const chip = page.locator('.turn-changes-warning .quiet-note-chip');
            if (locale === 'en') await expect(chip).toHaveText(`Undo doesn't cover this: ${said}`);
            await expect(chip).not.toContainText(/_|python|run skill/);
            await chip.click();
            await expect(page.locator('.turn-changes-warning .quiet-note-detail')).toHaveCSS('opacity', '1');
            expect(await audit(page)).toEqual([]);
            await page.locator('.turn-changes').screenshot({ path: info.outputPath(`undo-line-${name}-${locale}-${theme}.png`) });
        });
    }
}

/** A turn that saved a mail draft: its step rows above, what Undo misses below. */
async function withSavedDraft(page: Page): Promise<void> {
    await withUntrackedCommands(page, [DRAFT_SAVED, { kind: 'remove_bookmark', detail: '', paths: [] }]);
    const step = (id: number, tool: string, narration: string) =>
        ({ id, type: 'tool', label: 'Using tool', tool, narration, active: false, success: true, timestamp: id });
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                messages: [
                    { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'Save a draft to Sam about lunch, and drop the old bookmark.', created_at: NOW.toISOString(), rag_sources: null },
                    {
                        id: 2, session_id: ANSWER_SESSION, role: 'assistant', content: 'The draft is in your mailbox. I sent nothing.', created_at: NOW.toISOString(), rag_sources: null,
                        agent_steps: [
                            step(1, 'send-email/list_drafts', 'Running send email/list drafts'),
                            step(2, 'send-email/create_draft', 'Running send email/create draft'),
                        ],
                    },
                ],
                total: 2,
            },
        }),
    );
}

for (const [locale, theme] of [['en', 'light'], ['en', 'dark'], ['ar', 'light']] as const) {
    test(`a saved draft reads the same in the steps and in the undo line (${locale}, ${theme})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withSavedDraft, theme);
        const answer = page.locator('.msg-assistant');
        await answer.locator('.flow-steps-text').click();
        if (locale === 'en') {
            await expect(answer.getByText('Saved a draft in your mailbox', { exact: true })).toBeVisible();
            await expect(answer.locator('.quiet-note-chip')).toHaveText("Undo doesn't cover this: Saved a draft in your mailbox, removed a bookmark");
        }
        await expect(answer).not.toContainText(/create_draft|create draft|send-email/);
        expect(await audit(page)).toEqual([]);
        await page.locator('.messages-column').screenshot({ path: info.outputPath(`saved-draft-${locale}-${theme}.png`) });
    });
}

/** A turn that wrote a file in Full access: the call's unasked mark, the changed-files row under the answer. */
async function withFullAccessWrite(page: Page): Promise<void> {
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                messages: [
                    { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'اكتب ملاحظاتي في notes.txt', created_at: NOW.toISOString(), rag_sources: null },
                    {
                        id: 2, session_id: ANSWER_SESSION, role: 'assistant', content: 'كتبت ملاحظاتك في الملف.', created_at: NOW.toISOString(), rag_sources: null,
                        agent_steps: [
                            { id: 2, type: 'tool', label: 'Write file', tool: 'write_file', narration: 'Writing file: notes.txt', active: false, success: true, autoApproved: 'full_access', timestamp: 2 },
                        ],
                    },
                ],
                total: 2,
            },
        }),
    );
    await withRecordedWrite(page);
}

async function withRecordedWrite(page: Page, reread = false): Promise<void> {
    let restored = false;
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/changes`, (route) =>
        route.fulfill({
            json: {
                turns: [{
                    turn_id: 't1', session_id: ANSWER_SESSION, message_id: 2, started_at: NOW.toISOString(),
                    finished_at: NOW.toISOString(), restored_at: restored ? NOW.toISOString() : null, incomplete: false, untracked: [],
                    files: [{
                        path: 'C:\\Users\\me\\notes.txt', tool: 'write_file',
                        change: reread ? 'edited' : 'created', turn_start: reread ? 'remove' : undefined,
                    }],
                }],
            },
        }),
    );
    await page.route(`**/api/sessions/${ANSWER_SESSION}/changes/t1/undo`, async (route) => {
        restored = true;
        await route.fulfill({ json: {
            restored: [], removed: ['C:\\Users\\me\\notes.txt'], kept_folders: [],
            kept_copies: reread ? ['C:\\Users\\me\\.gaia\\snapshots\\chat\\20260102030405-0123abcd\\kept\\notes.txt'] : [],
        } });
    });
}

for (const locale of ['ar', 'en']) {
    test(`the Full access mark and the changed-files row follow the UI language (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withFullAccessWrite);
        const answer = page.locator('.msg-assistant');
        await expect(answer.locator('.turn-changes-row')).toBeVisible();
        // A step that changed something keeps its own row; opened, it says it ran unasked.
        await answer.locator('.flow-tool-header').first().click();
        await expect(answer.locator('.flow-tool-unasked')).toBeVisible();
        await expect(answer.locator('.flow-warning')).toHaveCount(0);
        await shot(page, `full-access-write-${locale}`);
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.msg-assistant')).toEqual([]);
        await page.locator('.turn-changes-btn', { hasText: locale === 'en' ? 'Undo this turn' : 'التراجع عن هذا الدور' }).click();
        await expect(answer.locator('.turn-changes-confirm')).toBeVisible();
        await shot(page, `full-access-write-confirm-${locale}`);
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.msg-assistant')).toEqual([]);
    });
}

/** A native file write. Older sessions can lack the undo record and context measurements. */
async function withNativeWrite(page: Page): Promise<void> {
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                messages: [
                    { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'اكتب ملاحظاتي في notes.txt', created_at: NOW.toISOString(), rag_sources: null },
                    {
                        id: 2, session_id: ANSWER_SESSION, role: 'assistant', content: 'كتبت ملاحظاتك في الملف.', created_at: NOW.toISOString(), rag_sources: null,
                        agent_steps: [
                            { id: 1, type: 'tool', label: 'Write file', tool: 'write_file', narration: 'Writing file: notes.txt', active: false, success: true, timestamp: 1 },
                        ],
                    },
                ],
                total: 2,
            },
        }),
    );
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/capabilities`, (route) =>
        route.fulfill({ json: { session_id: ANSWER_SESSION, agent_type: 'gaia', skills: null, program: 'gaiacpp', tools: [{ name: 'write_file', description: 'Write a file.', category: 'file_io' }] } }));
    await page.route(`**/api/chat/context/${ANSWER_SESSION}`, (route) => route.fulfill({
        json: { available: false, reason_code: 'not_reported', reason: 'No context usage measurement was available for this turn.' },
    }));
}

for (const locale of ['ar', 'en']) {
    test(`a re-read file offers its original only on request (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await withNativeWrite(p);
            await withRecordedWrite(p, true);
        });
        const answer = page.locator('.msg-assistant');
        await answer.locator('.turn-changes-btn', { hasText: translateBare(locale, 'turnChanges.undo') }).click();
        const confirm = answer.locator('.turn-changes-confirm');
        const choice = confirm.getByRole('checkbox');
        await expect(choice).not.toBeChecked();
        await expect(confirm).toContainText(translateBare(locale, 'turnChanges.removeNew'));
        await choice.check();
        await shot(page, `undo-versions-${locale}`);
        expect(await audit(page)).toEqual([]);
        const undo = page.waitForRequest(`**/api/sessions/${ANSWER_SESSION}/changes/t1/undo`);
        await confirm.locator('.is-primary').click();
        expect((await undo).postDataJSON()).toEqual({ force: false, original_paths: ['C:\\Users\\me\\notes.txt'] });
        await expect(answer.locator('.turn-changes-message')).toContainText('0123abcd');
        await shot(page, `undo-saved-copy-${locale}`);
        expect(await audit(page)).toEqual([]);
    });

    test(`a gaiacpp write with a snapshot can be undone after confirmation (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await withNativeWrite(p);
            await withMeasuredContext(p);
            await withRecordedWrite(p);
        });
        const answer = page.locator('.msg-assistant');
        await expect(page.locator('button.context-meter')).toBeVisible();
        await answer.locator('.turn-changes-btn', { hasText: translateBare(locale, 'turnChanges.undo') }).click();
        await expect(answer.locator('.turn-changes-confirm')).toBeVisible();
        const undo = page.waitForRequest(`**/api/sessions/${ANSWER_SESSION}/changes/t1/undo`);
        await answer.locator('.turn-changes-confirm .is-primary').click();
        const request = await undo;
        expect(request.method()).toBe('POST');
        expect(request.postDataJSON()).toEqual({ force: false });
        await expect(answer.locator('.turn-changes-summary')).toContainText(locale === 'ar' ? 'تم التراجع' : 'undone');
        await shot(page, `native-write-undone-${locale}`);
        expect(await audit(page)).toEqual([]);
    });

    test(`a gaiacpp write without a snapshot offers no undo (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withNativeWrite);
        await expect(page.locator('.msg-assistant')).toBeVisible();
        await nextFrames(page);
        await expect(page.locator('.msg-assistant .turn-changes')).toHaveCount(0);
        await expect(page.locator('.msg-assistant .turn-changes-btn')).toHaveCount(0);
        await shot(page, `native-no-undo-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

/** The server's crash notice is English; it ends a partial answer and repeats as the last error step. */
const CRASH_NOTICE = 'GAIA stopped unexpectedly while answering. Anything it had already written is kept above. Send your message again.';

async function withCrashedAnswer(page: Page): Promise<void> {
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                messages: [
                    { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'Write me an essay about rivers.', created_at: NOW.toISOString(), rag_sources: null },
                    {
                        id: 2, session_id: ANSWER_SESSION, role: 'assistant', created_at: NOW.toISOString(), rag_sources: null,
                        content: `Rivers shape the land they cross. They carve valleys and carry silt to the sea.\n\n${CRASH_NOTICE}`,
                        inference_stats: { seconds: 7, place: 'via Fireworks AI' },
                        agent_steps: [
                            { id: 1, type: 'thinking', label: 'Thinking', detail: 'Let me write.', active: false, timestamp: 1 },
                            { id: 2, type: 'error', label: 'Error', detail: CRASH_NOTICE, active: false, success: false, timestamp: 2 },
                        ],
                    },
                ],
                total: 2,
            },
        }),
    );
}

for (const locale of ['ar', 'en']) {
    test(`a crash notice under a partial answer reads left to right (${locale})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withCrashedAnswer);
        const note = page.locator('.msg-assistant .msg-cut-off', { hasText: 'GAIA stopped unexpectedly' });
        await expect(note).toHaveCount(1);
        expect(await note.evaluate((el) => getComputedStyle(el).direction)).toBe('ltr');
        await expect(page.locator('.msg-assistant .msg-stats-summary')).toContainText(locale === 'en' ? 'Failed after' : 'فشلت بعد');
        expect(await audit(page)).toEqual([]);
        await page.locator('.msg-assistant').screenshot({ path: info.outputPath(`crashed-answer-${locale}.png`) });
    });
}

/** A cloud provider drops one reply before any text and the next part-way; the last fails because the PC is offline. */
const PROVIDER_DROPPED = 'Fireworks AI closed the connection before it finished.';
const PROVIDER_DROPPED_IN: Record<string, RegExp> = {
    en: /Fireworks AI closed the connection/, de: /Fireworks AI hat die Verbindung geschlossen/, ar: /أغلق .*Fireworks AI.* الاتصال/,
};
const PROVIDER_OFFLINE = 'Fireworks AI could not be reached, because this PC looks offline. Check your internet connection.';
const PROVIDER_OFFLINE_IN: Record<string, RegExp> = { en: /this PC looks offline/, de: /offline zu sein scheint/, ar: /يبدو غير متصل/ };
const PROVIDER_FAILED = "Fireworks AI's connection failed: Out of memory.";
const PROVIDER_FAILED_IN: Record<string, RegExp> = {
    en: /connection failed: Out of memory\./, de: /Verbindungsfehler: Out of memory\./, ar: /فشل الاتصال مع .*Out of memory\./,
};
const DROPPED_ANSWER = 'Rivers shape the land they cross. They carve valleys and carry silt to the sea.';

async function withProviderDrops(page: Page): Promise<void> {
    const ask = (id: number) => ({ id, session_id: ANSWER_SESSION, role: 'user', content: 'Write me an essay about rivers.', created_at: NOW.toISOString(), rag_sources: null });
    const dropped = (id: number, content: string) => ({
        id, session_id: ANSWER_SESSION, role: 'assistant', content, created_at: NOW.toISOString(), rag_sources: null, failed: true, failure: 'reply_cut',
    });
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                messages: [
                    ask(1), dropped(2, `${PROVIDER_DROPPED} Try again.`),
                    ask(3), dropped(4, `${DROPPED_ANSWER}\n\n${PROVIDER_DROPPED} What was already written is kept above. Try again.`),
                    ask(5), dropped(6, `${PROVIDER_OFFLINE} Try again.`),
                    ask(7), dropped(8, `${PROVIDER_FAILED} Try again.`),
                ],
                total: 8,
            },
        }),
    );
}

for (const locale of ['ar', 'en', 'de']) {
    test(`a reply the cloud provider dropped names it in the interface language (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withProviderDrops);
        const notes = page.locator('.msg-assistant .msg-cut-off', { hasText: 'Fireworks AI' });
        await expect(notes).toHaveCount(4);
        await expect(page.getByText(PROVIDER_DROPPED_IN[locale])).toHaveCount(2);
        await expect(page.getByText(PROVIDER_OFFLINE_IN[locale])).toBeVisible();
        await expect(page.getByText(PROVIDER_FAILED_IN[locale])).toBeVisible();
        await expect(page.getByText(DROPPED_ANSWER)).toBeVisible();
        if (locale !== 'de') await expectVisibleTryAgain(page, locale);
        await shot(page, `provider-dropped-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

for (const locale of ['ar', 'en']) {
    test(`the latest answer's actions sit under its text, at the start edge (${locale})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, locale);
        const answer = page.locator('.msg-assistant').last();
        await expect(answer).toContainText('Action items from Aug 28');
        const actions = answer.locator('.msg-actions');
        await expect(actions).toHaveCSS('opacity', '1');
        const [row, body] = [await actions.boundingBox(), await answer.locator('.msg-body').boundingBox()];
        expect(row!.y).toBeGreaterThanOrEqual(body!.y + body!.height - 1);
        const startGap = locale === 'ar'
            ? Math.abs(row!.x + row!.width - (body!.x + body!.width))
            : Math.abs(row!.x - body!.x);
        expect(startGap).toBeLessThan(8);
        for (const button of await actions.locator('button').all()) {
            const box = await button.boundingBox();
            expect(Math.min(box!.width, box!.height)).toBeGreaterThanOrEqual(28);
        }
        expect(await audit(page)).toEqual([]);
        await answer.screenshot({ path: info.outputPath(`answer-actions-${locale}.png`) });
    });
}

for (const locale of ['ar', 'en']) {
    test(`Delete stands apart from Copy by a rule, in both action rows (${locale})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, locale);
        // Copy and Delete keep their 28 px boxes; between their centres sit the
        // 2 px flex gap and Delete's 18 px inline-start margin, ruled midway.
        const checkApart = async (message: Locator) => {
            const copy = message.locator('.msg-copy');
            const del = message.locator('.msg-delete');
            await expect(copy).toHaveCount(1);
            await expect(del).toHaveCount(1);
            const [copyBox, deleteBox] = [await copy.boundingBox(), await del.boundingBox()];
            expect(copyBox).not.toBeNull();
            expect(deleteBox).not.toBeNull();
            expect(Math.abs(copyBox!.width - 28)).toBeLessThan(1);
            expect(Math.abs(deleteBox!.width - 28)).toBeLessThan(1);
            const centres = Math.abs(deleteBox!.x + deleteBox!.width / 2 - (copyBox!.x + copyBox!.width / 2));
            expect(centres).toBeGreaterThanOrEqual(47);
            expect(centres).toBeLessThanOrEqual(49);
            const edgeGap = locale === 'ar'
                ? copyBox!.x - (deleteBox!.x + deleteBox!.width)
                : deleteBox!.x - (copyBox!.x + copyBox!.width);
            expect(edgeGap).toBeGreaterThanOrEqual(19);
            expect(edgeGap).toBeLessThanOrEqual(21);
            if (locale === 'ar') expect(deleteBox!.x).toBeLessThan(copyBox!.x);
            else expect(deleteBox!.x).toBeGreaterThan(copyBox!.x);
            const rule = await del.evaluate((el) => {
                const style = getComputedStyle(el, '::before');
                return {
                    content: style.content,
                    width: style.width,
                    backgroundColor: style.backgroundColor,
                    pointerEvents: style.pointerEvents,
                };
            });
            expect(rule.content).not.toBe('none');
            expect(rule.width).toBe('1px');
            expect(rule.backgroundColor).not.toBe('rgba(0, 0, 0, 0)');
            expect(rule.pointerEvents).toBe('none');
            const [rowBox, msgBox] = [await message.locator('.msg-actions').boundingBox(), await message.boundingBox()];
            expect(rowBox).not.toBeNull();
            expect(msgBox).not.toBeNull();
            expect(rowBox!.height).toBeLessThanOrEqual(29);
            // The latest answer's row carries a -6 px inline-start margin by
            // design, to align its first icon with the text; allow that, no more.
            const startSlack = 7;
            const endSlack = 1;
            if (locale === 'ar') {
                expect(rowBox!.x).toBeGreaterThanOrEqual(msgBox!.x - endSlack);
                expect(rowBox!.x + rowBox!.width).toBeLessThanOrEqual(msgBox!.x + msgBox!.width + startSlack);
            } else {
                expect(rowBox!.x).toBeGreaterThanOrEqual(msgBox!.x - startSlack);
                expect(rowBox!.x + rowBox!.width).toBeLessThanOrEqual(msgBox!.x + msgBox!.width + endSlack);
            }
        };
        const clipAroundActions = async (message: Locator, name: string) => {
            const rowBox = await message.locator('.msg-actions').boundingBox();
            expect(rowBox).not.toBeNull();
            await page.screenshot({
                path: info.outputPath(name),
                clip: {
                    x: Math.max(0, rowBox!.x - 16),
                    y: Math.max(0, rowBox!.y - 56),
                    width: rowBox!.width + 32,
                    height: rowBox!.height + 72,
                },
            });
        };

        const sent = page.locator('.msg-user').first();
        await sent.hover();
        await expect(sent.locator('.msg-delete')).toBeVisible();
        await checkApart(sent);
        await clipAroundActions(sent, `delete-apart-sent-${locale}.png`);

        const answer = page.locator('.msg-assistant').last();
        await checkApart(answer);
        await answer.locator('.msg-actions').scrollIntoViewIfNeeded();
        await clipAroundActions(answer, `delete-apart-answer-${locale}.png`);
        expect(await audit(page)).toEqual([]);

        await page.setViewportSize({ width: 390, height: 844 });
        await sent.locator('.msg-actions').scrollIntoViewIfNeeded();
        await sent.hover();
        await checkApart(sent);
        await checkApart(answer);
        // The closed sidebar drawer waits off screen at this width; judge the rows.
        const narrowProblems = (await audit(page)).filter((p) => p.includes('msg-actions') || p.includes('msg-delete') || p.includes('msg-copy') || p.includes('scrolls sideways'));
        expect(narrowProblems).toEqual([]);
    });
}

for (const locale of ['ar', 'en']) {
    test(`a sent message opened for editing (${locale})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, locale);
        await expect(page.getByText('Action items from Aug 28')).toBeVisible();
        await page.locator('textarea').first().focus();
        await page.keyboard.press('ArrowUp');
        const editor = page.locator('.msg-edit-input');
        await expect(editor).toBeFocused();
        await editor.press('End');
        await page.keyboard.type(' and the owners');
        expect(await audit(page)).toEqual([]);
        const [box, bubble] = [await editor.boundingBox(), await page.locator('.msg-user:has(.msg-edit) .msg-inner').boundingBox()];
        expect(box!.width).toBeGreaterThan(bubble!.width * 0.8);
        await page.screenshot({ path: info.outputPath(`edit-message-${locale}.png`) });
        await page.locator('.msg-assistant').last().hover();
        await page.screenshot({ path: info.outputPath(`answer-actions-${locale}.png`) });
    });
}

/** A turn GAIA re-checked: the model wrote its answer, read the file back, then wrote it again. */
const CHECKED_ANSWER = [
    'Done — except the last step, which you declined.',
    '',
    '| Month | Total |',
    '|---|---|',
    '| October 2026 | 47.70 |',
    '| November 2026 | 36.75 |',
    '| **Grand total** | **84.45** |',
    '',
    '**Renamed:** `draft_old.txt` → `draft_archive.txt`',
].join('\n');

async function withCheckedAnswer(page: Page): Promise<void> {
    const step = (id: number, extra: Record<string, unknown>) => ({ id, active: false, timestamp: id, ...extra });
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                messages: [
                    { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'Total both expense files into summary.md and rename draft_old.txt', created_at: NOW.toISOString(), rag_sources: null },
                    {
                        id: 2, session_id: ANSWER_SESSION, role: 'assistant', content: `${CHECKED_ANSWER}\n\nSay the word and I'll add the line.`, created_at: NOW.toISOString(), rag_sources: null,
                        agent_steps: [
                            step(1, { type: 'tool', label: 'Read file', tool: 'read_file', success: true }),
                            step(2, { type: 'tool', label: 'Write file', tool: 'write_file', success: true }),
                            step(3, { type: 'commentary', label: 'Commentary', detail: CHECKED_ANSWER }),
                            step(4, { type: 'tool', label: 'Read file', tool: 'read_file', success: true }),
                            step(5, { type: 'commentary', label: 'Commentary', detail: CHECKED_ANSWER.replace('declined.', 'declined (read back to confirm).') }),
                            step(6, { type: 'tool', label: 'Read file', tool: 'read_file', success: true }),
                        ],
                    },
                ],
                total: 2,
            },
        }),
    );
}

for (const locale of ['ar', 'en']) {
    test(`a re-checked answer shows once (${locale})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withCheckedAnswer);
        await expect(page.locator('.md-table')).toHaveCount(1);
        await expect(page.locator('.msg-assistant')).not.toContainText('read back to confirm');
        expect(await audit(page)).toEqual([]);
        await page.screenshot({ path: info.outputPath(`checked-answer-${locale}.png`) });
    });
}

const STAGE_TEXTS = ['Get the price', 'Check market signals', 'Weigh the evidence'];

/** A Bitcoin turn the model split into stages: finished, or stopped on the second stage. */
function withStages(stopped: boolean) {
    const step = (id: number, extra: Record<string, unknown>) => ({ id, active: false, timestamp: id * 1000, ...extra });
    const stages = (id: number, marks: string[]) => step(id, {
        type: 'plan', label: 'Created plan', planSteps: STAGE_TEXTS, planNarrations: STAGE_TEXTS, stageStatuses: marks, success: true,
    });
    const read = (id: number, page: string, done = true) => step(id, {
        type: 'tool', label: 'Using fetch_page', tool: 'fetch_page', narration: `Reading web page: ${page}`, detail: `url: https://${page}`,
        ...(done ? { success: true, result: 'ok' } : {}),
    });
    return async (page: Page): Promise<void> => {
        await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
            route.fulfill({
                json: {
                    messages: [
                        { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'Look up the BTC price and say whether it has bottomed', created_at: NOW.toISOString(), rag_sources: null },
                        {
                            id: 2, session_id: ANSWER_SESSION, role: 'assistant', created_at: NOW.toISOString(), rag_sources: null,
                            content: stopped ? '' : 'Bitcoin is at **$42,400**, down 16.8% today. No bottom yet: it is still making lower lows.',
                            ...(stopped ? { stopped: true } : {}),
                            agent_steps: [
                                stages(1, ['in_progress', 'pending', 'pending']),
                                read(2, 'coingecko.com/en/coins/bitcoin'),
                                stages(3, ['completed', 'in_progress', 'pending']),
                                read(4, 'coindesk.com/markets/bitcoin-fear-and-greed', !stopped),
                            ],
                        },
                    ],
                    total: 2,
                },
            }),
        );
    };
}

for (const locale of ['ar', 'en']) {
    test(`a finished turn opens to its stages, ticking only the ones it worked on (${locale})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withStages(false));
        await page.locator('.msg-assistant .flow-steps-summary').first().click();
        await expect(page.locator('.flow-stage')).toHaveCount(3);
        // The model answered without ticking the last stage, and did no work under it.
        expect(await page.locator('.flow-stage').evaluateAll((els) => els.map((el) => el.className))).toEqual([
            'flow-stage done', 'flow-stage done', 'flow-stage pending',
        ]);
        // Each stage opens to its own steps.
        await page.locator('.flow-stage').nth(1).locator('button.flow-stage-head').click();
        await expect(page.locator('.flow-stage').nth(1).locator('.flow-stage-steps')).toContainText('coindesk.com');
        expect(await audit(page)).toEqual([]);
        await page.locator('.msg-assistant').screenshot({ path: info.outputPath(`stages-done-${locale}.png`) });
    });

    test(`a stopped turn folds, and opens on the stage it reached (${locale})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withStages(true));
        await expect(page.locator('.msg-assistant .flow-steps-summary')).toHaveCount(1);
        await expect(page.locator('.flow-stage')).toHaveCount(0);
        await page.locator('.msg-assistant').screenshot({ path: info.outputPath(`stages-stopped-folded-${locale}.png`) });
        await page.locator('.msg-assistant .flow-steps-summary').click();
        await expect(page.locator('.flow-stage')).toHaveCount(3);
        expect(await page.locator('.flow-stage').evaluateAll((els) => els.map((el) => el.className))).toEqual([
            'flow-stage done', 'flow-stage stopped', 'flow-stage pending',
        ]);
        expect(await audit(page)).toEqual([]);
        await page.locator('.msg-assistant').screenshot({ path: info.outputPath(`stages-stopped-${locale}.png`) });
    });
}

/** A saved answer whose turn took the given steps. */
function withTurn(agentSteps: Record<string, unknown>[], content = 'Done.') {
    return async (page: Page): Promise<void> => {
        await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
            route.fulfill({
                json: {
                    messages: [
                        { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'Look up the BTC price and say whether it has bottomed', created_at: NOW.toISOString(), rag_sources: null },
                        { id: 2, session_id: ANSWER_SESSION, role: 'assistant', created_at: NOW.toISOString(), rag_sources: null, content, agent_steps: agentSteps },
                    ],
                    total: 2,
                },
            }),
        );
    };
}

const turnStep = (id: number, extra: Record<string, unknown>) => ({ id, active: false, timestamp: id * 1000, ...extra });
const stageList = (id: number, marks: string[], texts = STAGE_TEXTS) => turnStep(id, {
    type: 'plan', label: 'Created plan', planSteps: texts, planNarrations: texts, stageStatuses: marks, success: true,
});
const pageRead = (id: number, page: string) => turnStep(id, {
    type: 'tool', label: 'Using fetch_page', tool: 'fetch_page', narration: `Reading web page: ${page}`, detail: `url: https://${page}`, success: true, result: 'ok',
});

for (const locale of ['ar', 'en']) {
    test(`a folded turn with stages keeps its warning in view (${locale})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withTurn([
            stageList(1, ['in_progress', 'pending', 'pending']),
            pageRead(2, 'coingecko.com/en/coins/bitcoin'),
            pageRead(3, 'coindesk.com/markets/bitcoin-fear-and-greed'),
            turnStep(4, { type: 'status', label: 'Detected repetitive tool call pattern. Execution paused.', success: false }),
        ], 'Bitcoin is at **$42,400**. I stopped repeating the same lookup.'));
        await expect(page.locator('.msg-assistant .flow-steps-summary')).toHaveCount(1);
        await expect(page.locator('.flow-stages')).toHaveCount(0);
        await expect(page.locator('.msg-assistant .flow-warning')).toHaveCount(1);
        // A line still in English reads left to right in Arabic too, so its full stop stays at the end.
        expect(await page.locator('.msg-assistant .flow-warning span').evaluate((el) => getComputedStyle(el).direction)).toBe('ltr');
        expect(await audit(page)).toEqual([]);
        await page.locator('.msg-assistant').screenshot({ path: info.outputPath(`stages-folded-warning-${locale}.png`) });
    });

    test(`a replan files the earlier work under one line (${locale})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withTurn([
            stageList(1, ['in_progress', 'pending', 'pending']),
            pageRead(2, 'coingecko.com/en/coins/bitcoin'),
            stageList(3, ['in_progress', 'pending'], ['Compare with gold', 'Write the verdict']),
            pageRead(4, 'goldprice.org'),
        ], 'Bitcoin fell further than gold this week.'));
        await page.locator('.msg-assistant .flow-steps-summary').first().click();
        expect(await page.locator('.flow-stage').evaluateAll((els) => els.map((el) => el.className))).toEqual([
            'flow-stage done earlier', 'flow-stage done', 'flow-stage pending',
        ]);
        await page.locator('.flow-stage.earlier button.flow-stage-head').click();
        await expect(page.locator('.flow-stage.earlier .flow-stage-steps')).toContainText('coingecko.com');
        expect(await audit(page)).toEqual([]);
        await page.locator('.msg-assistant').screenshot({ path: info.outputPath(`stages-replan-${locale}.png`) });
    });

    test(`a long stage list shows five and offers the rest (${locale})`, async ({ page }, info) => {
        const seven = ['Get the price', 'Check volume', 'Check funding rates', 'Read the news', 'Compare with gold', 'Weigh the evidence', 'Write the verdict'];
        await open(page, `#${ANSWER_SESSION}`, locale, withTurn([
            stageList(1, ['completed', 'completed', 'completed', 'completed', 'in_progress', 'pending', 'pending'], seven),
            pageRead(2, 'goldprice.org'),
        ], 'Bitcoin fell further than gold this week.'));
        await page.locator('.msg-assistant .flow-steps-summary').first().click();
        await expect(page.locator('.flow-stage:not(.more)')).toHaveCount(5);
        await expect(page.locator('.flow-stage.more')).toHaveCount(1);
        expect(await audit(page)).toEqual([]);
        await page.locator('.msg-assistant').screenshot({ path: info.outputPath(`stages-long-${locale}.png`) });
        await page.locator('.flow-stage.more button').click();
        await expect(page.locator('.flow-stage')).toHaveCount(7);
    });

    test(`a command GAIA ran without asking is marked on its row (${locale})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withTurn([
            turnStep(1, {
                type: 'tool', label: 'Using run_shell_command', tool: 'run_shell_command', narration: 'Listing files in src', modelTitle: true,
                autoApproved: 'full_access', detail: 'command: rm -rf ~/Documents/old-drafts, description: Listing files in src', success: true, result: 'ok',
            }),
        ], 'Done.'));
        const row = page.locator('.msg-assistant .flow-tool-header');
        await expect(row).toHaveCount(1);
        await expect(row).toHaveAttribute('title', 'rm -rf ~/Documents/old-drafts');
        await expect(row.locator('.flow-tool-unasked-mark')).toBeVisible();
        expect(await audit(page)).toEqual([]);
        await page.locator('.msg-assistant').screenshot({ path: info.outputPath(`unasked-row-${locale}.png`) });
        await row.click();
        await expect(page.locator('.msg-assistant .flow-io-in')).toHaveText('rm -rf ~/Documents/old-drafts');
        await page.locator('.msg-assistant').screenshot({ path: info.outputPath(`unasked-row-opened-${locale}.png`) });
    });
}

async function withArabicTable(page: Page): Promise<void> {
    const table = '| الاسم | المبلغ |\n| --- | --- |\n| إيجار | 1200 |\n| طعام | 450 |';
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                messages: [
                    { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'اعرض مصاريفي', created_at: NOW.toISOString(), rag_sources: null },
                    { id: 2, session_id: ANSWER_SESSION, role: 'assistant', content: table, created_at: NOW.toISOString(), rag_sources: null },
                ],
                total: 2,
            },
        }),
    );
}

test('Arabic files follow the caption direction and keep their own list direction', async ({ page }, info) => {
    const answer = 'Ready.\n\nالتقرير.pdf is ready.\n\nالتقرير.pdf جاهز.\n\n**الملف.zip** is ready.\n\nوجدت هذه الملفات:\n\n- التقرير.pdf\n- الميزانية.xlsx (2 MB)';
    await open(page, `#${ANSWER_SESSION}`, 'en', (p) => R.withAnswer(p, answer));
    const lines = page.locator('.msg-assistant .md-content > .md-p');
    await expect(lines).toHaveCount(5);
    await info.attach('filename captions and list', {
        body: await page.locator('.msg-assistant .md-content').last().screenshot(),
        contentType: 'image/png',
    });
    const list = page.locator('.msg-assistant .md-content > .md-ul');
    await expect(list).toHaveCSS('direction', 'rtl');
    await expect(list.locator('li')).toHaveCount(2);
    for (const item of await list.locator('li').all()) await expect(item).toHaveCSS('direction', 'rtl');
    const file = list.locator('li').last().locator('.md-filename-line');
    await expect(file).toHaveCSS('direction', 'ltr');
    await expect(file).toHaveCSS('unicode-bidi', 'isolate');
    await expect(lines.nth(3)).toHaveCSS('direction', 'ltr');
    await expect(lines.nth(1)).toHaveCSS('direction', 'ltr');
    await expect(lines.nth(2)).toHaveCSS('direction', 'rtl');
    const edges = await lines.evaluateAll((paragraphs) => paragraphs.map((el) => {
        const range = document.createRange();
        range.selectNodeContents(el);
        return Math.round(range.getBoundingClientRect().left);
    }));
    expect(edges[1]).toBe(edges[0]);
    expect(edges[3]).toBe(edges[0]);
    expect(edges[2]).toBeGreaterThan(edges[0]);
});

for (const [name, answer] of [['mixed', R.MIXED], ['tables', R.TABLES], ['code', R.CODE], ['every element', R.RANGE], ['Arabic', R.ARABIC]] as const) {
    for (const locale of ['en', 'ar']) {
        test(`a formatted answer reads easily: ${name} (${locale})`, async ({ page }, info) => {
            await open(page, `#${ANSWER_SESSION}`, locale, (p) => R.withAnswer(p, answer));
            const content = page.locator('.msg-assistant .md-content');
            await expect(content).toBeVisible();
            await info.attach('answer', { body: await page.screenshot(), contentType: 'image/png' });
            expect(await audit(page)).toEqual([]);

            // A path or code word is one box, never one per line.
            const split = await content.locator('.inline-code, .file-path-link').evaluateAll((chips) =>
                chips.filter((c) => c.getClientRects().length > 1).map((c) => c.textContent));
            expect(split, 'a chip broke into several boxes').toEqual([]);

            // A table is as wide as the text or as the whole column, with no third edge between.
            const edges = await content.evaluate((el) => {
                const full = el.clientWidth;
                const text = Math.min(full, el.querySelector('.md-p')!.getBoundingClientRect().width);
                return [...el.querySelectorAll('.md-table-wrap')].map((w) => w.getBoundingClientRect().width)
                    .filter((w) => Math.abs(w - full) > 2 && Math.abs(w - text) > 2);
            });
            expect(edges, 'a table stops at an edge of its own').toEqual([]);
        });

        test(`a formatted answer fits a phone: ${name} (${locale})`, async ({ page }, info) => {
            await page.setViewportSize({ width: 390, height: 844 });
            await open(page, `#${ANSWER_SESSION}`, locale, (p) => R.withAnswer(p, answer));
            const content = page.locator('.msg-assistant .md-content');
            await expect(content).toBeVisible();
            await info.attach('answer', { body: await page.screenshot(), contentType: 'image/png' });
            // Only a table, code block or formula may scroll sideways, each in its own box.
            const wide = await content.evaluate((el) => [...el.children].filter((c) => c.getBoundingClientRect().width > el.clientWidth + 1).map((c) => c.className));
            expect(wide, 'wider than the phone').toEqual([]);
            expect(await content.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
        });
    }
}

test('an Arabic answer table reads right to left', async ({ page }) => {
    await open(page, `#${ANSWER_SESSION}`, 'ar', withArabicTable);
    const table = page.locator('.md-table');
    await expect(table).toHaveCount(1);
    expect(await table.evaluate((t) => getComputedStyle(t).direction)).toBe('rtl');
    const wrap = (await page.locator('.md-table-wrap').boundingBox())!;
    const header = (await page.locator('.md-table th').first().boundingBox())!;
    expect(header.x + header.width).toBeGreaterThan(wrap.x + wrap.width - 2);
});

async function withStoppedAnswer(page: Page): Promise<void> {
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                messages: [
                    { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'Write about the history of canals', created_at: NOW.toISOString(), rag_sources: null },
                    { id: 2, session_id: ANSWER_SESSION, role: 'assistant', content: 'The earliest canals carried water to fields, not boats. In Mesopotamia', created_at: NOW.toISOString(), rag_sources: null, stopped: true },
                ],
                total: 2,
            },
        }),
    );
}

for (const locale of ['ar', 'en']) {
    test(`a stopped answer offers Continue and Try again (${locale})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withStoppedAnswer);
        const actions = page.locator('.msg-assistant .msg-try-again');
        await expect(actions).toHaveCount(2);
        expect(await audit(page)).toEqual([]);
        await page.locator('.msg-assistant').screenshot({ path: info.outputPath(`stopped-answer-${locale}.png`) });
    });
}

/** The Connect card a mail tool sends when no account is usable. */
const CONNECT_CARD = { kind: 'connect_account', providers: ['google', 'microsoft'], agent_id: 'installed:gaia', success: false, status: 'error', display_message: 'Needs a connected account' };

async function withConnectCard(page: Page): Promise<void> {
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                messages: [
                    { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'Did my landlord email me about the lease?', created_at: NOW.toISOString(), rag_sources: null },
                    {
                        id: 2, session_id: ANSWER_SESSION, role: 'assistant', created_at: NOW.toISOString(), rag_sources: null,
                        // No marker and no command: the button comes from the tool result alone.
                        content: "I can't check yet because no mail account is connected. Use the Connect button below, then ask me again.",
                        agent_steps: [
                            { id: 1, type: 'tool', tool: 'list_inbox', active: false, success: false, render: 'connect_account', data: CONNECT_CARD },
                        ],
                    },
                ],
                total: 2,
            },
        }),
    );
}

for (const locale of ['ar', 'en']) {
    test(`a tool with no account shows the Connect card (${locale})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withConnectCard);
        const card = page.locator('.render-connect');
        await expect(card.locator('.render-connect__button')).toHaveCount(2);
        await expect(card.locator('.render-connect__button').first()).toContainText('Google');
        await expect(card).not.toContainText('gaia connectors');
        expect(await audit(page)).toEqual([]);
        await card.screenshot({ path: info.outputPath(`connect-card-${locale}.png`) });
        await shot(page, `connect-card-${locale}`);
    });

    test(`the Connect card says which account is already connected (${locale})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => { await withConnectCard(p); await withConnectors(p); });
        const card = page.locator('.render-connect');
        await expect(card.locator('.render-connect__connected')).toHaveCount(1);
        await expect(card.locator('.render-connect__button--quiet')).toHaveCount(1);
        // Returning with the account connected offers to run the question again.
        await expect(page.locator('.connector-retry-banner')).toBeVisible();
        expect(await audit(page)).toEqual([]);
        await card.screenshot({ path: info.outputPath(`connect-card-connected-${locale}.png`) });
        await shot(page, `connect-card-connected-${locale}`);
    });
}

test('the Connect card fits a phone', async ({ page }, info) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await open(page, `#${ANSWER_SESSION}`, 'ar', withConnectCard);
    await expect(page.locator('.render-connect__button')).toHaveCount(2);
    // The closed sidebar drawer waits off screen at this width; judge the card.
    const problems = (await audit(page)).filter((p) => p.includes('render-connect') || p.includes('scrolls sideways'));
    expect(problems).toEqual([]);
    await page.locator('.render-connect').screenshot({ path: info.outputPath('connect-card-phone.png') });
    await shot(page, 'connect-card-phone');
});

/** What app_help sends when the user asks how memory and the theme work. */
const APP_HELP_CARD = {
    kind: 'app_help',
    items: [{ setting: 'memory' }, { setting: 'appearance' }, { open: 'settings.permissions.full_access' }, { open: 'page.memory' }],
    success: true, status: 'ok', display_message: 'Found 3 sections',
};

async function withAppHelpCard(page: Page): Promise<void> {
    await page.route((url) => url.pathname === '/api/memory/settings', (route) =>
        route.fulfill({ json: { memory_enabled: true, mcp_memory_enabled: false, system_discovery_consent: false } }));
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                messages: [
                    { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'كيف أوقف الذاكرة وأغيّر المظهر؟', created_at: NOW.toISOString(), rag_sources: null },
                    {
                        id: 2, session_id: ANSWER_SESSION, role: 'assistant', created_at: NOW.toISOString(), rag_sources: null,
                        content: 'يمكنك إيقاف الذاكرة وتغيير المظهر من البطاقة أعلاه.',
                        agent_steps: [
                            { id: 1, type: 'tool', tool: 'app_help', active: false, success: true, render: 'app_help', data: APP_HELP_CARD },
                        ],
                    },
                ],
                total: 2,
            },
        }),
    );
}

for (const [locale, theme] of [['ar', 'light'], ['ar', 'dark'], ['en', 'light'], ['en', 'dark']] as const) {
    test(`the app help card draws its controls and ways in (${locale}, ${theme})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withAppHelpCard, theme);
        const card = page.locator('.render-apphelp');
        await expect(card.getByRole('switch')).toBeEnabled();
        await expect(card.getByRole('switch')).toBeChecked();
        await expect(card.getByRole('radio')).toHaveCount(3);
        await expect(card.locator('.render-apphelp__open')).toHaveCount(2);
        await expect(card.locator('.render-apphelp__where')).toHaveCount(2);
        expect(await audit(page)).toEqual([]);
        await card.screenshot({ path: info.outputPath(`app-help-card-${locale}-${theme}.png`) });
        await shot(page, `app-help-${locale}-${theme}`);
    });
}

test('the app help card fits a phone', async ({ page }, info) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await open(page, `#${ANSWER_SESSION}`, 'ar', withAppHelpCard);
    await expect(page.locator('.render-apphelp').getByRole('switch')).toBeEnabled();
    const problems = (await audit(page)).filter((p) => p.includes('render-apphelp') || p.includes('scrolls sideways'));
    expect(problems).toEqual([]);
    await page.locator('.render-apphelp').screenshot({ path: info.outputPath('app-help-card-phone.png') });
    await shot(page, 'app-help-phone');
});

async function withLongChat(page: Page): Promise<void> {
    const messages = Array.from({ length: 24 }, (_, i) => ({
        id: i + 1, session_id: ANSWER_SESSION, role: i % 2 ? 'assistant' : 'user', created_at: NOW.toISOString(), rag_sources: null,
        content: i % 2 ? `Answer ${i}: ${'The canal carried water to the fields long before it carried boats. '.repeat(6)}` : `Question ${i}`,
    }));
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({ json: { messages, total: messages.length } }));
}

for (const locale of ['ar', 'en']) {
    test(`jump to bottom floats clear of the composer, away from the text column's middle (${locale})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withLongChat);
        await expect(page.getByText('Question 22')).toBeVisible();
        await page.locator('.messages-scroll').hover();
        const button = page.locator('.scroll-bottom-btn');
        // A slow runner can still be settling onto the last answer and pull the list back down.
        await expect(async () => {
            await page.mouse.wheel(0, -20_000);
            await expect(button).toBeVisible({ timeout: 1_000 });
        }).toPass({ timeout: 15_000 });
        await button.evaluate((el) => Promise.all(el.getAnimations().map((a) => a.finished)));
        const [btn, composer] = [await button.boundingBox(), await page.locator('.input-column').boundingBox()];
        // 12px above the composer, never over its border (#7864), at its end, never in the middle of a line.
        expect(composer!.y - (btn!.y + btn!.height)).toBeGreaterThanOrEqual(11.5);
        expect(composer!.y - (btn!.y + btn!.height)).toBeLessThanOrEqual(16);
        const end = locale === 'ar' ? btn!.x - composer!.x : composer!.x + composer!.width - (btn!.x + btn!.width);
        expect(end).toBeLessThanOrEqual(40);
        expect(await button.evaluate((el) => {
            const b = el.getBoundingClientRect();
            const middle = b.left + b.width / 2;
            return document.elementFromPoint(middle, b.top + b.height / 2) === el
                || el.contains(document.elementFromPoint(middle, b.top + b.height / 2));
        })).toBe(true);
        // No fade over the list: over a dark code block it showed as a pale band.
        expect(await page.locator('.messages-scroll').evaluate((el) => getComputedStyle(el).maskImage)).toBe('none');
        expect(await audit(page)).toEqual([]);
        await page.screenshot({ path: info.outputPath(`jump-to-bottom-${locale}.png`) });
    });
}

async function withLongCode(page: Page): Promise<void> {
    const code = Array.from({ length: 24 }, (_, i) => `    total += row[${i}]  # add column ${i}`).join('\n');
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                messages: [
                    { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'Sum the columns in Python', created_at: NOW.toISOString(), rag_sources: null },
                    {
                        id: 2, session_id: ANSWER_SESSION, role: 'assistant', created_at: NOW.toISOString(), rag_sources: null,
                        content: `Here it is:\n\n\`\`\`python\ndef total(row):\n    total = 0\n${code}\n    return total\n\`\`\`\n\nRun it on each row.`,
                    },
                ],
                total: 2,
            },
        }),
    );
}

for (const locale of ['ar', 'en']) {
    test(`a long code block keeps Copy in view while it scrolls (${locale})`, async ({ page }, info) => {
        await page.setViewportSize({ width: 1400, height: 560 });
        await open(page, `#${ANSWER_SESSION}`, locale, withLongCode);
        const block = page.locator('.code-block');
        await expect(block).toBeVisible();
        const scroller = page.locator('.messages-scroll');
        const [top, blockBox] = [await scroller.boundingBox(), await block.boundingBox()];
        await scroller.evaluate((el, by) => { el.scrollTop += by; }, blockBox!.y - top!.y + 120);
        const header = await page.locator('.code-header').boundingBox();
        const after = await block.boundingBox();
        expect(after!.y).toBeLessThan(top!.y);
        // Unstuck, the header would be 120 px above the transcript's top edge.
        expect(header!.y).toBeGreaterThanOrEqual(top!.y - 1);
        expect(header!.y - top!.y).toBeLessThan(16);
        await expect(page.locator('.code-copy')).toBeInViewport();
        expect(await audit(page)).toEqual([]);
        await page.screenshot({ path: info.outputPath(`sticky-code-${locale}.png`) });
    });

    test(`a copy the clipboard refused says so, never Copied (${locale})`, async ({ page }, info) => {
        await page.addInitScript(() => {
            Object.defineProperty(navigator, 'clipboard', {
                configurable: true,
                value: { writeText: () => Promise.reject(new DOMException('denied', 'NotAllowedError')) },
            });
            document.execCommand = () => false;
        });
        await page.setViewportSize({ width: 1400, height: 900 });
        await open(page, `#${ANSWER_SESSION}`, locale, withLongCode);
        const failed = locale === 'ar' ? 'تعذّر النسخ' : "Couldn't copy";
        const codeCopy = page.locator('.code-copy');
        await codeCopy.click();
        await expect(codeCopy).toHaveClass(/\bfailed\b/);
        await expect(codeCopy).toContainText(failed);
        const reply = page.locator('.msg-assistant').last();
        await reply.hover();
        const msgCopy = reply.locator('.msg-copy');
        await msgCopy.click();
        await expect(msgCopy).toHaveClass(/\bfailed\b/);
        await expect(msgCopy).toHaveAttribute('aria-label', new RegExp(failed));
        await expect(page.locator('.copied')).toHaveCount(0);
        expect(await audit(page)).toEqual([]);
        await page.screenshot({ path: info.outputPath(`copy-failed-${locale}.png`) });
    });
}

async function withLongPasteAndTable(page: Page): Promise<void> {
    const paste = Array.from({ length: 200 }, (_, i) => `row ${i + 1}: the quick brown fox`).join('\n');
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                messages: [
                    { id: 1, session_id: ANSWER_SESSION, role: 'user', content: `${paste}\nWhich databases fit a team of five?`, created_at: NOW.toISOString(), rag_sources: null },
                    {
                        id: 2, session_id: ANSWER_SESSION, role: 'assistant', created_at: NOW.toISOString(), rag_sources: null,
                        content: [
                            '## Which one to use', '',
                            'Pick by where the data lives.', '',
                            '### Comparison', '',
                            '| Engine | Monthly cost | When it fits |',
                            '|---|---|---|',
                            '| SQLite | 0 | One app, small data, no server to run |',
                            '| PostgreSQL | 1,200 | Many writers, extensions such as PostGIS |',
                        ].join('\n'),
                    },
                ],
                total: 2,
            },
        }),
    );
}

for (const locale of ['ar', 'en']) {
    test(`a long paste shows its ending, and a table aligns only its numbers (${locale})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withLongPasteAndTable);
        await expect(page.locator('.msg-excerpt')).toContainText('Which databases fit a team of five?');
        const prose = page.locator('.md-table tr').nth(1).locator('td').nth(2);
        await expect(prose).toHaveCSS('text-align', 'start');
        await expect(page.locator('.md-table tr').nth(1).locator('td').nth(1)).toHaveClass('is-numeric');
        expect(await audit(page)).toEqual([]);
        await page.screenshot({ path: info.outputPath(`answer-polish-${locale}.png`) });
    });
}

async function withFormula(page: Page): Promise<void> {
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                messages: [
                    { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'How much does a columnar scan save?', created_at: NOW.toISOString(), rag_sources: null },
                    {
                        id: 2, session_id: ANSWER_SESSION, role: 'assistant', created_at: NOW.toISOString(), rag_sources: null,
                        content: 'The scan amplification is\n\n$$R = \\frac{C_{\\text{row}}}{C_{\\text{col}}} \\approx \\frac{W}{w}$$\n\nWith 50 columns and 4 read, $R \\approx 12.5$, and the bill drops from $5 to $0.40.',
                    },
                ],
                total: 2,
            },
        }),
    );
}

for (const locale of ['ar', 'en']) {
    test(`a formula in an answer is drawn, left to right (${locale})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withFormula);
        const answer = page.locator('.msg-assistant').last();
        await expect(answer.locator('.md-math math')).toHaveCount(2);
        await expect(answer).toContainText('from $5 to $0.40');
        await expect(answer.locator('.md-math').first()).toHaveAttribute('dir', 'ltr');
        expect(await audit(page)).toEqual([]);
        await answer.screenshot({ path: info.outputPath(`formula-${locale}.png`) });
    });
}

const LONG_SUM = `$$${Array.from({ length: 30 }, (_, i) => `a_{${i + 1}}`).join(' + ')} = S$$`;
const LONG_FORMULA_TEXT = `The quadratic formula is $$x = \\frac{-b \\pm \\sqrt{b^2 - 4ac}}{2a}$$ inline, and a very long one ${LONG_SUM} in the same paragraph.\n\n$$A = P\\left(1 + \\frac{r}{n}\\right)^{nt}$$`;

async function withLongFormula(page: Page): Promise<void> {
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                messages: [
                    { id: 1, session_id: ANSWER_SESSION, role: 'user', content: LONG_FORMULA_TEXT, created_at: NOW.toISOString(), rag_sources: null },
                    { id: 2, session_id: ANSWER_SESSION, role: 'assistant', content: LONG_FORMULA_TEXT, created_at: NOW.toISOString(), rag_sources: null },
                ],
                total: 2,
            },
        }),
    );
}

for (const theme of ['light', 'dark'] as const) {
    test(`a formula wider than its line scrolls in its own box, and one that fits has no scrollbar (${theme})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, 'en', withLongFormula, theme);
        const list = page.locator('.messages-scroll');
        await expect(page.locator('.md-math-wide')).toHaveCount(2);
        expect(await list.evaluate((el) => el.scrollWidth - el.clientWidth), 'the chat scrolls sideways').toBeLessThanOrEqual(1);
        for (const bubble of ['.msg-user', '.msg-assistant']) {
            const spill = await page.locator(bubble).last().evaluate((el) => {
                const edge = el.getBoundingClientRect().right;
                const math = el.querySelector('.md-math-wide')!.getBoundingClientRect();
                return math.right - edge;
            });
            expect(spill, `${bubble}: the formula's box runs past its message`).toBeLessThanOrEqual(1);
        }
        // The short formulas stay as they were: in the line, and with nothing to scroll.
        const fits = await page.locator('.msg-assistant').last().evaluate((el) =>
            [...el.querySelectorAll('.md-math:not(.md-math-wide)')].map((m) => ({
                display: m.classList.contains('md-math-display'),
                scrollsDown: m.scrollHeight > m.clientHeight && getComputedStyle(m).overflowY !== 'hidden',
            })));
        expect(fits).toEqual([{ display: false, scrollsDown: false }, { display: true, scrollsDown: false }]);
        expect(await audit(page)).toEqual([]);
        await page.locator('.messages-column').screenshot({ path: info.outputPath(`formula-long-${theme}.png`) });
    });
}

/** A question and an answer that each name a Windows path with spaces. */
const SPACED_PATH = 'C:\\Users\\test\\Documents\\Q3 report.txt';
const SPACED_ANSWER_PATH = 'C:\\Program Files (x86)\\GAIA\\Q3 summary.md';
/** A business OneDrive folder; markdown used to eat the `\` before `_drafts`. */
const MULTI_SPACE_PATH = 'C:\\Users\\test\\OneDrive - AMD\\_drafts\\plan.md';

async function withSpacedPaths(page: Page): Promise<void> {
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                messages: [
                    { id: 1, session_id: ANSWER_SESSION, role: 'user', content: `Summarize ${SPACED_PATH} and ${MULTI_SPACE_PATH} for me`, created_at: NOW.toISOString(), rag_sources: null },
                    { id: 2, session_id: ANSWER_SESSION, role: 'assistant', content: `Done. I saved the summary to ${SPACED_ANSWER_PATH}.`, created_at: NOW.toISOString(), rag_sources: null },
                ],
            },
        }),
    );
}

for (const locale of ['ar', 'en']) {
    test(`a path with spaces is one chip in the question and the answer (${locale})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withSpacedPaths);
        const chips = page.locator('.file-path-link');
        await expect(chips).toHaveText([SPACED_PATH, MULTI_SPACE_PATH, SPACED_ANSWER_PATH]);
        expect(await audit(page)).toEqual([]);
        await page.screenshot({ path: info.outputPath('spaced-paths.png') });
    });
}

/** A chat with 150 documents attached: more than one chat searches at once. */
const MANY_DOCS = Array.from({ length: 150 }, (_, i) => ({
    id: `station-${i}`, filename: `station_${String(i).padStart(3, '0')}.txt`,
    filepath: `C:\\Users\\me\\Stations\\station_${String(i).padStart(3, '0')}.txt`,
    file_size: 64, chunk_count: 1, indexed_at: NOW.toISOString(), last_accessed_at: null, sessions_using: 1, indexing_status: 'complete',
}));

async function withManyDocuments(page: Page): Promise<void> {
    await page.route((url) => url.pathname === '/api/documents', (route) =>
        route.fulfill({ json: { documents: MANY_DOCS, total: 150, total_size_bytes: 9600, total_chunks: 150 } }),
    );
    const sessions = SESSIONS.map((s) => (s.id === ANSWER_SESSION ? { ...s, document_ids: MANY_DOCS.map((d) => d.id) } : s));
    await page.route((url) => url.pathname === '/api/sessions', (route) =>
        route.fulfill({ json: { sessions, total: sessions.length } }),
    );
}

/** A path with no spaces, longer than the column; its chip made the whole chat scroll sideways. */
const LONG_PATH = `C:\\reports\\${'a_very_long_segment_'.repeat(9)}.pdf`;

async function withLongPath(page: Page): Promise<void> {
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                messages: [
                    { id: 1, session_id: ANSWER_SESSION, role: 'user', content: `Is ${LONG_PATH} the right report?`, created_at: NOW.toISOString(), rag_sources: null },
                    { id: 2, session_id: ANSWER_SESSION, role: 'assistant', content: `Yes, ${LONG_PATH} is the one.`, created_at: NOW.toISOString(), rag_sources: null },
                ],
            },
        }),
    );
}

for (const locale of ['ar', 'en']) {
    test(`a chat with more documents than it searches at once says so (${locale})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withManyDocuments);
        const notice = page.locator('.doc-context-past-cap');
        await expect(notice).toBeVisible();
        // The whole sentence shows beside the docked panel, never under it.
        const [box, bar] = await Promise.all([notice.locator('span').boundingBox(), page.locator('.messages-scroll').boundingBox()]);
        expect(box!.x).toBeGreaterThanOrEqual(bar!.x);
        expect(box!.x + box!.width).toBeLessThanOrEqual(bar!.x + bar!.width);
        expect(await audit(page)).toEqual([]);
        await page.screenshot({ path: info.outputPath(`docs-past-cap-${locale}.png`) });
    });
}

for (const locale of ['ar', 'en']) {
    test(`a long path with no spaces wraps inside the chat column (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withLongPath);
        const chips = page.locator('.file-path-link');
        await expect(chips).toHaveText([LONG_PATH, LONG_PATH]);
        const scroller = page.locator('.messages-scroll');
        const box = (await scroller.boundingBox())!;
        for (const chip of await chips.all()) {
            const r = (await chip.boundingBox())!;
            expect(r.x, 'the path chip starts outside the column').toBeGreaterThanOrEqual(box.x - 1);
            expect(r.x + r.width, 'the path chip runs past the column').toBeLessThanOrEqual(box.x + box.width + 1);
            // The whole path stays one click target, with the full path in its title.
            await expect(chip).toHaveAttribute('title', new RegExp(LONG_PATH.replace(/[\\.]/g, '\\$&')));
        }
        const sideways = await scroller.evaluate((el) => el.scrollWidth - el.clientWidth);
        expect(sideways, 'the chat scrolls sideways').toBeLessThanOrEqual(1);
        await shot(page, `long-path-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

/** A dropped file (stored with an id in front) and two same-named files, each cited by its path. */
const CITED_DOCS = [
    { id: 'drop', filename: 'notes.md', filepath: 'C:\\Users\\me\\.gaia\\documents\\0123456789ab_notes.md' },
    { id: 'r23', filename: 'report.pdf', filepath: 'C:\\Users\\me\\Finance\\2023\\report.pdf' },
    { id: 'r24', filename: 'report.pdf', filepath: 'C:\\Users\\me\\Finance\\2024\\report.pdf' },
].map((d) => ({ ...d, file_size: 2048, chunk_count: 3, indexed_at: NOW.toISOString(), last_accessed_at: null, sessions_using: 1, indexing_status: 'complete' }));

async function withCitedDocuments(page: Page): Promise<void> {
    await page.route((url) => url.pathname === '/api/documents', (route) =>
        route.fulfill({ json: { documents: CITED_DOCS, total: 3, total_size_bytes: 6144, total_chunks: 9 } }),
    );
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                messages: [
                    { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'Compare revenue in both reports', created_at: NOW.toISOString(), rag_sources: null },
                    {
                        id: 2, session_id: ANSWER_SESSION, role: 'assistant', created_at: NOW.toISOString(), rag_sources: null,
                        content: `According to ${CITED_DOCS[1].filepath} (page 2), revenue was 5M; according to ${CITED_DOCS[2].filepath} (page 4), 7M. ${CITED_DOCS[0].filepath}, page 1, lists the reasons.`,
                    },
                ],
            },
        }),
    );
}

for (const locale of ['ar', 'en']) {
    test(`citations open the right file and tell same-named files apart (${locale})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withCitedDocuments);
        const cites = page.locator('a.citation-link');
        await expect(cites).toHaveText(['2023/report.pdf', '2024/report.pdf', 'notes.md']);
        expect(await cites.evaluateAll((els) => els.map((el) => (el as HTMLElement).dataset.docId))).toEqual(['r23', 'r24', 'drop']);
        expect(await audit(page)).toEqual([]);
        await page.screenshot({ path: info.outputPath(`cited-documents-${locale}.png`) });
    });
}

/** A quoted path with " - " and double spaces; the chip and the prompt must show it as typed. */
const QUOTED_PATH = 'C:\\gtest\\run-rc11\\fx\\Team Docs  -  AMD Shared\\budget.txt';

async function withQuotedPath(page: Page): Promise<void> {
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                messages: [
                    { id: 1, session_id: ANSWER_SESSION, role: 'user', content: `Please index "${QUOTED_PATH}" into my document library`, created_at: NOW.toISOString(), rag_sources: null },
                ],
            },
        }),
    );
}

for (const locale of ['ar', 'en']) {
    test(`a quoted path with double spaces is one chip, spaces kept (${locale})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withQuotedPath);
        const chips = page.locator('.file-path-link');
        await expect(chips).toHaveCount(1);
        // innerText follows white-space, so collapsed spaces would show here; toHaveText would hide them.
        expect(await chips.evaluateAll((els) => els.map((el) => (el as HTMLElement).innerText))).toEqual([QUOTED_PATH]);
        expect(await audit(page)).toEqual([]);
        await page.screenshot({ path: info.outputPath('quoted-path.png') });
    });
}

/** POST /api/chat/send answers with one "Reading your request" status, then holds the turn open. */
function holdOnReading(): void {
    const realFetch = window.fetch.bind(window);
    window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
        if (!url.includes('/api/chat/send')) return realFetch(input, init);
        const event = { type: 'status', status: 'working', phase: 'reading', message: 'Reading your request' };
        let beat: ReturnType<typeof setInterval> | undefined;
        const body = new ReadableStream<Uint8Array>({
            start(controller) {
                controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(event)}\n\n`));
                // As the backend does. After 30 s of silence the app would reconnect.
                beat = setInterval(() => controller.enqueue(new TextEncoder().encode(': keepalive\n\n')), 5000);
            },
            cancel() { clearInterval(beat); },
        });
        return new Response(body, { status: 200, headers: { 'content-type': 'text/event-stream' } });
    };
}

test('a failed message stays fully visible after the queue entrance motion settles', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 680 });
    await open(page, `#${ANSWER_SESSION}`, 'en');
    await page.emulateMedia({ reducedMotion: 'no-preference' });
    await page.evaluate((id) => {
        const waiting = Array.from({ length: 12 }, (_, i) => ({ id: i + 2, state: 'queued', text: 'Check item ' + (i + 1) }));
        const failure = { id: 1, state: 'failed', text: 'Compare the two reports', error: 'offline' };
        localStorage.setItem('gaia-chat-message-queues', JSON.stringify({ [id]: [failure, ...waiting] }));
    }, ANSWER_SESSION);
    await page.reload();
    const failed = page.locator('.queued-message.is-failed').first();
    await expect(failed).toContainText('Compare the two reports');
    await failed.evaluate(async (row) => {
        await Promise.all(row.getAnimations().map((a) => a.finished));
    });
    await expect(failed).toBeInViewport({ ratio: 1 });
    await expect(failed.locator('.queued-message-text')).toBeInViewport({ ratio: 1 });
    await expect(page.locator('.composer-input')).toBeInViewport({ ratio: 1 });
    expect(await page.locator('.queued-messages').evaluate((el) => el.scrollTop)).toBe(0);
});

for (const [width, height, locale] of [[390, 680, 'en'], [360, 640, 'ar'], [768, 430, 'en'], [1366, 768, 'de']] as const) {
    test(`a long queue keeps Stop and the next message in reach (${width}×${height}, ${locale})`, async ({ page }) => {
        await page.setViewportSize({ width, height });
        await page.addInitScript(holdOnReading);
        await open(page, `#${ANSWER_SESSION}`, locale);
        const box = page.locator('.composer-input');
        const stop = page.locator('.composer-send.is-stop');
        const rows = page.locator('.queued-message');
        const toggle = page.locator('.queue-tray-toggle');
        await box.fill('Summarize these twelve files');
        await box.press('Enter');
        await expect(page.locator('.thinking-indicator').last()).toBeVisible();
        for (let i = 1; i <= 12; i++) {
            await box.fill(`Make a chart for file ${i}`);
            await box.press('Enter');
            await expect(box).toHaveValue('');
        }
        await expect(toggle).toHaveAttribute('aria-expanded', 'false');
        await expect(toggle).toContainText('Make a chart for file 1');
        await expect(rows).toHaveCount(0);
        await expect(stop).toBeInViewport({ ratio: 1 });
        await toggle.click();
        await expect(rows).toHaveCount(12);
        await expect(toggle).toBeInViewport({ ratio: 1 });
        await expect(stop).toBeInViewport({ ratio: 1 });
        const cut = await toggle.locator('.queue-tray-preview').evaluate((el) => el.scrollWidth > el.clientWidth + 1);
        expect(cut).toBe(false);
        const edit = rows.last().locator('.queued-message-steer').last();
        await edit.focus();
        await edit.press('Escape');
        await expect(toggle).toBeFocused();
        await expect(toggle).toHaveAttribute('aria-expanded', 'false');
        await expect(stop).toBeInViewport({ ratio: 1 });
        await toggle.press('Enter');
        await edit.click();
        await expect(box).toBeFocused();
        await expect(box).toHaveValue('Make a chart for file 12');
        await expect(toggle).toHaveAttribute('aria-expanded', 'false');
        await expect(page.locator('.composer-stop-too')).toBeInViewport({ ratio: 1 });
        await expect(page.locator('.composer-send')).toBeInViewport({ ratio: 1 });
        expect((await audit(page)).filter((p) => /queued|queue-tray|composer|scrolls sideways/.test(p))).toEqual([]);
    });
}

for (const [locale, reading] of [['ar', 'جارٍ قراءة طلبك'], ['en', 'Reading your request']] as const) {
    test(`live status line while the answer is prepared (${locale})`, async ({ page }) => {
        await page.addInitScript(holdOnReading);
        await open(page, `#${ANSWER_SESSION}`, locale);
        const box = page.getByRole('textbox').first();
        await box.fill('Summarize the minutes');
        await box.press('Enter');
        const line = page.locator('.thinking-indicator').last();
        await expect(line.locator('.thinking-indicator-text')).toContainText(reading);
        await page.clock.setFixedTime(NOW.getTime() + 12_000);
        // The line has one clock, counting from when the message was sent.
        const seconds = page.locator('.flow-live-row').last().locator('.flow-tool-latency');
        await expect(seconds).toHaveText(/^\d+s$/);
        await expect(line.locator('.thinking-indicator-elapsed')).toHaveCount(0);
        expect(await seconds.evaluate((el) => getComputedStyle(el).direction)).toBe('ltr');
        // GAIA's eyes lead the line: a drawn 16px square on the side the text starts from.
        // They are the turn's line's own, so they stay put once the first step starts.
        const row = page.locator('.flow-live-row').last();
        const eyes = row.locator('.gaia-eyes');
        await expect(eyes).toHaveAttribute('data-eyes', 'read');
        const eyesBox = (await eyes.boundingBox())!;
        const textBox = (await line.locator('.thinking-indicator-text').boundingBox())!;
        expect([eyesBox.width, eyesBox.height]).toEqual([16, 16]);
        expect(await eyes.evaluate((el) => getComputedStyle(el).maskImage)).toContain('url(');
        if (locale === 'ar') expect(eyesBox.x).toBeGreaterThanOrEqual(textBox.x + textBox.width);
        else expect(eyesBox.x + eyesBox.width).toBeLessThanOrEqual(textBox.x);
        // In Arabic the eyes are mirrored, so they scan a line from right to left.
        expect(await eyes.evaluate((el) => getComputedStyle(el).scale))
            .toBe(locale === 'ar' ? '-1 1' : 'none');
        // They sit in a fixed slot, the same as a step's icon, so the text beside them never moves.
        const slot = (await row.locator('.step-glyph').boundingBox())!;
        expect([slot.width, slot.height]).toEqual([16, 16]);
        await shot(page, `live-status-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

for (const locale of ['ar', 'en'] as const) {
    test(`a message sent while GAIA starts waits above the box (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await p.route('**/api/system/status', (route) => route.fulfill({
                json: { ...SYSTEM_STATUS, init_state: 'initializing', init_tasks: SYSTEM_STATUS.init_tasks.map((task) => ({ ...task, status: 'running' })) },
            }));
        });
        const box = page.getByRole('textbox').first();
        await expect(box).toBeEnabled();
        await box.fill('Summarize the minutes');
        await box.press('Enter');
        await expect(page.locator('.queued-message')).toHaveCount(1);
        await expect(box).toHaveValue('');
        await shot(page, `queued-while-starting-${locale}`);
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.queued-message-state')).toEqual([]);
    });
}

for (const locale of ['ar', 'en']) for (const [width, height] of [[800, 500], [390, 844]]) {
    test(`the queued-message strip and its buttons stay inside the message area at ${width}x${height} (${locale})`, async ({ page }) => {
        await page.setViewportSize({ width, height });
        await page.addInitScript(holdOnReading);
        await open(page, `#${ANSWER_SESSION}`, locale);
        const box = page.getByRole('textbox').first();
        await box.fill('Summarize the minutes');
        await box.press('Enter');
        await expect(page.locator('.thinking-indicator').last()).toBeVisible();
        await box.fill('And what if the rate were 5%?');
        await box.press('Enter');
        const strip = page.locator('.queued-message');
        await expect(strip).toHaveCount(1);
        await expect(strip.locator('.queued-message-steer')).toHaveCount(2);
        await expect(strip.locator('.queued-message-text')).toHaveAttribute('dir', 'auto');
        const spills = await strip.evaluate((row) => {
            const box = row.getBoundingClientRect();
            const problems: string[] = [];
            if (box.left < 0 || box.right > window.innerWidth) problems.push('the strip runs off the screen');
            for (const el of Array.from(row.children) as HTMLElement[]) {
                const r = el.getBoundingClientRect();
                if (r.left < box.left - 1 || r.right > box.right + 1) problems.push(`${el.className} spills out of the strip`);
                if (!el.classList.contains('queued-message-text') && el.scrollWidth > el.clientWidth + 1) problems.push(`${el.className} is cut`);
            }
            return problems;
        });
        expect(spills).toEqual([]);
        await shot(page, `queued-strip-${width}-${locale}`);
        const hidden = await strip.locator('.queued-message-text').evaluate((el) => el.scrollWidth - el.clientWidth);
        expect(hidden, 'the message is squeezed out by its buttons').toBeLessThanOrEqual(1);
        const problems = await audit(page);
        expect(width > 480 ? problems : problems.filter((p) => /queued|composer|scrolls sideways/.test(p))).toEqual([]);
    });
}

for (const locale of ['en', 'ar']) {
    test(`GAIA's eyes take the running step's icon spot, then each step gets its own icon (${locale})`, async ({ page }, testInfo) => {
        const theme = testInfo.project.name === 'dark' ? 'dark' : 'light';
        await page.addInitScript(() => {
            const real = window.fetch;
            window.fetch = (input, init) => {
                if (!String(input).includes('/chat/send')) return real(input, init);
                const body = new ReadableStream({
                    start(controller) {
                        (window as unknown as { __send: (e: unknown) => void }).__send = (event) =>
                            controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(event)}\n\n`));
                    },
                });
                return Promise.resolve(new Response(body, { headers: { 'Content-Type': 'text/event-stream' } }));
            };
        });
        await open(page, `#${ANSWER_SESSION}`, locale, undefined, theme);
        const send = (events: unknown[]) => page.evaluate((list) => {
            for (const e of list) (window as unknown as { __send: (e: unknown) => void }).__send(e);
        }, events);
        const box = page.getByRole('textbox').first();
        await box.fill('Summarize the minutes');
        await box.press('Enter');
        await page.waitForFunction(() => '__send' in window);

        // Measured in one pass: a row can re-render between two separate calls.
        // Only slots that are rendered count; one inside a folded part of the page has no box.
        const edges = async () => {
            const boxes = await page.locator('.agent-activity .flow-card .step-glyph').evaluateAll((glyphs) =>
                glyphs.filter((g) => g.checkVisibility()).map((g) => { const b = g.getBoundingClientRect(); return [b.x, b.width, b.height]; }));
            expect(boxes.length).toBeGreaterThanOrEqual(2);
            for (const [, width, height] of boxes) expect([width, height]).toEqual([16, 16]);
            return boxes.map(([x, width]) => (locale === 'ar' ? Math.round(x + width) : Math.round(x)));
        };

        // 1. A live thought: the eyes, on the turn's one line.
        const line = page.locator('.flow-live-row');
        await send([{ type: 'thinking', content: 'The minutes are in notes.txt.' }]);
        await expect(line.locator('.step-glyph .gaia-eyes')).toHaveAttribute('data-eyes', 'think');
        await expect(page.locator('.flow-tool-spinner')).toHaveCount(0);
        await shot(page, `step-rows-thinking-${theme}-${locale}`);
        expect(await audit(page)).toEqual([]);

        // 2. A running call: the line names it, and the eyes read.
        await send([{ type: 'tool_start', tool: 'read_file', narration: 'Reading file: notes.txt' }]);
        await expect(line.locator('.step-glyph .gaia-eyes')).toHaveAttribute('data-eyes', 'read');
        await expect(page.locator('.flow-tool-spinner')).toHaveCount(0);
        await shot(page, `step-rows-tool-${theme}-${locale}`);
        expect(await audit(page)).toEqual([]);

        // 3. All done and the answer streams: blue icon for the call, a brain for the thought.
        await send([
            { type: 'tool_end', success: true },
            { type: 'thinking', content: 'Three dates are listed.' },
            { type: 'chunk', content: 'The minutes list three dates.' },
        ]);
        // The page clock is frozen; let the moment the last step waits for GAIA's mood pass.
        await page.clock.setFixedTime(NOW.getTime() + 10_000);
        // The line opens to the steps so far, each with its own icon.
        await line.click();
        const call = page.locator('.flow-card .flow-tool').last();
        await expect(call.locator('.step-glyph .gaia-eyes')).toHaveCount(0);
        await expect(call.locator('.step-glyph svg.flow-tool-icon')).toBeVisible();
        await expect(page.locator('.flow-card .flow-reasoning').last().locator('.step-glyph .gaia-eyes')).toHaveAttribute('data-eyes', 'brain');
        // Every label starts at the same edge, eyes or icon.
        expect(new Set(await edges()).size).toBe(1);
        await shot(page, `step-rows-done-${theme}-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

for (const locale of ['en', 'ar']) {
    test(`a turn with stages keeps one live line, and the same eyes, under its list (${locale})`, async ({ page }, testInfo) => {
        const theme = testInfo.project.name === 'dark' ? 'dark' : 'light';
        await page.addInitScript(() => {
            const real = window.fetch;
            window.fetch = (input, init) => {
                if (!String(input).includes('/chat/send')) return real(input, init);
                const body = new ReadableStream({
                    start(controller) {
                        (window as unknown as { __send: (e: unknown) => void }).__send = (event) =>
                            controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(event)}\n\n`));
                    },
                });
                return Promise.resolve(new Response(body, { headers: { 'Content-Type': 'text/event-stream' } }));
            };
        });
        await open(page, `#${ANSWER_SESSION}`, locale, undefined, theme);
        const send = (events: unknown[]) => page.evaluate((list) => {
            for (const e of list) (window as unknown as { __send: (e: unknown) => void }).__send(e);
        }, events);
        const box = page.getByRole('textbox').first();
        await box.fill('Look up the BTC price and say whether it has bottomed');
        await box.press('Enter');
        await page.waitForFunction(() => '__send' in window);
        const stages = (marks: string[]) => ({ type: 'plan', steps: STAGE_TEXTS, step_narrations: STAGE_TEXTS, stage_statuses: marks });

        await send([
            stages(['in_progress', 'pending', 'pending']),
            { type: 'tool_start', tool: 'fetch_page', narration: 'Reading web page: coingecko.com/en/coins/bitcoin' },
        ]);
        const line = page.locator('.flow-live-row');
        await expect(line).toHaveCount(1);
        await expect(line).toContainText('coingecko.com');
        await page.evaluate(() => { (window as unknown as { __eyes: Element | null }).__eyes = document.querySelector('.flow-live-row .step-glyph'); });

        await send([
            { type: 'tool_end', success: true },
            stages(['completed', 'in_progress', 'pending']),
            { type: 'tool_start', tool: 'fetch_page', narration: 'Reading web page: coindesk.com/markets/bitcoin-fear-and-greed' },
        ]);
        await expect(line).toContainText('coindesk.com');
        await expect(page.locator('.flow-stage.done')).toHaveCount(1);
        // The line is under the list, not in a stage, and its eyes are the same ones: they never jumped.
        await expect(page.locator('.flow-stages .flow-live-row')).toHaveCount(0);
        expect(await page.evaluate(() => {
            const kept = (window as unknown as { __eyes: Element | null }).__eyes;
            return !!kept && kept.isConnected && kept === document.querySelector('.flow-live-row .step-glyph');
        })).toBe(true);
        await expect(line.locator('.step-glyph.is-live')).toHaveCount(1);
        await shot(page, `stages-running-${theme}-${locale}`);
        expect(await audit(page)).toEqual([]);

        // A finished stage opens to the steps it took.
        const first = page.locator('.flow-stage').first().locator('button.flow-stage-head');
        await first.click();
        await expect(first).toHaveAttribute('aria-expanded', 'true');
        await expect(page.locator('.flow-stage').first().locator('.flow-stage-steps')).toContainText('coingecko.com');
        await shot(page, `stages-running-opened-${theme}-${locale}`);
        expect(await audit(page)).toEqual([]);

        // The model's words inside a stage add no second folded line: what came before opens with the live card.
        await send([
            { type: 'tool_end', success: true },
            { type: 'commentary', content: 'The fear and greed index loaded. Now the funding rates.' },
            { type: 'tool_start', tool: 'fetch_page', narration: 'Reading web page: coinglass.com/FundingRate' },
        ]);
        await expect(line).toContainText('coinglass.com');
        await expect(page.locator('.agent-activity.active .flow-steps-summary')).toHaveCount(0);
        await shot(page, `stages-running-words-${theme}-${locale}`);
        await line.click();
        await expect(page.locator('.flow-live + .flow-card, .flow-group .flow-card').last()).toContainText('coindesk.com');
        await shot(page, `stages-running-words-opened-${theme}-${locale}`);
        await line.click();
        expect(await audit(page)).toEqual([]);

        // While GAIA waits on an approval, the stage under way says so.
        await send([
            { type: 'tool_end', success: true },
            { type: 'tool_start', tool: 'run_shell_command', narration: 'Running command: ls ~/Downloads' },
            { type: 'permission_request', tool: 'run_shell_command', tool_label: 'Running a shell command', confirm_id: 'c-stage', args: { command: 'ls ~/Downloads' } },
        ]);
        await expect(page.locator('.flow-stage.waiting')).toHaveCount(1);
        await shot(page, `stages-waiting-${theme}-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

for (const locale of ['en', 'ar']) {
    for (const [mood, reply, glyph] of [
        ['apologetic', 'Sorry, I could not find the minutes for that day.', 'tear'],
        ['happy', 'Happy to help!\n\nWhere are you leaving from?', 'question'],
        ['happy', 'Hello! The backup finished.', 'sun'],
    ] as const) {
        test(`GAIA's eyes settle on the ${glyph} once she answers (${locale})`, async ({ page }, testInfo) => {
            const theme = testInfo.project.name === 'dark' ? 'dark' : 'light';
            await page.addInitScript((reply) => {
                const real = window.fetch;
                window.fetch = (input, init) => {
                    if (!String(input).includes('/chat/send')) return real(input, init);
                    const events = [
                        { type: 'chunk', content: reply },
                        { type: 'done', message_id: 77, content: reply },
                    ];
                    const body = events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join('');
                    return Promise.resolve(new Response(body, { headers: { 'Content-Type': 'text/event-stream' } }));
                };
            }, reply);
            await open(page, `#${ANSWER_SESSION}`, locale, undefined, theme);
            const saved = {
                messages: [
                    ...MESSAGES.messages,
                    { id: 76, session_id: ANSWER_SESSION, role: 'user', content: 'Hello', created_at: NOW.toISOString(), rag_sources: null },
                    { id: 77, session_id: ANSWER_SESSION, role: 'assistant', content: reply, created_at: NOW.toISOString(), rag_sources: null },
                ],
                total: MESSAGES.messages.length + 2,
            };
            await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) => route.fulfill({ json: saved }));
            const box = page.getByRole('textbox').first();
            await box.fill('Hello');
            await box.press('Enter');
            // GAIA reacts to her reply once it has finished streaming.
            await expect(page.locator(`.gaia-eyes[data-eyes="${mood}"]`)).toHaveCount(1);
            await expect(page.locator('.composer-send.is-stop')).toHaveCount(0);
            // The streamed bubble hands over to the saved reply; one copy stays.
            await expect(page.getByText(reply.split('\n')[0])).toHaveCount(1);
            // The page clock is frozen; move it past the mood so the icon settles.
            await page.clock.setFixedTime(NOW.getTime() + 10_000);
            const icon = page.locator('.msg-assistant').last().locator(`.final-glyph[data-glyph="${glyph}"]`);
            // The mood's own timer runs on real time, up to the longest mood.
            await expect(icon).toBeVisible({ timeout: 15_000 });
            await expect(icon).toHaveAttribute('aria-label', /.+/);
            const b = (await icon.boundingBox())!;
            expect([b.width, b.height]).toEqual([16, 16]);
            await expect(page.locator('.gaia-eyes:not([data-eyes="brain"])')).toHaveCount(1);
            // Mirrored in Arabic, so the question mark becomes the Arabic one.
            const flip = await page.locator(`.gaia-eyes[data-eyes="${glyph}"]`).evaluate((el) => getComputedStyle(el).scale);
            expect(flip).toBe(locale === 'ar' ? '-1 1' : 'none');
            await shot(page, `final-glyph-${glyph}-${theme}-${locale}`);
            expect(await audit(page)).toEqual([]);
        });
    }
}

const QUESTION_EVENTS = [
    {
        type: 'needs_input', request_id: 'q-1', question: 'Which colour do you prefer?',
        options: [
            { value: 'red', label: 'Red', description: '' },
            { value: 'green', label: 'Green', description: '' },
            { value: 'blue', label: 'Blue', description: '' },
        ],
        allow_free_text: true, sensitive: false, timeout_seconds: 300,
    },
];

for (const locale of ['en', 'ar']) {
    test(`a waiting question is answered from the message box and kept as a record (${locale})`, async ({ page }) => {
        await page.addInitScript((events) => {
            const real = window.fetch;
            window.fetch = (input, init) => {
                if (!String(input).includes('/chat/send')) return real(input, init);
                const body = new ReadableStream({
                    start(controller) {
                        for (const event of events) controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(event)}\n\n`));
                    },
                });
                return Promise.resolve(new Response(body, { headers: { 'Content-Type': 'text/event-stream' } }));
            };
        }, QUESTION_EVENTS);
        await open(page, `#${ANSWER_SESSION}`, locale);
        await page.route('**/api/chat/user-input', (route) => route.fulfill({ json: { status: 'ok', request_id: 'q-1' } }));
        const box = page.getByRole('textbox').first();
        await box.fill('Ask me a colour');
        await box.press('Enter');
        await expect(page.locator('.render-needs-input__option')).toHaveCount(3);
        await expect(box).toBeFocused();
        await expect(page.locator('.render-needs-input__hint').last(), 'the question is hidden under the message box').toBeInViewport({ ratio: 1 });
        await shot(page, `question-waiting-${locale}`);
        expect(await audit(page)).toEqual([]);
        await box.fill('2');
        await box.press('Enter');
        await expect(page.locator('.render-needs-input__answered-note')).toBeVisible();
        await expect(page.locator('.queued-message')).toHaveCount(0);
        await shot(page, `question-answered-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

const UNANSWERABLE_CONFIRMATION = [
    { type: 'needs_confirmation', action: 'write_file', summary: 'Write notes.txt in /home/you/projects/gaia' },
];

for (const locale of ['en', 'ar']) {
    test(`a step an old agent stopped at says it did not run and offers nothing to approve (${locale})`, async ({ page }) => {
        await page.addInitScript((events) => {
            const real = window.fetch;
            window.fetch = (input, init) => {
                if (!String(input).includes('/chat/send')) return real(input, init);
                const body = new ReadableStream({
                    start(controller) {
                        for (const event of events) controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(event)}\n\n`));
                    },
                });
                return Promise.resolve(new Response(body, { headers: { 'Content-Type': 'text/event-stream' } }));
            };
        }, UNANSWERABLE_CONFIRMATION);
        await open(page, `#${ANSWER_SESSION}`, locale);
        const box = page.getByRole('textbox').first();
        await box.fill('Save my notes');
        await box.press('Enter');
        const card = page.locator('.render-confirmation');
        await expect(card).toBeVisible();
        await expect(card.getByRole('button')).toHaveCount(1);
        await expect(card).not.toContainText('write_file');
        await expect(card.locator('.render-confirmation__label')).toContainText(locale === 'ar' ? 'كتابة ملف' : 'Writing file');
        const footer = await card.locator('.render-confirmation__footer').evaluate((row) => {
            const box = row.getBoundingClientRect();
            const button = row.querySelector('button')!.getBoundingClientRect();
            return { inside: button.left >= box.left - 1 && button.right <= box.right + 1, atEnd: getComputedStyle(row).direction === 'rtl' ? button.left - box.left < 2 : box.right - button.right < 2 };
        });
        expect(footer, 'Dismiss sits at the end of the footer, inside the card').toEqual({ inside: true, atEnd: true });
        await shot(page, `confirmation-not-run-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

/** A multi-step turn that reasons before every call, then keeps thinking. */
function holdOnThoughtfulSteps(): void {
    const realFetch = window.fetch.bind(window);
    window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
        if (!url.includes('/api/chat/send')) return realFetch(input, init);
        const files = ['expenses_oct.csv', 'expenses_nov.csv', 'notes.txt', 'draft_old.txt'];
        const events = files.flatMap((f) => [
            { type: 'thinking', content: `I need to read ${f} next.` },
            { type: 'tool_start', tool: 'read_file', detail: `file_path: ${f}`, narration: `Reading file: ${f}` },
            { type: 'tool_end', success: true, result: 'Read 2 KB' },
        ]).concat([{ type: 'thinking', content: 'Now add up the months.' }]);
        const body = new ReadableStream<Uint8Array>({
            start(controller) {
                for (const e of events) controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(e)}\n\n`));
            },
        });
        return new Response(body, { status: 200, headers: { 'content-type': 'text/event-stream' } });
    };
}

for (const locale of ['ar', 'en'] as const) {
    test(`a running turn lists its steps, not a thought between each (${locale})`, async ({ page }) => {
        await page.addInitScript(holdOnThoughtfulSteps);
        await open(page, `#${ANSWER_SESSION}`, locale);
        const box = page.getByRole('textbox').first();
        await box.fill('Read the four files');
        await box.press('Enter');
        // The turn's one line opens to the steps so far.
        await page.locator('.flow-live-row').click();
        const live = page.locator('.agent-activity.active .flow-card');
        await expect(live.locator('.flow-tool')).toHaveCount(4);
        await expect(live.locator('.flow-reasoning')).toHaveCount(1);
        await expect(live.locator('.flow-thought-hacker')).toHaveCount(0);
        await shot(page, `thoughtful-steps-${locale}`);
        await live.locator('.flow-tool-header').first().click();
        await live.locator('.flow-tool-thought .flow-details-toggle').first().click();
        await expect(live.locator('.flow-tool-thought')).toContainText('expenses_oct.csv');
        await shot(page, `thoughtful-steps-open-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

/** The user opened the session panel before, so it starts open; it is closed on a fresh profile. */
const withPanelOpen = (page: Page) => page.addInitScript(() => window.localStorage.setItem('gaia.sessionPanel.open', '1'));

/** Every tile and the close button sit beside the docked session panel, not under it. */
async function expectClearOfPanel(page: Page): Promise<void> {
    const panel = (await page.locator('.session-panel.is-docked').boundingBox())!;
    // The row break between this PC's stats and the model's is an empty layout element.
    // A tile, or its ✕, in a row that scrolls sideways is judged by the part the row shows.
    const row = page.locator('.resource-strip .resource-tiles');
    const rowBox = (await row.count()) ? await row.boundingBox() : null;
    for (const el of await page.locator('.resource-strip li:not(.resource-break), .resource-strip button').all()) {
        await expect(el).toBeVisible();
        let { x, width } = (await el.boundingBox())!;
        if (rowBox && (await el.evaluate((e) => !!e.closest('.resource-tiles')))) {
            const left = Math.max(x, rowBox.x);
            width = Math.max(0, Math.min(x + width, rowBox.x + rowBox.width) - left);
            x = left;
            // Scrolled wholly out of the row, so not drawn at all.
            if (width === 0) continue;
        }
        expect(x + width <= panel.x || x >= panel.x + panel.width).toBe(true);
    }
}

test('resource usage strip', async ({ page }) => {
    await withPanelOpen(page);
    await open(page, `#${ANSWER_SESSION}`, 'ar', withResourceStrip);
    const strip = page.getByRole('region', { name: 'استخدام الموارد على هذا الجهاز' });
    await expect(strip.locator('li[data-kind]')).toHaveCount(10);
    await expect(strip.locator('.kind-memory .resource-value')).toHaveText('71%');
    // The unit follows the Arabic figures, not only the English in brackets, which a narrow tile cuts.
    await expect(strip.locator('.kind-network')).toContainText(/↑[^(]*0[^(]*↓[^(]*8\.0[^(]*Kbps/);
    await expect(strip.locator('.kind-speed .resource-value')).toHaveText('41.2 tok/s');
    // Stats appear without a banner explaining that they do.
    await expect(page.locator('.resource-hidden-note')).toHaveCount(0);
    // The close button sits at the row's end, which is the left in rtl.
    const closeBox = (await strip.getByRole('button', { name: 'إخفاء استخدام الموارد' }).boundingBox())!;
    const firstTile = (await strip.locator('li').first().boundingBox())!;
    expect(closeBox.x).toBeLessThan(firstTile.x);
    await expectClearOfPanel(page);
    expect(await audit(page)).toEqual([]);
    await page.screenshot({ path: 'visual/test-results/resource-strip-ar.png' });
});

for (const { lang, kept } of [{ lang: 'en', kept: true }, { lang: 'en', kept: false }, { lang: 'ar', kept: true }] as const) {
    test(`an answer too short to time shows ${kept ? 'the last speed' : 'a dash'} (${lang})`, async ({ page }, info) => {
        const last = CHAT_PERFORMANCE.turns[CHAT_PERFORMANCE.turns.length - 1];
        const short = {
            ...last, tokens_out: 4, tokens_new: 40,
            generation_tokens_per_second: null, generation_source: null, prefill_tokens_per_second: null, prefill_source: null,
            unknown: {
                generation_tokens_per_second: 'The reply was too short to time how fast it was written.',
                prefill_tokens_per_second: 'Too few new tokens to give a reading speed; the rest came from the cache.',
            },
        };
        await open(page, `#${ANSWER_SESSION}`, lang, async (p) => {
            await withResourceStrip(p);
            await p.route('**/api/chat/performance/**', (route) => route.fulfill({
                json: { ...CHAT_PERFORMANCE, turns: kept ? [...CHAT_PERFORMANCE.turns.slice(0, -1), short] : [short] },
            }));
        });
        const strip = page.locator('section.resource-strip');
        await expect(strip.locator('.kind-speed .resource-value')).toHaveText(kept ? '38.9 tok/s' : '– tok/s');
        await expect(strip.locator('.kind-reading .resource-value')).toHaveText(kept ? '715 tok/s' : '– tok/s');
        await strip.locator('.kind-speed').hover();
        await expect(strip.locator('.kind-speed .resource-tip')).toContainText(lang === 'ar' ? 'كانت الإجابة أقصر' : 'too short');
        expect(await audit(page)).toEqual([]);
        await page.screenshot({ path: `visual/test-results/speed-unmeasured-${lang}-${kept ? 'kept' : 'dash'}-${info.project.name}.png` });
    });
}

for (const lang of ['en', 'de', 'es-419', 'ar'] as const) {
    test(`a network reading changing length moves no tile (${lang})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, lang, withResourceStrip);
        const strip = page.locator('section.resource-strip');
        await expect(strip.locator('li[data-kind]')).toHaveCount(10);
        const detail = strip.locator('.kind-network .resource-detail');
        const reading = (await detail.textContent())!;
        const boxes = () => strip.locator('li[data-kind]').evaluateAll((items) =>
            items.map((li) => { const r = li.getBoundingClientRect(); return [Math.round(r.left), Math.round(r.top), Math.round(r.width)]; }));
        const show = (text: string) => detail.evaluate((el, s) => { el.textContent = s; }, text);
        await show(reading.replace(/\d+(\.\d+)?/g, '0'));
        const narrow = await boxes();
        // The widest a rate gets: formatRate gives "99.9" below 100 and "160" above.
        await show(reading.replace(/\d+(\.\d+)?/g, '99.9').replace(/[KG]bps/, 'Mbps'));
        expect(await boxes()).toEqual(narrow);
    });
}

/** Each stat label the strip cuts short or its close button covers, as "label: why". */
const hiddenStatLabels = (page: Page): Promise<string[]> =>
    page.locator('.resource-strip li[data-kind]').evaluateAll((items) =>
        items.flatMap((li) => {
            const label = li.querySelector('.resource-label');
            if (!label) return [];
            const text = label.querySelector('bdi')?.textContent ?? '';
            const problems: string[] = [];
            if (label.scrollWidth > label.clientWidth + 0.5) problems.push(`${text}: cut short`);
            const x = li.querySelector('.resource-tile-x')?.getBoundingClientRect();
            // The text a person sees: not the full name kept for screen readers.
            const seen = [...label.childNodes].filter((n) => !(n instanceof Element && n.classList.contains('resource-sr-only')));
            const hit = x && seen.some((node) => {
                const range = document.createRange();
                range.selectNodeContents(node);
                return [...range.getClientRects()].some(
                    (r) => r.width > 0 && r.left < x.right && r.right > x.left && r.top < x.bottom && r.bottom > x.top,
                );
            });
            if (hit) problems.push(`${text}: under its close button`);
            return problems;
        }),
    );

/** A reply mid-stream: a finished search card, the first words, and the model's speed so far. */
const MID_REPLY = [
    { type: 'tool_start', tool: 'query_documents', detail: '', narration: 'Searching your documents' },
    { type: 'tool_result', success: true, summary: 'Found 3 matches in meeting-minutes-2026-08-28.md' },
    { type: 'chunk', content: 'The action items from the Aug 28 meeting are' },
    { type: 'speed', tokens: 90, ms: 3000 },
];

test.describe('on a touch screen', () => {
    // A touch device reports hover: none, where each stat's close button always shows.
    test.use({ hasTouch: true, isMobile: true });
    for (const lang of ['en', 'ar'] as const) {
        test(`no stat's close button covers its label (${lang})`, async ({ page }) => {
            await open(page, `#${ANSWER_SESSION}`, lang, withResourceStrip);
            expect(await page.evaluate(() => matchMedia('(hover: none)').matches)).toBe(true);
            await expect(page.locator('.resource-strip li[data-kind]')).toHaveCount(10);
            expect(await hiddenStatLabels(page)).toEqual([]);
            await page.screenshot({ path: `visual/test-results/resource-strip-touch-${lang}.png` });
        });

        test(`a reply mid-stream keeps every stat label whole (${lang})`, async ({ page }) => {
            await page.addInitScript(streamThenWait, MID_REPLY);
            await open(page, `#${ANSWER_SESSION}`, lang, withResourceStrip);
            const box = page.getByRole('textbox').first();
            await box.fill('List the action items');
            await box.press('Enter');
            const live = page.locator('.streaming-bubble');
            await expect(live).toContainText('The action items from the Aug 28 meeting are');
            const paragraph = live.locator('.md-content > .md-p').last();
            const previous = page.locator('.msg-assistant .md-content > .md-p').first();
            const leftEdge = (p: Locator) => p.evaluate((el) => {
                const range = document.createRange();
                range.selectNodeContents(el);
                return Math.round(range.getClientRects()[0].left);
            });
            await expect(previous).toContainText('Rainier this weekend');
            await expect(paragraph).toHaveCSS('direction', 'ltr');
            expect(await leftEdge(paragraph)).toBe(await leftEdge(previous));
            await expect(paragraph.locator('.cursor')).toBeVisible();
            await expect(live.locator('.flow-live-row')).toBeVisible();
            await expect(page.locator('.composer-send.is-stop')).toBeVisible();
            const strip = page.locator('section.resource-strip');
            await expect(strip.locator('.kind-speed')).toHaveClass(/is-live/);
            await expect(strip.locator('.kind-first')).toBeVisible();
            expect(await hiddenStatLabels(page)).toEqual([]);
            const [stripBox, bubbleBox] = [(await strip.boundingBox())!, (await live.boundingBox())!];
            expect(stripBox.y + stripBox.height <= bubbleBox.y || bubbleBox.y + bubbleBox.height <= stripBox.y).toBe(true);
            expect(await audit(page)).toEqual([]);
            await page.screenshot({ path: `visual/test-results/resource-strip-touch-mid-reply-${lang}.png` });
            await live.locator('.flow-live-row').click();
            await expect(live.locator('.flow-tool')).toHaveCount(1);
            await expect(live.locator('.flow-tool-label')).toContainText(translateBare(lang, 'tool.query_documents.done'));
            if (lang === 'ar') expect(await untranslated(page, '.streaming-bubble .flow-tool-label')).toEqual([]);
        });
    }
});

test('closing the resource usage strip offers it back in one short line', async ({ page }) => {
    await withPanelOpen(page);
    await open(page, `#${ANSWER_SESSION}`, 'ar', withResourceStrip);
    await page.getByRole('region', { name: 'استخدام الموارد على هذا الجهاز' }).getByRole('button', { name: 'إخفاء استخدام الموارد' }).click();
    const note = page.locator('.resource-hidden-note');
    await expect(note).toContainText('استخدام الموارد مخفي.');
    await expect(note.getByRole('button')).toBeVisible();
    expect((await note.boundingBox())!.height, 'the note wraps onto a second line').toBeLessThan(40);
    await expectClearOfPanel(page);
    expect(await audit(page)).toEqual([]);
    await page.screenshot({ path: 'visual/test-results/resource-strip-ar-closed.png' });
});

test('resource usage strip with no GPU counters keeps CPU and memory', async ({ page }) => {
    await withPanelOpen(page);
    await open(page, `#${ANSWER_SESSION}`, 'ar', async (p) => {
        await withResourceStrip(p);
        await p.route('**/api/system/resources', (route) =>
            route.fulfill({
                json: { ...RESOURCES, devices: [], networks: [], devices_error: "function 'D3DKMTEnumAdapters3' not found", networks_error: null },
            }));
    });
    const strip = page.getByRole('region', { name: 'استخدام الموارد على هذا الجهاز' });
    await expect(strip.locator('.kind-memory .resource-value')).toHaveText('71%');
    await expect(strip.locator('.kind-gpu')).toContainText('غير متاح');
    await expect(strip.locator('.kind-cpu')).toBeVisible();
    await expectClearOfPanel(page);
    expect(await audit(page)).toEqual([]);
    await page.screenshot({ path: 'visual/test-results/resource-strip-ar-no-gpu.png' });
});

test('resource usage chooser and tip in Arabic', async ({ page }) => {
    await withPanelOpen(page);
    await open(page, `#${ANSWER_SESSION}`, 'ar', withResourceStrip);
    const strip = page.getByRole('region', { name: 'استخدام الموارد على هذا الجهاز' });
    await strip.locator('.kind-temp').hover();
    const tip = strip.locator('.kind-temp .resource-tip');
    await expect(tip).toBeVisible();
    const box = (await tip.boundingBox())!;
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(page.viewportSize()!.width);
    await page.screenshot({ path: 'visual/test-results/resource-strip-ar-tip.png' });
    await strip.getByRole('button', { name: 'اختيار الإحصاءات' }).click();
    const chooser = page.getByRole('dialog', { name: 'اختيار الإحصاءات' });
    await expect(chooser).toBeVisible();
    await expect(chooser.getByRole('checkbox', { name: 'الحرارة' })).toBeChecked();
    expect(await audit(page)).toEqual([]);
    await page.screenshot({ path: 'visual/test-results/resource-strip-ar-chooser.png' });
});

test('resource usage strip memory and GPU tips in Arabic show binary GB', async ({ page }) => {
    await withPanelOpen(page);
    await open(page, `#${ANSWER_SESSION}`, 'ar', withResourceStrip);
    const strip = page.getByRole('region', { name: 'استخدام الموارد على هذا الجهاز' });
    await strip.locator('.kind-memory').hover();
    const memoryTip = strip.locator('.kind-memory .resource-tip');
    await expect(memoryTip).toBeVisible();
    await expect(memoryTip).toContainText('45.0/63.6 GB');
    await page.screenshot({ path: 'visual/test-results/resource-strip-ar-memory-tip.png' });
    await shot(page, 'resource-strip-ar-memory-tip');
    await strip.locator('.kind-gpu').hover();
    const gpuTip = strip.locator('.kind-gpu .resource-tip');
    await expect(gpuTip).toBeVisible();
    await expect(gpuTip).toContainText('30.0 GB');
    await page.screenshot({ path: 'visual/test-results/resource-strip-ar-gpu-tip.png' });
    await shot(page, 'resource-strip-ar-gpu-tip');
    expect(await audit(page)).toEqual([]);
});

/** An answer still being written, with the model's live speed every 400 ms: 30 tok/s. */
function holdOnWriting(): void {
    const realFetch = window.fetch.bind(window);
    window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
        if (!url.includes('/api/chat/send')) return realFetch(input, init);
        const send = (c: ReadableStreamDefaultController<Uint8Array>, e: object) =>
            c.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(e)}\n\n`));
        const body = new ReadableStream<Uint8Array>({
            start(controller) {
                send(controller, { type: 'chunk', content: 'The action items from Aug 28 are' });
                let ms = 3000;
                send(controller, { type: 'speed', tokens: 90, ms });
                window.setInterval(() => { ms += 400; send(controller, { type: 'speed', tokens: (ms * 30) / 1000, ms }); }, 400);
            },
        });
        return new Response(body, { status: 200, headers: { 'content-type': 'text/event-stream' } });
    };
}

for (const locale of ['ar', 'en'] as const) {
    test(`the Speed tile shows the answer's speed live while it is written (${locale})`, async ({ page }) => {
        await withPanelOpen(page);
        await page.addInitScript(holdOnWriting);
        await open(page, `#${ANSWER_SESSION}`, locale, withResourceStrip);
        const box = page.getByRole('textbox').first();
        await box.fill('List the action items');
        await box.press('Enter');
        const speed = page.locator('.resource-strip .kind-speed');
        await expect(speed).toHaveClass(/is-live/);
        await expect(speed.locator('.resource-value')).toHaveText('30.0 tok/s');
        await speed.hover();
        await expect(speed.locator('.resource-tip')).toContainText(locale === 'ar' ? 'الآن' : 'right now');
        await expectClearOfPanel(page);
        expect(await audit(page)).toEqual([]);
        await page.screenshot({ path: `visual/test-results/resource-strip-${locale}-live-speed.png` });
    });
}

for (const [locale, theme] of [['en', 'light'], ['ar', 'light'], ['en', 'dark']] as const) {
    test(`usage panel (${locale}, ${theme})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, undefined, theme);
        await page.locator('.sb-tools-toggle').click();
        await page.getByRole('button', { name: locale === 'ar' ? /الاستخدام/ : /^Usage$/ }).first().click();
        const panel = page.locator('.usage-page');
        await expect(panel.locator('.usage-kpi')).toHaveCount(4);
        await expect(panel.locator('.usage-chart')).toHaveCount(2);
        await expect(panel.locator('.usage-slower')).toHaveCount(1);
        await expect(panel.locator('.usage-table tbody tr')).toHaveCount(2);
        await expect(panel.locator('.usage-math')).toHaveCount(0);
        await panel.locator('.usage-price-pick select').selectOption('kimi-k3');
        // The savings line items add up to the total they show.
        await expect(panel.locator('.usage-math-total dd')).not.toHaveText('');
        expect(await audit(page)).toEqual([]);
        // Each price pair in the dropdown is its own left-to-right run, or Arabic shows "0.50$ / 0.15$".
        for (const text of (await panel.locator('.usage-price-pick option').allTextContents()).slice(1)) expect(text).toMatch(/\u2066\$[\d.]+ \/ \$[\d.]+\u2069$/);
        // Units on the charts stay as written, like names in <bdi>.
        if (locale === 'ar') expect(await untranslated(page, '.usage-page', 'bdi, .usage-unit')).toEqual([]);
        await page.screenshot({ path: `visual/test-results/usage-${locale}-${theme}.png` });
        await panel.locator('.usage-body').evaluate((el) => el.scrollTo(0, el.scrollHeight));
        expect(await audit(page)).toEqual([]);
        await page.screenshot({ path: `visual/test-results/usage-${locale}-${theme}-end.png` });
    });
}

for (const [locale, theme, width] of [['en', 'light', 1440], ['en', 'dark', 1440], ['ar', 'light', 1440], ['de', 'light', 390]] as const) {
    test(`usage shows no dollars when only this PC worked (${locale}, ${theme}, ${width}px)`, async ({ page }) => {
        await page.setViewportSize({ width, height: 844 });
        const none = { answers: 0, tokens_in: 0, tokens_cached: 0, tokens_reuse_unknown: 0, tokens_out: 0, uncounted: 0 };
        await open(page, `#${ANSWER_SESSION}`, locale, (p) => p.route('**/api/usage**', (route) => route.fulfill({ json: {
            ...USAGE_REPORT, by_day: USAGE_REPORT.by_day.map((d) => ({ ...d, cloud: none })),
            totals: { ...USAGE_REPORT.totals, cloud: { ...none, usd: 0, unpriced: 0 } }, models: USAGE_REPORT.models.filter((m) => m.local),
        } })), theme);
        if (width < 768) await page.locator('.sidebar-toggle').click();
        await page.locator('.sb-tools-toggle').click();
        await page.locator('.sb-nav-item').filter({ hasText: locale === 'ar' ? 'الاستخدام' : locale === 'de' ? 'Nutzung' : 'Usage' }).click();
        const panel = page.locator('.usage-page');
        await expect(panel.locator('.usage-kpi')).toHaveCount(3);
        expect(await panel.textContent()).not.toContain('$');
        await expect(panel.locator('.usage-price-pick select')).toBeVisible();
        // Both charts have the whole row: neither may stretch its labels past the other's.
        const labels = await panel.locator('.usage-chart').evaluateAll((all) => all.map((svg) =>
            parseFloat(getComputedStyle(svg.querySelector('text')!).fontSize) * svg.getBoundingClientRect().width / (svg as SVGSVGElement).viewBox.baseVal.width));
        expect(Math.max(...labels), 'chart labels blown up').toBeLessThanOrEqual(Math.min(...labels) * 1.25);
        expect((await audit(page)).filter((x) => x.includes('usage') || x.includes('scrolls sideways'))).toEqual([]);
        await shot(page, `usage-local-only-${locale}-${theme}-${width}`);
        await panel.locator('.usage-body').evaluate((el) => el.scrollTo(0, el.scrollHeight));
        await shot(page, `usage-local-only-${locale}-${theme}-${width}-end`);
    });
}

test.describe('usage tips on a phone', () => {
    test.use({ hasTouch: true, isMobile: true, viewport: { width: 390, height: 844 } });
    for (const lang of ['en', 'ar'] as const) {
        test(`a tap opens each usage tip whole, inside the window, and a second tap closes it (${lang})`, async ({ page }) => {
            await open(page, `#${ANSWER_SESSION}`, lang);
            await page.getByRole('button', { name: lang === 'ar' ? 'فتح الشريط الجانبي' : 'Open sidebar' }).tap();
            await page.locator('.sb-tools-toggle').tap();
            await page.locator('.sb [data-destination="usage"]').tap();
            const icons = page.locator('.usage-panel-head h2 button');
            // "Saved by running local" shows only once a price is picked.
            await page.locator('.usage-price-pick select').selectOption('kimi-k3');
            await expect(icons).toHaveCount(3);
            for (let i = 0; i < 3; i++) {
                await icons.nth(i).scrollIntoViewIfNeeded();
                await page.waitForTimeout(150);
                await icons.nth(i).tap();
                const tip = page.getByRole('tooltip');
                await expect(tip).toBeVisible();
                const box = (await tip.boundingBox())!;
                expect(box.x).toBeGreaterThanOrEqual(0);
                expect(box.x + box.width).toBeLessThanOrEqual(390);
                expect(box.y).toBeGreaterThanOrEqual(0);
                expect(box.y + box.height).toBeLessThanOrEqual(844);
                await shot(page, `usage-tip-phone-${lang}-${i}`);
                await icons.nth(i).tap();
                await expect(tip).toHaveCount(0);
            }
        });
    }
});

test('usage panel at phone width', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await open(page, `#${ANSWER_SESSION}`, 'en');
    await page.getByRole('button', { name: /Open sidebar/ }).click();
    await page.locator('.sb-tools-toggle').click();
    await page.locator('.sb').getByRole('button', { name: /^Usage$/ }).click();
    const panel = page.locator('.usage-page');
    await expect(panel.locator('.usage-kpi')).toHaveCount(4);
    const problems = (await audit(page)).filter((p) => p.includes('usage') || p.includes('scrolls sideways'));
    expect(problems).toEqual([]);
    await page.screenshot({ path: 'visual/test-results/usage-en-phone.png', fullPage: true });
});

test('resource usage strip in a small window keeps every stat in view on two rows', async ({ page }) => {
    await page.setViewportSize({ width: 800, height: 600 });
    await open(page, `#${ANSWER_SESSION}`, 'en', withResourceStrip);
    const strip = page.getByRole('region', { name: 'Resource usage on this PC' });
    await expect(strip.locator('li[data-kind]')).toHaveCount(10);
    // A wrapped strip took four rows (about 230px of 600) from the conversation.
    expect((await strip.boundingBox())!.height).toBeLessThan(90);
    const row = strip.locator('.resource-tiles');
    expect(await row.evaluate((el) => el.scrollWidth > el.clientWidth)).toBe(false);
    const last = strip.locator('li[data-kind]').last();
    await last.hover();
    const tip = last.locator('.resource-tip');
    await expect(tip).toBeVisible();
    const [tileBox, tipBox] = [(await last.boundingBox())!, (await tip.boundingBox())!];
    expect(tipBox.y).toBeGreaterThanOrEqual(tileBox.y + tileBox.height);
    expect(tipBox.x + tipBox.width).toBeLessThanOrEqual(800);
    await page.screenshot({ path: 'visual/test-results/resource-strip-en-800x600.png' });
});

for (const locale of ['en', 'de', 'ar'] as const) {
    for (const width of [390, 800, 1200, 1440, 1800]) {
        test(`every resource stat is whole, and its graph shows where it fits (${locale}, ${width}px)`, async ({ page }) => {
            await page.setViewportSize({ width, height: 844 });
            await open(page, `#${ANSWER_SESSION}`, locale, withResourceStrip);
            const strip = page.locator('section.resource-strip');
            await expect(strip.locator('li[data-kind]')).toHaveCount(10);
            await nextFrames(page);
            const seen = await strip.locator('.resource-tiles').evaluate((row) => {
                const box = row.getBoundingClientRect();
                const tiles = [...row.querySelectorAll<HTMLElement>('li[data-kind]')];
                return {
                    outside: tiles.filter((li) => {
                        const text = li.querySelector('.resource-reading')!.getBoundingClientRect();
                        return text.left < box.left - 1 || text.right > box.right + 1;
                    }).map((li) => li.dataset.kind),
                    cut: tiles.filter((li) => [...li.querySelectorAll('.resource-value, .resource-detail')].some((el) => el.scrollWidth > el.clientWidth + 1 && getComputedStyle(el).display !== 'inline')).map((li) => li.dataset.kind),
                    rows: new Set(tiles.map((li) => Math.round(li.getBoundingClientRect().top))).size,
                    graphs: tiles.filter((li) => li.querySelector('.resource-spark')!.getClientRects().length > 0).length,
                };
            });
            expect(seen.outside, 'readings past the strip').toEqual([]);
            expect(seen.cut, 'readings cut short').toEqual([]);
            // Arabic labels carry the English too, so a small window takes one row more.
            expect(seen.rows).toBeLessThanOrEqual(width < 500 || (width === 800 && locale === 'ar') ? 3 : width >= 1800 ? 1 : 2);
            expect(seen.graphs).toBe(width >= 1200 ? 10 : 0);
        });
    }
}

test('usage panel in a small window keeps chart labels readable and amounts inside their cards', async ({ page }) => {
    await page.setViewportSize({ width: 800, height: 600 });
    await open(page, `#${ANSWER_SESSION}`, 'en');
    await page.locator('.sb-tools-toggle').click();
    await page.locator('.sb').getByRole('button', { name: /^Usage$/ }).click();
    const panel = page.locator('.usage-page');
    await expect(panel.locator('.usage-kpi')).toHaveCount(4);
    // The chart is a scaled drawing: judge the size its labels end up on screen.
    const shownPx = await panel.locator('.usage-chart.is-wide').first().evaluate((svg) => {
        const scale = svg.getBoundingClientRect().width / 720;
        return parseFloat(getComputedStyle(svg.querySelector('text')!).fontSize) * scale;
    });
    expect(shownPx).toBeGreaterThanOrEqual(7.5);
    const cut = await panel.locator('.usage-kpi-value').evaluateAll((els) => els.filter((e) => e.scrollWidth > e.parentElement!.clientWidth - 28).map((e) => e.textContent));
    expect(cut).toEqual([]);
    await page.screenshot({ path: 'visual/test-results/usage-en-800x600.png' });
});

test('resource usage strip at phone width', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await open(page, `#${ANSWER_SESSION}`, 'ar', withResourceStrip);
    const strip = page.getByRole('region', { name: 'استخدام الموارد على هذا الجهاز' });
    await expect(strip.locator('li[data-kind]')).toHaveCount(10);
    await expect(strip.locator('.resource-spark').first()).toBeHidden();
    // The closed sidebar drawer waits off screen at this width; judge the strip.
    const problems = (await audit(page)).filter((p) => p.includes('resource') || p.includes('scrolls sideways'));
    expect(problems).toEqual([]);
    await page.screenshot({ path: 'visual/test-results/resource-strip-ar-phone.png' });
});

for (const locale of ['ar', 'en'] as const) {
    for (const status of TOOL_STATUS) {
        test(`a running tool's row says what its model calls are doing: ${status.name} (${locale})`, async ({ page }) => {
            await open(page, `#${ANSWER_SESSION}`, locale, (p) => holdOnToolStatus(p, status));
            const box = page.getByRole('textbox').first();
            await box.fill('List every action item in the minutes');
            await box.press('Enter');
            const row = page.locator('.flow-live-row');
            await expect.poll(() => shownText(row.locator('.flow-live-title'))).toContain(status[locale]);
            expect(await row.evaluate((el) => getComputedStyle(el).direction)).toBe(locale === 'ar' ? 'rtl' : 'ltr');
            await shot(page, `tool-status-${status.name}-${locale}`);
            expect(await audit(page)).toEqual([]);
        });
    }
}

test('a long running command in an Arabic step row shows the start of the command', async ({ page }) => {
    const command = 'cd /var/folders/work/project && python3 build_report.py --input quarterly_numbers.csv --output board_summary.pdf --verbose';
    await open(page, `#${ANSWER_SESSION}`, 'ar', async (p) => {
        await p.addInitScript((narration) => {
            const realFetch = window.fetch.bind(window);
            window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
                const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
                if (!url.includes('/api/chat/send')) return realFetch(input, init);
                const body = new ReadableStream<Uint8Array>({
                    start(controller) {
                        controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify({ type: 'tool_start', tool: 'run_shell_command', detail: '', narration })}\n\n`));
                    },
                });
                return new Response(body, { status: 200, headers: { 'content-type': 'text/event-stream' } });
            };
        }, `Running command: ${command}`);
    });
    const box = page.getByRole('textbox').first();
    await box.fill('Build the report');
    await box.press('Enter');
    const label = page.locator('.flow-live-title');
    await expect(label).toContainText('cd /var/folders');
    const start = await label.evaluate((el) => {
        const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
        for (let n = walker.nextNode(); n; n = walker.nextNode()) {
            const at = (n.textContent ?? '').indexOf('cd /var');
            if (at < 0) continue;
            const range = document.createRange();
            range.setStart(n, at);
            range.setEnd(n, at + 7);
            const r = range.getBoundingClientRect();
            const box = el.getBoundingClientRect();
            return { left: r.left, right: r.right, boxLeft: box.left, boxRight: box.right };
        }
        return null;
    });
    expect(start).not.toBeNull();
    expect(start!.left).toBeGreaterThanOrEqual(start!.boxLeft - 1);
    expect(start!.right).toBeLessThanOrEqual(start!.boxRight + 1);
    await shot(page, 'running-command-ar-long');
});

for (const locale of ['ar', 'en'] as const) {
    test(`a running command shows its last lines under its row (${locale})`, async ({ page }) => {
        const lines = ['step 1', 'step 2', `copying ${'build/output/'.repeat(20)}report.pdf`];
        await runCommandPrinting(page, locale, lines);
        // Shut, the turn's one line carries the output; opened, the running row in the card does.
        await expect(page.locator('.flow-live > .flow-tool-live .flow-tool-live-line')).toHaveCount(3);
        await page.locator('.flow-live-row').last().click();
        const row = page.locator('.flow-tool.active').last();
        const live = row.locator('.flow-tool-live');
        await expect(live.locator('.flow-tool-live-line')).toHaveCount(3);
        // Output is left-to-right code even in an Arabic page, and sits under the row on its start side.
        const layout = await row.evaluate((el) => {
            const block = el.querySelector('.flow-tool-live') as HTMLElement;
            const pre = block.querySelector('pre') as HTMLElement;
            const first = block.querySelector('.flow-tool-live-line') as HTMLElement;
            const label = el.querySelector('.flow-tool-label') as HTMLElement;
            const r = block.getBoundingClientRect();
            const l = label.getBoundingClientRect();
            const t = document.createRange();
            t.selectNodeContents(first);
            const text = t.getBoundingClientRect();
            const long = block.querySelectorAll('.flow-tool-live-line')[2] as HTMLElement;
            const row = el.getBoundingClientRect();
            const rtl = getComputedStyle(el).direction === 'rtl';
            return {
                startGap: rtl ? row.right - r.right : r.left - row.left,
                labelGap: rtl ? row.right - l.right : l.left - row.left,
                rowDir: getComputedStyle(el).direction,
                preDir: getComputedStyle(pre).direction,
                textLeft: text.left - first.getBoundingClientRect().left,
                insideRow: r.left >= el.getBoundingClientRect().left - 1 && r.right <= el.getBoundingClientRect().right + 1,
                longCut: long.scrollWidth > long.clientWidth,
            };
        });
        expect(layout.rowDir).toBe(locale === 'ar' ? 'rtl' : 'ltr');
        expect(layout.preDir).toBe('ltr');
        expect(layout.textLeft).toBeLessThan(2);
        // Indented from the row's start side, so it reads as the step's own output.
        expect(layout.startGap).toBeGreaterThan(10);
        expect(layout.startGap).toBeLessThanOrEqual(layout.labelGap + 1);
        expect(layout.insideRow).toBe(true);
        expect(layout.longCut).toBe(true);
        expect(await live.getAttribute('aria-label')).toBeTruthy();
        await shot(page, `running-command-output-${locale}`);
        expect(await audit(page)).toEqual([]);
    });

    test(`a command's short output sits against its row's start edge (${locale})`, async ({ page }) => {
        await runCommandPrinting(page, locale, ['step 1', 'step 2']);
        await page.locator('.flow-live-row').last().click();
        const block = page.locator('.flow-tool.active .flow-tool-live').last();
        await expect(block.locator('.flow-tool-live-line')).toHaveCount(2);
        const gap = await block.evaluate((el) => {
            const r = el.getBoundingClientRect();
            const t = document.createRange();
            t.selectNodeContents(el.querySelector('.flow-tool-live-line') as HTMLElement);
            const text = t.getBoundingClientRect();
            // From the border on the start side to the nearest edge of the text.
            return getComputedStyle(el).direction === 'rtl' ? r.right - text.right : text.left - r.left;
        });
        expect(gap).toBeLessThan(40);
        expect(await audit(page)).toEqual([]);
    });
}

test('documents', async ({ page }) => {
    await open(page);
    await page.locator('.sb').getByRole('button', { name: /Documents/ }).click();
    await expect(page.getByText('q3-board.pdf')).toBeVisible();
    expect(await audit(page)).toEqual([]);
});

test('document being indexed', async ({ page }) => {
    await open(page);
    await page.route('**/api/documents', (route) =>
        route.fulfill({
            json: {
                documents: [
                    {
                        id: 'd1',
                        filename: 'report.pdf',
                        filepath: 'C:/report.pdf',
                        file_size: 10485760,
                        chunk_count: 0,
                        indexing_status: 'indexing',
                        indexed_at: null,
                    },
                ],
                total: 1,
                total_size_bytes: 10485760,
                total_chunks: 0,
            },
        }),
    );
    await page.locator('.sb').getByRole('button', { name: /Documents/ }).click();
    await expect(page.locator('.btn-cancel')).toBeVisible();
    expect(await audit(page)).toEqual([]);
});

for (const locale of ['en', 'ar']) {
    // Adding a folder is a background job: the dialog lists each file with its state, and a failed one says why (#10930).
    test(`a folder being added shows each file's state (${locale})`, async ({ page }) => {
        const folder = 'C:\\Users\\me\\Documents\\reports';
        const job = {
            job_id: 'job-1', state: 'running', folder, recursive: false, total: 5, indexed: 1, failed: 1, skipped: 0,
            skipped_files: [], skipped_images: 0, documents: [], errors: ['broken.docx: The file appears to be corrupted'],
            failures: [{ file: 'broken.docx', kind: 'corrupted' }],
            files: [
                { file: 'q3-board.pdf', state: 'done', doc_id: 'd1', chunk_count: 44 },
                { file: 'broken.docx', state: 'failed', error_kind: 'corrupted', error: 'RAG indexing failed for broken.docx: The file appears to be corrupted' },
                { file: 'readings-2026.csv', state: 'embedding', chunks_done: 412, chunks_total: 1180 },
                { file: 'lease-agreement-final.pdf', state: 'queued' },
                { file: 'تقرير الميزانية.xlsx', state: 'queued' },
            ],
        };
        await open(page, '', locale, async (p) => {
            await p.route('**/api/documents/upload-path', (route) =>
                route.fulfill({ status: 400, json: { detail: { status: 'is_folder', message: `${folder} is a folder, not a file.` } } }));
            await p.route('**/api/documents/index-folder', (route) => route.fulfill({ json: job }));
            await p.route('**/api/documents/index-jobs/job-1', (route) => route.fulfill({ json: job }));
        });
        await page.locator('.sb').getByRole('button', { name: /Documents/ }).click();
        await page.locator('.path-input').fill(folder);
        await page.locator('.path-input').press('Enter');
        const box = page.locator('.doc-folder-job');
        await expect(box.locator('.doc-folder-job-file')).toHaveCount(5);
        await expect(box).toContainText(locale === 'ar' ? 'يبدو أن' : 'looks damaged');
        await expect(box.getByRole('button')).toBeVisible();
        if (locale === 'ar') expect(await untranslated(page, '.doc-folder-job', 'bdi')).toEqual([]);
        await shot(page, `documents-${locale}-folder-job`);
        expect(await audit(page)).toEqual([]);
    });
}

for (const locale of ['en', 'ar']) {
    // A long library: one-line drop zone, a filter, and which chats each document is in.
    test(`a long document library says where each document is used (${locale})`, async ({ page }) => {
        const docs = ['q3-board.pdf', 'lease-agreement-final.pdf', 'garden-notes.txt', 'تقرير الميزانية.xlsx', 'meeting-notes.md', 'recipes.docx', 'taxes-2025.pdf']
            .map((filename, i) => ({ id: `d${i}`, filename, filepath: `C:/docs/${filename}`, file_size: 4096 * (i + 1), chunk_count: i + 1, indexing_status: 'complete', indexed_at: NOW.toISOString(), last_accessed_at: null, sessions_using: i % 3 }));
        await open(page, '', locale, async (p) => {
            await p.route('**/api/documents', (route) => route.fulfill({ json: { documents: docs, total: docs.length, total_size_bytes: 1, total_chunks: 1 } }));
        });
        await page.locator('.sb').getByRole('button', { name: /Documents/ }).click();
        await expect(page.locator('.doc-meta')).toHaveCount(docs.length);
        await expect(page.locator('.doc-filter-input')).toBeVisible();
        await page.locator('.doc-row').nth(1).hover();
        await shot(page, `documents-${locale}-long-library`);
        expect(await audit(page)).toEqual([]);
        await page.locator('.doc-filter-input').fill('notes');
        await expect(page.locator('.doc-row:visible')).toHaveCount(2);
        await shot(page, `documents-${locale}-filtered`);
        expect(await audit(page)).toEqual([]);

        // Filtering out the only queued document must not insert a line above the filter.
        const filter = page.locator('.doc-filter-input');
        await filter.clear();
        await page.locator('.doc-row').filter({ hasText: 'q3-board.pdf' }).locator('.doc-attach').click();
        const groups = page.locator('.library-group:visible');
        await expect(groups).toHaveCount(2);
        await filter.focus();
        const top = (await filter.boundingBox())!.y;
        await filter.fill('notes');
        await expect(groups).toHaveCount(1);
        expect(Math.abs((await filter.boundingBox())!.y - top)).toBeLessThan(1);
        await shot(page, 'documents-' + locale + '-queued-filtered');
        await filter.clear();
        await expect(groups).toHaveCount(2);
        expect(Math.abs((await filter.boundingBox())!.y - top)).toBeLessThan(1);
    });
}

for (const locale of ['en', 'ar']) {
    // Every line in the library was the same grey weight: seven lines of explanation before the first document.
    test(`the document library leads with one action and reads as grouped rows (${locale})`, async ({ page }) => {
        const docs = [
            { id: 'h1', filename: 'Quarterly business review for the regional sales team final draft v7.pdf', sessions_using: 3 },
            { id: 'o1', filename: 'garden-notes.txt', sessions_using: 0 },
            { id: 'o2', filename: 'تقرير الميزانية.xlsx', sessions_using: 2 },
        ].map((d) => ({ ...d, filepath: `C:/docs/${d.filename}`, file_size: 82, chunk_count: 1, indexing_status: 'complete', indexed_at: new Date(NOW.getTime() - 3 * 60_000).toISOString(), last_accessed_at: null }));
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await p.route((url) => url.pathname === '/api/documents', (route) =>
                route.fulfill({ json: { documents: docs, total: docs.length, total_size_bytes: 246, total_chunks: 3 } }));
            const sessions = SESSIONS.map((s) => (s.id === ANSWER_SESSION ? { ...s, document_ids: ['h1'] } : s));
            await p.route((url) => url.pathname === '/api/sessions', (route) =>
                route.fulfill({ json: { sessions, total: sessions.length } }));
        });
        await page.locator('.sb').getByRole('button', { name: /Documents|المستندات/ }).click();
        const modal = page.locator('.doc-modal');
        await expect(modal.locator('.doc-row')).toHaveCount(3);
        // Browse sits inside the drop zone; the formats are its tooltip, not a line of text.
        await expect(modal.locator('.drop-zone .drop-zone-browse')).toBeVisible();
        await expect(modal.locator('.drop-zone')).toHaveAttribute('title', /PDF/);
        await expect(modal.locator('.drop-zone-target')).toHaveAccessibleDescription(/PDF/);
        await expect(modal.locator('.drop-hint, .doc-target-hint, .doc-path-hint, .path-hint')).toHaveCount(0);
        await expect(modal.locator('.path-subfolders input[type="checkbox"]')).not.toBeChecked();
        // The open chat's documents come first, under a heading; no per-row usage tag.
        const titles = modal.locator('.library-group-title');
        await expect(titles).toHaveCount(2);
        await expect(modal.locator('.library-group').first().locator('.doc-row')).toHaveCount(1);
        // Rows: no border, a larger name than the muted line under it, and its actions in view without a hover.
        const look = await modal.locator('.doc-row').first().evaluate((row) => {
            const name = getComputedStyle(row.querySelector('.doc-name')!);
            const meta = getComputedStyle(row.querySelector('.doc-meta')!);
            return {
                border: getComputedStyle(row).borderTopWidth,
                nameSize: parseFloat(name.fontSize), metaSize: parseFloat(meta.fontSize),
                nameColor: name.color, metaColor: meta.color,
                actions: getComputedStyle(row.querySelector('.doc-row-actions')!).opacity,
            };
        });
        expect(look.border).toBe('0px');
        expect(look.nameSize).toBeGreaterThan(look.metaSize);
        expect(look.nameColor).not.toBe(look.metaColor);
        expect(look.actions).toBe('1');
        // A long name loses its middle, so the extension stays in view.
        await expect(modal.locator('.doc-name-tail').first()).toHaveText(/\.pdf$/);
        await expect(modal.locator('.doc-name-tail').first()).toBeInViewport();
        await shot(page, `documents-${locale}-grouped`);
        expect(await audit(page)).toEqual([]);
        // They take keyboard focus and stay in view.
        await modal.locator('.doc-row').nth(1).locator('.doc-delete').focus();
        await expect.poll(() => modal.locator('.doc-row').nth(1).locator('.doc-row-actions').evaluate((el) => getComputedStyle(el).opacity)).toBe('1');
        await shot(page, `documents-${locale}-grouped-focus`);
        expect(await audit(page)).toEqual([]);
    });
}

for (const locale of ['en', 'ar']) {
    // The dialog was centred on its content, so its title and path box jumped as rows came and went.
    test(`the document library stays put as rows arrive, and long names keep their end (${locale})`, async ({ page }) => {
        const names = [
            'Quarterly business review for the regional sales team final draft v7 (reviewed by finance).pdf',
            'مراجعة الأعمال الفصلية لفريق المبيعات الإقليمي المسودة النهائية الإصدار السابع.docx',
            'garden-notes.txt',
        ];
        let listed = false;
        await open(page, '', locale, async (p) => {
            await p.route('**/api/documents', (route) => route.fulfill({ json: listed
                ? { documents: names.map((filename, i) => ({ id: `d${i}`, filename, filepath: `C:/docs/${filename}`, file_size: 4096, chunk_count: 2, indexing_status: 'complete', indexed_at: NOW.toISOString(), last_accessed_at: null, sessions_using: 0 })), total: 3, total_size_bytes: 1, total_chunks: 1 }
                : { documents: [], total: 0, total_size_bytes: 0, total_chunks: 0 } }));
        });
        // Read the top once the panel's slide-in (12px) has landed, or a slow runner measures mid-slide.
        const settledTop = async () => {
            const modal = page.locator('.doc-modal');
            await modal.evaluate((el) => Promise.all(el.getAnimations().map((a) => a.finished)));
            return (await modal.boundingBox())!.y;
        };
        await page.locator('.sb').getByRole('button', { name: /Documents/ }).click();
        await expect(page.locator('.empty-docs')).toBeVisible();
        const topEmpty = await settledTop();
        await shot(page, `documents-${locale}-empty`);
        listed = true;
        // Re-open, which lists again: the same dialog with three rows.
        await page.keyboard.press('Escape');
        await expect(page.locator('.doc-modal')).toHaveCount(0);
        await page.locator('.sb').getByRole('button', { name: /Documents/ }).click();
        await expect(page.locator('.doc-row')).toHaveCount(3);
        expect(Math.abs((await settledTop()) - topEmpty)).toBeLessThan(1);
        const tail = page.locator('.doc-name-tail').first();
        await expect(tail).toHaveText(/finance\)\.pdf$/);
        await expect(tail).toBeInViewport();
        // A cut name fades at its own end: the right for an English name, the left for an Arabic one, in either UI.
        const fades = await page.locator('.doc-name-head').evaluateAll((els) =>
            els.map((el) => getComputedStyle(el).getPropertyValue('--fade-to').trim()));
        expect(fades).toEqual(['right', 'left']);
        // A name in the other script still starts at the UI's own edge.
        const other = page.locator('.doc-name-split').nth(locale === 'ar' ? 0 : 1);
        const [textBox, infoBox] = await other.evaluate((el) => {
            const parts = [...el.children].map((c) => c.getBoundingClientRect());
            const info = el.closest('.doc-info')!.getBoundingClientRect();
            return [
                { left: Math.min(...parts.map((r) => r.left)), right: Math.max(...parts.map((r) => r.right)) },
                { left: info.left, right: info.right },
            ];
        });
        if (locale === 'ar') expect(Math.abs(textBox.right - infoBox.right)).toBeLessThan(2);
        else expect(Math.abs(textBox.left - infoBox.left)).toBeLessThan(2);
        // A long Arabic name ends with ".docx" read left to right, never "docx." at its front.
        const arabic = page.locator('.doc-name-split').nth(1);
        const ext = await arabic.evaluate((el) => {
            const last = el.lastElementChild!;
            const text = last.firstChild!;
            const box = (from: number, to: number) => {
                const r = document.createRange();
                r.setStart(text, from);
                r.setEnd(text, to);
                return r.getBoundingClientRect();
            };
            const at = (text.textContent ?? '').lastIndexOf('.');
            return {
                text: last.textContent,
                box: last.getBoundingClientRect(),
                dot: box(at, at + 1), word: box(at + 1, at + 5),
            };
        });
        expect(ext.dot.right, 'the dot should come before "docx", read left to right').toBeLessThanOrEqual(ext.word.left + 0.5);
        expect(ext.text).toBe('.docx');
        // The name runs right to left, so its end, the extension, is its left-most part.
        const headBox = await arabic.locator('.doc-name-head').boundingBox();
        expect(ext.box.right).toBeLessThanOrEqual(headBox!.x + 0.5);
        await shot(page, `documents-${locale}-long-names`);
        expect(await audit(page)).toEqual([]);
    });

    // A file GAIA couldn't read used to be counted with the readable ones.
    test(`a document library with a file that could not be read (${locale})`, async ({ page }) => {
        await open(page, '', locale, async (p) => {
            await p.route('**/api/documents', (route) => route.fulfill({ json: {
                documents: [
                    { id: 'd1', filename: 'broken.pdf', filepath: 'C:/broken.pdf', file_size: 1024, chunk_count: 0, indexing_status: 'failed', error_kind: 'corrupt', last_error: 'Could not read PDF: broken.pdf', indexed_at: NOW.toISOString(), last_accessed_at: null, sessions_using: 0 },
                    { id: 'd2', filename: 'garden-notes.txt', filepath: 'C:/garden-notes.txt', file_size: 7270, chunk_count: 7, indexing_status: 'complete', indexed_at: NOW.toISOString(), last_accessed_at: null, sessions_using: 1 },
                ],
                total: 2, total_size_bytes: 8294, total_chunks: 7,
            } }));
        });
        await page.locator('.sb').getByRole('button', { name: /Documents/ }).click();
        await expect(page.locator('.doc-stats-failed')).toBeVisible();
        await shot(page, `documents-${locale}-unreadable`);
        expect(await audit(page)).toEqual([]);
    });

    // A down model server was blamed on the file, with the raw connection error.
    test(`a document that failed because the model server was down (${locale})`, async ({ page }) => {
        await open(page, '', locale, async (p) => {
            await failReindex(p);
            await p.route('**/api/documents', (route) => route.fulfill({ json: {
                documents: [
                    { id: 'd1', filename: 'third.md', filepath: 'C:/third.md', file_size: 1024, chunk_count: 0, indexing_status: 'failed', error_kind: 'model_server_down', last_error: "RAG indexing failed for third.md: Lemonade Server is not reachable: HTTPConnectionPool(host='127.0.0.1', port=59999): Max retries exceeded", indexed_at: NOW.toISOString(), last_accessed_at: null, sessions_using: 0 },
                ],
                total: 1, total_size_bytes: 1024, total_chunks: 0,
            } }));
        });
        await page.locator('.sb').getByRole('button', { name: /Documents/ }).click();
        const row = page.locator('.doc-failure');
        await expect(row).toBeVisible();
        await expect(row).not.toContainText('HTTPConnectionPool');
        await expect(row.locator('.doc-status-waiting')).toContainText(locale === 'ar' ? 'قيد الانتظار' : 'Waiting');
        if (locale === 'ar') expect(await untranslated(page, '.doc-failure', 'bdi')).toEqual([]);
        // The count above the list agrees with the row: the file isn't unreadable.
        const stats = page.locator('.doc-stats');
        await expect(stats.locator('.doc-stats-server')).toBeVisible();
        await expect(stats).not.toContainText(locale === 'ar' ? 'تعذّرت قراءتها' : "couldn't be read");
        if (locale === 'ar') expect(await untranslated(page, '.doc-stats', 'bdi')).toEqual([]);
        await shot(page, `documents-${locale}-server-down`);
        expect(await audit(page)).toEqual([]);
    });

    // The damaged-file hint was an English table, so Arabic showed ".The file looks damaged".
    test(`a damaged document says what to do in the interface language (${locale})`, async ({ page }) => {
        await open(page, '', locale, async (p) => {
            await p.route('**/api/documents', (route) => route.fulfill({ json: {
                documents: [
                    { id: 'd1', filename: 'broken.pdf', filepath: 'C:/broken.pdf', file_size: 1024, chunk_count: 0, indexing_status: 'failed', error_kind: 'corrupted', last_error: 'Could not read PDF: broken.pdf', indexed_at: NOW.toISOString(), last_accessed_at: null, sessions_using: 0 },
                ],
                total: 1, total_size_bytes: 1024, total_chunks: 0,
            } }));
        });
        await page.locator('.sb').getByRole('button', { name: /Documents/ }).click();
        const row = page.locator('.doc-failure');
        await expect(row).toContainText(locale === 'ar' ? 'يبدو أن الملف تالف' : 'The file looks damaged');
        if (locale === 'ar') expect(await untranslated(page, '.doc-failure', 'bdi')).toEqual([]);
        await shot(page, `documents-${locale}-damaged`);
        expect(await audit(page)).toEqual([]);
    });

    // The upload toast built its titles and links in English code, so Arabic showed English.
    test(`a file type GAIA can't add says so in the interface language (${locale})`, async ({ page }) => {
        await open(page, '', locale, async (p) => {
            await p.route('**/api/documents/upload-path', (route) =>
                route.fulfill({ status: 400, json: { detail: 'Unsupported file type: .zip' } }));
        });
        await page.locator('.sb').getByRole('button', { name: /Documents/ }).click();
        await page.locator('.path-input').fill('C:\\Users\\you\\Downloads\\photos.zip');
        await page.locator('.path-input').press('Enter');
        const toast = page.locator('.upload-error-toast');
        await expect(toast).toContainText(locale === 'ar' ? 'الملفات المضغوطة غير مدعومة' : 'Archive files not supported');
        if (locale === 'ar') expect(await untranslated(page, '.upload-error-toast', 'bdi')).toEqual([]);
        await shot(page, `documents-${locale}-archive-toast`);
        expect(await audit(page)).toEqual([]);
    });

    // A busy-server file showed Failed with Retry, was counted as waiting, and was retried behind the user's back.
    test(`a document the model server was too busy to add (${locale})`, async ({ page }) => {
        let retried = 0;
        await open(page, '', locale, async (p) => {
            await p.route('**/api/documents/*/reindex', (route) => {
                retried += 1;
                return route.fulfill({ status: 500, json: { detail: 'Reindex failed; see server logs for details' } });
            });
            await p.route('**/api/documents', (route) => route.fulfill({ json: {
                documents: [
                    { id: 'd1', filename: 'busy.md', filepath: 'C:/busy.md', file_size: 1024, chunk_count: 0, indexing_status: 'failed', error_kind: 'model_server_busy', last_error: 'RAG indexing failed for busy.md: Lemonade Server timed out', indexed_at: NOW.toISOString(), last_accessed_at: null, sessions_using: 0 },
                ],
                total: 1, total_size_bytes: 1024, total_chunks: 0,
            } }));
        });
        await page.locator('.sb').getByRole('button', { name: /Documents/ }).click();
        const row = page.locator('.doc-failure');
        await expect(row.locator('.doc-status-failed')).toBeVisible();
        const stats = page.locator('.doc-stats');
        await expect(stats).toContainText(locale === 'ar' ? 'بحاجة إلى إعادة المحاولة: 1' : '1 to retry');
        await expect(stats.locator('.doc-stats-server')).toHaveCount(0);
        if (locale === 'ar') {
            expect(await untranslated(page, '.doc-failure', 'bdi')).toEqual([]);
            expect(await untranslated(page, '.doc-stats', 'bdi')).toEqual([]);
        }
        expect(retried, 'a busy-server file waits for the Retry button').toBe(0);
        await shot(page, `documents-${locale}-server-busy`);
        expect(await audit(page)).toEqual([]);
    });

    // The chat's document bar called a server-down file unreadable while the library didn't.
    test(`the chat's document bar with a file waiting for the model server (${locale})`, async ({ page }) => {
        const docs = [
            { id: 'd1', filename: 'third.md', filepath: 'C:/third.md', file_size: 1024, chunk_count: 0, indexing_status: 'failed', error_kind: 'model_server_down', last_error: 'Lemonade Server is not reachable', indexed_at: NOW.toISOString(), last_accessed_at: null, sessions_using: 1 },
            { id: 'd2', filename: 'broken.pdf', filepath: 'C:/broken.pdf', file_size: 1024, chunk_count: 0, indexing_status: 'failed', error_kind: 'corrupt', last_error: 'Could not read PDF: broken.pdf', indexed_at: NOW.toISOString(), last_accessed_at: null, sessions_using: 1 },
            { id: 'd3', filename: 'garden-notes.txt', filepath: 'C:/garden-notes.txt', file_size: 7270, chunk_count: 7, indexing_status: 'complete', indexed_at: NOW.toISOString(), last_accessed_at: null, sessions_using: 1 },
        ];
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await failReindex(p);
            await p.route((url) => url.pathname === '/api/documents', (route) =>
                route.fulfill({ json: { documents: docs, total: docs.length, total_size_bytes: 9318, total_chunks: 7 } }));
            const sessions = SESSIONS.map((s) => (s.id === ANSWER_SESSION ? { ...s, document_ids: docs.map((d) => d.id) } : s));
            await p.route((url) => url.pathname === '/api/sessions', (route) =>
                route.fulfill({ json: { sessions, total: sessions.length } }));
        });
        const label = page.locator('.doc-context-label');
        await expect(label).toBeVisible();
        // Same split as the library: one waiting for the server, one truly unreadable.
        await expect(label).toContainText(locale === 'ar' ? 'بانتظار خادم النماذج: 1' : '1 waiting for the model server');
        await expect(label).toContainText(locale === 'ar' ? 'تعذّرت قراءتها: 1' : "1 couldn't be read");
        await expect(page.locator('.doc-pill', { hasText: 'third.md' })).toHaveAttribute('title', locale === 'ar' ? /بانتظار خادم النماذج/ : /waiting for GAIA's model server/);
        if (locale === 'ar') expect(await untranslated(page, '.doc-context-bar', '.doc-pill-name')).toEqual([]);
        await shot(page, `chat-docs-bar-${locale}-server-down`);
        expect(await audit(page)).toEqual([]);
    });
}

for (const locale of ['ar', 'en']) {
    // A library that couldn't be listed used to look empty, as if every document were gone.
    test(`a document library that could not be listed, then a remove that failed (${locale})`, async ({ page }) => {
        // The app lists documents at startup too, so the list fails until Try again.
        let listable = false;
        await open(page, '', locale, async (p) => {
            await p.route('**/api/documents', (route) => {
                if (listable) return route.fulfill({ json: { documents: [{ id: 'd1', filename: 'q3-board.pdf', filepath: 'C:/q3-board.pdf', file_size: 2_048_000, chunk_count: 40, indexing_status: 'complete', indexed_at: NOW.toISOString(), last_accessed_at: null, sessions_using: 0 }], total: 1, total_size_bytes: 2_048_000, total_chunks: 40 } });
                return route.fulfill({ status: 500, json: { detail: 'database is locked' } });
            });
            await p.route('**/api/documents/d1', (route) => route.fulfill({ status: 500, json: { detail: 'database is locked' } }));
        });
        await page.locator('.sb').getByRole('button', { name: /Documents/ }).click();
        await expect(page.locator('.doc-load-error')).toBeVisible();
        await shot(page, `documents-${locale}-load-failed`);
        expect(await audit(page)).toEqual([]);

        listable = true;
        await page.locator('.doc-load-error button').click();
        // Row actions are in view without a hover, and take keyboard focus.
        const actions = page.locator('.doc-row-actions').first();
        await expect(actions).toHaveCSS('opacity', '1');
        await page.locator('.doc-delete').focus();
        await expect(actions).toHaveCSS('opacity', '1');
        await page.locator('.doc-delete').click();
        await expect(page.locator('.doc-removed-notice')).toBeVisible();
        await shot(page, `documents-${locale}-removed-undo`);
        expect(await audit(page)).toEqual([]);
        await expect(page.locator('.doc-action-error')).toBeVisible({ timeout: 10_000 });
        await shot(page, `documents-${locale}-remove-failed`);
        expect(await audit(page)).toEqual([]);
    });

    // Over a list it already shows, the load error is a notice, not the empty-library error.
    test(`a document library that could not reload over documents it lists (${locale})`, async ({ page }) => {
        let listable = true;
        let listed = 0;
        await open(page, '', locale, async (p) => {
            await p.route('**/api/documents', (route) => (listable && ++listed
                ? route.fulfill({ json: { documents: [{ id: 'd1', filename: 'q3-board.pdf', filepath: 'C:/q3-board.pdf', file_size: 2_048_000, chunk_count: 40, indexing_status: 'complete', indexed_at: NOW.toISOString(), last_accessed_at: null, sessions_using: 0 }], total: 1, total_size_bytes: 2_048_000, total_chunks: 40 } })
                : route.fulfill({ status: 500, json: { detail: 'database is locked' } })));
        });
        // The app's startup listing fills the store; the library's own load then fails.
        await expect.poll(() => listed).toBeGreaterThan(0);
        listable = false;
        await page.locator('.sb').getByRole('button', { name: /Documents/ }).click();
        await expect(page.locator('.doc-action-error')).toBeVisible();
        await expect(page.locator('.doc-load-error')).toHaveCount(0);
        await shot(page, `documents-${locale}-reload-failed`);
        expect(await audit(page)).toEqual([]);
    });

    // A rename the server refused used to fail with only a console line.
    test(`a chat rename the server refuses says why above the composer (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await p.route(`**/api/sessions/${ANSWER_SESSION}`, (route) => (route.request().method() === 'PUT'
                ? route.fulfill({ status: 500, json: { detail: 'database is locked' } })
                : route.fallback()));
        });
        await page.locator('.task-title').click();
        await page.locator('.title-edit').fill(locale === 'ar' ? 'خطة الربع الثالث' : 'Q3 plan');
        await page.locator('.title-edit').press('Enter');
        await expect(page.locator('.input-area .export-error-bar')).toBeVisible();
        await shot(page, `chat-${locale}-rename-failed`);
        expect(await audit(page)).toEqual([]);
    });
}

const OLD_FILE = { name: 'q1-plan.pdf', path: 'C:\\Users\\me\\Documents\\q1-plan.pdf', size: 2_048_000, at: '2026-03-14T10:00:00Z' };
const ARABIC_MONTH = /يناير|فبراير|مارس|أبريل|مايو|يونيو|يوليو|أغسطس|سبتمبر|أكتوبر|نوفمبر|ديسمبر/;

/** A document and a file from March, old enough to show a date rather than "2h ago". */
async function withOldFile(page: Page): Promise<void> {
    await page.route('**/api/documents', (route) => route.fulfill({
        json: {
            documents: [{
                id: 'd1', filename: OLD_FILE.name, filepath: OLD_FILE.path, file_size: OLD_FILE.size, chunk_count: 40,
                indexed_at: OLD_FILE.at, last_accessed_at: null, sessions_using: 0, indexing_status: 'complete',
            }],
            total: 1, total_size_bytes: OLD_FILE.size, total_chunks: 40,
        },
    }));
    await page.route('**/api/files/browse**', (route) => route.fulfill({
        json: {
            current_path: 'C:\\Users\\me\\Documents', parent_path: 'C:\\Users\\me', quick_links: [],
            entries: [{ name: OLD_FILE.name, path: OLD_FILE.path, type: 'file', size: OLD_FILE.size, extension: '.pdf', modified: OLD_FILE.at }],
        },
    }));
}

for (const locale of ['ar', 'en']) {
    test(`dates read in the interface language, not the PC's (${locale})`, async ({ page }) => {
        const month = locale === 'ar' ? ARABIC_MONTH : /Mar/;
        await open(page, '', locale, withOldFile);
        await page.locator('.sb').getByRole('button', { name: /Documents/ }).click();
        await expect(page.locator('.doc-timestamp')).toHaveText(month);
        await shot(page, `dates-${locale}-documents`);
        expect(await audit(page)).toEqual([]);

        await page.getByRole('button', { name: /Browse files/ }).click();
        await expect(page.locator('.fb-entry-date')).toHaveText(month);
        await shot(page, `dates-${locale}-files`);
        // No audit yet: the file browser's names and sizes still break the RTL rules, tracked separately.

        // Closing a browser opened from the library used to drop you back in the chat.
        await page.keyboard.press('Escape');
        await expect(page.locator('.doc-modal')).toBeVisible();
        await expect(page.locator('.fb-entry-date')).toHaveCount(0);
    });

    // At 200% zoom the action buttons sat below the window and the wheel couldn't reach them.
    test(`the file browser's buttons can be scrolled to at 200% zoom (${locale})`, async ({ page }) => {
        await open(page, '', locale, withOldFile);
        await page.locator('.sb').getByRole('button', { name: /Documents/ }).click();
        await page.getByRole('button', { name: /Browse files/ }).click();
        await page.locator('.fb-entry').first().click();
        await page.setViewportSize({ width: 640, height: 400 });
        const ask = page.locator('.fb-action-btn.primary');
        await expect(ask).toBeEnabled();
        await page.locator('.fb-file-list').hover();
        for (let i = 0; i < 10; i++) await page.mouse.wheel(0, 200);
        await expect(ask).toBeInViewport({ ratio: 1 });
        await shot(page, `files-${locale}-zoomed`);
    });

    // A folder's damaged file showed the indexer's English reason under a "1 file(s)" title.
    test(`a folder added from the file browser names its damaged file in the interface language (${locale})`, async ({ page }) => {
        await open(page, '', locale, async (p) => {
            await withOldFile(p);
            await p.route('**/api/files/browse**', (route) => route.fulfill({
                json: {
                    current_path: 'C:\\Users\\me\\Documents', parent_path: 'C:\\Users\\me', quick_links: [],
                    entries: [{ name: 'Reports', path: 'C:\\Users\\me\\Documents\\Reports', type: 'folder', size: 0, extension: '', modified: OLD_FILE.at }],
                },
            }));
            await p.route('**/api/documents/index-folder', (route) => route.fulfill({ json: {
                indexed: 0, failed: 1, skipped: 0, documents: [],
                errors: ['broken.pdf: Could not read PDF: broken.pdf'],
                failures: [{ file: 'broken.pdf', kind: 'corrupted' }],
            } }));
        });
        await page.locator('.sb').getByRole('button', { name: /Documents/ }).click();
        await page.getByRole('button', { name: /Browse files/ }).click();
        await page.locator('.fb-entry').getByRole('checkbox').click();
        await page.getByRole('button', { name: /Add to library|إضافة إلى المكتبة/ }).click();
        const toast = page.locator('.upload-error-toast');
        await expect(toast).toContainText(locale === 'ar' ? 'يبدو أن الملف تالف' : 'The file looks damaged');
        await expect(toast).toContainText('broken.pdf');
        await expect(toast).not.toContainText(/file\(s\)|Could not read PDF/);
        if (locale === 'ar') expect(await untranslated(page, '.upload-error-toast', 'bdi')).toEqual([]);
        await shot(page, `files-${locale}-folder-damaged`);
    });

    // A refused attach was only logged, and GAIA was asked about a file the chat didn't have.
    test(`a file that can't be attached to the chat says so and asks nothing (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await withOldFile(p);
            await p.route('**/api/documents/upload-path', (route) => route.fulfill({ json: {
                id: 'd1', filename: OLD_FILE.name, filepath: OLD_FILE.path, file_size: OLD_FILE.size, chunk_count: 40,
                indexed_at: OLD_FILE.at, last_accessed_at: null, sessions_using: 0, indexing_status: 'complete',
            } }));
            await p.route(`**/api/sessions/${ANSWER_SESSION}/documents`, (route) => route.fulfill({ status: 500, json: { detail: 'The chat database is locked' } }));
        });
        await page.locator('.sb').getByRole('button', { name: /Documents/ }).click();
        await page.locator('.drop-zone-browse').click();
        await page.locator('.fb-entry').getByRole('checkbox').click();
        await page.locator('.fb-action-btn.primary').click();
        const toast = page.locator('.upload-error-toast');
        await expect(toast).toContainText('The chat database is locked');
        await expect(toast).toContainText(OLD_FILE.name);
        await expect(page.locator('.fb-entry').getByRole('checkbox')).toBeChecked();
        await shot(page, `files-${locale}-attach-failed`);
    });

    test(`a path that can't be opened says why beside it (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await p.route('**/api/files/open', (route) => route.fulfill({ status: 404, json: { detail: 'File not found' } }));
        });
        await page.locator('.file-path-link').first().click();
        await expect(page.locator('.path-link-error')).toContainText('action-items.md');
        await shot(page, `path-${locale}-open-failed`);
        expect(await audit(page)).toEqual([]);
    });

    // A long path scrolls inside the path bar; the open folder and Go up stayed out of reach.
    test(`the file browser keeps the open folder and Go up in view four folders deep (${locale})`, async ({ page }) => {
        await page.setViewportSize({ width: 800, height: 600 });
        const deep = 'C:\\Shared Projects\\quarterly-financial-reports\\design-review-meeting-notes\\final-archive-2026-edition';
        await open(page, '', locale, async (p) => {
            await withOldFile(p);
            await p.route('**/api/files/browse**', (route) => route.fulfill({
                json: { current_path: deep, parent_path: 'C:\\Shared Projects\\quarterly-financial-reports\\design-review-meeting-notes', quick_links: [], entries: [] },
            }));
        });
        await page.locator('.sb').getByRole('button', { name: /Documents/ }).click();
        await page.getByRole('button', { name: /Browse files/ }).click();
        await expect(page.locator('.fb-crumb').last()).toHaveText('final-archive-2026-edition');
        // Chromium rounds the scroll end to whole pixels, so right-to-left can clip a fraction of the button's padding.
        await expect(page.locator('.fb-crumb').last()).toBeInViewport({ ratio: 0.95 });
        await expect(page.locator('.fb-up-btn')).toBeInViewport({ ratio: 1 });
        await shot(page, `files-${locale}-deep-path`);
    });

    test(`an answer's timestamp and outputs read in the interface language (${locale})`, async ({ page }) => {
        await withPanelOpen(page);
        const month = locale === 'ar' ? ARABIC_MONTH : /Mar/;
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await p.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) => route.fulfill({
                json: {
                    messages: [
                        { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'Summarize the Q1 plan.', created_at: OLD_FILE.at, rag_sources: null },
                        {
                            id: 2,
                            session_id: ANSWER_SESSION,
                            role: 'assistant',
                            content: 'The plan has three goals.',
                            created_at: OLD_FILE.at,
                            rag_sources: null,
                            library_notices: [
                                'schedule-fall.xlsx was kept in your documents library for this chat.',
                                'run.exe couldn\'t be added to your documents (.exe files are not supported).',
                            ],
                        },
                    ],
                    total: 2,
                },
            }));
            await p.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/outputs`, (route) => route.fulfill({
                json: {
                    session_id: ANSWER_SESSION,
                    items: [{
                        id: 'o1', kind: 'export', name: 'q1-summary.csv', path: 'C:\\Users\\me\\Documents\\q1-summary.csv', detail: null,
                        message_id: 2, created_at: '2026-03-14 10:00:00', change: 'created', state: 'present', openable: true, revealable: true,
                    }],
                },
            }));
        });
        await expect(page.locator('.msg-stats-ts')).toHaveText(month);
        await expect(page.getByText('q1-summary.csv')).toBeVisible();
        await expect(page.locator('.sp-list[aria-label]:has(.sp-output)')).toContainText(month);
        await expect(page.locator('.library-notices')).toContainText('schedule-fall.xlsx');
        await expect(page.locator('.library-notices')).toContainText('run.exe');
        await page.getByText('The plan has three goals.').hover();
        await shot(page, `dates-${locale}-answer`);
        expect(await audit(page)).toEqual([]);
    });
}

test('settings', async ({ page }) => {
    await open(page);
    await page.getByRole('button', { name: /Settings/ }).first().click();
    await expect(page.getByRole('dialog')).toBeVisible();
    expect(await audit(page)).toEqual([]);
});

// A short window fills the tab column, so a squeezed two-line tab label shows on any OS's fonts.
test('settings tabs keep their wrapped labels whole in a short window (ar)', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 640 });
    await open(page, '', 'ar');
    await page.getByRole('button', { name: /Settings/ }).first().click();
    await expect(page.getByRole('dialog')).toBeVisible();
    await shot(page, 'settings-short-window-ar');
    expect(await audit(page)).toEqual([]);
});

test('settings in the dark theme', async ({ page }) => {
    await open(page, '', 'ar', undefined, 'dark');
    await page.getByRole('button', { name: /Settings/ }).first().click();
    await expect(page.getByRole('dialog')).toBeVisible();
    expect(await audit(page)).toEqual([]);
});

for (const locale of ['en', 'ar', 'de', 'es-419', 'pt-BR']) {
    test(`native chat summaries and document settings are separate from memory (${locale})`, async ({ page }) => {
        const writes: unknown[] = [];
        await open(page, '', locale, async (p) => {
            await p.route('**/api/settings', async (route) => {
                if (route.request().method() !== 'PUT') return route.fallback();
                writes.push(route.request().postDataJSON());
                await route.fulfill({ json: { ...SETTINGS, history_compaction: false } });
            });
        });
        await page.getByRole('button', { name: translateBare(locale, 'sidebar.settings') }).first().click();
        const dialog = page.getByRole('dialog');
        await openSection(dialog, 'memory');
        const summaryCard = dialog.locator('section[aria-labelledby="chat-summary-title"]');
        const summary = summaryCard.getByRole('switch');
        const embedder = dialog.locator('#embedder-device');
        await expect(summary).toBeChecked();
        await expect(embedder).toHaveValue('profile');
        await expect(embedder.locator('option[value="npu"]')).toBeDisabled();
        await expect(dialog.locator('.settings-notice').first()).toContainText(translateBare(locale, 'settings.memory.searchNotice'));
        await summaryCard.locator('.toggle-track').click();
        await expect(summary).toBeEnabled();
        await expect(summary).not.toBeChecked();
        expect(writes).toEqual([{ history_compaction: false }]);
        await expect(dialog.locator('[data-pane="memory"] input[type="checkbox"]:not([role="switch"])')).toBeChecked();
        await expect(embedder).toHaveValue('profile');
        await shot(page, `memory-native-controls-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

for (const [locale, theme] of [['ar', 'light'], ['ar', 'dark'], ['en', 'light']] as const) {
    test(`image creation settings (${locale}, ${theme})`, async ({ page }) => {
        await open(page, '', locale, undefined, theme);
        await page.getByRole('button', { name: /Settings/ }).first().click();
        await openSection(page.getByRole('dialog'), 'images');
        await expect(page.locator('#image-size')).toHaveValue('1280x720');
        await expect(page.locator('#vision-model')).toHaveValue('Qwen3-VL-4B-Instruct-GGUF');
        const notice = page.locator('.settings-notice');
        await expect(notice).toBeVisible();
        // The notice hugs its two lines and button, never a stretched empty box.
        const { height } = (await notice.boundingBox())!;
        expect(height).toBeLessThan(160);
        expect(await audit(page)).toEqual([]);
    });

    test(`image creation settings on Fast and light (${locale}, ${theme})`, async ({ page }) => {
        await open(page, '', locale, (p) => withAgentPrograms(p, { current: 'gaiacpp' }), theme);
        await page.getByRole('button', { name: /Settings/ }).first().click();
        await openSection(page.getByRole('dialog'), 'images');
        await expect(page.locator('#vision-model')).toBeVisible();
        await expect(page.locator('#image-model')).toBeVisible();
        await expect(page.locator('#image-model')).toHaveValue('Z-Image-Turbo');
        await expect(page.locator('.settings-notice')).toBeVisible();
        await shot(page, `image-settings-fast-agent-${locale}-${theme}`);
        expect(await audit(page)).toEqual([]);
    });

    test(`memory settings on Fast and light (${locale}, ${theme})`, async ({ page }) => {
        await open(page, '', locale, (p) => withAgentPrograms(p, { current: 'gaiacpp' }), theme);
        await page.getByRole('button', { name: /Settings/ }).first().click();
        await openSection(page.getByRole('dialog'), 'memory');
        const notice = page.locator('.settings-pane .settings-notice').first();
        await expect(notice).toBeVisible();
        await expect(notice).toContainText(locale === 'ar'
            ? 'يبحث GAIA في ذاكرة المحادثات بالكلمات.'
            : 'GAIA searches chat memory by words.');
        await expect(page.locator('#chat-summary-title')).toBeVisible();
        await expect(page.locator('#embedder-device')).toHaveValue('profile');
        await shot(page, `memory-settings-fast-agent-${locale}-${theme}`);
        expect(await audit(page)).toEqual([]);
    });

    test(`read-aloud settings (${locale}, ${theme})`, async ({ page }) => {
        await open(page, '', locale, undefined, theme);
        await page.getByRole('button', { name: /Settings/ }).first().click();
        await openSection(page.getByRole('dialog'), 'voice');
        await expect(page.locator('#read-aloud-voice')).toHaveValue('bf_emma');
        await expect(page.locator('#read-aloud-speed')).toHaveValue('125');
        expect(await audit(page)).toEqual([]);
    });

    test(`read aloud where GAIA doesn't offer it (${locale}, ${theme})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await p.route('**/api/speech/settings', (route) =>
                route.fulfill({
                    status: 200,
                    contentType: 'application/json',
                    body: JSON.stringify({
                        voice: 'bf_emma', speed: 125, auto: true, min_speed: 50, max_speed: 200, voices: [],
                        available: false, unavailable_reason: "Reading aloud and dictation aren't offered on macOS yet.",
                    }),
                }),
            );
        }, theme);
        const reply = page.locator('.msg-assistant').last();
        await reply.hover();
        await expect(reply.locator('.msg-copy')).toBeVisible();
        await expect(reply.locator('.msg-read-aloud')).toHaveCount(0);
        await page.getByRole('button', { name: /Settings/ }).first().click();
        await openSection(page.getByRole('dialog'), 'voice');
        await expect(page.getByRole('dialog').locator('.settings-pane-lede[role="status"]')).toBeVisible();
        await expect(page.locator('#read-aloud-voice')).toHaveCount(0);
        expect(await audit(page)).toEqual([]);
        await shot(page, `read-aloud-unavailable-${locale}-${theme}`);
    });

    test(`a reply that could not be read aloud (${locale}, ${theme})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await p.route('**/api/speech', (route) =>
                route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ detail: 'Lemonade Server is not reachable at http://127.0.0.1:13305' }) }),
            );
        }, theme);
        const reply = page.locator('.msg-assistant').last();
        await reply.hover();
        await reply.locator('.msg-read-aloud').click();
        await expect(reply.locator('.msg-read-aloud-error')).toBeVisible();
        expect(await audit(page)).toEqual([]);
    });
}

test('the dynamic tools setting', async ({ page }) => {
    await open(page);
    await page.getByRole('button', { name: /Settings/ }).first().click();
    const dialog = page.getByRole('dialog');
    await openSection(dialog, 'developer');
    const title = dialog.locator('#developer-dynamic-title');
    await title.scrollIntoViewIfNeeded();
    await expect(title).toHaveText(/الأدوات الديناميكية/);
    await expect(dialog.getByText('يبدأ كل محادثة بأكثر أدوات GAIA استخدامًا', { exact: false })).toBeVisible();
    await page.screenshot({ path: test.info().outputPath('dynamic-tools-setting.png') });
});

for (const locale of ['ar', 'en']) {
    test(`developer mode explains itself in a bubble that stays on screen (${locale})`, async ({ page }) => {
        await open(page, '', locale, withSettingsPanes);
        await page.getByRole('button', { name: /Settings/ }).first().click();
        const dialog = page.getByRole('dialog');
        await openSection(dialog, 'developer');
        const row = dialog.locator('.developer-mode-row');
        await expect(row.getByRole('switch')).toBeChecked();
        // The switch names itself and is held back by the chat model, in words.
        await expect(dialog.locator('.model-warning')).toContainText('DeepSeek');
        await row.locator('.info-bubble-icon').hover();
        const bubble = page.getByRole('tooltip');
        await expect(bubble).toBeVisible();
        const box = await bubble.boundingBox();
        const view = page.viewportSize();
        if (!box || !view) throw new Error('the developer mode bubble did not lay out');
        expect(box.x >= 0 && box.y >= 0 && box.x + box.width <= view.width && box.y + box.height <= view.height,
            'the bubble runs off the screen').toBe(true);
        // Each nested element follows its parent into view a frame later.
        await expect.poll(() => bubble.evaluate((el) => [...el.querySelectorAll('*')].every((n) => getComputedStyle(n).visibility === 'visible'))).toBe(true);
        await shot(page, `developer-mode-bubble-${locale}`);
        expect(await audit(page)).toEqual([]);
        // Reading the bubble must not flip the switch it describes.
        await row.locator('.info-bubble-icon').click();
        await expect(row.getByRole('switch')).toBeChecked();
    });

    test(`the developer screen lets you pick who fixes, and with which model (${locale})`, async ({ page }) => {
        await open(page, '', locale, withSettingsPanes);
        await page.getByRole('button', { name: /Settings/ }).first().click();
        const dialog = page.getByRole('dialog');
        await openSection(dialog, 'developer');
        const coder = dialog.getByRole('radiogroup').filter({ has: page.getByRole('radio', { name: 'Claude Code' }) });
        const model = dialog.locator('.developer-coder-models');
        await coder.scrollIntoViewIfNeeded();
        await expect(coder.getByRole('radio', { checked: true })).toHaveText(/GAIA/);
        // A model id reads left to right in both languages.
        await expect(model.locator('bdi').first()).toHaveAttribute('dir', 'ltr');
        // Nothing on this screen folds away: no chevron to sit off its row.
        await expect(dialog.locator('[data-pane="developer"] details')).toHaveCount(0);
        const pane = await dialog.locator('[data-pane="developer"]').boundingBox();
        for (const field of [coder, model]) {
            const box = await field.boundingBox();
            if (!box || !pane) throw new Error('the coder choice did not lay out');
            expect(box.x >= pane.x && box.x + box.width <= pane.x + pane.width,
                'a coder field runs past the settings pane').toBe(true);
        }
        await shot(page, `developer-coder-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

/** Holds the chat stream open on one status event, so the live line stays up. */
const holdStreamOn = (page: Page, event: object) =>
    page.addInitScript((payload) => {
        const real = window.fetch;
        window.fetch = (input, init) => {
            if (!String(input).includes('/chat/send')) return real(input, init);
            const body = new ReadableStream({
                start: (controller) => controller.enqueue(new TextEncoder().encode(`data: ${payload}\n\n`)),
            });
            return Promise.resolve(new Response(body, { headers: { 'Content-Type': 'text/event-stream' } }));
        };
    }, JSON.stringify(event));

for (const [locale, wording] of [['ar', 'جارٍ تحميل المزيد من الأدوات'], ['en', 'Loading more tools']]) {
    test(`a tool re-read is worded in ${locale}`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, (p) =>
            holdStreamOn(p, { type: 'status', status: 'working', phase: 'loading_tools', message: 'backend words' }));
        const box = page.locator('textarea').first();
        await box.fill('hello');
        await box.press('Enter');
        await expect(page.getByText(wording).first()).toBeVisible();
        await page.screenshot({ path: test.info().outputPath('loading-tools.png') });
        await expect(page.getByText('backend words')).toHaveCount(0);
    });
}

/** How far each Arabic item name's text sits from the row's left and right edges. */
const arabicNameGaps = (page: Page) =>
    page.locator('.sp-item-name').evaluateAll((els) =>
        els
            .filter((el) => /[\u0600-\u06ff]/.test(el.textContent ?? ''))
            .map((el) => {
                const box = el.getBoundingClientRect();
                const range = document.createRange();
                range.selectNodeContents(el);
                const text = range.getBoundingClientRect();
                return { name: el.textContent, left: Math.round(text.left - box.left), right: Math.round(box.right - text.right) };
            }),
    );

test('session panel with Arabic names', async ({ page }) => {
    await withPanelOpen(page);
    await open(page, `#${ANSWER_SESSION}`, 'ar', withArabicEnvironment);
    await expect(page.locator('.sp-item-name', { hasText: 'تقارير' })).toBeVisible();
    const gaps = await arabicNameGaps(page);
    expect(gaps).toHaveLength(2);
    for (const gap of gaps) expect(gap.right, gap.name ?? '').toBeLessThanOrEqual(1);
    expect(await audit(page)).toEqual([]);
});

for (const locale of ['ar', 'en'] as const) {
    test(`the session panel leads with the environment, details last (${locale})`, async ({ page }) => {
        await withPanelOpen(page);
        await open(page, `#${ANSWER_SESSION}`, locale);
        const panel = page.locator('.session-panel');
        await expect(panel.locator('.sp-group-title')).toBeVisible();
        const titles = await panel.locator('.sp-section-title, .sp-group-title').allInnerTexts();
        const details = titles.findIndex((t) => t.includes(locale === 'ar' ? 'التفاصيل' : 'Details'));
        const context = titles.findIndex((t) => t.includes(locale === 'ar' ? 'السياق' : 'Context'));
        expect(details).toBeGreaterThan(0);
        expect(context).toBeGreaterThan(details);
        expect(await audit(page)).toEqual([]);
        await shot(page, `session-panel-${locale}`);
    });
}

test('a long folder path stays on its row and gives way to the folder name', async ({ page }) => {
    await withPanelOpen(page);
    const path = `C:\\gtest\\h-r6\\${'a-long-folder-name\\'.repeat(4)}.gaia\\documents`;
    await open(page, `#${ANSWER_SESSION}`, 'ar', async (p) => {
        await p.route(`**/api/sessions/${ANSWER_SESSION}/environment`, (route) =>
            route.fulfill({
                json: {
                    session_id: ANSWER_SESSION,
                    folders: [{ path, kind: 'folder', source: 'added', removable: false }],
                    removed: [], internet: true, enforced: true,
                },
            }),
        );
    });
    const el = page.locator('.sp-item-path', { hasText: 'h-r6' });
    await expect(el).toBeVisible();
    const layout = await el.evaluate((node) => {
        const text = document.createRange();
        text.selectNodeContents(node);
        const name = node.parentElement!.querySelector('.sp-item-name')!;
        return {
            lines: new Set([...text.getClientRects()].map((r) => Math.round(r.top))).size,
            clipped: node.scrollWidth > node.clientWidth,
            nameCut: name.scrollWidth > name.clientWidth + 1,
            sameRow: Math.abs(name.getBoundingClientRect().top - node.getBoundingClientRect().top) < 6,
        };
    });
    expect(layout.lines, 'the path wraps onto a second line').toBe(1);
    expect(layout.clipped, 'the path should be long enough to be cut short').toBe(true);
    expect(layout.nameCut, 'the folder name is cut instead of the path').toBe(false);
    expect(layout.sameRow, 'the path dropped below its name').toBe(true);
    expect(await audit(page)).toEqual([]);
});

/** A chat that has made things: every section that only shows with content, at once. */
async function withBusyPanel(page: Page): Promise<void> {
    await page.route(`**/api/sessions/${ANSWER_SESSION}/environment`, (route) =>
        route.fulfill({
            json: {
                session_id: ANSWER_SESSION,
                folders: [
                    { path: 'C:\\Users\\you\\Work\\gaia', kind: 'folder', source: 'added', removable: true },
                    { path: 'C:\\Users\\you\\.gaia\\documents', kind: 'folder', source: 'gaia_documents', removable: false },
                    { path: 'C:\\Users\\you\\Documents\\lease-2026.pdf', kind: 'file', source: 'document', removable: false },
                ],
                removed: [], internet: false, enforced: true, internet_enforced: true,
            },
        }),
    );
    await page.route('**/api/providers/local/status', (route) =>
        route.fulfill({
            json: {
                state: 'loaded', active_model: 'Gemma-4-E4B-it-GGUF', active_display_name: 'Gemma 4 E4B', active_remote: false,
                model: 'Gemma-4-E4B-it-GGUF', display_name: 'Gemma 4 E4B',
                placement: { device: 'gpu', backend: 'vulkan', label: 'GPU · Vulkan', source: 'lemonade', warning: null },
                ctx_size: 65536, memory: { source: 'lemonade', total_gb: 96, free_gb: 65.2, model_gb: 6.2 }, memory_error: null,
                error: null, base_url: 'http://127.0.0.1:13305', owner: 'gaia', busy: false, restarting: false, restart_error: null,
            },
        }),
    );
    await page.route(`**/api/sessions/${ANSWER_SESSION}/outputs`, (route) =>
        route.fulfill({
            json: {
                session_id: ANSWER_SESSION,
                items: [{
                    id: 'o1', kind: 'file', name: 'action-items.md', path: 'C:\\Users\\you\\Documents\\action-items.md', detail: null,
                    message_id: 2, created_at: null, change: 'created', state: 'present', openable: true, revealable: true,
                }],
            },
        }),
    );
    await page.route(`**/api/sessions/${ANSWER_SESSION}/capabilities`, (route) =>
        route.fulfill({
            json: {
                session_id: ANSWER_SESSION, agent_type: 'gaia',
                skills: [{ name: 'summarize', how: 'model' }],
                tools: [{ name: 'read_file', description: 'Read a file from disk.', category: 'file_io' }],
            },
        }),
    );
}

for (const locale of ['ar', 'en'] as const) {
    test(`the session panel with outputs, a skill and internet off (${locale})`, async ({ page }) => {
        await withPanelOpen(page);
        await open(page, `#${ANSWER_SESSION}`, locale, withBusyPanel);
        const panel = page.locator('.session-panel');
        await expect(panel.locator('.sp-item-name', { hasText: 'action-items.md' })).toBeVisible();
        await expect(panel.locator('.sp-item-name', { hasText: 'summarize' })).toBeVisible();
        await expect(panel.getByRole('switch').first()).toHaveAttribute('aria-checked', 'false');
        expect(await audit(page)).toEqual([]);
expect(await forcedLeftToRight(page)).toEqual([]);
        await shot(page, `session-panel-full-${locale}`);
    });
}

/**
 * Translated phrases that an ancestor forces left to right. In Arabic that
 * reverses the phrase: "3 من 5" reads as "5 of 3". Only numbers, paths and
 * names take dir="ltr"; a sentence takes its language's direction.
 */
const forcedLeftToRight = (page: Page, within = '.session-panel'): Promise<string[]> =>
    page.evaluate((selector) =>
        [...document.querySelectorAll(`${selector} [dir="ltr"] i18n-label`)]
            .map((el) => `forced left to right: "${(el.closest('[dir="ltr"]')?.textContent ?? '').trim().slice(0, 60)}"`),
    within);

/** The panel shapes itself to the chat: each kind of work brings its own rows. */
const json = (body: unknown) => (route: { fulfill: (r: { json: unknown }) => Promise<void> }) => route.fulfill({ json: body });

const CONTEXT_USED = {
    available: true, session_id: ANSWER_SESSION, window: 65536, reply_reserve: 4096, system: 6200, tools: 5400, documents: 3100,
    history: 2800, query: 200, used: 17700, history_budget: 40000, history_used: 2800, turns_in_view: 2, turns_hidden: 0,
    at_risk: [], categories: [], model: 'Gemma-4-E4B-it-GGUF', tokenizer: { exact: true, model: 'Gemma-4-E4B-it-GGUF' },
};

async function withCodingPanel(page: Page): Promise<void> {
    await page.route(`**/api/sessions/${ANSWER_SESSION}/environment`, json({
        session_id: ANSWER_SESSION,
        folders: [
            { path: '/home/you/projects/kestrel', kind: 'folder', source: 'working_folder', removable: false },
            { path: '/home/you/.gaia/documents', kind: 'folder', source: 'gaia_documents', removable: false },
        ],
        removed: [], internet: true, enforced: true, internet_enforced: true,
    }));
    await page.route(`**/api/sessions/${ANSWER_SESSION}/changes/total`, json({
        files: [
            {
                path: '/home/you/projects/kestrel/src/upload.ts', change: 'edited', unified: '', binary: false, too_large: false,
                truncated: false, additions: 14, deletions: 6, before_size: 900, after_size: 1100, message_ids: [2], changed_since: null,
            },
            {
                path: '/home/you/projects/kestrel/tests/upload.test.ts', change: 'created', unified: '', binary: false, too_large: false,
                truncated: false, additions: 42, deletions: 0, before_size: 0, after_size: 1300, message_ids: [2], changed_since: null,
            },
        ],
        totals: { files: 2, additions: 56, deletions: 6, uncounted: 0 }, turns: 1, pending: false, untracked: [], incomplete: false,
    }));
    await page.route(`**/api/sessions/${ANSWER_SESSION}/changes/git`, json({
        available: true,
        repos: [{
            root: '/home/you/projects/kestrel', branch: 'fix/flaky-upload', remote: 'origin', default_branch: 'main', gh: true,
            files: ['src/upload.ts', 'tests/upload.test.ts'], uncommitted: ['src/upload.ts', 'tests/upload.test.ts'], ignored: [],
            draft: { title: 'Fix the flaky upload test', body: '' }, pr_blocked: null,
        }],
    }));
    await page.route(`**/api/sessions/${ANSWER_SESSION}/capabilities`, json({
        session_id: ANSWER_SESSION, agent_type: 'gaia', skills: [{ name: 'coding', how: 'model' }],
        tools: [{ name: 'read_file', description: 'Read a file from disk.', category: 'file_io' }],
    }));
    await page.route(`**/api/chat/context/${ANSWER_SESSION}`, json({ ...CONTEXT_USED, used: 54300 }));
}

for (const locale of ['ar', 'en']) {
    test(`review and git dialogs sit above the sidebar and restore focus (${locale})`, async ({ page }) => {
        await page.setViewportSize({ width: 1200, height: 790 });
        await withPanelOpen(page);
        await open(page, `#${ANSWER_SESSION}`, locale, withCodingPanel);
        const changes = page.locator('.sp-changes');
        const review = changes.getByRole('button', { name: translateBare(locale, 'chg.review') });
        const git = changes.locator('.sp-git button');
        for (const action of [review, git.first(), git.last()]) {
            await action.click();
            const modal = page.locator('.modal-overlay:visible').last();
            await expect(modal).toBeVisible();
            // Geometry alone misses a fixed dialog behind the sidebar's stacking context.
            await expect.poll(() => modal.evaluate((el) => [20, innerWidth - 20].every((x) =>
                el.contains(document.elementFromPoint(x, innerHeight / 2))))).toBe(true);
            if (action === review) {
                const filter = modal.getByRole('searchbox');
                await expect(filter).toBeFocused();
                await filter.fill('tests/');
                await expect(modal.locator('.changes-review-file')).toHaveCount(1);
                await expect(modal.locator('.changes-review-file')).toContainText('upload.test.ts');
            } else {
                await expect(modal.locator('.sp-git-dialog')).toBeInViewport({ ratio: 1 });
                await modal.locator('input').fill('Weekend service');
            }
            // Crossing the docked/overlay breakpoint used to discard the draft.
            await page.setViewportSize({ width: 390, height: 680 });
            await expect(page.locator('.session-panel.is-overlay')).toBeVisible();
            await expect(modal.locator('input')).toHaveValue(action === review ? 'tests/' : 'Weekend service');
            await expect(modal.locator('.modal-panel')).toBeInViewport({ ratio: 0.99 });
            await page.setViewportSize({ width: 1200, height: 790 });
            await expect(page.locator('.session-panel')).toBeVisible();
            await expect(modal.locator('input')).toBeFocused();
            await page.keyboard.press('Escape');
            await expect(action).toBeFocused();
        }
    });

    test(`the folder picker keeps a typed path when narrowing the window (${locale})`, async ({ page }) => {
        await page.setViewportSize({ width: 1200, height: 790 });
        await withPanelOpen(page);
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await withCodingPanel(p);
            await p.route('**/api/files/browse*', json({ current_path: '/home/you', entries: [], quick_links: [] }));
        });
        const env = page.locator('[data-section="environment"]');
        await expect(env).toBeVisible();
        const expand = env.locator('button[aria-expanded="false"]').first();
        if (await expand.isVisible()) await expand.click();
        await env.getByRole('button', { name: translateBare(locale, 'env.addFolder') }).click();
        const path = page.locator('.sp-picker-path input');
        await expect(path).toHaveValue('/home/you');
        await path.fill('/home/you/Harbor');
        await page.setViewportSize({ width: 390, height: 680 });
        await expect(page.locator('.session-panel.is-overlay')).toBeVisible();
        await expect(path).toHaveValue('/home/you/Harbor');
        await expect(page.locator('.sp-picker .btn-primary')).toBeDisabled();
        await page.route('**/api/files/browse*', json({ current_path: '/home/you/Harbor', entries: [], quick_links: [] }));
        await path.press('Enter');
        await page.route('**/api/sessions/*/environment/folders', (route) =>
            route.fulfill({ status: 400, json: { detail: 'Harbor folder unavailable' } }));
        await page.locator('.sp-picker .btn-primary').click();
        await expect(page.locator('.sp-picker')).toHaveCount(0);
        await expect(env.getByText(/Harbor folder unavailable/)).toBeVisible();
        await page.keyboard.press('Escape');
        await expect(page.locator('.session-panel')).toHaveCount(0);
    });

    test(`a PR confirmed after narrowing keeps the result in view (${locale})`, async ({ page }) => {
        await page.setViewportSize({ width: 1200, height: 790 });
        await withPanelOpen(page);
        await open(page, `#${ANSWER_SESSION}`, locale, withCodingPanel);
        const url = 'https://github.com/example/kestrel/pull/7';
        let calls = 0;
        await page.route('**/api/sessions/*/changes/git/pr', (route) => {
            calls++;
            return route.fulfill({ json: { root: '/home/you/projects/kestrel', url } });
        });
        const action = page.locator('.sp-git button').last();
        await action.click();
        await page.setViewportSize({ width: 390, height: 680 });
        await expect(page.locator('.session-panel.is-overlay')).toBeVisible();
        await page.locator('.sp-git-dialog .btn-primary').click();
        const result = page.locator('.sp-git .sp-ok');
        await expect(result).toContainText(url);
        await expect(result).toBeInViewport();
        await expect(action).toBeFocused();
        await page.setViewportSize({ width: 1200, height: 790 });
        await expect(result).toBeVisible();
        expect(calls).toBe(1);
    });

    test(`Undo all offers the originals and names the saved copies (${locale})`, async ({ page }) => {
        await withPanelOpen(page);
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await withCodingPanel(p);
            const file = {
                unified: '', binary: false, too_large: false, truncated: false, additions: 14, deletions: 6,
                before_size: 900, after_size: 1100, message_ids: [2], changed_since: null,
            };
            await p.route(`**/api/sessions/${ANSWER_SESSION}/changes/total`, json({
                files: [
                    { ...file, path: '/home/you/projects/kestrel/src/upload.ts', change: 'edited', turn_start: 'restore' },
                    { ...file, path: '/home/you/projects/kestrel/tests/upload.test.ts', change: 'created', turn_start: 'remove' },
                ],
                totals: { files: 2, additions: 28, deletions: 12, uncounted: 0 }, turns: 1, pending: false, untracked: [], incomplete: false,
            }));
            await p.route(`**/api/sessions/${ANSWER_SESSION}/changes/undo`, json({
                turn_ids: ['t1'], restored: ['/home/you/projects/kestrel/src/upload.ts'], removed: [], kept_folders: [],
                kept_copies: ['/home/you/.gaia/snapshots/chat/20260102030405-0123abcd/kept/upload.ts'], untracked: [], incomplete: false,
            }));
        });
        const changes = page.locator('.sp-changes');
        await changes.locator('.sp-action', { hasText: translateBare(locale, 'chg.undoAll') }).click();
        await expect(changes.getByRole('checkbox')).toHaveCount(2);
        await changes.getByRole('checkbox').first().check();
        await changes.scrollIntoViewIfNeeded();
        await shot(page, `undo-all-versions-${locale}`);
        expect(await audit(page)).toEqual([]);
        expect(await forcedLeftToRight(page)).toEqual([]);
        await changes.locator('.sp-confirm .is-danger').click();
        await expect(changes.locator('.sp-ok')).toContainText('0123abcd');
        await shot(page, `undo-all-saved-copy-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

async function withDocumentsPanel(page: Page): Promise<void> {
    await page.route(`**/api/sessions/${ANSWER_SESSION}/environment`, json({
        session_id: ANSWER_SESSION,
        folders: [
            { path: '/home/you/.gaia/documents', kind: 'folder', source: 'gaia_documents', removable: false },
            { path: '/home/you/Documents/lease-2025.pdf', name: 'lease-2025.pdf', kind: 'file', source: 'document', removable: false },
            { path: '/home/you/Documents/lease-2026.pdf', name: 'lease-2026.pdf', kind: 'file', source: 'document', removable: false },
            { path: '/home/you/Documents/addendum-scan.pdf', name: 'addendum-scan.pdf', kind: 'file', source: 'document', removable: false },
        ],
        removed: [], internet: true, enforced: true, internet_enforced: true,
    }));
    const doc = (id: string, name: string, chunks: number, status: string, error: string | null = null) => ({
        id, filename: name, filepath: `/home/you/Documents/${name}`, file_size: 200_000, chunk_count: chunks, indexed_at: NOW.toISOString(),
        last_accessed_at: null, sessions_using: 1, indexing_status: status, last_error: error,
    });
    await page.route((url) => url.pathname === '/api/documents', json({
        documents: [
            doc('d1', 'lease-2025.pdf', 84, 'complete'),
            doc('d2', 'lease-2026.pdf', 91, 'complete'),
            doc('d3', 'addendum-scan.pdf', 0, 'indexing'),
        ],
        total: 3, total_size_bytes: 600_000, total_chunks: 175,
    }));
    await page.route(`**/api/chat/context/${ANSWER_SESSION}`, json(CONTEXT_USED));
}

async function withScheduledPanel(page: Page): Promise<void> {
    await page.route((url) => url.pathname === '/api/schedules', json({
        schedules: [{
            id: 's9', name: 'Morning brief', interval_seconds: 86_400, prompt: 'Summarize my unread email and calendar for today',
            status: 'active', created_at: NOW.toISOString(), last_run_at: NOW.toISOString(),
            next_run_at: new Date(NOW.getTime() + 17 * 3_600_000).toISOString(),
            last_result: '3 new items', run_count: 9, error_count: 0, session_id: ANSWER_SESSION, schedule_config: null,
            last_error: null, description: 'Every day',
            description_parts: { kind: 'every', count: 1, unit: 'day', days: null, time: null, start_hour: null, end_hour: null },
        }],
        total: 1,
    }));
}

/** A chat that only ran shell commands: no file GAIA tracks changed, no skill loaded. */
async function withCommandsPanel(page: Page): Promise<void> {
    const shell = (id: number, command: string, over: Record<string, unknown> = {}) => ({
        id, type: 'tool', tool: 'run_shell_command', label: 'Using run_shell_command', detail: `command: ${command}, timeout: 120`,
        success: true, active: false, timestamp: id, ...over,
    });
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, json({
        messages: [
            { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'Clone the gaia repo into my Work folder', created_at: NOW.toISOString(), rag_sources: null },
            {
                id: 2, session_id: ANSWER_SESSION, role: 'assistant', content: 'Git is installed, but the clone was not run.',
                created_at: NOW.toISOString(), rag_sources: null,
                agent_steps: [
                    shell(1, 'git clone https://github.com/amd/gaia.git /home/you/Work/gaia', { success: false }),
                    // As the server saves a finished command: its output kept, in snake_case.
                    shell(2, 'winget install Git.Git --source winget --silent --accept-source-agreements', {
                        commandOutput: {
                            command: 'winget install Git.Git --source winget --silent --accept-source-agreements',
                            stdout: 'Successfully installed', stderr: '', return_code: 0, cwd: null, duration_seconds: 41.5, truncated: false,
                        },
                    }),
                    shell(3, 'git clone https://github.com/amd/gaia.git /home/you/Work/gaia', { success: false, declined: true }),
                    shell(4, 'echo hi\u200bthere'),
                ],
            },
        ],
        total: 2,
    }));
}

const USE_CASES: Array<{ name: string; setup: (page: Page) => Promise<void>; chip: string; section: string }> = [
    { name: 'commands', setup: withCommandsPanel, chip: 'commands', section: 'commands' },
    { name: 'coding', setup: withCodingPanel, chip: 'coding', section: 'changes' },
    { name: 'documents', setup: withDocumentsPanel, chip: 'documents', section: 'documents' },
    { name: 'scheduled', setup: withScheduledPanel, chip: 'scheduled', section: 'schedule' },
];

for (const useCase of USE_CASES) {
    for (const locale of ['ar', 'en'] as const) {
        test(`the session panel for a ${useCase.name} chat brings that work's rows (${locale})`, async ({ page }) => {
            await withPanelOpen(page);
            await open(page, `#${ANSWER_SESSION}`, locale, useCase.setup);
            const panel = page.locator('.session-panel');
            await expect(panel.locator(`[data-section="${useCase.section}"]`)).toBeVisible();
            // The chip for this work, by its kind, so the check holds in every language.
            await expect(panel.locator(`.sp-chip.is-${useCase.chip}`)).toBeVisible();
            await expect(panel.locator('.sp-chip.is-chat')).toHaveCount(0);
            if (useCase.name === 'commands') {
                // Two ran, one failed, one was refused: a saved command is not called failed for how it was stored.
                for (const [state, count] of [['ok', 2], ['failed', 1], ['declined', 1]] as const) {
                    await expect(panel.locator(`.sp-cmd-icon.is-${state}`)).toHaveCount(count);
                }
                // A character that doesn't show is marked, as on the approval card.
                await expect(panel.locator('[data-section="commands"] code').first()).toHaveText('echo hi[U+200B]there');
            }
            // Nothing for work this chat isn't doing.
            for (const other of USE_CASES.filter((u) => u !== useCase)) {
                await expect(panel.locator(`[data-section="${other.section}"]`)).toHaveCount(0);
            }
            expect(await audit(page)).toEqual([]);
expect(await forcedLeftToRight(page)).toEqual([]);
            await shot(page, `session-panel-${useCase.name}-${locale}`);
        });
    }
}

/** A long chat on a 128K window: at 32K its history no longer fits, so the panel asks first. */
async function withContextSizeGuard(page: Page, summaries: { available: boolean; blocker: string | null }): Promise<void> {
    await page.route(`**/api/chat/context/${ANSWER_SESSION}`, json({ ...CONTEXT_USED, window: 131072, history: 52000, used: 66900 }));
    await page.route((url) => url.pathname === `/api/chat/context-fit/${ANSWER_SESSION}`, (route) => {
        const size = new URL(route.request().url()).searchParams.get('ctx_size');
        return route.fulfill({
            json: {
                model: 'Gemma-4-E4B-it-GGUF', local: true, window: 131072, turns: 40, history_tokens: 52000, history_budget: 65536,
                overhead_measured: true, summaries,
                ...(size ? { fit: { ctx_size: Number(size), history_budget: 12000, fits: false, turns_hidden: 31 } } : {}),
            },
        });
    });
    await page.route('**/api/providers/local/context*', json({
        model: 'Gemma-4-E4B-it-GGUF', display_name: 'Gemma 4 E4B (Multimodal)', chosen: 131072, automatic: 65536, min: 32768,
        max_fit: 1048576, options: [32768, 65536, 131072, 262144, 524288, 1048576], loaded_ctx: 131072,
        memory_source: 'AMD iGPU', note: null,
    }));
}

for (const [name, summaries] of [
    ['summarize first', { available: true, blocker: null }],
    ['summaries off', { available: false, blocker: 'off' }],
] as const) {
    for (const locale of ['ar', 'en'] as const) {
        test(`the session panel asks before shrinking the context below the chat's history: ${name} (${locale})`, async ({ page }) => {
            await withPanelOpen(page);
            await open(page, `#${ANSWER_SESSION}`, locale, (p) => withContextSizeGuard(p, summaries));
            const panel = page.locator('.session-panel');
            await panel.locator('[data-section="context"] .sp-section-head').click();
            const select = panel.locator('.cs-select');
            await expect(select).toHaveValue('131072');
            await expect(select.locator('option')).toHaveCount(7);
            await select.selectOption('32768');
            const guard = panel.locator('.cs-guard');
            await expect(guard).toBeVisible();
            await expect(guard.locator('button')).toHaveCount(summaries.available ? 2 : 3);
            // Nothing was switched while the user decides.
            await expect(select).toHaveValue('131072');
            expect(await audit(page)).toEqual([]);
            expect(await forcedLeftToRight(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.cs-box')).toEqual([]);
            await shot(page, `session-panel-context-size-${name.replace(' ', '-')}-${locale}`);
        });
    }
}

for (const locale of ['ar', 'en'] as const) {
    test(`the session panel drops its reload note once the model is back at the new size (${locale})`, async ({ page }) => {
        await withPanelOpen(page);
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await withContextSizeGuard(p, { available: true, blocker: null });
            const base = {
                model: 'Gemma-4-E4B-it-GGUF', display_name: 'Gemma 4 E4B (Multimodal)', automatic: 65536, min: 32768,
                max_fit: 1048576, options: [32768, 65536, 131072, 262144, 524288, 1048576], memory_source: 'AMD iGPU', note: null,
            };
            let reloads = 0;
            await p.route('**/api/providers/local/context*', (route) => {
                if (route.request().method() === 'PUT') {
                    reloads += 1;
                    return route.fulfill({ json: { ...base, chosen: 1048576, loaded_ctx: 131072, reload: { started: true, reason: null } } });
                }
                // The first check after the reload finds the model back at 1M.
                return route.fulfill({ json: { ...base, chosen: reloads ? 1048576 : 131072, loaded_ctx: reloads ? 1048576 : 131072 } });
            });
        });
        const panel = page.locator('.session-panel');
        await panel.locator('[data-section="context"] .sp-section-head').click();
        const select = panel.locator('.cs-select');
        await expect(select).toHaveValue('131072');
        await select.selectOption('1048576');
        const notice = panel.locator('.cs-ok');
        await expect(notice).toBeVisible();
        await expect(notice).toBeHidden({ timeout: 10_000 });
        await expect(select).toHaveValue('1048576');
        await expect(panel.locator('.cs-box .cp-note').nth(1)).toContainText('1M');
        expect(await audit(page)).toEqual([]);
        expect(await forcedLeftToRight(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.cs-box')).toEqual([]);
        await shot(page, `session-panel-context-size-reloaded-${locale}`);
    });
}

/** The plan's lines in the interface language, as the agent writes them. */
const PLAN_LINES = {
    en: ['Read the upload handler', 'Make the retry wait for the lock', 'Run the upload tests'],
    ar: ['قراءة معالج الرفع', 'جعل إعادة المحاولة تنتظر القفل', 'تشغيل اختبارات الرفع'],
};

/** POST /api/chat/send makes a three-step plan, is on its second step, then holds the turn open. */
async function holdOnPlan(page: Page, narrations: string[]): Promise<void> {
    await page.addInitScript((stepNarrations) => {
        const realFetch = window.fetch.bind(window);
        window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
            const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
            if (!url.includes('/api/chat/send')) return realFetch(input, init);
            const events = [
                {
                    type: 'plan', steps: ['read_file', 'edit_file', 'run_shell_command'],
                    step_narrations: stepNarrations,
                    current_step: 1,
                },
                { type: 'tool_start', tool: 'edit_file', detail: '', narration: 'Editing upload.ts' },
            ];
            const body = new ReadableStream<Uint8Array>({
                start(controller) {
                    for (const e of events) controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(e)}\n\n`));
                },
            });
            return new Response(body, { status: 200, headers: { 'content-type': 'text/event-stream' } });
        };
    }, narrations);
}

for (const locale of ['ar', 'en'] as const) {
    test(`the session panel shows the plan a running turn is working through (${locale})`, async ({ page }) => {
        await withPanelOpen(page);
        await open(page, `#${ANSWER_SESSION}`, locale, (p) => holdOnPlan(p, PLAN_LINES[locale]));
        const panel = page.locator('.session-panel');
        await expect(panel.locator('[data-section="plan"]')).toHaveCount(0);
        const box = page.getByRole('textbox').first();
        await box.fill('Fix the flaky upload test');
        await box.press('Enter');
        const steps = panel.locator('[data-section="plan"] .sp-plan-step');
        await expect(steps).toHaveCount(3);
        await expect(steps.nth(0)).toHaveClass(/is-done/);
        await expect(steps.nth(1)).toHaveClass(/is-running/);
        await expect(steps.nth(2)).toHaveClass(/is-pending/);
        await expect(panel.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '1');
        expect(await audit(page)).toEqual([]);
expect(await forcedLeftToRight(page)).toEqual([]);
        await shot(page, `session-panel-plan-${locale}`);
    });
}

for (const locale of ['ar', 'en'] as const) {
    test(`the session panel keeps a finished plan, all ticked, after the reply ends (${locale})`, async ({ page }) => {
        await withPanelOpen(page);
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await p.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, json({
                messages: [
                    { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'Fix the flaky upload test', created_at: NOW.toISOString(), rag_sources: null },
                    {
                        id: 2, session_id: ANSWER_SESSION, role: 'assistant', content: 'The upload test passes now.',
                        created_at: NOW.toISOString(), rag_sources: null,
                        agent_steps: [{
                            id: 1, type: 'plan', label: 'Created plan', active: false, success: true, timestamp: 1,
                            planSteps: ['read_file', 'edit_file', 'run_shell_command'], planNarrations: PLAN_LINES[locale], currentStep: 2,
                        }, {
                            id: 2, type: 'tool', tool: 'run_shell_command', label: 'Using run_shell_command', detail: 'command: npm test',
                            success: true, active: false, timestamp: 2,
                        }],
                    },
                ],
                total: 2,
            }));
        });
        const panel = page.locator('.session-panel');
        const steps = panel.locator('[data-section="plan"] .sp-plan-step');
        await expect(steps).toHaveCount(3);
        await expect(page.getByText(locale === 'en' ? 'The upload test passes now.' : /The upload test passes now/).first()).toBeVisible();
        await expect(panel.locator('[data-section="plan"] .sp-plan-step.is-done')).toHaveCount(3);
        await expect(panel.locator('[data-section="plan"] .sp-plan-step.is-done svg').first()).toBeVisible();
        await expect(panel.locator('[data-section="plan"] .spin')).toHaveCount(0);
        await expect(panel.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '3');
        // The work is over: the chat is no longer "working a plan".
        await expect(panel.locator('.sp-chip.is-plan')).toHaveCount(0);
        expect(await audit(page)).toEqual([]);
expect(await forcedLeftToRight(page)).toEqual([]);
        await shot(page, `session-panel-plan-finished-${locale}`);
    });
}

test('a plain chat keeps the panel to its environment, with one quiet chip', async ({ page }) => {
    await withPanelOpen(page);
    await open(page, `#${ANSWER_SESSION}`, 'en');
    const panel = page.locator('.session-panel');
    await expect(panel.locator('.sp-chip')).toHaveText(['Chat']);
    for (const section of ['plan', 'schedule', 'documents', 'commands', 'changes', 'outputs', 'skills']) {
        await expect(panel.locator(`[data-section="${section}"]`)).toHaveCount(0);
    }
});

test('a section that turns up later eases in; one there from the start does not', async ({ page }) => {
    await withPanelOpen(page);
    let made = false;
    await open(page, `#${ANSWER_SESSION}`, 'en', async (p) => {
        await p.route(`**/api/sessions/${ANSWER_SESSION}/outputs`, (route) =>
            route.fulfill({
                json: {
                    session_id: ANSWER_SESSION,
                    items: made ? [{
                        id: 'o1', kind: 'file', name: 'action-items.md', path: '/home/you/Documents/action-items.md', detail: null,
                        message_id: 2, created_at: null, change: 'created', state: 'present', openable: true, revealable: true,
                    }] : [],
                },
            }),
        );
    });
    const panel = page.locator('.session-panel');
    await expect(panel.locator('[data-section="environment"]')).toBeVisible();
    await expect(panel.locator('[data-section="environment"]')).not.toHaveClass(/sp-appear/);
    // Past the settle window, the chat makes something: an undo event makes Outputs read again.
    await page.waitForTimeout(1200);
    made = true;
    await page.evaluate((id) => window.dispatchEvent(new CustomEvent('gaia:changes-undone', { detail: id })), ANSWER_SESSION);
    const outputs = panel.locator('[data-section="outputs"]');
    await expect(outputs).toBeVisible();
    await expect(outputs).toHaveClass(/sp-appear/);
});

test.describe('English', () => {
    test('new chat', async ({ page }) => {
        await open(page, '', 'en');
        await expect(page.locator('html')).not.toHaveAttribute('dir', 'rtl');
        await expect(page.locator('.sb-location-name')).toBeVisible();
        expect(await audit(page)).toEqual([]);
    });

    test('finished answer', async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, 'en');
        await expect(page.getByText('Action items from Aug 28')).toBeVisible();
        await expect(page.locator('.resource-strip')).toHaveCount(0);
        await expect(page.getByRole('button', { name: 'Resource usage' })).toHaveAttribute('aria-pressed', 'false');
        expect(await audit(page)).toEqual([]);
    });

    test('resource usage strip', async ({ page }) => {
        await withPanelOpen(page);
        await open(page, `#${ANSWER_SESSION}`, 'en', withResourceStrip);
        const strip = page.getByRole('region', { name: 'Resource usage on this PC' });
        await expect(strip.getByText('↑ 0 ↓ 8.0 Kbps')).toBeVisible();
        await expect(strip.locator('li[data-kind]')).toHaveCount(10);
        const closeBox = (await strip.getByRole('button', { name: 'Hide resource usage' }).boundingBox())!;
        const firstTile = (await strip.locator('li').first().boundingBox())!;
        expect(closeBox.x).toBeGreaterThan(firstTile.x);
        await expectClearOfPanel(page);
        expect(await audit(page)).toEqual([]);
        await page.screenshot({ path: 'visual/test-results/resource-strip-en.png' });
    });

    test('resource usage strip memory and GPU tips show binary GB', async ({ page }) => {
        await withPanelOpen(page);
        await open(page, `#${ANSWER_SESSION}`, 'en', withResourceStrip);
        const strip = page.getByRole('region', { name: 'Resource usage on this PC' });
        await strip.locator('.kind-memory').hover();
        const memoryTip = strip.locator('.kind-memory .resource-tip');
        await expect(memoryTip).toBeVisible();
        await expect(memoryTip).toContainText('45.0/63.6 GB in use');
        await page.screenshot({ path: 'visual/test-results/resource-strip-en-memory-tip.png' });
        await shot(page, 'resource-strip-en-memory-tip');
        await strip.locator('.kind-gpu').hover();
        const gpuTip = strip.locator('.kind-gpu .resource-tip');
        await expect(gpuTip).toBeVisible();
        await expect(gpuTip).toContainText('30.0 GB in use');
        await page.screenshot({ path: 'visual/test-results/resource-strip-en-gpu-tip.png' });
        await shot(page, 'resource-strip-en-gpu-tip');
        expect(await audit(page)).toEqual([]);
    });

    test('closing the resource usage strip offers it back in one short line', async ({ page }) => {
        await withPanelOpen(page);
        await open(page, `#${ANSWER_SESSION}`, 'en', withResourceStrip);
        await page.getByRole('button', { name: 'Hide resource usage' }).click();
        const note = page.locator('.resource-hidden-note');
        await expect(note).toHaveText(/^Resource usage hidden\./);
        await expectClearOfPanel(page);
        expect(await audit(page)).toEqual([]);
        await page.screenshot({ path: 'visual/test-results/resource-strip-en-closed.png' });
        await note.getByRole('button', { name: 'Show resource usage' }).click();
        await expect(page.getByRole('region', { name: 'Resource usage on this PC' })).toBeVisible();
    });

    test('resource usage strip on a wide window is one row for this PC and one for the model', async ({ page }) => {
        await page.setViewportSize({ width: 1920, height: 1000 });
        await withPanelOpen(page);
        await open(page, `#${ANSWER_SESSION}`, 'en', withResourceStrip);
        const strip = page.getByRole('region', { name: 'Resource usage on this PC' });
        await expect(strip.locator('li[data-kind]')).toHaveCount(10);
        const tops = (sel: string) => strip.locator(sel).evaluateAll((els) => els.map((el) => Math.round(el.getBoundingClientRect().top)));
        const pc = await tops('li:is(.kind-cpu, .kind-gpu, .kind-npu, .kind-memory, .kind-network, .kind-power, .kind-temp)');
        const model = await tops('li:is(.kind-speed, .kind-first, .kind-reading)');
        expect(new Set(pc).size).toBe(1);
        expect(new Set(model).size).toBe(1);
        expect(model[0]).toBeGreaterThan(pc[0]);
        await expectClearOfPanel(page);
        expect(await audit(page)).toEqual([]);
        await page.screenshot({ path: 'visual/test-results/resource-strip-en-wide.png' });
    });

    test('resource usage strip in the dark theme', async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, 'en', withResourceStrip, 'dark');
        await expect(page.getByRole('region', { name: 'Resource usage on this PC' }).locator('li[data-kind]')).toHaveCount(10);
        expect(await audit(page)).toEqual([]);
        await page.screenshot({ path: 'visual/test-results/resource-strip-en-dark.png' });
    });

    test('a resource tile keeps its place when a network reading grows (#7135)', async ({ page }) => {
        let reads = 0;
        await withPanelOpen(page);
        await open(page, `#${ANSWER_SESSION}`, 'en', async (p) => {
            await withResourceStrip(p);
            await p.route('**/api/system/resources', (route) => {
                reads += 1;
                const net = RESOURCES.networks[0];
                const fast = reads > 1 ? { send_bps: 1.2e6, recv_bps: 160e6 } : { send_bps: 0, recv_bps: 0 };
                return route.fulfill({ json: { ...RESOURCES, networks: [{ ...net, ...fast }] } });
            });
        });
        const strip = page.getByRole('region', { name: 'Resource usage on this PC' });
        await expect(strip.locator('.kind-network')).toContainText('↑ 0 ↓ 0 Kbps');
        const boxes = () => strip.locator('li[data-kind]').evaluateAll((els) => els.map((el) => {
            const r = el.getBoundingClientRect();
            return `${el.getAttribute('data-kind')} ${Math.round(r.left)} ${Math.round(r.width)}`;
        }));
        const before = await boxes();
        await expect(strip.locator('.kind-network')).toContainText('↑ 1.2 ↓ 160 Mbps', { timeout: 5000 });
        expect(await boxes()).toEqual(before);
    });

    test('resource tile hover tip explains the reading', async ({ page }) => {
        await withPanelOpen(page);
        await open(page, `#${ANSWER_SESSION}`, 'en', withResourceStrip);
        const strip = page.getByRole('region', { name: 'Resource usage on this PC' });
        const temp = strip.locator('.kind-temp');
        await expect(temp.locator('.resource-value')).toHaveText('64 °C');
        await expect(temp.locator('.resource-tip')).toBeHidden();
        await expect(strip.getByRole('button', { name: 'Hide Temp' })).toHaveCSS('opacity', '0');
        await temp.hover();
        const tip = temp.locator('.resource-tip');
        await expect(tip).toBeVisible();
        await expect(tip).toContainText('board sensor');
        await expect(strip.getByRole('button', { name: 'Hide Temp' })).toHaveCSS('opacity', '1');
        // The tip stays inside the window.
        const box = (await tip.boundingBox())!;
        expect(box.x).toBeGreaterThanOrEqual(0);
        expect(box.x + box.width).toBeLessThanOrEqual(page.viewportSize()!.width);
        await page.screenshot({ path: 'visual/test-results/resource-strip-en-tip.png' });
        await strip.locator('.kind-speed').hover();
        await expect(strip.locator('.kind-speed .resource-tip')).toContainText('Last answer took 6.4 s: 4.7 s in the model, 1.5 s in tools.');
        await page.screenshot({ path: 'visual/test-results/resource-strip-en-speed-tip.png' });
    });

    test('resource strip says when the PC slows down to cool off', async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, 'en', async (p) => {
            await withResourceStrip(p);
            await p.route('**/api/system/resources', (route) => route.fulfill({
                json: { ...RESOURCES, temperature: { ...RESOURCES.temperature, celsius: 97.4, throttled: true, speed_percent: 62 } },
            }));
        });
        const temp = page.getByRole('region', { name: 'Resource usage on this PC' }).locator('.kind-temp');
        await expect(temp).toHaveClass(/is-warn/);
        await expect(temp).toContainText('97 °C');
        await expect(temp).toContainText('slowing');
        expect(await audit(page)).toEqual([]);
        await page.screenshot({ path: 'visual/test-results/resource-strip-en-slowing.png' });
    });

    test('choosing which stats the resource strip shows', async ({ page }) => {
        await withPanelOpen(page);
        await open(page, `#${ANSWER_SESSION}`, 'en', withResourceStrip);
        const strip = page.getByRole('region', { name: 'Resource usage on this PC' });
        await expect(strip.locator('.kind-cpu')).toBeVisible();
        await strip.getByRole('button', { name: 'Choose stats' }).click();
        const chooser = page.getByRole('dialog', { name: 'Choose stats' });
        await expect(chooser).toBeVisible();
        await chooser.getByRole('checkbox', { name: 'Network' }).uncheck();
        await expect(strip.locator('.kind-network')).toHaveCount(0);
        await chooser.getByRole('radio', { name: '°F' }).click();
        await expect(strip.locator('.kind-temp .resource-value')).toHaveText('147 °F');
        expect(await audit(page)).toEqual([]);
        await page.screenshot({ path: 'visual/test-results/resource-strip-en-chooser.png' });
    });

    test('closing one resource tile says how to undo it', async ({ page }) => {
        await withPanelOpen(page);
        await open(page, `#${ANSWER_SESSION}`, 'en', withResourceStrip);
        const strip = page.getByRole('region', { name: 'Resource usage on this PC' });
        await strip.locator('.kind-power').hover();
        await strip.getByRole('button', { name: 'Hide Power' }).click();
        await expect(strip.locator('.kind-power')).toHaveCount(0);
        const note = page.locator('.resource-hidden-note');
        await expect(note).toContainText('Power hidden until GAIA restarts.');
        await expectClearOfPanel(page);
        expect(await audit(page)).toEqual([]);
        await page.screenshot({ path: 'visual/test-results/resource-strip-en-tile-closed.png' });
        await note.getByRole('button', { name: 'Undo' }).click();
        await expect(strip.locator('.kind-power')).toHaveCount(1);
    });

    test('documents', async ({ page }) => {
        await open(page, '', 'en');
        await page.locator('.sb').getByRole('button', { name: /Documents/ }).click();
        await expect(page.getByText('q3-board.pdf')).toBeVisible();
        expect(await audit(page)).toEqual([]);
    });

    test('settings', async ({ page }) => {
        await open(page, '', 'en');
        await page.getByRole('button', { name: /Settings/ }).first().click();
        await expect(page.getByRole('dialog')).toBeVisible();
        expect(await audit(page)).toEqual([]);
    });

    test('an Arabic name in the session panel stays on the left', async ({ page }) => {
        await withPanelOpen(page);
        await open(page, `#${ANSWER_SESSION}`, 'en', withArabicEnvironment);
        await expect(page.locator('.sp-item-name', { hasText: 'تقارير' })).toBeVisible();
        const gaps = await arabicNameGaps(page);
        expect(gaps).toHaveLength(2);
        for (const gap of gaps) expect(gap.left, gap.name ?? '').toBeLessThanOrEqual(1);
        expect(await audit(page)).toEqual([]);
    });
});

for (const locale of ['en', 'ar']) {
    for (const width of [1280, 600]) {
        test(`settings search lists results and says when nothing matches at ${width}px (${locale})`, async ({ page }) => {
            await page.setViewportSize({ width, height: 800 });
            await open(page, '', locale);
            // At narrow widths the sidebar, and its Settings button, is a closed drawer.
            await page.keyboard.press('Control+,');
            const dialog = page.getByRole('dialog');
            const search = dialog.getByRole('searchbox');
            await expect(search).toBeVisible();

            await search.fill('vram');
            await expect(dialog.locator('.settings-nav-hit').first()).toBeVisible();
            await shot(page, `settings-search-results-${width}-${locale}`);
            // At narrow widths the closed sidebar sits off screen by design, so check the hits fit.
            for (const hit of await dialog.locator('.settings-nav-hit').all()) {
                const box = (await hit.boundingBox())!;
                expect(box.x >= 0 && box.x + box.width <= width, 'a search result runs off the window').toBe(true);
            }
            if (width >= 1280) expect(await audit(page)).toEqual([]);

            await search.fill('zzzz');
            await expect(dialog.locator('.settings-nav-empty')).toBeVisible();
            await shot(page, `settings-search-none-${width}-${locale}`);
            if (width >= 1280) expect(await audit(page)).toEqual([]);

            await search.press('Escape');
            await expect(search).toHaveValue('');
            await expect(dialog.locator('[data-section="general"]')).toBeVisible();
        });
    }
}

/** Buttons and fields matching *selector* that are on screen and under 44 px tall or wide. */
const smallTargets = (page: Page, selector: string): Promise<string[]> =>
    page.locator(selector).evaluateAll((els) => els
        .map((el) => ({ box: el.getBoundingClientRect(), name: el.getAttribute('aria-label') ?? el.textContent ?? '' }))
        .filter(({ box }) => box.width > 0 && (box.width < 43.5 || box.height < 43.5))
        .map(({ box, name }) => `${name.trim()} ${Math.round(box.width)}x${Math.round(box.height)}`));

for (const locale of ['en', 'de', 'ar']) {
    for (const theme of ['light', 'dark'] as const) {
        test(`the Settings menu never sits above a section at phone width (${locale}, ${theme})`, async ({ page }) => {
            await page.setViewportSize({ width: 390, height: 844 });
            await open(page, '', locale, async (p) => { await withSettingsPanes(p); await withConnectors(p); }, theme);
            await expect(page.locator('.sidebar-toggle')).toBeVisible();
            await page.keyboard.press('Control+,');
            const dialog = page.getByRole('dialog');
            await expect(dialog.locator('[data-section="general"]')).toBeVisible();
            await shot(page, `settings-phone-${locale}-${theme}-list`);
            // The closed sidebar drawer waits off screen at this width; judge the settings window.
            const problems = async () => (await audit(page)).filter((p) => /settings|scrolls sideways/.test(p));
            expect(await problems()).toEqual([]);

            for (const section of ['general', 'agent', 'features', 'connectors', 'model', 'advanced'] as const) {
                await openSection(dialog, section);
                await expect(dialog.locator(PAGE_TITLE)).toBeVisible();
                await shot(page, `settings-phone-${locale}-${theme}-${section}`);
                const top = await dialog.locator('.settings-scroll').evaluate((el) => el.getBoundingClientRect().top);
                expect(top, 'the menu takes the screen from the section').toBeLessThanOrEqual(64);
                expect(await smallTargets(page, '.settings-back, .settings-close, .settings-link-row')).toEqual([]);
                expect(await problems()).toEqual([]);
            }
            await dialog.locator('.settings-back').click();
            await expect(dialog.locator('[data-section="advanced"]')).toBeFocused();
            await expect(dialog.locator('[data-section="advanced"]')).toBeInViewport();
            expect(await smallTargets(page, '.settings-nav :is(button, input), .settings-close')).toEqual([]);
            // The way out stays put however far the list has scrolled.
            await expect(dialog.locator('.settings-close')).toBeInViewport({ ratio: 1 });
        });
    }
}

const lastColor = (page: Page): Promise<string> =>
    page.evaluate(() => (window as unknown as { __colors: { color: string }[] }).__colors.at(-1)?.color ?? '');

const brightness = (hex: string): number =>
    [1, 3, 5].reduce((sum, at) => sum + parseInt(hex.slice(at, at + 2), 16), 0);

for (const locale of ['ar', 'en']) {
    test(`settings close button stays pinned while the pane scrolls (${locale})`, async ({ page }) => {
        await open(page, '', locale);
        await page.getByRole('button', { name: /Settings/ }).first().click();
        const dialog = page.getByRole('dialog');
        await openSection(dialog, 'advanced');
        const title = dialog.locator(PAGE_TITLE);
        await expect(title).toBeVisible();
        // Advanced fits the dialog until its sections are open.
        await dialog.locator('.settings-disclosure:not([open]) > summary').evaluateAll((els) => els.forEach((el) => (el as HTMLElement).click()));

        const close = dialog.locator('.settings-close');
        const before = await close.boundingBox();
        const titleBefore = await title.boundingBox();
        const dialogBox = await dialog.boundingBox();
        const scroller = dialog.locator('.settings-scroll');
        const scrollerBox = await scroller.boundingBox();
        if (!before || !titleBefore || !dialogBox || !scrollerBox) throw new Error('settings dialog did not lay out');

        // Wheel over a plain patch of the pane, the way a person scrolls, so the
        // rule doesn't name the scroller and no control under the cursor eats
        // the wheel. Edge points proved unreliable on the macOS runner (the
        // overlay scrollbar lives there), so probe for a spot that is inside
        // the pane but on no control.
        let scrolled = false;
        for (let attempt = 0; attempt < 3 && !scrolled; attempt++) {
            const box = await scroller.boundingBox();
            if (!box) throw new Error('settings pane left the layout');
            const wheelPoint = await page.evaluate(([x0, y0, w, h]) => {
                const interactive = 'button, a, input, select, textarea, summary, [role="button"]';
                for (const fx of [0.5, 0.3, 0.7, 0.15, 0.85]) {
                    for (const fy of [0.5, 0.3, 0.7, 0.15, 0.85]) {
                        const x = x0 + w * fx;
                        const y = y0 + h * fy;
                        const el = document.elementFromPoint(x, y);
                        if (el?.closest('.settings-scroll') && !el.closest(interactive)) return [x, y];
                    }
                }
                return null;
            }, [box.x, box.y, box.width, box.height] as const);
            if (!wheelPoint) throw new Error('no scrollable patch in the settings pane');
            await page.mouse.move(wheelPoint[0], wheelPoint[1]);
            await page.mouse.wheel(0, 10_000);
            try {
                await expect.poll(() => scroller.evaluate((el) => el.scrollTop), { timeout: 3_000 }).toBeGreaterThan(100);
                scrolled = true;
            } catch {
                // The point went stale under load; probe again on the next pass.
            }
        }
        expect(scrolled, 'the settings pane did not scroll').toBe(true);
        // The tab title stays in view as a header (#7402).
        const titleAfter = await title.boundingBox();
        expect(titleAfter && titleAfter.y >= dialogBox.y && titleAfter.y < titleBefore.y + 1).toBe(true);
        const titleShown = await page.evaluate(([x, y]) => !!document.elementFromPoint(x, y)?.closest('.settings-page-title'),
            [titleAfter!.x + titleAfter!.width / 2, titleAfter!.y + titleAfter!.height / 2]);
        expect(titleShown, 'scrolled rows are drawn over the tab title').toBe(true);
        await shot(page, `settings-sticky-title-${locale}`);

        const after = await close.boundingBox();
        if (!after) throw new Error('close button left the layout after scrolling');
        expect(Math.abs(after.x - before.x)).toBeLessThanOrEqual(1);
        expect(Math.abs(after.y - before.y)).toBeLessThanOrEqual(1);
        expect(after.y - dialogBox.y).toBeLessThan(40);
        const onTop = await page.evaluate(([x, y]) => !!document.elementFromPoint(x, y)?.closest('.settings-close'),
            [after.x + after.width / 2, after.y + after.height / 2]);
        expect(onTop, 'the close button is covered by scrolled content').toBe(true);

        // Another tab opens at its own top, not at this one's scroll offset.
        await openSection(dialog, 'general');
        await expect(title).toHaveText(/General|عام/);
        expect(await dialog.locator('.settings-scroll').evaluate((el) => el.scrollTop)).toBe(0);
    });
}

/** Starts with digits, like a real Hugging Face org: unisolated, an Arabic line moves them to its end. */
const UNLISTED_ID = '01-ai/no-such-model-violet-otter';
const CUSTOM_TITLE = { ar: 'معرّف نموذج مخصص', en: 'Custom model ID' };
const CUSTOM_NOTE = {
    ar: { unlisted: 'لا يُدرج', unchecked: 'تعذّر على GAIA التحقق' },
    en: { unlisted: "doesn't list", unchecked: "couldn't check this ID" },
};

for (const locale of ['ar', 'en'] as const) {
    for (const checked of [true, false]) {
        const state = checked ? 'unlisted' : 'unchecked';
        test(`a saved custom model the server ${checked ? 'does not list' : 'could not check'} gets a note (${locale})`, async ({ page }) => {
            await open(page, '', locale, (p) => p.route((url) => url.pathname === '/api/settings', (route) => {
                if (route.request().method() !== 'PUT') return route.fallback();
                return route.fulfill({ json: {
                    custom_model: UNLISTED_ID, context_size: null, agent_mode: 'goal_driven', dynamic_tools: false, dynamic_tools_locked: false,
                    model_status: { found: false, downloaded: false, loaded: false, checked },
                    network_policy: 'cloud_allowed', flagship_agent: 'gaiacpp', gaiacpp_available: true,
                } });
            }));
            await page.getByRole('button', { name: /Settings/ }).first().click();
            const dialog = page.getByRole('dialog');
            await openSection(dialog, 'advanced');
            const section = dialog.locator('details.settings-disclosure', { has: page.locator('summary', { hasText: CUSTOM_TITLE[locale] }) });
            await section.locator('summary').first().scrollIntoViewIfNeeded();
            await section.locator('summary').first().click();
            const input = section.locator('input.model-input');
            await input.fill(UNLISTED_ID);
            await input.press('Enter');

            const note = section.locator('.model-warning[role="status"]');
            await expect(note).toContainText(CUSTOM_NOTE[locale][state]);
            await note.scrollIntoViewIfNeeded();
            await shot(page, `custom-model-${state}-${locale}`);
            if (checked) {
                // The ID is its own bidi island in the Arabic sentence, under the section title and in the box.
                await expect(note).toContainText(UNLISTED_ID);
                if (locale === 'ar') expect(await note.textContent()).toContain(`⁨${UNLISTED_ID}⁩`);
                expect(await section.locator('.settings-disclosure-hint').textContent()).toBe(`⁦${UNLISTED_ID}⁩`);
                expect(await input.evaluate((el) => getComputedStyle(el).direction)).toBe('ltr');
            } else {
                await expect(note).not.toContainText(UNLISTED_ID);
            }
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.model-warning')).toEqual([]);
        });
    }
}

/** Text left in English in the Arabic UI, outside names, numbers and the English gloss. */
const leftoverEnglish = (root: Page) =>
    root.locator('.setup').evaluate((setup) => {
        const left: string[] = [];
        const walker = document.createTreeWalker(setup, NodeFilter.SHOW_TEXT);
        for (let node = walker.nextNode(); node; node = walker.nextNode()) {
            const parent = node.parentElement!;
            const text = node.textContent?.trim() ?? '';
            if (!/[A-Za-z]{3,}/.test(text) || /[؀-ۿ]/.test(text)) continue;
            if (parent.closest('bdi, .i18n-gloss, pre, code, [dir="ltr"], .setup-result-error')) continue;
            if (parent.checkVisibility()) left.push(text);
        }
        return left;
    });


/** Saves what a test sees when GAIA_VISUAL_SHOTS names a folder, so a person can read it. */
// Sends a message whose reply is a shell command still running, having printed `lines`.
async function runCommandPrinting(page: Page, locale: string, lines: string[]): Promise<void> {
    await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
        await p.addInitScript((shown) => {
            const realFetch = window.fetch.bind(window);
            window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
                const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
                if (!url.includes('/api/chat/send')) return realFetch(input, init);
                const send = (e: object) => new TextEncoder().encode(`data: ${JSON.stringify(e)}\n\n`);
                const body = new ReadableStream<Uint8Array>({
                    start(controller) {
                        controller.enqueue(send({ type: 'tool_start', tool: 'run_shell_command', detail: '', narration: 'Running command: ./build.sh' }));
                        controller.enqueue(send({ type: 'status', phase: 'command_output', message: shown[shown.length - 1], lines: shown }));
                    },
                });
                return new Response(body, { status: 200, headers: { 'content-type': 'text/event-stream' } });
            };
        }, lines);
    });
    const box = page.getByRole('textbox').first();
    await box.fill('Build it');
    await box.press('Enter');
}

// Two commands Auto checks and lets run; `window.__send` plays the turn one event at a time.
async function runAutoCheckedCommand(page: Page, theme: 'light' | 'dark'): Promise<(events: object[]) => Promise<void>> {
    await open(page, `#${ANSWER_SESSION}`, 'en', async (p) => {
        await p.addInitScript(() => {
            const realFetch = window.fetch.bind(window);
            window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
                const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
                if (!url.includes('/api/chat/send')) return realFetch(input, init);
                const body = new ReadableStream<Uint8Array>({
                    start(controller) {
                        (window as unknown as { __send: (e: object) => void }).__send = (e) =>
                            controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(e)}\n\n`));
                    },
                });
                return new Response(body, { status: 200, headers: { 'content-type': 'text/event-stream' } });
            };
        });
    }, theme);
    const box = page.getByRole('textbox').first();
    await box.fill("What's using the most space on this PC?");
    await box.press('Enter');
    await page.waitForFunction(() => '__send' in window);
    return (events) => page.evaluate((list) => {
        for (const e of list) (window as unknown as { __send: (e: object) => void }).__send(e);
    }, events);
}

for (const theme of ['light', 'dark'] as const) {
    test(`the live line leaves "Checking whether this needs your OK" once Auto decides (${theme})`, async ({ page }) => {
        const send = await runAutoCheckedCommand(page, theme);
        const checking = page.getByText('Checking whether this needs your OK');
        for (const [n, narration] of ['Checking folder sizes', 'Listing files in Downloads'].entries()) {
            await send([
                { type: 'tool_start', tool: 'run_shell_command', detail: '', narration },
                { type: 'status', status: 'working', phase: 'auto_check', message: 'Checking whether this needs your OK…' },
            ]);
            await expect(checking.first()).toBeVisible();
            await send([
                { type: 'status', status: 'working', phase: 'auto_checked', message: narration },
                { type: 'status', status: 'warning', message: `Auto mode is on, so GAIA didn't ask first. ${narration}` },
            ]);
            await expect(checking).toHaveCount(0);
            await expect(page.getByText(narration).first()).toBeVisible();
            await shot(page, `auto-checked-${n + 1}-${theme}`);
            await send([{ type: 'tool_result', success: true, summary: 'ok' }]);
        }
    });
}

async function shot(page: Page, name: string): Promise<void> {
    await expectNoFixtureGap(page);
    const dir = process.env.GAIA_VISUAL_SHOTS;
    if (dir) await page.screenshot({ path: `${dir}/${name}.png` });
}

interface ModelPageOptions {
    models?: unknown[];
    status?: unknown;
    theme?: 'light' | 'dark';
    fireworks?: Record<string, unknown>;
    localOnly?: boolean;
    agent?: AgentProgramsAnswers;
    before?: BeforeOpen;
    /** Settings › Models (the agent, the model in use, its context and thinking) or Model provider. */
    section?: 'agent' | 'model';
}

async function openModelPage(page: Page, locale: string, { models = MODEL_LIST, status, theme = 'light', fireworks, localOnly = false, agent, before, section = 'model' }: ModelPageOptions = {}): Promise<void> {
    await open(page, '', locale, async (p) => {
        await withModelPage(p, models, SETUP_PLAN, status, fireworks, localOnly);
        if (agent) await withAgentPrograms(p, agent);
        await before?.(p);
    }, theme);
    await showSidebar(page);
    await page.getByRole('button', { name: /Settings/ }).first().click();
    await openSection(page.getByRole('dialog'), section);
    await expect(page.locator(section === 'agent' ? '.model-in-use-name' : '.run-mode-card').first()).toBeVisible();
}

const scrollPane = (page: Page, to: 'top' | 'bottom') =>
    page.locator('.settings-scroll').evaluate((el, at) => { el.scrollTop = at === 'top' ? 0 : el.scrollHeight; }, to);

const groups = (page: Page) => page.locator('.settings-card .settings-disclosure');

for (const locale of ['ar', 'en']) {
    test.describe(`settings model page (${locale})`, () => {

        for (const [gaiacpp, width] of [['installed', 1440], ['unavailable', 390]] as const) {
            test(`only gaiacpp is shown even with a legacy listing (${gaiacpp}, ${width}px)`, async ({ page }) => {
                await page.setViewportSize({ width, height: 844 });
                await openModelPage(page, locale, { agent: { gaiacpp, current: 'gaiapy' }, section: 'agent' });
                const agent = page.locator('.agent-choice');
                await expect(agent.locator('.agent-choice-item')).toHaveCount(1);
                await expect(agent.locator('.agent-choice-name')).toHaveText('gaiacpp');
                await expect(agent.getByRole('radio')).toHaveCount(0);
                await expect(agent.getByRole('button')).toHaveCount(0);
                await expect(agent.locator('.agent-choice-why')).toHaveCount(gaiacpp === 'unavailable' ? 1 : 0);
                await expect(agent).not.toContainText(/gaiapy|Full-featured/);
                if (gaiacpp === 'unavailable') {
                    const reason = await agent.locator('.agent-choice-why').innerText();
                    expect(reason.match(/Update GAIA/g)).toHaveLength(1);
                    if (locale === 'ar') expect(reason.match(/هذا الإصدار/g)).toHaveLength(1);
                }
                await shot(page, `model-${locale}-agent-${gaiacpp}-${width}`);
                expect(await audit(page)).toEqual([]);
            });
        }

        test('gaiacpp not on this PC: a Download button on its row, and Download shows a bar', async ({ page }) => {
            await openModelPage(page, locale, { agent: { gaiacpp: 'downloadable', poll: AGENT_DOWNLOADING }, section: 'agent' });
            const agent = page.locator('.agent-choice');
            const button = agent.locator('.agent-choice-download');
            await expect(button).toBeVisible();
            // The button stays inside its row, clear of the row's text.
            const [row, btn, what] = await Promise.all([
                agent.locator('.agent-choice-item').boundingBox(),
                button.boundingBox(),
                agent.locator('.agent-choice-item .agent-choice-what').boundingBox(),
            ]);
            expect(btn!.x).toBeGreaterThanOrEqual(row!.x);
            expect(btn!.x + btn!.width).toBeLessThanOrEqual(row!.x + row!.width);
            expect(btn!.x >= what!.x + what!.width || btn!.x + btn!.width <= what!.x).toBe(true);
            await shot(page, `model-${locale}-agent-download-button`);
            expect(await audit(page)).toEqual([]);

            await button.click();
            await expect(agent.getByRole('progressbar', { name: /gaiacpp/ })).toHaveAttribute('aria-valuenow', '40');
            await expect(agent.getByRole('radio')).toHaveCount(0);
            // The bar replaces the button; a dimmed button once slid out of its row here.
            await expect(button).toHaveCount(0);
            await shot(page, `model-${locale}-agent-downloading`);
            expect(await audit(page)).toEqual([]);
        });

        test('a gaiacpp from another GAIA release is marked out of date, with Update on its row', async ({ page }) => {
            await openModelPage(page, locale, { agent: { gaiacpp: 'outdated', poll: AGENT_DOWNLOADING }, section: 'agent' });
            const agent = page.locator('.agent-choice');
            const row = agent.locator('.agent-choice-item');
            const note = agent.locator('.agent-choice-why');
            await expect(note).toBeVisible();
            await expect(note).toContainText('0.27.0-rc.8');
            await expect(note).toContainText('0.27.0-rc.10');
            const button = agent.locator('.agent-choice-download');
            await expect(button).toBeVisible();
            // The button stays inside its row, clear of the row's text and tags.
            const [rowBox, btn] = await Promise.all([row.boundingBox(), button.boundingBox()]);
            expect(btn!.x).toBeGreaterThanOrEqual(rowBox!.x);
            expect(btn!.x + btn!.width).toBeLessThanOrEqual(rowBox!.x + rowBox!.width);
            for (const part of await row.locator('.agent-choice-what, .setup-choice-tag').all()) {
                const box = (await part.boundingBox())!;
                expect(btn!.x >= box.x + box.width || btn!.x + btn!.width <= box.x, 'Update overlaps the row').toBe(true);
            }
            expect(rowBox!.height).toBeLessThan(48);
            await shot(page, `model-${locale}-agent-outdated`);
            expect(await audit(page)).toEqual([]);

            await button.click();
            await expect(agent.getByRole('progressbar', { name: /gaiacpp/ })).toHaveAttribute('aria-valuenow', '40');
            await expect(button).toHaveCount(0);
            // Updating never switches the agent in use.
            await expect(agent.getByRole('radio')).toHaveCount(0);
            await shot(page, `model-${locale}-agent-updating`);
            expect(await audit(page)).toEqual([]);
        });

        test('a failed gaiacpp download says so in the card, with Retry', async ({ page }) => {
            await openModelPage(page, locale, { agent: { gaiacpp: 'downloadable', download: AGENT_DOWNLOADING, poll: AGENT_DOWNLOAD_FAILED }, section: 'agent' });
            const failed = page.locator('.agent-choice .dl-fail');
            await expect(failed).toBeVisible();
            await expect(failed.getByRole('button')).toBeVisible();
            await shot(page, `model-${locale}-agent-download-failed`);
            expect(await audit(page)).toEqual([]);
        });

        test('an older server keeps thinking usable through a failed retry and recovery', async ({ page }) => {
            const requests: string[] = [];
            await openModelPage(page, locale, {
                section: 'agent',
                before: p => p.route(url => url.pathname === '/api/providers/local/thinking', route => {
                    requests.push(route.request().method());
                    if (requests.length === 2) return route.fulfill({ status: 503, json: { detail: 'Connection refused' } });
                    return route.fulfill({ json: {
                        ...MODEL_THINKING, chosen: 'low', sampling: requests.length === 1 ? undefined : {},
                    } });
                }),
            });
            const level = page.locator('#thinking-level');
            const retry = page.locator('.model-in-use [role="status"] button.link-btn');
            await expect(level).toHaveValue('low');
            await expect(page.locator('.model-sampling')).toHaveCount(0);
            await retry.scrollIntoViewIfNeeded();
            await shot(page, `model-${locale}-sampling-unavailable`);
            expect(await audit(page)).toEqual([]);
            await retry.click();
            await expect(page.locator('.model-in-use [role="alert"]')).toBeVisible();
            await expect(level).toHaveValue('low');
            await expect(level).toBeEnabled();
            await retry.click();
            await expect(page.locator('.model-sampling input')).toHaveCount(5);
            await expect(level).toHaveValue('low');
            await expect(retry).toHaveCount(0);
            expect(requests).toEqual(['GET', 'GET', 'GET']);
        });

        test('Settings › Models shows the model in use with its context and thinking controls in view', async ({ page }) => {
            await openModelPage(page, locale, { section: 'agent' });
            await expect(page.locator('#ctx-size')).toBeVisible();
            await expect(page.locator('#thinking-level')).toBeVisible();
            await expect(page.locator('.model-sampling input')).toHaveCount(5);
            await page.locator('#sampling-temperature').fill('0');
            await expect(page.locator('.model-sampling .btn-primary')).toBeEnabled();
            await scrollPane(page, 'top');
            const pane = await page.locator('.settings-scroll').boundingBox();
            const context = await page.locator('#ctx-size').boundingBox();
            expect(context!.y + context!.height).toBeLessThan(pane!.y + pane!.height);
            await shot(page, `model-${locale}-top`);
            expect(await audit(page)).toEqual([]);
        });

        test('long list, every group and detail open', async ({ page }) => {
            await openModelPage(page, locale);
            await expect.poll(() => groups(page).evaluateAll((els) => els.filter((el) => !(el as HTMLDetailsElement).open).length))
                .toBeGreaterThan(0);
            // Open again until it shows: a group that renders late is still closed after one pass.
            await expect(async () => {
                await page.locator('.settings-disclosure:not([open]) > summary').evaluateAll((els) => els.forEach((el) => (el as HTMLElement).click()));
                await page.locator('.settings-more:not([open]) > summary').evaluateAll((els) => els.forEach((el) => (el as HTMLElement).click()));
                await expect(page.getByText('needs 180 GB of memory', { exact: false }).first()).toBeVisible({ timeout: 1_000 });
            }).toPass({ timeout: 15_000 });
            // A model that fits but squeezes other apps says so instead of "Fits this PC".
            await expect(page.locator('.model-badge.is-tight')).toHaveCount(1);
            await page.locator('.model-badge.is-tight').scrollIntoViewIfNeeded();
            await shot(page, `model-${locale}-tight`);
            // A size inside a sentence stays whole only inside its own bidi isolate.
            if (locale === 'ar') await expect(page.locator('.model-row-meta', { hasText: 'tok/s' }).first()).toContainText('\u206841 tok/s\u2069');
            await shot(page, `model-${locale}-long`);
            await scrollPane(page, 'bottom');
            await shot(page, `model-${locale}-long-end`);
            expect(await audit(page)).toEqual([]);
        });

        test('nothing downloaded yet: the download group starts open', async ({ page }) => {
            const none = MODEL_LIST.map((m) => ({ ...m, downloaded: false, state: 'not_downloaded' }));
            await openModelPage(page, locale, { models: none });
            await expect(page.locator('.model-row').first()).toBeVisible();
            await shot(page, `model-${locale}-none-downloaded`);
            expect(await audit(page)).toEqual([]);
        });

        test('an empty list says so', async ({ page }) => {
            await openModelPage(page, locale, { models: [] });
            await expect(page.locator('.settings-card .settings-field > .settings-hint').first()).toBeVisible();
            await shot(page, `model-${locale}-empty`);
            expect(await audit(page)).toEqual([]);
        });

        test('downloading: the group opens and the row shows progress', async ({ page }) => {
            const running = MODEL_LIST.map((m, i) => (i === 4
                ? { ...m, download_progress: { state: 'downloading', percent: 38, bytes_done: 1.1e9, bytes_total: 3e9 } } : m));
            await openModelPage(page, locale, { models: running });
            await expect(page.locator('.model-row progress')).toBeVisible();
            await page.locator('.model-row progress').scrollIntoViewIfNeeded();
            await shot(page, `model-${locale}-downloading`);
            expect(await audit(page)).toEqual([]);
        });

        test('setup downloads sit above the list, one row failed', async ({ page }) => {
            await openModelPage(page, locale, { status: SETUP_RUNNING });
            const downloads = page.locator('.models-downloads-slot');
            await expect(downloads.locator('.dl-row.is-failed')).toBeVisible();
            const [slot, first] = await Promise.all([downloads.boundingBox(), groups(page).first().boundingBox()]);
            expect(slot!.y).toBeLessThan(first!.y);
            await downloads.scrollIntoViewIfNeeded();
            await shot(page, `model-${locale}-setup-downloads`);
            expect(await audit(page)).toEqual([]);
        });

        test('a failed link check lists each line', async ({ page }) => {
            await openModelPage(page, locale);
            const add = page.locator('.settings-disclosure', { has: page.locator('#custom-model-url') });
            await add.locator('summary').click();
            await page.locator('#custom-model-url').fill('https://huggingface.co/unsloth/flint-GGUF');
            await add.locator('button[type="submit"]').click();
            await expect(add.locator('.custom-model-checks li.is-failed')).toBeVisible();
            await add.locator('.custom-model-checks li.is-failed').scrollIntoViewIfNeeded();
            await shot(page, `model-${locale}-failed-check`);
            expect(await audit(page)).toEqual([]);
        });

        test('the cloud tab lists its models under the run modes, Local still in use', async ({ page }) => {
            await openModelPage(page, locale);
            await page.getByRole('radio', { name: /Fireworks AI/ }).click();
            await expect(page.locator('.settings-card .model-row').first()).toBeVisible();
            await expect(page.locator('.run-mode-card').first()).toHaveClass(/is-active/);
            await shot(page, `model-${locale}-cloud`);
            expect(await audit(page)).toEqual([]);
        });

        test('an environment key that is not connected says why there are no models', async ({ page }) => {
            await openModelPage(page, locale, { fireworks: { key_source: 'environment', key_from_gaia_env: true, key_hint: null, models_discovered: false } });
            await page.getByRole('radio', { name: /Fireworks AI/ }).click();
            await expect(page.locator('.settings-key-masked')).toBeVisible();
            await expect(page.locator('.settings-key-status.settings-error')).toBeVisible();
            await shot(page, `model-${locale}-cloud-env-key-not-connected`);
            expect(await audit(page)).toEqual([]);
        });

        test('a closed key store prompt reads as locked, with Try again', async ({ page }) => {
            const message = 'The OS credential store is locked: its unlock prompt was closed (Prompt dismissed).';
            await openModelPage(page, locale, { fireworks: { key_source: null, key_hint: null, models_discovered: false, key_state: 'store_locked', key_message: message } });
            await page.getByRole('radio', { name: /Fireworks AI/ }).click();
            await expect(page.getByRole('button', { name: locale === 'ar' ? 'حاول مرة أخرى' : 'Try again' })).toBeVisible();
            await expect(page.getByText(message)).toBeHidden();
            await shot(page, `model-${locale}-cloud-key-store-locked`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.settings-hint[role="status"]')).toEqual([]);
        });

        test('dark theme', async ({ page }) => {
            await openModelPage(page, locale, { theme: 'dark' });
            await shot(page, `model-${locale}-dark`);
            expect(await audit(page)).toEqual([]);
        });

        test('phone width', async ({ page }) => {
            await page.setViewportSize({ width: 390, height: 844 });
            await openModelPage(page, locale);
            await shot(page, `model-${locale}-phone`);
            await scrollPane(page, 'bottom');
            await shot(page, `model-${locale}-phone-end`);
            expect(await audit(page)).toEqual([]);
        });
    });
}

for (const locale of ['ar', 'en']) {
    test(`Local only privacy control (${locale})`, async ({ page }) => {
        await open(page, '', locale, (p) => withSettingsPanes(p, {
            networkPolicy: 'cloud_allowed',
            policyNotices: [{ code: 'users_server_keeps_keys', severity: 'info', url: 'http://127.0.0.1:13305' }],
        }));
        await page.getByRole('button', { name: /Settings/ }).first().click();
        const dialog = page.getByRole('dialog');
        await openSection(dialog, 'privacy');
        const toggle = page.locator('[data-settings-target="local-only"]');
        await expect(toggle).toHaveRole('switch');
        await expect(toggle).not.toBeChecked();
        // Drawn as a slider like every other Settings switch, not the bare word "Off" (#7404).
        const track = page.locator('.toggle-switch', { has: toggle }).locator('.toggle-track');
        const box = await track.boundingBox();
        expect(box && box.width >= 24 && box.height >= 14).toBe(true);
        await shot(page, `privacy-local-only-${locale}-off`);
        await track.click();
        await expect(toggle).toBeChecked();
        await expect(page.locator('.settings-ok[role="status"]')).toBeVisible();
        await shot(page, `privacy-local-only-${locale}-on-notice`);
        expect(await audit(page)).toEqual([]);
    });

    // A down model server showed the raw connection error under the switch.
    test(`Local only with the model server not answering (${locale})`, async ({ page }) => {
        await open(page, '', locale, (p) => withSettingsPanes(p, {
            networkPolicy: 'cloud_allowed',
            policyNotices: [
                {
                    code: 'saved_models_not_checked', severity: 'warning', cause: 'model_server_down', models: ['collection.router'],
                    reason: "couldn't check whether collection.router is a cloud model: Request failed: HTTPConnectionPool(host='127.0.0.1', port=59999): Max retries exceeded [WinError 10061]",
                },
                { code: 'users_server_keeps_keys', severity: 'info', url: 'http://127.0.0.1:59999' },
            ],
        }));
        await page.getByRole('button', { name: /Settings/ }).first().click();
        await openSection(page.getByRole('dialog'), 'privacy');
        await page.locator('[data-settings-target="local-only"] + .toggle-track').click();
        const notice = page.locator('.settings-error[role="alert"]');
        await expect(notice).toBeVisible();
        await expect(notice).not.toContainText('HTTPConnectionPool');
        await expect(notice).not.toContainText('WinError');
        await shot(page, `privacy-local-only-${locale}-server-down`);
        expect(await audit(page)).toEqual([]);
    });

    // The user's own server down: "Local only is on" said twice, around a quoted exception (#9583).
    test(`Local only with the user's own model server down (${locale})`, async ({ page }) => {
        await open(page, '', locale, (p) => withSettingsPanes(p, {
            networkPolicy: 'cloud_allowed',
            policyNotices: [
                { code: 'users_server_keeps_keys', severity: 'info', url: 'http://127.0.0.1:59999' },
                {
                    code: 'saved_models_not_checked', severity: 'warning', cause: 'model_server_down',
                    reason: "the local model could not be picked: The local model server is not reachable at http://127.0.0.1:59999/api/v1. GAIA doesn't run this model server, so it can't start it. Start it the way you usually do, then try again.",
                },
            ],
        }));
        await page.getByRole('button', { name: /Settings/ }).first().click();
        await openSection(page.getByRole('dialog'), 'privacy');
        await page.locator('[data-settings-target="local-only"] + .toggle-track').click();
        const notice = page.locator('.settings-error[role="alert"]');
        await expect(notice).toBeVisible();
        await expect(notice).not.toContainText('not reachable');
        await shot(page, `privacy-local-only-${locale}-own-server-down`);
        expect(await audit(page)).toEqual([]);
        const more = page.locator('[data-settings-target="local-only"]').locator('xpath=ancestor::section').locator('details.settings-more');
        await more.locator('summary').click();
        await expect(more.locator('.settings-notice-raw')).toBeVisible();
        await expect(more.locator('.settings-notice-raw')).toContainText('not reachable');
        await shot(page, `privacy-local-only-${locale}-own-server-down-details`);
        expect(await audit(page)).toEqual([]);
    });

    test(`Delete all chats asks in a dialog (${locale})`, async ({ page }) => {
        await open(page, '', locale, withSettingsPanes);
        await page.getByRole('button', { name: /Settings/ }).first().click();
        await openSection(page.getByRole('dialog'), 'privacy');
        await scrollPane(page, 'bottom');
        await page.locator('.settings-pane .btn-danger').click();
        const ask = page.getByRole('alertdialog');
        await expect(ask).toBeVisible();
        // The safe choice starts focused, so Enter never deletes (#7405).
        await expect(ask.locator('.btn-secondary')).toBeFocused();
        await shot(page, `privacy-delete-all-${locale}`);
        expect(await audit(page)).toEqual([]);
    });

    test(`Delete all chats leaves its result in view (${locale})`, async ({ page }) => {
        await open(page, '', locale, async (p) => {
            await withSettingsPanes(p);
            await p.route(
                (url) => url.pathname.startsWith('/api/sessions/') && url.pathname.split('/').length === 4,
                (route) => (route.request().method() === 'DELETE' ? route.fulfill({ json: {} }) : route.fallback()),
            );
        });
        await page.getByRole('button', { name: /Settings/ }).first().click();
        await openSection(page.getByRole('dialog'), 'privacy');
        await scrollPane(page, 'bottom');
        await page.locator('.settings-pane .btn-danger').click();
        const ask = page.getByRole('alertdialog');
        await expect(ask).toBeVisible();
        await ask.locator('.btn-danger').click();
        const done = page.locator('.settings-pane [role="status"]');
        await expect(done).toBeVisible();
        // Focus lands on the result where the eye is, not back on the disabled button (#7713).
        await expect(done).toBeFocused();
        await shot(page, `privacy-deleted-${locale}`);
        expect(await audit(page)).toEqual([]);
    });

    test(`a skills search that matches nothing says so (${locale})`, async ({ page }) => {
        await open(page, '', locale, withSettingsPanes);
        await page.getByRole('button', { name: /Settings/ }).first().click();
        await openSection(page.getByRole('dialog'), 'skills');
        const search = page.locator('.settings-pane input[type="search"]');
        await search.fill('zzzz');
        // Not a blank pane (#7410).
        await expect(page.locator('.settings-pane [role="status"]')).toBeVisible();
        await expect(page.locator('.settings-pane .link-btn')).toBeVisible();
        await shot(page, `skills-search-none-${locale}`);
        expect(await audit(page)).toEqual([]);
    });

    test(`Mobile access without ngrok (${locale})`, async ({ page }) => {
        const missing = { active: false, url: null, token: null, startedAt: null, reason: 'ngrok_not_installed', installCommands: ['choco install ngrok'], error: 'ngrok is not installed. Install it from https://ngrok.com/download or run:\n    choco install ngrok' };
        await open(page, '', locale, (p) => p.route('**/api/tunnel/start', (route) => route.fulfill({ json: missing })));
        await page.locator('.sb-icon-btn').filter({ has: page.locator('.lucide-smartphone') }).click();
        const dialog = page.locator('.mobile-modal');
        await expect(dialog.locator('.tunnel-setup')).toBeVisible();
        // Desktop text names what is needed and where to get it, never a command to run (#7415).
        await expect(dialog).not.toContainText('choco');
        // The status dot stays a dot; the setup screen's `.setup` class once stretched it into a bar.
        const dot = await dialog.locator('.status-dot').boundingBox();
        expect(dot && dot.width <= 10 && dot.height <= 10).toBe(true);
        await shot(page, `mobile-access-ngrok-missing-${locale}`);
        expect(await audit(page)).toEqual([]);
    });

    test(`Mobile access with the tunnel on (${locale})`, async ({ page }) => {
        const active = { active: true, url: 'https://quiet-otter.ngrok.app', token: 'a1b2c3d4-0000-4000-8000-00000000beef', startedAt: NOW.toISOString(), error: null, reason: null, installCommands: [], device: null };
        await open(page, '', locale, async (p) => {
            await p.route('**/api/tunnel/start', (route) => route.fulfill({ json: active }));
            await p.route('**/api/tunnel/status', (route) => route.fulfill({ json: active }));
        });
        await page.locator('.sb-icon-btn').filter({ has: page.locator('.lucide-smartphone') }).click();
        const dialog = page.locator('.mobile-modal');
        await expect(dialog.locator('.tunnel-url-area')).toBeVisible();
        // ngrok is a third party; the dialog must not promise the data stays secure.
        await expect(dialog).toContainText('ngrok');
        await expect(dialog).not.toContainText('stays secure');
        await shot(page, `mobile-access-active-${locale}`);
        expect(await audit(page)).toEqual([]);
    });

    test(`a Setup row lands on its setting, with a way back (${locale})`, async ({ page }) => {
        await open(page, '', locale, async (p) => {
            await withModelPage(p, MODEL_LIST, SETUP_PLAN);
            await p.route('**/api/onboarding/preflight', (route) => route.fulfill({ json: { gpu_name: 'Radeon 8060S', npu_detected: true, ram_gb: 128 } }));
        });
        await page.getByRole('button', { name: /Settings/ }).first().click();
        const dialog = page.getByRole('dialog');
        await openSection(dialog, 'setup');
        await dialog.locator('.settings-setup-row').filter({ hasText: /Context window|نافذة السياق/ }).click();
        // The setting itself, not the top of the Model tab (#7403).
        await expect(page.locator('#ctx-size')).toBeFocused();
        await expect(page.locator('#ctx-size')).toBeInViewport();
        const back = dialog.locator('.settings-back');
        await expect(back).toBeVisible();
        // Nothing drawn over it: a sticky tab title once covered the link (#7699).
        const link = await back.boundingBox();
        if (!link) throw new Error('the Back link did not lay out');
        expect(await page.evaluate(([x, y]) => !!document.elementFromPoint(x, y)?.closest('.settings-back'),
            [link.x + link.width / 2, link.y + link.height / 2])).toBe(true);
        await shot(page, `setup-row-jump-${locale}`);
        expect(await audit(page)).toEqual([]);
        // The pinned tab title must not paint over the button.
        await dialog.locator('.settings-scroll').evaluate((el) => { el.scrollTop = 0; });
        const backBox = await back.boundingBox();
        const backOnTop = await page.evaluate(([x, y]) => !!document.elementFromPoint(x, y)?.closest('.settings-back'),
            [backBox!.x + backBox!.width / 2, backBox!.y + backBox!.height / 2]);
        expect(backOnTop, 'the tab title covers the Back button').toBe(true);
        await shot(page, `setup-row-jump-${locale}-top`);
        await back.click();
        await expect(dialog.locator('[data-pane="setup"]')).toBeVisible();
        // Setup is itself one step below Models.
        await back.click();
        await expect(dialog.locator('[data-section="agent"]')).toHaveAttribute('aria-current', 'page');
        await expect(back).toHaveCount(0);
    });

    test(`GPU memory row lands on it after a slow model list (${locale})`, async ({ page }) => {
        // Enough downloaded models that the list runs well past the view.
        const many = [...MODEL_LIST, ...Array.from({ length: 12 }, (_, i) => ({ ...(MODEL_LIST[1] as object), id: `Extra-${i}-GGUF`, display_name: `Extra ${i}`, downloaded: true, state: 'idle' }))];
        await open(page, '', locale, async (p) => {
            await withModelPage(p, many, SETUP_PLAN);
            await p.route('**/api/gpu-memory', (route) => route.fulfill({ json: SETUP_GPU }));
            await p.route('**/api/onboarding/preflight', (route) => route.fulfill({ json: { gpu_name: 'Radeon 8060S', npu_detected: true, ram_gb: 128 } }));
            // A busy model server lists its models after GPU memory has drawn.
            await p.route('**/api/providers/local/models', async (route) => {
                await new Promise((done) => setTimeout(done, 6500));
                await route.fallback();
            });
        });
        await page.getByRole('button', { name: /Settings/ }).first().click();
        const dialog = page.getByRole('dialog');
        await openSection(dialog, 'setup');
        await dialog.locator('.settings-setup-row').filter({ hasText: /GPU memory|ذاكرة GPU/ }).click();
        const summary = dialog.locator('summary').filter({ has: page.locator('#settings-gpu-title') });
        await expect(summary).toBeFocused();
        await expect(dialog.locator('[data-settings-target="models-on-pc"] .model-list')).toHaveCount(1, { timeout: 10_000 });
        await page.waitForTimeout(300);
        // Focused and in view, not focused somewhere below the list that arrived above it.
        expect(await summary.evaluate((el) => {
            const view = el.closest('.settings-scroll')!.getBoundingClientRect();
            const box = el.getBoundingClientRect();
            return box.top >= view.top && box.bottom <= view.bottom;
        })).toBe(true);
        await shot(page, `setup-row-gpu-memory-${locale}`);
    });

    test(`Local only blocks cloud model picker (${locale})`, async ({ page }) => {
        await openModelPage(page, locale, { localOnly: true });
        const cloud = page.getByRole('radio', { name: /Fireworks AI/ });
        await expect(cloud).toBeDisabled();
        await shot(page, `model-${locale}-local-only-blocked`);
        expect(await audit(page)).toEqual([]);
    });

    for (const section of ['general', 'features', 'permissions', 'skills', 'memory', 'notifications', 'privacy', 'advanced', 'developer', 'about'] as const) {
        test(`settings ${section} pane (${locale})`, async ({ page }) => {
            await open(page, '', locale, withSettingsPanes);
            await page.getByRole('button', { name: /Settings/ }).first().click();
            await openSection(page.getByRole('dialog'), section);
            await expect(page.locator(PAGE_TITLE)).toBeVisible();
            await expect(page.locator('.loading-text, .spin')).toHaveCount(0);
            if (section === 'features') await expect(page.locator('[data-link="settings.section.browser"]')).toHaveCount(0);
            if (section === 'notifications') {
                await expect(page.locator('#alert-finished')).toBeVisible();
                await expect(page.locator('#keep-awake-title, #battery-floor')).toHaveCount(0);
            }
            await shot(page, `pane-${section}-${locale}`);
            expect(await audit(page)).toEqual([]);

            await page.locator('.settings-disclosure:not([open]) > summary, .settings-more:not([open]) > summary').evaluateAll((els) => els.forEach((el) => (el as HTMLElement).click()));
            await scrollPane(page, 'bottom');
            await shot(page, `pane-${section}-${locale}-open`);
            expect(await audit(page)).toEqual([]);
        });
    }
}

test('Revoke all offers Undo in its chat, in view and clickable (en, dark)', async ({ page }) => {
    await open(page, '', 'en', async (p) => {
        await withSettingsPanes(p);
        await p.route(`**/api/chat/permissions/${ANSWER_SESSION}/grants`, (route) =>
            route.fulfill({ json: { session_id: ANSWER_SESSION, mode: 'full_access', grants: [] } }));
    }, 'dark');
    await page.getByRole('button', { name: /Settings/ }).first().click();
    await openSection(page.getByRole('dialog'), 'permissions');
    await page.locator('.permission-chat').first().getByRole('button', { name: 'Revoke all in this chat' }).click();
    const bar = page.locator('.permission-chat').first().locator('.undo-bar');
    await expect(bar).toContainText('Removed all of them');
    const box = await bar.boundingBox();
    expect(box && box.y >= 0 && box.y + box.height <= page.viewportSize()!.height).toBe(true);
    const onTop = await bar.locator('.undo-bar-btn').evaluate((el) => {
        const r = el.getBoundingClientRect();
        return el.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2));
    });
    expect(onTop).toBe(true);
    await shot(page, 'revoke-all-undo-en-dark');
});

// Settings › Advanced: one GPU row per card, memory only beside the one it was read for.
for (const locale of ['ar', 'en']) {
    test(`settings advanced lists every GPU (${locale})`, async ({ page }) => {
        await open(page, '', locale, withSettingsPanes);
        await page.getByRole('button', { name: /Settings/ }).first().click();
        await openSection(page.getByRole('dialog'), 'advanced');
        await page.locator('.settings-more > summary').first().click();
        const gpus = page.locator('.status-row').filter({ hasText: /^GPU/ });
        await expect(gpus).toHaveCount(2);
        await expect(gpus.nth(0)).toContainText('AMD Radeon RX 7900 XTX (24.0 GB)');
        await expect(gpus.nth(1)).toHaveText(/AMD Radeon 8060S$/);
        await gpus.nth(1).scrollIntoViewIfNeeded();
        await shot(page, `pane-advanced-${locale}-gpus`);
        expect(await audit(page)).toEqual([]);
    });
}

// Settings › Safety and privacy › Delete old chats: on, then saved with chats deleted.
for (const locale of ['ar', 'en']) {
    test(`old-chat deletion (${locale})`, async ({ page }) => {
        await open(page, '', locale, withSettingsPanes);
        await page.getByRole('button', { name: /Settings/ }).first().click();
        await openSection(page.getByRole('dialog'), 'privacy');
        const section = page.locator('.settings-disclosure', { has: page.locator('#retention-days') });
        await section.locator('summary').click();
        const days = page.locator('#retention-days');
        await expect(days).toHaveValue('30');
        await expect(page.locator('#retention-enabled')).toBeChecked();
        await shot(page, `privacy-retention-${locale}-on`);
        await days.fill('90');
        await section.locator('.btn-primary').click();
        await expect(section.locator('.settings-ok[role="status"]')).toContainText(locale === 'en' ? 'Deleted 4 chats older than 90 days' : '90');
        await section.locator('.settings-ok').scrollIntoViewIfNeeded();
        await shot(page, `privacy-retention-${locale}-saved`);
        expect(await audit(page)).toEqual([]);
    });
}

// Settings › Abilities: the mode cards, the part switches and their notes, in each state.
async function openFeatures(page: Page, locale: string, view: Record<string, unknown>, put?: { status: number; json: unknown }): Promise<void> {
    await open(page, '', locale, (p) => withHarness(p, view, put));
    await showSidebar(page);
    await page.getByRole('button', { name: /Settings/ }).first().click();
    await openSection(page.getByRole('dialog'), 'features');
    await expect(page.locator('.features-mode').first()).toBeVisible();
}

/** Pill-shaped tags that wrapped: a two-line pill reads as a box, not a tag. */
const wrappedPills = (page: Page): Promise<string[]> => page.locator('.features-tag').evaluateAll((tags) => tags
    .filter((el) => {
        const style = getComputedStyle(el);
        const line = parseFloat(style.lineHeight) || 1.3 * parseFloat(style.fontSize);
        return parseFloat(style.borderTopLeftRadius) >= 99 && el.getBoundingClientRect().height > 1.6 * line;
    })
    .map((el) => el.textContent ?? ''));

/** Sizes ("128 GB") split across two lines: the number and its unit must stay together. */
const brokenSizes = (page: Page): Promise<string[]> => page.locator('.features-pane bdi[dir="ltr"]').evaluateAll((sizes) => sizes
    .filter((el) => /^\d[\d.,]*\s*[KMGT]B$/.test((el.textContent ?? '').trim()))
    .filter((el) => new Set(Array.from(el.getClientRects(), (r) => Math.round(r.top))).size > 1)
    .map((el) => el.textContent ?? ''));

for (const locale of ['ar', 'en']) {
    test.describe(`settings features (${locale})`, () => {
        // The Recommended tag ends on its size, so a narrow card breaks it there first.
        for (const width of [1440, 1024, 390]) {
            test(`a size never splits from its unit on a 128 GB PC at ${width}px`, async ({ page }) => {
                await page.setViewportSize({ width, height: 900 });
                await openFeatures(page, locale, harness('balanced', {}, { recommended: 'full', ram_gb: 128 }));
                await expect(page.locator('.features-tag.is-recommended bdi[dir="ltr"]')).toHaveText('128 GB');
                expect(await brokenSizes(page)).toEqual([]);
                await scrollPane(page, 'bottom');
                expect(await brokenSizes(page)).toEqual([]);
            });
        }

        test('Light picked: what each mode saves, sizes kept whole', async ({ page }) => {
            await openFeatures(page, locale, harness('light'));
            await expect(page.locator('.features-mode[data-mode="light"]')).toHaveAttribute('aria-checked', 'true');
            await expect(page.locator('.features-mode[data-mode="light"] bdi[dir="ltr"]')).toHaveText('2.9 GB');
            await expect(page.locator('.features-mode[data-mode="balanced"] bdi[dir="ltr"]')).toHaveText('1.1 GB');
            await expect(page.locator('.features-customized')).toHaveCount(0);
            await shot(page, `features-${locale}-light`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page)).toEqual([]);
            await scrollPane(page, 'bottom');
            await expect(page.locator('.features-status bdi[dir="ltr"]')).toHaveText('2.9 GB');
            await shot(page, `features-${locale}-light-end`);
            expect(await audit(page)).toEqual([]);
        });

        test('customized on Fast and light: Reset and native features', async ({ page }) => {
            await openFeatures(page, locale, harness('balanced', { media: true, helpers: true }, { harness: 'gaiacpp', saved_mb: 640 }));
            await expect(page.locator('.features-customized button')).toBeVisible();
            // Document search, Pictures and sound, and Helpers all work on the native agent.
            await expect(page.locator('.features-part[data-part="document_search"] .features-part-note')).toHaveCount(0);
            await expect(page.locator('.features-part[data-part="media"] .features-part-note')).toHaveCount(0);
            await expect(page.locator('.features-part[data-part="helpers"] .features-part-note')).toHaveCount(0);
            await shot(page, `features-${locale}-customized`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page)).toEqual([]);
            await scrollPane(page, 'bottom');
            await shot(page, `features-${locale}-customized-end`);
            expect(await audit(page)).toEqual([]);
        });

        test('a chat answering: every control waits and says why', async ({ page }) => {
            await openFeatures(page, locale, harness('full', {}, { busy: true }));
            await expect(page.locator('.features-pane .settings-notice')).toBeVisible();
            for (const radio of await page.getByRole('radio').all()) await expect(radio).toBeDisabled();
            for (const toggle of await page.getByRole('switch').all()) await expect(toggle).toBeDisabled();
            await shot(page, `features-${locale}-busy`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page)).toEqual([]);
        });

        test('a refused change is told in the UI words, never the server sentence', async ({ page }) => {
            await openFeatures(page, locale, harness('full'), {
                status: 409, json: { detail: { status: 'features_chat_busy', message: 'Server sentence that must not show.' } },
            });
            await page.locator('.features-mode[data-mode="light"]').click();
            const alert = page.locator('.features-pane .settings-error[role="alert"]');
            await expect(alert).toBeVisible();
            await expect(alert).not.toContainText('Server sentence');
            // Beside the cards that were clicked, not below the list where it can't be seen.
            expect(await alert.evaluate((el) => el.previousElementSibling?.getAttribute('role'))).toBe('radiogroup');
            await alert.scrollIntoViewIfNeeded();
            await shot(page, `features-${locale}-refused`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page)).toEqual([]);
        });

        test('a change saved but not applied says to restart GAIA, never the server sentence', async ({ page }) => {
            await openFeatures(page, locale, harness('full'), {
                status: 500, json: { detail: { status: 'features_restart_failed', message: 'Server sentence that must not show.' } },
            });
            await page.locator('.features-mode[data-mode="light"]').click();
            const alert = page.locator('.features-pane .settings-error[role="alert"]');
            await expect(alert).toBeVisible();
            await expect(alert).not.toContainText('Server sentence');
            await alert.scrollIntoViewIfNeeded();
            await shot(page, `features-${locale}-restart-failed`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page)).toEqual([]);
        });

        test('Document search with Memory off: turning it off frees the search model, size kept whole', async ({ page }) => {
            await openFeatures(page, locale, harness('balanced', { memory: false }));
            const row = page.locator('.features-part[data-part="document_search"]');
            await expect(row.locator('bdi[dir="ltr"]')).toHaveText('0.8 GB');
            await row.scrollIntoViewIfNeeded();
            await shot(page, `features-${locale}-docs-frees`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page)).toEqual([]);
        });

        test('Document search on Fast and light: the search model can be freed even with Memory on', async ({ page }) => {
            await openFeatures(page, locale, harness('balanced', {}, { harness: 'gaiacpp' }));
            const row = page.locator('.features-part[data-part="document_search"]');
            await expect(row.locator('bdi[dir="ltr"]')).toHaveText('0.8 GB');
            await expect(page.locator('.features-part[data-part="memory"] bdi[dir="ltr"]')).toHaveCount(0);
            await row.scrollIntoViewIfNeeded();
            await shot(page, `features-${locale}-docs-with-memory`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page)).toEqual([]);
        });

        test('at phone width the cards stack and nothing spills', async ({ page }) => {
            await page.setViewportSize({ width: 390, height: 844 });
            await openFeatures(page, locale, harness('balanced', { media: true }, { harness: 'gaiacpp', saved_mb: 640 }));
            // The sidebar drawer waits off screen at this width; judge the settings window.
            const problems = async () => (await audit(page)).filter((p) => /features|settings|scrolls sideways/.test(p));
            expect(await problems()).toEqual([]);
            await shot(page, `features-${locale}-phone`);
            await scrollPane(page, 'bottom');
            await shot(page, `features-${locale}-phone-end`);
            expect(await problems()).toEqual([]);
        });

        test('Memory with memory off under Features points there', async ({ page }) => {
            await open(page, '', locale, (p) => withHarness(p, harness('light')));
            await page.getByRole('button', { name: /Settings/ }).first().click();
            await openSection(page.getByRole('dialog'), 'memory');
            const notice = page.locator('.settings-pane .settings-notice').filter({ has: page.getByRole('button') });
            await expect(notice).toBeVisible();
            // The saved setting still shows; Features is what keeps it from running.
            await expect(page.locator('.settings-pane .toggle-switch input').first()).toBeChecked();
            await expect(page.locator('.settings-pane .toggle-switch input').first()).toBeDisabled();
            // Native chat summaries and the document embedder are independent of chat memory.
            const summarize = page.getByRole('switch', { name: locale === 'ar' ? 'تلخيص المحادثات الطويلة' : 'Summarize long chats' });
            await expect(summarize).toBeChecked();
            await expect(summarize).toBeEnabled();
            await expect(page.locator('#embedder-device')).toBeEnabled();
            await shot(page, `features-${locale}-memory-off`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page)).toEqual([]);
            await notice.locator('button').click();
            await expect(page.locator('.features-mode').first()).toBeVisible();
        });

        // Automatic is the choice nobody made: it must say what it picked and why, and show that mode as the one in use.
        for (const width of [0, 390]) {
            test(`Automatic on a 16 GB PC: Light, and why${width ? ' at phone width' : ''}`, async ({ page }) => {
                if (width) await page.setViewportSize({ width, height: 844 });
                await openFeatures(page, locale, AUTO_LIGHT_16GB);
                const auto = page.locator('.features-mode[data-mode="auto"]');
                await expect(auto).toHaveAttribute('aria-checked', 'true');
                await expect(auto.locator('bdi[dir="ltr"]')).toHaveText('16 GB');
                await expect(auto).toContainText(locale === 'ar' ? 'خفيف' : 'Light on this PC');
                const light = page.locator('.features-mode[data-mode="light"]');
                await expect(light).toHaveAttribute('aria-checked', 'false');
                await expect(light.locator('.features-tag.is-in-use')).toBeVisible();
                // In use, and Recommended with the memory it is based on.
                await expect(page.locator('.features-tag')).toHaveCount(2);
                await expect(light.locator('.features-tag.is-recommended bdi[dir="ltr"]')).toHaveText('16 GB');
                // One sentence: the icon row must not split it around the number.
                await expect(light.locator('.features-tag.is-recommended > bdi')).toHaveCount(0);
                const tag = await light.locator('.features-tag.is-recommended').boundingBox();
                const size = await light.locator('.features-tag.is-recommended bdi').boundingBox();
                expect(size!.x).toBeGreaterThanOrEqual(tag!.x - 1);
                expect(size!.x + size!.width).toBeLessThanOrEqual(tag!.x + tag!.width + 1);
                expect(await wrappedPills(page)).toEqual([]);
                // One group: arrows reach Automatic and the three modes alike.
                await expect(page.locator('.features-modes [role="radio"]')).toHaveCount(4);
                await expect(page.locator('.features-part[data-part="image_reading"] [role="switch"]')).toBeEnabled();
                const problems = async () => (await audit(page)).filter((p) => !width || /features|settings|scrolls sideways/.test(p));
                expect(await problems()).toEqual([]);
                if (locale === 'ar') expect(await untranslated(page)).toEqual([]);
                await shot(page, `features-${locale}-auto-light${width ? '-phone' : ''}`);
                await scrollPane(page, 'bottom');
                await shot(page, `features-${locale}-auto-light${width ? '-phone' : ''}-end`);
                expect(await problems()).toEqual([]);
            });
        }

        test('a mode the user chose: Automatic unpicked, and the one it would pick tagged', async ({ page }) => {
            await openFeatures(page, locale, harness('full', {}, { recommended: 'balanced', ram_gb: 32 }));
            await expect(page.locator('.features-mode[data-mode="auto"]')).toHaveAttribute('aria-checked', 'false');
            await expect(page.locator('.features-mode[data-mode="full"]')).toHaveAttribute('aria-checked', 'true');
            await expect(page.locator('.features-mode[data-mode="balanced"] .features-tag.is-recommended')).toBeVisible();
            await expect(page.locator('.features-tag')).toHaveCount(1);
            expect(await wrappedPills(page)).toEqual([]);
            await shot(page, `features-${locale}-chosen`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page)).toEqual([]);
        });

        test('image reading off with no text-only build: the switch still works and says off saves no memory', async ({ page }) => {
            await openFeatures(page, locale, harness('light', {}, { chat_model: 'Gemma 4 E4B', image_reading_available: false }));
            const row = page.locator('.features-part[data-part="image_reading"]');
            await expect(row.getByRole('switch')).toBeEnabled();
            await expect(row.getByRole('switch')).not.toBeChecked();
            await expect(row.locator('.features-part-note')).toContainText('Gemma 4 E4B');
            // The server leaves the text-only build out of what Light saves.
            await expect(page.locator('.features-mode[data-mode="light"] bdi[dir="ltr"]')).toHaveText('1.8 GB');
            await row.scrollIntoViewIfNeeded();
            await shot(page, `features-${locale}-image-unavailable`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page)).toEqual([]);
        });

        test('turning image reading off names the chat model it switched to', async ({ page }) => {
            const after = harness('light', {}, {
                auto: true, auto_reason: 'model', recommended: 'light', chat_model: 'Qwen3.5 2B', image_reading_available: true,
                chat_model_changed: { from: 'Qwen3.5 2B', to: 'Qwen3.5 2B Text' },
            });
            await openFeatures(page, locale, harness('light', { image_reading: true }, {
                auto: true, auto_reason: 'model', recommended: 'light', chat_model: 'Qwen3.5 2B', image_reading_available: true,
            }), { status: 200, json: after });
            await expect(page.locator('.features-mode[data-mode="auto"]')).toContainText('Qwen3.5 2B');
            await page.locator('.features-part[data-part="image_reading"] label').click();
            const changed = page.locator('.features-status .features-model-changed');
            await expect(changed).toContainText('Qwen3.5 2B Text');
            await scrollPane(page, 'bottom');
            await shot(page, `features-${locale}-model-changed`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page)).toEqual([]);
        });

        test('the document library with document search off says where to turn it on', async ({ page }) => {
            await open(page, '', locale, (p) => withHarness(p, harness('light')));
            await page.locator('.sb').getByRole('button', { name: /Documents|المستندات/ }).click();
            const notice = page.locator('.doc-modal .doc-features-off');
            await expect(notice).toBeVisible();
            // First thing in the dialog, above the controls it turns off.
            expect(await notice.evaluate((el) => el.parentElement?.firstElementChild === el)).toBe(true);
            await expect(page.locator('.doc-modal .drop-zone-target')).toHaveAttribute('aria-disabled', 'true');
            await expect(page.locator('.doc-modal .path-input')).toBeDisabled();
            await expect(page.getByRole('button', { name: /Browse files/ })).toBeDisabled();
            await shot(page, `documents-${locale}-features-off`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.doc-modal', 'bdi, .doc-name, .path-input')).toEqual([]);
            await notice.getByRole('button').click();
            await expect(page.locator('.doc-modal')).toHaveCount(0);
            await expect(page.locator('.features-mode').first()).toBeVisible();
        });

        test('an upload refused because document search is off says so in the UI words', async ({ page }) => {
            await open(page, '', locale, (p) => p.route('**/api/documents/upload', (route) => route.fulfill({
                status: 409, json: { detail: { status: 'features_documents_off', message: 'Server sentence that must not show.' } },
            })));
            await page.locator('.sb').getByRole('button', { name: /Documents|المستندات/ }).click();
            await page.locator('.doc-modal input[type="file"]').setInputFiles({ name: 'notes.txt', mimeType: 'text/plain', buffer: Buffer.from('x') });
            const toast = page.locator('.upload-error-toast');
            await expect(toast).toBeVisible();
            await expect(toast).not.toContainText('Server sentence');
            await expect(toast).toContainText(locale === 'ar' ? '«الميزات»' : 'turned off under Settings › Abilities › Features');
            await shot(page, `documents-${locale}-upload-features-off`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.upload-error-toast')).toEqual([]);
        });
    });
}

// Opening and switching ease in on purpose; with reduced motion asked for, nothing moves.
test.describe('arrivals ease in (en)', () => {
    const openSkills = async (page: Page, motion: 'no-preference' | 'reduce') => {
        await open(page, '', 'en', withSettingsPanes);
        await page.emulateMedia({ reducedMotion: motion });
        await page.getByRole('button', { name: /Settings/ }).first().click();
        await openSection(page.getByRole('dialog'), 'skills');
        await expect(page.locator(PAGE_TITLE)).toBeVisible();
    };

    // The section's height sampled every few ms once its summary is
    // clicked. Wall-clock sampling, not rAF counting: a loaded runner drops
    // frames, and frame-counted samples then miss the heights in between
    // even though the section still grows instead of jumping.
    const openFrames = (page: Page) => page.locator('.settings-pane details:not([open])').first().evaluate((el) =>
        new Promise<number[]>((done) => {
            const heights: number[] = [];
            (el.querySelector('summary') as HTMLElement).click();
            const start = performance.now();
            let changed = start;
            // Until it has opened and come to rest: a busy machine can start the growth late.
            const timer = setInterval(() => {
                const now = performance.now();
                heights.push(el.getBoundingClientRect().height);
                if (heights.length > 1 && heights[heights.length - 1] !== heights[heights.length - 2]) changed = now;
                if ((changed > start && now - changed > 700) || now - start > 6000) {
                    clearInterval(timer);
                    done(heights);
                }
            }, 5);
        }));

    test('a section grows open over several frames instead of jumping', async ({ page }) => {
        await openSkills(page, 'no-preference');
        // Slowed down, since a busy machine can drop half a second of frames.
        await page.locator('.settings-pane').evaluate((el) => (el as HTMLElement).style.setProperty('--duration-slow', '2s'));
        const heights = await openFrames(page);
        const full = heights[heights.length - 1];
        const between = new Set(heights.filter((h) => h > heights[0] + 1 && h < full - 1));
        expect(between.size, `heights: ${heights.map(Math.round).join(' ')}`).toBeGreaterThanOrEqual(3);
    });

    test('with reduced motion a section opens at once', async ({ page }) => {
        await openSkills(page, 'reduce');
        const heights = await openFrames(page);
        // It may snap a frame late under load, but never passes through a height in between.
        const full = heights[heights.length - 1];
        const between = heights.filter((h) => h > heights[0] + 1 && h < full - 1);
        expect(between, `heights: ${heights.map(Math.round).join(' ')}`).toEqual([]);
    });

    test('a Settings tab fades in when picked', async ({ page }) => {
        await openSkills(page, 'no-preference');
        await page.locator('.settings-pane').evaluate((el) => el.setAttribute('data-was', 'skills'));
        await openSection(page.getByRole('dialog'), 'privacy');
        // A new pane element, so its entry animation plays again, and that animation is the fade.
        const pane = page.locator('[data-pane="privacy"] .settings-pane');
        await expect(page.locator('[data-was="skills"]')).toHaveCount(0);
        expect(await pane.evaluate((el) => getComputedStyle(el).animationName)).toBe('fadeIn');
    });
});

/** The composer's run-mode chip (its neighbour is the customize button). */
const modeChip = (page: Page) => page.locator('.run-mode-chip-wrap .composer-chip').first();

for (const [width, height] of [[360, 510], [390, 720], [790, 600], [1024, 640]]) {
    test(`wrapped model and advanced menus stay inside the window at ${width}px`, async ({ page }) => {
        await page.setViewportSize({ width, height });
        await open(page, '', 'en');
        for (const [trigger, menu] of [
            [modeChip(page), page.locator('.run-mode-menu')],
            [page.locator('.run-mode-customize'), page.locator('.composer-options')],
        ]) {
            await trigger.click();
            await expect(menu).toBeInViewport({ ratio: 1 });
            await page.keyboard.press('Escape');
            await expect(trigger).toBeFocused();
        }
    });
}

/** Cloud in use on GLM, with the model page's providers and lists behind the menu. */
async function withCloudInUse(page: Page, fireworks: Record<string, unknown> = {}): Promise<void> {
    await withModelPage(page, MODEL_LIST, null, undefined, fireworks);
    await page.route('**/api/providers/active', (route) => route.fulfill({
        json: {
            provider: 'fireworks', model: 'fireworks.glm-5p3-flash', label: 'glm-5p3-flash', remote: true,
            provider_name: 'Fireworks AI', is_default: false, restore: { status: 'none', message: null },
        },
    }));
    await page.route('**/api/run-modes', (route) => route.fulfill({ json: runModes('cloud') }));
    // Every chat reports the model it runs, as the backend does once the pick lands.
    const sessions = SESSIONS.map((s) => ({
        ...s, model: 'fireworks.glm-5p3-flash', effective_model: 'fireworks.glm-5p3-flash',
        inference_remote: true, inference_provider: 'fireworks', inference_provider_name: 'Fireworks AI',
    }));
    await page.route((url) => url.pathname === '/api/sessions', (route) => route.fulfill({ json: { sessions, total: sessions.length } }));
}

for (const locale of ['en', 'ar']) {
    test(`the run-mode menu offers Local and Cloud, opens each mode's models, and asks before a download (${locale})`, async ({ page }) => {
        await open(page, '', locale, (p) => withCloudInUse(p));
        await expect(modeChip(page)).toContainText(locale === 'ar' ? 'سحابي' : 'Cloud');
        await modeChip(page).click();
        const menu = page.getByRole('dialog');
        // Two choices first: the model lists stay closed until asked for.
        await expect(menu.getByRole('option')).toHaveCount(2);
        await expect(menu.getByRole('option').nth(1)).toHaveAttribute('aria-selected', 'true');
        await expect(menu.getByRole('option').nth(1)).toContainText('glm-5p3-flash');
        await shot(page, `run-mode-menu-${locale}`);
        expect(await audit(page)).toEqual([]);

        await menu.locator('.run-mode-expand').nth(1).click();
        await expect(menu.locator('.popover-heading').first()).toHaveText('Fireworks AI');
        await menu.locator('.run-mode-expand').first().click();
        await expect(menu.locator('.popover-subheading')).toBeVisible();
        // Each local row carries setup's tag, on one line beside the name.
        await expect(menu.locator('.mc-chip.is-verified').first()).toBeVisible();
        await expect(menu.locator('.mc-chip.is-untested').first()).toBeVisible();
        for (const chip of await menu.locator('.mc-chip').all()) {
            expect((await chip.boundingBox())!.height).toBeLessThan(24);
        }
        await shot(page, `run-mode-menu-open-${locale}`);
        // A Latin model name that doesn't fit fades at its end, even in Arabic.
        const fadedStart = await menu.locator('.popover-item-title.is-model').evaluateAll((els) => els
            .filter((el) => el.scrollWidth > el.clientWidth + 1 && getComputedStyle(el).getPropertyValue('--fade-to').trim() !== 'right')
            .map((el) => el.textContent));
        expect(fadedStart, 'model names faded at their start').toEqual([]);
        expect(await audit(page)).toEqual([]);
        await menu.getByRole('option', { name: /gpt-oss 20B/ }).click();
        await expect(menu.locator('.model-download-confirm')).toContainText('3 GB');
        await shot(page, `run-mode-menu-confirm-${locale}`);
        // The question scrolls into view under its row, so the list is scrolled on purpose here.
        expect((await audit(page)).filter((p) => !p.startsWith('popover opens scrolled'))).toEqual([]);
    });

    test(`the run-mode menu says Cloud needs a key (${locale})`, async ({ page }) => {
        await open(page, '', locale, (p) => withModelPage(p, MODEL_LIST, null, undefined, { models_discovered: false, key_source: null, key_hint: null }));
        await modeChip(page).click();
        const menu = page.getByRole('dialog');
        await expect(menu.getByRole('option').nth(1)).toContainText(locale === 'ar' ? 'غير متصل' : 'Not connected');
        await menu.getByRole('option').nth(1).click();
        await expect(menu.locator('.run-mode-models').getByRole('option')).toHaveCount(1);
        await shot(page, `run-mode-menu-no-key-${locale}`);
        expect(await audit(page)).toEqual([]);
    });

    test(`the run-mode menu fits a phone (${locale})`, async ({ page }) => {
        await page.setViewportSize({ width: 390, height: 780 });
        await open(page, '', locale, (p) => withCloudInUse(p));
        const advanced = page.locator('.run-mode-customize');
        await expect(advanced).toBeInViewport({ ratio: 1 });
        await advanced.click();
        await expect(page.locator('.composer-options .popover-item')).toHaveCount(4);
        await expect(page.locator('.composer-options')).toBeInViewport({ ratio: 1 });
        await page.keyboard.press('Escape');
        await expect(advanced).toBeFocused();
        // A settled screenshot misses the frame where the animation used to cancel the sideways shift.
        const pause = await page.addStyleTag({ content: `
            .run-mode-menu {
                animation-duration: 1s !important;
                animation-delay: -500ms !important;
                animation-play-state: paused !important;
            }
        ` });
        await modeChip(page).click();
        const menu = page.getByRole('dialog');
        await expect(menu.getByRole('option')).toHaveCount(2);
        const box = await menu.evaluate((el) => {
            const { left, right } = el.getBoundingClientRect();
            return { left, right, paused: el.getAnimations().some(a => a.playState === 'paused') };
        });
        expect(box.paused).toBe(true);
        expect(box.left).toBeGreaterThanOrEqual(0);
        expect(box.right).toBeLessThanOrEqual(390);
        await pause.evaluate((el) => (el as HTMLStyleElement).remove());
        await shot(page, `run-mode-menu-phone-${locale}`);
        // The closed sidebar drawer waits off screen at this width; judge the menu and the chips.
        const problems = (await audit(page)).filter((p) => /popover|run-mode|composer|scrolls sideways/.test(p));
        expect(problems).toEqual([]);
    });
}

/** The AMD LLM Gateway reachable beside a Fireworks key: the menu's three choices. */
async function withGatewayReachable(page: Page): Promise<void> {
    await withModelPage(page, MODEL_LIST, null);
    await page.route('**/api/providers', (route) => route.fulfill({
        json: {
            providers: [
                { id: 'local', name: 'Local', remote: false, privacy_notice: 'Runs on this PC. Nothing leaves your machine.' },
                { id: 'amd', name: 'AMD LLM Gateway', remote: true, models_discovered: true, key_source: 'stored', key_hint: 'c3d4', network: { reachable: true }, privacy_notice: 'Chat history is sent to the AMD LLM Gateway.' },
                { id: 'fireworks', name: 'Fireworks AI', remote: true, models_discovered: true, key_source: 'stored', key_hint: 'a1b2', env_var: 'FIREWORKS_API_KEY', privacy_notice: 'Chat history is sent to Fireworks AI.' },
            ],
        },
    }));
    await page.route('**/api/providers/amd/models', (route) => route.fulfill({
        json: { provider: 'amd', models: [{ id: 'amd.DeepSeek-V4.1-Flash', context_length: 131072, downloaded: true, labels: [], rank: 1, note: null, evidence: null, price: null }] },
    }));
    const view = runModes('local') as { active: string; modes: Array<Record<string, unknown>> };
    const gateway = {
        id: 'gateway', active: false, capabilities: (view.modes[1] as { capabilities: unknown }).capabilities,
        chat: { model: 'amd.DeepSeek-V4.1-Flash', display_name: 'DeepSeek-V4.1-Flash', provider: 'amd', provider_name: 'AMD LLM Gateway', default_model: 'amd.DeepSeek-V4.1-Flash', default_display_name: 'DeepSeek-V4.1-Flash', customized: false },
    };
    await page.route('**/api/run-modes', (route) => route.fulfill({ json: { ...view, modes: [view.modes[0], gateway, view.modes[1]] } }));
}

for (const locale of ['en', 'ar']) {
    test(`the run-mode menu offers Local, the AMD LLM Gateway and Cloud, each with its own models (${locale})`, async ({ page }) => {
        await open(page, '', locale, withGatewayReachable);
        await modeChip(page).click();
        const menu = page.getByRole('dialog');
        await expect(menu.getByRole('option')).toHaveCount(3);
        if (locale === 'en') {
            await expect(menu.getByRole('option').nth(0)).toContainText('On this PC');
            await expect(menu.getByRole('option').nth(1)).toContainText('AMD LLM Gateway');
            await expect(menu.getByRole('option').nth(1)).toContainText("AMD's network");
            await expect(menu.getByRole('option').nth(2)).toContainText('Third-party providers');
        }
        await shot(page, `run-mode-menu-gateway-${locale}`);
        expect(await audit(page)).toEqual([]);
        // The gateway's model sits under its own choice, and Cloud lists none of its models.
        const modelRows = (name: RegExp) => menu.locator('[role="option"]:not([data-row^="mode:"])', { hasText: name });
        await menu.locator('.run-mode-expand').nth(1).click();
        await expect(modelRows(/DeepSeek-V4\.1-Flash/)).toHaveCount(1);
        await menu.locator('.run-mode-expand').nth(2).click();
        await expect(modelRows(/glm-5p3-flash/).first()).toBeVisible();
        await expect(modelRows(/DeepSeek-V4\.1-Flash/)).toHaveCount(1);
        await shot(page, `run-mode-menu-gateway-open-${locale}`);
        expect((await audit(page)).filter((p) => !p.startsWith('popover opens scrolled'))).toEqual([]);
    });
}

/** Settings › Models › Model provider's run-mode cards, opened from the run-mode menu's Customize (the way in at every width). */
async function openRunModes(page: Page, locale: string, before: (page: Page) => Promise<void>, theme: 'light' | 'dark' = 'light'): Promise<void> {
    await open(page, '', locale, before, theme);
    await modeChip(page).click();
    const customize = page.getByRole('dialog').locator('.popover-item').last();
    await expect(customize).toBeVisible({ timeout: 20_000 });
    await customize.click();
    await expect(page.locator('.run-mode-card')).toHaveCount(2, { timeout: 20_000 });
}

const RUN_MODE_STATES: Array<{ name: string; before: (page: Page) => Promise<void>; shows: (page: Page) => Promise<void> }> = [
    {
        // Local in use; Cloud moved off its default, so its Reset is live.
        name: 'customized',
        before: async (p) => {
            await withModelPage(p, MODEL_LIST, null);
            await p.route('**/api/run-modes', (route) => route.fulfill({ json: runModes('local', 'fireworks.deepseek-v4p1') }));
        },
        shows: async (page) => {
            const cards = page.locator('.run-mode-card');
            await expect(cards.first()).toHaveClass(/is-active/);
            await expect(cards.first().locator('.btn-secondary').last()).toBeDisabled();
            await expect(cards.nth(1).locator('.btn-secondary').last()).toBeEnabled();
            await expect(cards.nth(1).locator('.run-mode-why')).toHaveCount(5);
        },
    },
    {
        name: 'no-key',
        before: (p) => withModelPage(p, MODEL_LIST, null, undefined, { models_discovered: false, key_source: null, key_hint: null }),
        shows: async (page) => {
            const cloud = page.locator('.run-mode-card').nth(1);
            await expect(cloud.locator('.settings-notice')).toBeVisible();
            await expect(cloud.locator('.btn-primary')).toBeDisabled();
        },
    },
    {
        name: 'local-only',
        before: (p) => withModelPage(p, MODEL_LIST, null, undefined, {}, true),
        shows: async (page) => {
            await expect(page.locator('.run-mode-card').nth(1).locator('.settings-notice')).toBeVisible();
        },
    },
    {
        name: 'cloud-in-use',
        before: (p) => withCloudInUse(p),
        shows: async (page) => {
            await expect(page.locator('.run-mode-card').nth(1)).toHaveClass(/is-active/);
        },
    },
];

for (const locale of ['en', 'ar']) {
    for (const state of RUN_MODE_STATES) {
        test(`settings run mode shows both modes and what serves each capability (${state.name}, ${locale})`, async ({ page }) => {
            await openRunModes(page, locale, state.before);
            await state.shows(page);
            await shot(page, `run-mode-settings-${state.name}-${locale}`);
            expect(await audit(page)).toEqual([]);
            await scrollPane(page, 'bottom');
            await shot(page, `run-mode-settings-${state.name}-bottom-${locale}`);
            expect(await audit(page)).toEqual([]);
        });
    }

    test(`settings run mode reads well in the dark (${locale})`, async ({ page }) => {
        await openRunModes(page, locale, RUN_MODE_STATES[0].before, 'dark');
        await shot(page, `run-mode-settings-dark-${locale}`);
        expect(await audit(page)).toEqual([]);
    });

    test(`settings run mode fits a phone (${locale})`, async ({ page }) => {
        await page.setViewportSize({ width: 390, height: 780 });
        await openRunModes(page, locale, RUN_MODE_STATES[0].before);
        // The closed sidebar drawer waits off screen at this width; judge the settings window.
        const problems = async () => (await audit(page)).filter((p) => /run-mode|settings|scrolls sideways/.test(p));
        await shot(page, `run-mode-settings-phone-${locale}`);
        expect(await problems()).toEqual([]);
        await scrollPane(page, 'bottom');
        await shot(page, `run-mode-settings-phone-bottom-${locale}`);
        expect(await problems()).toEqual([]);
    });
}

for (const locale of ['en', 'ar']) {
    test(`the model menu's last row can be reached in a 1280x800 window (${locale})`, async ({ page }) => {
        await page.setViewportSize({ width: 1280, height: 800 });
        // A verified model to download, sent last: the menu still lists it before the untested ones.
        const verified = { ...MODEL_LIST[1], id: 'Qwen3.5-4B-GGUF', display_name: 'Qwen3.5 4B', downloaded: false, state: 'not_downloaded', size_gb: 7, support: 'verified' };
        await open(page, '', locale, (p) => withModelPage(p, [...MODEL_LIST, verified], null));
        await modeChip(page).click();
        const menu = page.getByRole('dialog');
        // Both modes' model lists open, the longest the menu gets.
        await menu.locator('.run-mode-expand').first().click();
        await menu.locator('.run-mode-expand').nth(1).click();
        await expect(menu.locator('.popover-subheading')).toBeVisible();
        // Every provider's list is in, so nothing grows the menu after it is measured.
        await expect(menu.locator('[role="option"]:not([data-row^="mode:"])', { hasText: /glm-5p3-flash/ })).toBeAttached();
        const box = (await menu.boundingBox())!;
        expect(box.y).toBeGreaterThanOrEqual(0);
        expect(box.y + box.height).toBeLessThanOrEqual(800);
        const last = menu.locator('button').last();
        // A placement re-render can reset the scroll after it is set, so retry the
        // scroll until the last row is really inside the menu, not just the window.
        await expect(async () => {
            await menu.evaluate((el) => { el.scrollTop = el.scrollHeight; });
            const row = (await last.boundingBox())!;
            expect(row.y + row.height).toBeLessThanOrEqual(box.y + box.height + 1);
        }).toPass({ timeout: 10_000 });
        // Verified rows to download come before untested ones.
        const tags = await menu.locator('.popover-subheading ~ .popover-row .mc-chip').evaluateAll((chips) => chips.map((c) => c.classList.contains('is-verified')));
        expect(tags[0]).toBe(true);
        expect(tags.slice(tags.indexOf(false))).not.toContain(true);
    });
}

for (const locale of ['en', 'de', 'ar']) {
    test(`the model menu shows a tagged model's whole name and tags an untested backend once (${locale})`, async ({ page }) => {
        // What Experimental backends adds to the list: Qwen4 on an untested NPU build, and on Loom.
        const npu = { ...MODEL_LIST[1], id: 'qwen4-35b-a3b-FLM', display_name: 'Qwen4 35B A3B NPU', recipe: 'flm', size_gb: 45, support: 'untested', backend_untested: true };
        const loom = { ...MODEL_LIST[1], id: 'Qwen4-35B-A3B-Loom', display_name: 'Qwen4 35B A3B on Loom', recipe: 'loom', downloaded: false, state: 'not_downloaded', size_gb: 38.2, support: 'verified', experimental: true };
        await open(page, '', locale, (p) => withModelPage(p, [MODEL_LIST[0], MODEL_LIST[2], npu, MODEL_LIST[1], loom], null));
        await modeChip(page).click();
        const menu = page.getByRole('dialog');
        await menu.locator('.run-mode-expand').first().click();
        const npuRow = menu.getByRole('option', { name: /Qwen4 35B A3B NPU/ });
        await expect(npuRow).toBeVisible();
        await expect(npuRow.locator('.mc-chip')).toHaveCount(1);
        await expect(npuRow.locator('.mc-chip')).toHaveClass(/is-untested-backend/);
        for (const name of ['Qwen4 35B A3B NPU', 'Qwen4 35B A3B on Loom']) {
            const title = menu.locator('.popover-item-title.is-model', { hasText: name });
            expect(await title.evaluate((el) => el.scrollWidth <= el.clientWidth + 1), `${name} is cut`).toBe(true);
        }
        await shot(page, `model-menu-tagged-names-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

for (const locale of ['en', 'de', 'ar']) {
    test(`the model menu offers a retry when a saved key found no models (${locale})`, async ({ page }) => {
        await open(page, '', locale, async (p) => {
            await withModelPage(p, MODEL_LIST, null, undefined, { models_discovered: false });
            await p.route('**/api/providers/fireworks/refresh', (route) => route.fulfill({
                status: 502,
                json: { detail: { status: 'cloud_no_models', message: "Fireworks AI found no models: the key may be wrong, or Fireworks AI didn't answer. Try again, or check the key in Settings." } },
            }));
        });
        await modeChip(page).click();
        const menu = page.getByRole('dialog');
        await menu.locator('.run-mode-expand').nth(1).click();
        const refresh = menu.locator('.popover-heading-action');
        await expect(refresh).toBeVisible();
        await expect(menu.locator('.run-mode-state.is-warning')).toBeVisible();
        await shot(page, `model-menu-no-models-${locale}`);
        expect(await audit(page)).toEqual([]);

        await refresh.click();
        await expect(menu.locator('.popover-message.is-error')).toBeVisible();
        await expect(refresh).toBeEnabled();
        await shot(page, `model-menu-no-models-retried-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

/** A Google connector holding these accounts, as GET /api/connectors sends it. */
const MULTI_ACCOUNT_GOOGLE = (accounts: Array<{ account_id: string; email: string; status: string; is_default: boolean }>) => ({
    id: 'google', display_name: 'Google', type: 'oauth_pkce', icon: null, category: 'email', tier: 'core',
    description: 'Connect GAIA to your Google account for Gmail, Calendar, Drive, and more.', product_url: 'https://example.com', docs_url: null,
    configured: accounts.some((a) => a.status === 'ok'), configurable: true, enabled: true,
    account_id: accounts.find((a) => a.is_default && a.status === 'ok')?.email ?? null, accounts,
    scopes: ['openid'], default_scopes: [], available_scopes: [], mcp_env_keys: [], oauth_setup_fields: [], supports_device_code: false,
    oauth_client: { source: 'env', client_id: 'example-client', has_secret: false },
});

for (const locale of ['ar', 'en']) {
    test.describe(`settings connectors (${locale})`, () => {
        const openConnectors = async (page: Page, rows?: unknown[], extra?: Record<string, unknown>) => {
            await open(page, '', locale, (p) => withConnectors(p, rows, extra));
            await page.getByRole('button', { name: /Settings/ }).first().click();
            await openSection(page.getByRole('dialog'), 'connectors');
            await expect(page.locator(PAGE_TITLE)).toBeVisible();
            await expect(page.locator('.connectors-loading')).toHaveCount(0);
        };

        test('groups: connected open, the rest closed', async ({ page }) => {
            await openConnectors(page);
            await expect(page.locator('.connector-tile').first()).toBeVisible();
            await expect(page.locator('details[open] .connector-tile')).toHaveCount(3);
            await shot(page, `connectors-${locale}-top`);
            expect(await audit(page)).toEqual([]);
        });

        test('a connector GAIA could not read shows as unavailable, and search keeps working', async ({ page }) => {
            const server = (name: string) => ({
                id: name.toLowerCase(), display_name: name, type: 'mcp_server', description: `${name} tools`,
                configured: false, configurable: true, enabled: true, mcp_env_keys: [], oauth_setup_fields: [],
            });
            await openConnectors(page, [
                { id: 'microsoft', display_name: 'Microsoft', error: 'unavailable' },
                ...['Git', 'Notion', 'Postgres', 'Memory', 'Filesystem', 'Fetch'].map(server),
            ]);
            const broken = page.locator('details[open] .connector-tile', { hasText: 'Microsoft' });
            await expect(broken).toBeVisible();
            await shot(page, `connectors-${locale}-unavailable`);
            expect(await audit(page)).toEqual([]);
            await page.locator('.connectors-section input[type=search]').fill('o');
            await expect(page.locator('.connector-tile', { hasText: 'Notion' })).toBeVisible();
            await expect(broken).toBeVisible();
        });

        test('every group and a tile open, with no button inside a button', async ({ page }) => {
            await openConnectors(page);
            await page.locator('.settings-disclosure:not([open]) > summary').evaluateAll((els) => els.forEach((el) => (el as HTMLElement).click()));
            await page.locator('.connector-tile-header', { hasText: 'Microsoft' }).click();
            await expect(page.locator('.connector-detail')).toBeVisible();
            await page.locator('.connector-detail').scrollIntoViewIfNeeded();
            await shot(page, `connectors-${locale}-open`);
            await page.locator('.connector-tile-header', { hasText: 'Slack' }).click();
            await expect(page.locator('.oauth-setup-form')).toBeVisible();
            await page.locator('.oauth-setup-form').scrollIntoViewIfNeeded();
            await shot(page, `connectors-${locale}-setup`);
            await expect(page.locator('button button')).toHaveCount(0);
            expect(await audit(page)).toEqual([]);
        });

        test('a connected tile offers Personalize, and connecting a server offers it once, on its card', async ({ page }) => {
            const brave = { id: 'brave-search', display_name: 'Brave Search', type: 'mcp_server', icon: null, category: 'general',
                tier: 'core', description: 'Lets GAIA work with Brave Search on your behalf.', configurable: true, enabled: true,
                account_id: null, default_scopes: [], available_scopes: [], mcp_env_keys: ['BRAVE_API_KEY'], oauth_setup_fields: [] };
            await openConnectors(page, undefined, {
                'POST /connectors/brave-search/configure': {},
                'POST /connectors/brave-search/test': { ok: true, detail: '' },
                'GET /connectors/brave-search': { ...brave, configured: true },
            });
            await page.locator('.connector-tile-header', { hasText: 'Google' }).click();
            const row = page.locator('.connector-detail .connector-personalize');
            await expect(row).toBeVisible();
            await row.scrollIntoViewIfNeeded();
            await shot(page, `connectors-${locale}-personalize-tile`);
            expect(await audit(page)).toEqual([]);

            await page.locator('.connector-tile-header', { hasText: 'Google' }).click();
            await page.locator('.settings-disclosure:not([open]) > summary').evaluateAll((els) => els.forEach((el) => (el as HTMLElement).click()));
            await page.locator('.connector-tile-header', { hasText: 'Brave Search' }).click();
            await page.locator('.mcp-key-input').fill('BSA-not-a-real-key');
            await page.locator('.configure-actions .btn-primary').click();
            const offer = page.locator('.connector-personalize--offer');
            await expect(offer).toBeVisible();
            // One offer, on the card: a second one once sat above the list (#7703).
            await expect(page.locator('.connector-personalize')).toHaveCount(1);
            await expect(page.locator('.connector-tile--open .connector-tile-menu')).toHaveCount(0);
            await offer.scrollIntoViewIfNeeded();
            await shot(page, `connectors-${locale}-personalize-offer`);
            expect(await audit(page)).toEqual([]);
        });

        test('a keyed server walks through its setup in steps', async ({ page }) => {
            await openConnectors(page, [{
                id: 'mcp-slack', display_name: 'Slack', type: 'mcp_server', description: 'Read channels, threads, and DMs in your Slack workspace.',
                configured: false, configurable: true, enabled: true, mcp_env_keys: ['SLACK_MCP_XOXB_TOKEN'], oauth_setup_fields: [],
                setup_url: 'https://api.slack.com/apps?new_app=1&manifest_json=%7B%7D',
                config_fields: [{
                    key: 'SLACK_MCP_XOXB_TOKEN', label: 'Slack bot token', kind: 'secret', required: true, placeholder: 'xoxb-…',
                    help_md: 'Click **Create Slack app**, pick your workspace, then **Install to Workspace**. Then type `/invite @GAIA` in each channel GAIA should read.',
                }],
            }]);
            await page.locator('.settings-disclosure:not([open]) > summary').evaluateAll((els) => els.forEach((el) => (el as HTMLElement).click()));
            await page.locator('.connector-tile-header', { hasText: 'Slack' }).click();
            // The steps carry the catalog link; the long hint and the separate button would repeat them.
            await expect(page.locator('.connector-guide .setup-step')).toHaveCount(4);
            await expect(page.locator('.setup-step-link')).toHaveAttribute('href', /api\.slack\.com\/apps/);
            await expect(page.locator('.connector-setup-link')).toHaveCount(0);
            await expect(page.locator('.mcp-key-help')).toHaveCount(0);
            await expect(page.locator('.mcp-key-input')).toHaveAttribute('dir', 'ltr');
            await page.locator('.connector-guide').scrollIntoViewIfNeeded();
            await shot(page, `connectors-${locale}-mcp-setup`);
            expect(await audit(page)).toEqual([]);
        });

        test('with only GAIA, a connected server has one switch that names the service', async ({ page }) => {
            await openConnectors(page, [{
                id: 'mcp-slack', display_name: 'Slack', type: 'mcp_server', description: 'Read channels, threads, and DMs in your Slack workspace.',
                configured: true, configurable: true, enabled: true, mcp_env_keys: ['SLACK_MCP_XOXB_TOKEN'], oauth_setup_fields: [],
            }], {
                'GET /agents': { agents: [{ id: 'gaia', name: 'GAIA', namespaced_agent_id: 'installed:gaia', consumes_mcp_servers: true }] },
                'GET /connectors/mcp-slack/activations': { activations: { 'installed:gaia': true } },
            });
            await page.locator('.settings-disclosure:not([open]) > summary').evaluateAll((els) => els.forEach((el) => (el as HTMLElement).click()));
            await page.locator('.connector-tile-header', { hasText: 'Slack' }).click();
            const tile = page.locator('.connector-tile', { hasText: 'Slack' });
            const row = tile.locator('.connection-grants .connector-toggle-row');
            await expect(row).toContainText('GAIA');
            await expect(row).toContainText('Slack');
            await expect(tile.locator('input[type=checkbox]')).toHaveCount(1);
            await expect(tile.locator('.grant-agent-card, .grants-empty')).toHaveCount(0);
            await row.scrollIntoViewIfNeeded();
            await shot(page, `connectors-${locale}-mcp-switch`);
            expect(await audit(page)).toEqual([]);
        });

        test('nothing connected: accounts start open', async ({ page }) => {
            await openConnectors(page, [{ id: 'microsoft', display_name: 'Microsoft', type: 'oauth_pkce', description: 'Mail', configured: false, configurable: true, mcp_env_keys: [], oauth_setup_fields: [] }]);
            await expect(page.locator('.connector-tile')).toBeVisible();
            await shot(page, `connectors-${locale}-none`);
            expect(await audit(page)).toEqual([]);
        });

        test('a connected server that will not start says so, with the reason', async ({ page }) => {
            const slack = {
                id: 'mcp-slack', display_name: 'Slack', type: 'mcp_server', icon: null, category: 'general', tier: 'core',
                description: 'Lets GAIA read and post in Slack.', product_url: 'https://example.com', docs_url: null,
                configured: true, configurable: true, enabled: true, account_id: null, default_scopes: [], available_scopes: [],
                mcp_env_keys: ['SLACK_MCP_XOXB_TOKEN'], oauth_setup_fields: [], supports_device_code: false,
            };
            await openConnectors(page, [slack]);
            await page.route('**/api/connectors/mcp-slack/test', (route) => route.fulfill({
                json: { ok: false, detail: 'Authentication failed - check your Slack tokens: invalid_auth (token revoked or expired; xoxb token for workspace T0123456789)' },
            }));
            await page.locator('.connector-tile-header', { hasText: 'Slack' }).click();
            await page.locator('.connector-detail .configure-actions .btn-secondary').first().click();
            await expect(page.locator('.connector-check--failed')).toBeVisible();
            await page.locator('.connector-check--failed summary').click();
            await expect(page.locator('.connector-check--failed pre')).toBeVisible();
            await page.locator('.connector-check--failed').scrollIntoViewIfNeeded();
            await shot(page, `connectors-${locale}-check-failed`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.settings-scroll', 'bdi, pre, .mcp-key-label')).toEqual([]);
        });

        test('a server that was only slow to start is not blamed on the token', async ({ page }) => {
            const slack = {
                id: 'mcp-slack', display_name: 'Slack', type: 'mcp_server', icon: null, category: 'general', tier: 'core',
                description: 'Lets GAIA read and post in Slack.', product_url: 'https://example.com', docs_url: null,
                configured: true, configurable: true, enabled: true, account_id: null, default_scopes: [], available_scopes: [],
                mcp_env_keys: ['SLACK_MCP_XOXB_TOKEN'], oauth_setup_fields: [], supports_device_code: false,
            };
            await openConnectors(page, [slack]);
            await page.route('**/api/connectors/mcp-slack/test', (route) => route.fulfill({
                json: { ok: false, reason: 'timeout', detail: 'did not start within 10 seconds' },
            }));
            await page.locator('.connector-tile-header', { hasText: 'Slack' }).click();
            await page.locator('.connector-detail .configure-actions .btn-secondary').first().click();
            await expect(page.locator('.connector-check--failed')).toBeVisible();
            await page.locator('.connector-check--failed summary').click();
            await expect(page.locator('.connector-check--failed pre')).toBeVisible();
            await page.locator('.connector-check--failed').scrollIntoViewIfNeeded();
            await shot(page, `connectors-${locale}-check-slow`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.settings-scroll', 'bdi, pre, .mcp-key-label')).toEqual([]);
        });

        test('several accounts: a row each, one expired, a long address, and the disconnect question', async ({ page }) => {
            const accounts = [
                { account_id: 'a1', email: 'jane.with.a.rather.long.name@example.com', status: 'ok', is_default: true },
                { account_id: 'a2', email: 'jane.work@example.com', status: 'ok', is_default: false },
                { account_id: 'a3', email: 'jane@outlook-example.com', status: 'reauth_required', is_default: false },
            ];
            await openConnectors(page, [MULTI_ACCOUNT_GOOGLE(accounts)]);
            const tile = page.locator('.connector-tile', { hasText: 'Google' });
            await expect(tile.locator('.connector-status.failed')).toBeVisible();
            await tile.locator('.connector-tile-header').click();
            await expect(tile.locator('.connector-account')).toHaveCount(3);
            await tile.locator('.connector-accounts').scrollIntoViewIfNeeded();
            await shot(page, `connectors-${locale}-accounts-open`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.settings-scroll', 'bdi, pre, .mcp-key-label')).toEqual([]);
            // Each address keeps to the start edge of its row, cut in its middle, whole on hover.
            const address = tile.locator('.account-address').first();
            await expect(address).toHaveAttribute('title', accounts[0].email);
            await expect(address).toHaveText(/…@example\.com$/);
            const edge = await tile.locator('.connector-account').first().evaluate((row) => {
                const a = row.querySelector('.account-address')!.getBoundingClientRect();
                const r = row.getBoundingClientRect();
                return getComputedStyle(row).direction === 'rtl' ? r.right - a.right : a.left - r.left;
            });
            expect(edge, 'the address drifted off the start edge').toBeLessThan(16);
            // Long Arabic labels push the actions to a second line rather than over the address.
            const spilled = await tile.locator('.connector-account').evaluateAll((rows) => rows.flatMap((row) => {
                const r = row.getBoundingClientRect();
                return [...row.querySelectorAll('.connector-account-who, .account-address, .connector-status, button')].filter((el) => {
                    const b = el.getBoundingClientRect();
                    const range = document.createRange();
                    range.selectNodeContents(el);
                    const text = range.getBoundingClientRect();
                    return Math.min(b.left, text.left) < r.left - 1 || Math.max(b.right, text.right) > r.right + 1
                        || (el.scrollWidth > el.clientWidth + 1 && el.clientWidth > 0);
                }).map((el) => `${el.className || el.tagName}: ${el.textContent}`);
            }));
            expect(spilled, 'an account row spills out of its box').toEqual([]);

            await tile.locator('.connector-account').nth(1).locator('.connector-account-actions .btn-secondary').last().click();
            const ask = page.locator('.confirm-sheet');
            await expect(ask).toContainText('jane.work@example.com');
            await shot(page, `connectors-${locale}-accounts-disconnect`);
            expect(await audit(page)).toEqual([]);
        });

        test('one account: unchanged, plus a quiet link to add another', async ({ page }) => {
            await openConnectors(page, [MULTI_ACCOUNT_GOOGLE([{ account_id: 'a1', email: 'jane@example.com', status: 'ok', is_default: true }])]);
            const tile = page.locator('.connector-tile', { hasText: 'Google' });
            await tile.locator('.connector-tile-header').click();
            await expect(tile.locator('.connector-add-account')).toBeVisible();
            await expect(tile.locator('.connector-account')).toHaveCount(0);
            await tile.locator('.configure-actions').scrollIntoViewIfNeeded();
            await shot(page, `connectors-${locale}-accounts-one`);
            expect(await audit(page)).toEqual([]);
        });

        test('a Disconnect that finds several accounts names them all and asks first', async ({ page }) => {
            await openConnectors(page, [MULTI_ACCOUNT_GOOGLE([{ account_id: 'a1', email: 'jane@example.com', status: 'ok', is_default: true }])]);
            // Another window added sam@ since this tile loaded, so the server refuses a plain disconnect.
            await page.route('**/api/connectors/google', (route) => (route.request().method() === 'DELETE' ? route.fulfill({
                status: 409,
                json: { detail: {
                    error: 'account_choice_required', connector_id: 'google', choices: ['jane@example.com', 'sam@example.com'],
                    message: 'google has 2 connected accounts (jane@example.com, sam@example.com). Choose one to disconnect, or disconnect them all.',
                } },
            }) : route.fallback()));
            const tile = page.locator('.connector-tile', { hasText: 'Google' });
            await tile.locator('.connector-tile-header').click();
            await tile.locator('.configure-actions .btn-secondary').click();
            const ask = page.getByRole('alertdialog');
            await expect(ask).toContainText('Google');
            await shot(page, `connectors-${locale}-disconnect-ask`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.confirm-sheet', 'bdi')).toEqual([]);
            await ask.locator('.btn-danger').click();
            await expect(ask.locator('.confirm-accounts li')).toHaveCount(2);
            await shot(page, `connectors-${locale}-disconnect-all`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.confirm-sheet', 'bdi')).toEqual([]);
        });

        test('phone width: a long account stays on screen', async ({ page }) => {
            await page.setViewportSize({ width: 390, height: 844 });
            await open(page, '', locale, (p) => withConnectors(p));
            await page.getByRole('button', { name: /Open sidebar/ }).click();
            await page.getByRole('button', { name: /Settings/ }).first().click();
            await openSection(page.getByRole('dialog'), 'connectors');
            await expect(page.locator('.connector-tile').first()).toBeVisible();
            await shot(page, `connectors-${locale}-phone`);
            expect(await audit(page)).toEqual([]);
        });
    });
}

for (const locale of ['ar', 'en']) {
    for (const [state, status] of Object.entries(DISCORD_STATES)) {
        test(`settings messaging: discord ${state} (${locale})`, async ({ page }) => {
            await open(page, '', locale, (p) => withDiscord(p, status));
            await page.getByRole('button', { name: /Settings/ }).first().click();
            await openSection(page.getByRole('dialog'), 'messaging');
            await expect(page.locator('.messaging-card')).toBeVisible();
            await expect(page.locator('.settings-pane > .settings-hint .spin')).toHaveCount(0);
            await shot(page, `messaging-${locale}-${state}`);
            await scrollPane(page, 'bottom');
            await shot(page, `messaging-${locale}-${state}-end`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page)).toEqual([]);
        });
    }

    test(`settings messaging: disconnect confirmation (${locale})`, async ({ page }) => {
        await open(page, '', locale, (p) => withDiscord(p, DISCORD_STATES.connected));
        await page.getByRole('button', { name: /Settings/ }).first().click();
        await openSection(page.getByRole('dialog'), 'messaging');
        await page.locator('.messaging-footer .btn-danger').click();
        await expect(page.getByRole('alertdialog')).toBeVisible();
        await shot(page, `messaging-${locale}-disconnect`);
        expect(await audit(page)).toEqual([]);
    });

    test(`settings messaging: phone width while pairing (${locale})`, async ({ page }) => {
        await page.setViewportSize({ width: 390, height: 844 });
        await open(page, '', locale, (p) => withDiscord(p, DISCORD_STATES.pairing));
        await page.getByRole('button', { name: /Open sidebar/ }).click();
        await page.getByRole('button', { name: /Settings/ }).first().click();
        await openSection(page.getByRole('dialog'), 'messaging');
        await page.locator('.messaging-code').scrollIntoViewIfNeeded();
        await shot(page, `messaging-${locale}-phone`);
        expect(await audit(page)).toEqual([]);
    });
}

const openDevices = async (page: Page) => {
    await page.getByRole('button', { name: /Settings/ }).first().click();
    await openSection(page.getByRole('dialog'), 'devices');
    await expect(page.locator('.devices-pane')).toBeVisible();
};

for (const locale of ['ar', 'en']) {
    for (const [state, answers] of Object.entries(DEVICE_STATES)) {
        test(`settings devices: ${state} (${locale})`, async ({ page }) => {
            await open(page, '', locale, (p) => withDevices(p, answers));
            await openDevices(page);
            // A row's words wrap as one line of text, not as flex items in columns.
            for (const row of await page.locator('.devices-failed').all()) await expect(row.locator('> *')).toHaveCount(2);
            await shot(page, `devices-${locale}-${state}`);
            await scrollPane(page, 'bottom');
            await shot(page, `devices-${locale}-${state}-end`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.settings-scroll', 'bdi')).toEqual([]);
        });
    }

    test(`settings devices: pairing code shown (${locale})`, async ({ page }) => {
        await open(page, '', locale, (p) => withDevices(p, DEVICE_STATES.empty));
        await openDevices(page);
        await page.locator('.devices-pane .btn-primary').first().click();
        await expect(page.locator('.devices-qr img')).toBeVisible();
        await expect(page.locator('.devices-pairing .btn-secondary').first()).toBeVisible();
        await shot(page, `devices-${locale}-pairing`);
        expect(await audit(page)).toEqual([]);
    });

    test(`settings devices: remove and reset confirmations (${locale})`, async ({ page }) => {
        await open(page, '', locale, (p) => withDevices(p, DEVICE_STATES.waiting));
        await openDevices(page);
        await page.locator('.devices-row[data-device-id="dev-ipad"] .btn-secondary').click();
        await expect(page.getByRole('alertdialog')).toBeVisible();
        await shot(page, `devices-${locale}-remove`);
        expect(await audit(page)).toEqual([]);
        await page.keyboard.press('Escape');
        await page.locator('.devices-pane .btn-danger').click();
        await expect(page.getByRole('alertdialog')).toBeVisible();
        await shot(page, `devices-${locale}-reset`);
        expect(await audit(page)).toEqual([]);
    });

    for (const width of [390, 768]) {
        test(`settings devices: ${width} px with a device waiting (${locale})`, async ({ page }) => {
            await page.setViewportSize({ width, height: 844 });
            await open(page, '', locale, (p) => withDevices(p, DEVICE_STATES.waiting));
            await page.getByRole('button', { name: /Open sidebar/ }).click();
            await openDevices(page);
            await page.locator('.devices-row').first().scrollIntoViewIfNeeded();
            await shot(page, `devices-${locale}-${width}`);
            expect(await audit(page)).toEqual([]);
        });
    }
}

/** What an allowed iPad gave a new chat, as the PC's event stream sends it. */
const DEVICE_GRANTED = {
    type: 'device_granted', device_id: 'dev-ipad', session_id: SESSIONS[1].id, title: 'Quarterly tax receipts',
    folders: ['C:\\Users\\sara\\Documents\\Taxes\\2026 receipts and statements'], documents: 3,
};

for (const locale of ['ar', 'en']) {
    test(`a phone's grant shows on the PC as a notice that opens the chat (${locale})`, async ({ page }) => {
        await open(page, '', locale, async (p) => {
            await withDevices(p, DEVICE_STATES.waiting);
            await p.route('**/api/sessions/events', (route) => route.fulfill({
                status: 200, headers: { 'content-type': 'text/event-stream' }, body: `data: ${JSON.stringify(DEVICE_GRANTED)}\n\n`,
            }));
        });
        await page.locator('.sb-bottom-actions .sb-icon-btn').first().click();
        const item = page.locator('.notification-center .notification-item').first();
        await expect(item.locator('.notification-title')).toContainText("Someone's iPad Pro");
        // Open chat and the panel's own dismiss: nothing to allow, deny or review.
        await expect(item.locator('.notification-action-btn')).toHaveCount(1);
        await expect(item.locator('.notification-action-btn')).toContainText(locale === 'ar' ? 'فتح المحادثة' : 'Open chat');
        await expect(page.locator('.notification-center')).toBeVisible();
        await shot(page, `device-granted-${locale}`);
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.notification-center', '.notification-agent, .notification-title, .notification-message, bdi')).toEqual([]);
    });
}

/** Local times, so the picture reads the same in every time zone. */
const dueAt = (day: number, hour: number) => new Date(2026, 10, day, hour, 5).getTime() / 1000;
const automationRow = (id: number, content: string, automation: object, extra: object = {}) => ({
    id, session_id: ANSWER_SESSION, role: 'system', content, created_at: '2026-11-13T09:05:00Z', rag_sources: null, automation, ...extra,
});
const DELIVERED_IN_CHAT = [
    automationRow(901, 'Call Sam about the venue deposit.', { name: 'Call Sam', kind: 'reminder', due_at: dueAt(13, 9), late: false }),
    automationRow(902, '**3 pull requests** merged overnight:\n\n- `#481` fixes the login loop\n- `#482` updates the docs\n\nNothing needs a reply today.', { name: 'Repo digest', kind: 'summary', due_at: dueAt(12, 18), late: true }),
    automationRow(903, 'Qwen4-35B-A3B-GGUF is not downloaded. Download it in Settings › Agent & model.', { name: 'Heartbeat', kind: 'alert', due_at: dueAt(13, 9), late: false }, { failed: true }),
];
const delivery = (id: string, text: string, extra: object) => ({
    id, name: 'Call Sam', kind: 'reminder', text, due_at: dueAt(13, 9), delivered_at: dueAt(13, 9), late: false, failed: false,
    session_id: null, announced: true, read: false, ...extra,
});
const DELIVERED_AS_NOTICES = [
    delivery('n1', 'Call Sam about the venue deposit.', { read: true }),
    delivery('n2', '**3 pull requests** merged overnight:\n\n- `#481` fixes the login loop\n- `#482` updates the docs', { name: 'Repo digest', kind: 'summary', due_at: dueAt(12, 18), late: true }),
];

for (const [locale, theme] of [['ar', 'light'], ['en', 'light'], ['en', 'dark'], ['de', 'light']] as const) {
    test(`what automations say, in their chat and in the notifications (${locale} ${theme})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await answersLike(p, ANSWER_SESSION, { messages: [...MESSAGES.messages, ...DELIVERED_IN_CHAT], total: MESSAGES.messages.length + 3 });
            await p.route('**/api/automations/deliveries', (route) => route.fulfill({ json: { deliveries: DELIVERED_AS_NOTICES } }));
        }, theme);
        await expect(page.locator('.automation-note')).toHaveCount(3);
        await page.locator('.automation-note').last().scrollIntoViewIfNeeded();
        await shot(page, `automation-notes-${locale}-${theme}`);
        expect(await audit(page)).toEqual([]);
        await page.locator('.sb-bottom-actions .sb-icon-btn').first().click();
        await expect(page.locator('.notif-type-automation')).toHaveCount(2);
        await shot(page, `automation-notices-${locale}-${theme}`);
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.notification-center', '.notification-agent, .notification-automation-text, bdi')).toEqual([]);
    });
}

const openAutomations = async (page: Page) => {
    await page.getByRole('button', { name: /Settings/ }).first().click();
    await openSection(page.getByRole('dialog'), 'automations');
};

for (const locale of ['ar', 'en']) {
    test(`settings automations: list (${locale})`, async ({ page }) => {
        await open(page, '', locale, (p) => withAutomations(p, AUTOMATIONS));
        await openAutomations(page);
        await expect(page.locator('.automation-card')).toHaveCount(AUTOMATIONS.length);
        await shot(page, `automations-${locale}-list`);
        await scrollPane(page, 'bottom');
        await shot(page, `automations-${locale}-list-end`);
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page)).toEqual([]);
    });

    test(`settings automations: empty (${locale})`, async ({ page }) => {
        await open(page, '', locale, (p) => withAutomations(p, []));
        await openAutomations(page);
        await expect(page.locator('.automation-empty')).toBeVisible();
        await shot(page, `automations-${locale}-empty`);
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page)).toEqual([]);
    });

    test(`settings automations: load failed (${locale})`, async ({ page }) => {
        await open(page, '', locale, async (p) => { await p.route('**/api/automations', (route) => route.fulfill({ status: 500, json: { detail: 'automations.json is not usable: unexpected keyword. Delete it to clear your automations.' } })); });
        await openAutomations(page);
        await expect(page.locator('.settings-pane .settings-error')).toBeVisible();
        await shot(page, `automations-${locale}-failed`);
        expect(await audit(page)).toEqual([]);
    });

    test(`settings automations: remove offers Undo (${locale})`, async ({ page }) => {
        await open(page, '', locale, (p) => withAutomations(p, AUTOMATIONS));
        await openAutomations(page);
        await page.locator('.automation-card').first().locator('.btn-danger').click();
        await expect(page.getByRole('alertdialog')).toHaveCount(0);
        await expect(page.locator('.schedule-removed-notice')).toBeVisible();
        await shot(page, `automations-${locale}-remove`);
        expect(await audit(page)).toEqual([]);
    });

    test(`settings automations: phone width (${locale})`, async ({ page }) => {
        await page.setViewportSize({ width: 390, height: 844 });
        await open(page, '', locale, (p) => withAutomations(p, AUTOMATIONS));
        await page.getByRole('button', { name: /Open sidebar/ }).click();
        await openAutomations(page);
        await expect(page.locator('.automation-card').first()).toBeVisible();
        await shot(page, `automations-${locale}-phone`);
        expect(await audit(page)).toEqual([]);
    });
}

const SETTINGS_UPDATE_STATES: Array<[string, Record<string, unknown>]> = [
    ['idle', {}],
    ['available', { status: 'available', version: '0.26.0' }],
    ['downloading', { status: 'downloading', version: '0.26.0', progress: 42 }],
    ['ready', { status: 'downloaded', version: '0.26.0' }],
    ['skipped', { status: 'downloaded', version: '0.26.0', skippedVersion: '0.26.0' }],
    ['automatic', { updateMode: 'auto' }],
    ['failed', { status: 'error', error: 'net::ERR_INTERNET_DISCONNECTED' }],
    ['pinned', { pinnedVersion: 'v0.25.3', currentVersion: '0.25.3-rc.2' }],
];

for (const locale of ['ar', 'en']) {
    for (const [state, update] of SETTINGS_UPDATE_STATES) {
        test(`desktop app and updates: ${state} (${locale})`, async ({ page }) => {
            await open(page, '', locale, async (p) => { await withSettingsPanes(p); await withDesktopBridges(p, update); });
            await page.getByRole('button', { name: /Settings/ }).first().click();
            const updates = page.locator('.settings-disclosure', { hasText: /Updates/ });
            await expect(updates).toBeVisible();
            await page.locator('.settings-disclosure:not([open]) > summary').evaluateAll((els) => els.forEach((el) => (el as HTMLElement).click()));
            await updates.scrollIntoViewIfNeeded();
            await shot(page, `updates-${locale}-${state}`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page)).toEqual([]);
        });
    }

    test(`desktop app and updates: skipped, dark (${locale})`, async ({ page }) => {
        const update = { status: 'downloaded', version: '0.26.0', skippedVersion: '0.26.0' };
        await open(page, '', locale, async (p) => { await withSettingsPanes(p); await withDesktopBridges(p, update); }, 'dark');
        await page.getByRole('button', { name: /Settings/ }).first().click();
        const updates = page.locator('.settings-disclosure', { hasText: /Updates/ });
        await expect(updates).toBeVisible();
        await updates.scrollIntoViewIfNeeded();
        await shot(page, `updates-${locale}-skipped-dark`);
        expect(await audit(page)).toEqual([]);
    });

    test(`desktop app and updates: skipped, phone width (${locale})`, async ({ page }) => {
        await page.setViewportSize({ width: 390, height: 844 });
        const update = { status: 'downloaded', version: '0.26.0', skippedVersion: '0.26.0' };
        await open(page, '', locale, async (p) => { await withSettingsPanes(p); await withDesktopBridges(p, update); });
        await page.getByRole('button', { name: /Open sidebar/ }).click();
        await page.getByRole('button', { name: /Settings/ }).first().click();
        await openSection(page.getByRole('dialog'), 'general');
        const updates = page.locator('.settings-disclosure', { hasText: /Updates/ });
        await expect(updates).toBeVisible();
        await page.locator('#updates-mode').scrollIntoViewIfNeeded();
        await expect(page.locator('#updates-mode')).toBeInViewport({ ratio: 1 });
        await shot(page, `updates-${locale}-skipped-phone`);
        expect(await audit(page)).toEqual([]);
    });

    test(`desktop app and updates: status unreadable (${locale})`, async ({ page }) => {
        const failure = "Error invoking remote method 'gaia-updater:get-status': Error: No handler registered for 'gaia-updater:get-status'";
        await open(page, '', locale, async (p) => { await withSettingsPanes(p); await withDesktopBridges(p, {}, undefined, failure); });
        await page.getByRole('button', { name: /Settings/ }).first().click();
        const updates = page.locator('.settings-disclosure', { hasText: /Updates/ });
        await expect(updates).toHaveAttribute('open', '');
        await expect(updates).toContainText(locale === 'ar' ? 'تعذّرت قراءة حالة التحديث' : "Couldn't read the update status");
        await expect(updates).not.toContainText(/up to date|محدّث/);
        await expect(updates).not.toContainText(/handler|gaia-updater/i);
        await expect(updates.getByRole('button', { name: locale === 'ar' ? 'إعادة المحاولة' : 'Try again' })).toBeVisible();
        await updates.scrollIntoViewIfNeeded();
        await shot(page, `updates-${locale}-unreadable`);
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page)).toEqual([]);
    });

    test(`desktop app on a desktop with no tray (${locale})`, async ({ page }) => {
        await open(page, '', locale, async (p) => {
            await withSettingsPanes(p);
            await withDesktopBridges(p, {}, { available: false, reason: 'no-host' });
        });
        await page.getByRole('button', { name: /Settings/ }).first().click();
        const desktop = page.locator('.settings-disclosure', { hasText: /Desktop app|تطبيق سطح المكتب/ });
        await expect(desktop).toBeVisible();
        await page.locator('.settings-disclosure:not([open]) > summary').evaluateAll((els) => els.forEach((el) => (el as HTMLElement).click()));
        await desktop.scrollIntoViewIfNeeded();
        await expect(desktop.locator('#desktop-minimizeToTray-hint')).not.toContainText('AppIndicator');
        await expect(desktop.locator('#desktop-minimizeToTray-hint')).toContainText(locale === 'ar' ? 'شريط التطبيقات' : 'dock');
        await shot(page, `desktop-${locale}-no-tray`);
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page)).toEqual([]);
    });

    test(`notifications on the desktop app (${locale})`, async ({ page }) => {
        await open(page, '', locale, async (p) => { await withSettingsPanes(p); await withDesktopBridges(p); });
        await page.getByRole('button', { name: /Settings/ }).first().click();
        await openSection(page.getByRole('dialog'), 'notifications');
        await expect(page.locator('#battery-floor')).toBeVisible();
        await shot(page, `notifications-${locale}-desktop`);
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page)).toEqual([]);
    });

    test(`notifications test banner sent (${locale})`, async ({ page }) => {
        await open(page, '', locale, async (p) => {
            await withSettingsPanes(p);
            await withDesktopBridges(p);
            await p.addInitScript(() => {
                const api = (window as unknown as { gaiaAPI: Record<string, Record<string, unknown>> }).gaiaAPI;
                const stubbed = api.notification;
                api.notification = new Proxy({ show: async () => true }, {
                    get: (t, key) => (key in t ? t[key as keyof typeof t] : stubbed[key as string]),
                });
            });
        });
        await page.getByRole('button', { name: /Settings/ }).first().click();
        await openSection(page.getByRole('dialog'), 'notifications');
        await page.getByRole('button', { name: locale === 'ar' ? 'إرسال إشعار تجريبي' : 'Send a test banner' }).click();
        await expect(page.locator('.settings-pane [role="status"]')).toContainText('GAIA');
        await shot(page, `notifications-${locale}-test-sent`);
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page)).toEqual([]);
    });
}

/** Visible text left in English on an Arabic screen; names and paths sit in <bdi>. */
const untranslated = (page: Page, within = '.settings-scroll', userText = 'bdi'): Promise<string[]> =>
    page.evaluate(([selector, skip]) => {
        const root = document.querySelector(selector) as Element;
        const left = new Set<string>();
        const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
        for (let n = walker.nextNode(); n; n = walker.nextNode()) {
            const text = n.textContent?.trim() ?? '';
            const el = n.parentElement as Element;
            if (!/[A-Za-z]{3}/.test(text) || /[\u0600-\u06ff]/.test(text) || !el.checkVisibility()) continue;
            if (el.closest(`.i18n-gloss, code, bdi, kbd, select, .provider-tab, .skill-row-name, .connector-tile-type, .beta-badge, .status-label, .status-value, ${skip}`)) continue;
            left.add(text.slice(0, 60));
        }
        return [...left];
    }, [within, userText]);

const LOCAL_STATUS = {
    state: 'loaded', active_model: 'Gemma-4-E4B-it-GGUF', active_display_name: 'Gemma 4 E4B', active_remote: false,
    model: 'Gemma-4-E4B-it-GGUF', display_name: 'Gemma 4 E4B',
    placement: { device: 'gpu', backend: 'vulkan', label: 'GPU · Vulkan', source: 'reported', warning: null },
    ctx_size: 65536, memory: { source: 'AMD iGPU', total_gb: 112, free_gb: 80.5, model_gb: 30.8 }, memory_error: null,
    error: null, base_url: 'http://127.0.0.1:13305', owner: 'gaia', busy: false, restarting: false, restart_error: null,
};

const POPOVER_STATES: Array<[string, Record<string, unknown>]> = [
    ['local', LOCAL_STATUS],
    ['cloud', { ...LOCAL_STATUS, active_model: 'deepseek-v4p1-flash-1214', active_display_name: 'DeepSeek V4.1 Flash', active_remote: true }],
];

for (const locale of ['ar', 'en']) {
    for (const [state, status] of POPOVER_STATES) {
        test(`sidebar model-status popover: ${state} (${locale})`, async ({ page }) => {
            await open(page, '', locale, async (p) => { await p.route('**/api/providers/local/status', (route) => route.fulfill({ json: status })); });
            await page.locator('.sb-location').click();
            const popover = page.locator('.popover .model-status');
            await expect(popover.locator('.model-status-grid')).toBeVisible();
            await shot(page, `model-status-${locale}-${state}`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.popover .model-status')).toEqual([]);
        });
    }
}

// The backend words a down server in English; the popover must word it itself.
const SERVER_DOWN = (owner: 'gaia' | 'user') => ({
    ...LOCAL_STATUS, state: 'stopped', model: null, display_name: null, placement: null, ctx_size: null, memory: null, owner,
    error: `The model server isn't answering at ${LOCAL_STATUS.base_url}. `
        + (owner === 'gaia' ? 'Restart starts it.' : "GAIA doesn't start a server it doesn't run; start it yourself."),
    error_detail: `The local model server is not reachable at ${LOCAL_STATUS.base_url} (connection refused).`,
    error_cause: 'model_server_down',
});

for (const locale of ['ar', 'en']) {
    for (const owner of ['gaia', 'user'] as const) {
        test(`sidebar model-status popover: server not answering, ${owner}'s server (${locale})`, async ({ page }) => {
            await open(page, '', locale, async (p) => { await p.route('**/api/providers/local/status', (route) => route.fulfill({ json: SERVER_DOWN(owner) })); });
            await page.locator('.sb-location').click();
            const alert = page.locator('.popover .model-status .settings-error[role="alert"]');
            await expect(alert).toBeVisible();
            await expect(alert.locator('bdi[dir="ltr"]').first()).toHaveText(LOCAL_STATUS.base_url);
            if (locale === 'ar') await expect(alert).toContainText('خادم النماذج لا يستجيب');
            await shot(page, `model-status-${locale}-server-down-${owner}`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.popover .model-status')).toEqual([]);
        });

        test(`session panel Runs on: server not answering, ${owner}'s server (${locale})`, async ({ page }) => {
            await withPanelOpen(page);
            await open(page, `#${ANSWER_SESSION}`, locale, async (p) => { await p.route('**/api/providers/local/status', (route) => route.fulfill({ json: SERVER_DOWN(owner) })); });
            const row = page.locator('.session-panel .sp-row').filter({ has: page.locator('.sp-error') });
            await row.scrollIntoViewIfNeeded();
            const error = row.locator('.sp-error');
            await expect(error).toBeVisible();
            await expect(error.locator('bdi[dir="ltr"]').first()).toHaveText(LOCAL_STATUS.base_url);
            if (locale === 'ar') await expect(error).toContainText('خادم النماذج لا يستجيب');
            await shot(page, `session-panel-runs-on-${locale}-server-down-${owner}`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.session-panel .sp-row:has(.sp-error)')).toEqual([]);
        });
    }
}

const OPENCODE = 'opencode.big-model';

for (const locale of ['ar', 'en']) {
    test(`a cloud model learned from Lemonade's list reads as cloud (${locale})`, async ({ page }) => {
        await open(page, '', locale, async (p) => {
            await withModelPage(p, MODEL_LIST, SETUP_PLAN);
            // No chats yet, so the chip goes by the picked model alone.
            await p.route((url) => url.pathname === '/api/sessions', (route) => route.fulfill({ json: { sessions: [], total: 0 } }));
            await p.route('**/api/providers/active', (route) => route.fulfill({
                json: {
                    provider: 'local', model: OPENCODE, display_name: 'big-model', label: 'big-model · opencode', remote: true,
                    provider_name: 'opencode', downloaded: null, inference_remote: true, inference_description: null,
                    is_default: false, restore: { status: 'none', message: null },
                },
            }));
        });
        await expect(page.getByText(/downloaded yet/)).toHaveCount(0);
        // The chip says where chat runs; the model and who answers it are a hover away.
        await expect(modeChip(page)).toContainText(locale === 'ar' ? 'سحابي' : 'Cloud');
        await expect(modeChip(page)).toHaveAttribute('title', /big-model.*opencode/);
        await shot(page, `chip-${locale}-cloud-from-lemonade-list`);
        await showSidebar(page);
        await page.getByRole('button', { name: /Settings/ }).first().click();
        await openSection(page.getByRole('dialog'), 'model');
        await expect(page.locator('.run-mode-card').first()).toBeVisible();
        await expect(page.getByText(/downloaded yet/)).toHaveCount(0);
        await shot(page, `model-${locale}-cloud-from-lemonade-list`);
        expect(await audit(page)).toEqual([]);
    });
}

const FLASH = 'fireworks.deepseek-v4p1-flash-1214';

/** The answer chat on DeepSeek on Fireworks, with three priced answers and a stopped one. */
async function withCloudSpending(page: Page): Promise<void> {
    const sessions = SESSIONS.map((s) => (s.id === ANSWER_SESSION
        ? { ...s, model: FLASH, effective_model: FLASH, inference_remote: true, inference_provider: 'fireworks', inference_provider_name: 'Fireworks AI' }
        : s));
    await page.route((url) => url.pathname === '/api/sessions', (route) => route.fulfill({ json: { sessions, total: sessions.length } }));
    await page.route('**/api/providers/active', (route) => route.fulfill({
        json: { provider: 'fireworks', model: FLASH, label: 'DeepSeek V4.1 Flash', remote: true, is_default: false, restore: { status: 'none', message: null } },
    }));
    const at = (minutesAgo: number) => new Date(NOW.getTime() - minutesAgo * 60_000).toISOString();
    await page.route((url) => url.pathname === `/api/spending/chat/${ANSWER_SESSION}`, (route) => route.fulfill({
        json: {
            paid: true, model: FLASH, price_source: 'Fireworks AI list price',
            chat: {
                usd: 0.0431, answers: 4, unpriced_answers: 1,
                items: [
                    { message_id: 2, created_at: at(40), model: 'DeepSeek V4.1 Flash', kind: 'estimate', usd: 0.0214 },
                    { message_id: 4, created_at: at(25), model: 'DeepSeek V4.1 Flash', kind: 'estimate', usd: 0.0008 },
                    { message_id: 6, created_at: at(12), model: 'DeepSeek V4.1 Flash', kind: 'unreported', usd: null },
                    { message_id: 8, created_at: at(2), model: 'DeepSeek V4.1 Flash', kind: 'estimate', usd: 0.0209 },
                ],
            },
            today: { usd: 0.3127, answers: 19, unpriced_answers: 1, chats: 5, since: NOW.toISOString() },
        },
    }));
}

for (const locale of ['ar', 'en']) {
    // Fonts differ by OS, so a row that fits on one PC runs past the panel's edge on another. Narrowest panel, longest row.
    test(`a cloud chat's rows stay inside the session panel at its narrowest (${locale})`, async ({ page }) => {
        await withPanelOpen(page);
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await withCloudSpending(p);
            await p.addInitScript(() => window.localStorage.setItem('gaia.sessionPanel.width', '280'));
        });
        const panel = page.locator('.session-panel');
        await expect(panel.locator('.sp-row.is-remote')).toBeVisible();
        expect(Math.round((await panel.boundingBox())!.width)).toBe(280);
        expect(await audit(page)).toEqual([]);
expect(await forcedLeftToRight(page)).toEqual([]);
        await shot(page, `session-panel-cloud-narrow-${locale}`);
    });

    test(`cloud spending chip and breakdown (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withCloudSpending);
        const chip = page.locator('.spend-meter');
        await expect(chip).toContainText('$0.04');
        await expect(chip).toContainText('$0.31');
        await shot(page, `spend-chip-${locale}`);
        expect(await audit(page)).toEqual([]);
        await chip.click();
        await expect(page.locator('.spend-meter-answers .context-meter-row')).toHaveCount(4);
        await shot(page, `spend-popover-${locale}`);
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.spend-meter-panel')).toEqual([]);
    });
}

const MONTH_SPENDING = {
    month: '2026-10', total_usd: 3.42, turns: 37, unpriced_turns: 4, unreported_turns: 5,
    limit_usd: 20, state: 'ok', by_model: [], price_source: 'list price', may_raise: true,
};

for (const locale of ['ar', 'en']) {
    test(`monthly spending headline leaves out unpriced and unreported turns (${locale})`, async ({ page }) => {
        await openModelPage(page, locale);
        await page.route((url) => url.pathname === '/api/spending', (route) => route.fulfill({ json: MONTH_SPENDING }));
        await page.getByRole('radio', { name: /Fireworks AI/ }).click();
        const spending = page.locator('section.spending');
        await expect(spending.locator('.spending-total')).toContainText('$3.42');
        await expect(spending.locator('.spending-total')).toContainText('$20');
        await expect(spending.locator('.spending-total')).toContainText(locale === 'ar' ? 'أدوار المحادثة السحابية: 28' : /28 cloud chat turns/);
        await expect(spending.locator('p.settings-hint')).toHaveCount(2);
        await expect(spending.locator('p.settings-hint').nth(0)).toContainText(locale === 'ar' ? '(4)' : 'Plus 4 turns on models with an unknown price');
        await expect(spending.locator('p.settings-hint').nth(1)).toContainText(locale === 'ar' ? '(5)' : 'Plus 5 turns whose usage wasn’t reported');
        await spending.scrollIntoViewIfNeeded();
        await scrollPane(page, 'bottom');
        await shot(page, `spending-month-${locale}`);
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, 'section.spending')).toEqual([]);
    });
}

for (const locale of ['ar', 'en']) {
    test(`monthly spending limit over mobile access can only be lowered (${locale})`, async ({ page }) => {
        await openModelPage(page, locale);
        await page.route((url) => url.pathname === '/api/spending', (route) => route.fulfill({
            json: { ...MONTH_SPENDING, total_usd: 21.5, state: 'reached', may_raise: false },
        }));
        await page.getByRole('radio', { name: /Fireworks AI/ }).click();
        const spending = page.locator('section.spending');
        await expect(spending.locator('p[role="note"]')).toBeVisible();
        await expect(spending.getByRole('button')).toHaveCount(1);
        await spending.scrollIntoViewIfNeeded();
        await scrollPane(page, 'bottom');
        await shot(page, `spending-phone-${locale}`);
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, 'section.spending')).toEqual([]);
    });
}

test('no spending chip on a model on this PC', async ({ page }) => {
    await open(page, `#${ANSWER_SESSION}`, 'en');
    await expect(page.getByText('Action items from Aug 28')).toBeVisible();
    await expect(page.locator('.spend-meter')).toHaveCount(0);
});

for (const section of ['general', 'features', 'permissions', 'skills', 'memory', 'notifications', 'privacy', 'advanced', 'developer', 'about'] as const) {
    test(`settings ${section} pane has no leftover English`, async ({ page }) => {
        await open(page, '', 'ar', withSettingsPanes);
        await page.getByRole('button', { name: /Settings/ }).first().click();
        await openSection(page.getByRole('dialog'), section);
        await expect(page.locator(PAGE_TITLE)).toBeVisible();
        await expect(page.locator('.loading-text, .spin')).toHaveCount(0);
        await page.locator('.settings-disclosure:not([open]) > summary, .settings-more:not([open]) > summary').evaluateAll((els) => els.forEach((el) => (el as HTMLElement).click()));
        await page.waitForTimeout(100);
        expect(await untranslated(page)).toEqual([]);
        expect(await barePaths(page)).toEqual([]);
    });
}

/**
 * Paths starting `~/` or `.dir/` on an Arabic screen outside an LTR isolate or `<bdi dir="ltr">`,
 * where bidi moves the leading punctuation to the far end ("gaia/skills./~").
 */
const barePaths = (page: Page): Promise<string[]> =>
    page.evaluate(() => {
        const root = document.querySelector('.settings-scroll') as Element;
        const bare: string[] = [];
        const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
        for (let n = walker.nextNode(); n; n = walker.nextNode()) {
            const text = n.textContent ?? '';
            const path = /(?:^|[\s(])(?:~\/|\.[A-Za-z][\w-]*\/)/;
            if (!path.test(text) || n.parentElement?.closest('bdi[dir="ltr"]')) continue;
            const stripped = text.replace(/[⁦⁨][^⁦-⁩]*⁩/g, '');
            if (path.test(stripped)) bare.push(text.trim().slice(0, 60));
        }
        return bare;
    });

/** Schedules with a failed run, a chat to open and a run history; and a "when" GAIA can't read. */
async function withSchedules(page: Page, schedules: unknown[] = SCHEDULE_ROWS): Promise<void> {
    await page.route('**/api/schedules', (route) => route.fulfill({ json: { schedules, total: schedules.length } }));
    await page.route('**/api/schedules/*/results*', (route) => route.fulfill({
        json: { results: [
            { id: 'r1', task_id: 's1', executed_at: new Date(NOW.getTime() - 7 * 60_000).toISOString(), result: '3 new items', error: null },
            { id: 'r2', task_id: 's1', executed_at: new Date(NOW.getTime() - 3 * 3_600_000).toISOString(), result: null, error: 'The model server stopped.' },
        ] },
    }));
    await page.route('**/api/schedules/parse', (route) => route.fulfill({
        json: route.request().postDataJSON().input === 'every 2m'
            ? { interval_seconds: 120, time_of_day: null, start_hour: null, end_hour: null, days_of_week: null, description: 'Every 2 minutes', description_parts: { ...NO_PARTS, kind: 'every', count: 2, unit: 'minute' }, next_run_at: new Date(NOW.getTime() + 120_000).toISOString(), valid: true }
            : { interval_seconds: 0, time_of_day: null, start_hour: null, end_hour: null, days_of_week: null, description: "25:00 isn't a time — use 0:00–23:59.", description_parts: null, next_run_at: null, valid: false },
    }));
}

const NO_PARTS = { kind: 'every', count: null, unit: null, days: null, time: null, start_hour: null, end_hour: null };

const SCHEDULE_ROW = {
    id: 's1', name: 'Morning brief', interval_seconds: 86_400, prompt: 'Summarize my unread email and calendar for today',
    status: 'active', created_at: null, last_run_at: new Date(NOW.getTime() - 7 * 60_000).toISOString(),
    next_run_at: new Date(NOW.getTime() + 17 * 60_000).toISOString(), last_result: '3 new items', run_count: 9, error_count: 1,
    session_id: 'chat-1', schedule_config: null, description: 'Weekdays at 8:00 AM', last_error: 'The model server stopped.',
    description_parts: { ...NO_PARTS, kind: 'days', days: [0, 1, 2, 3, 4], time: '08:00' },
};
const SCHEDULE_ROWS = [
    SCHEDULE_ROW,
    {
        ...SCHEDULE_ROW, id: 's2', name: 'Weekly budget check-in', status: 'paused', next_run_at: null, error_count: 0, last_error: null, session_id: null,
        description: 'Every Monday, Wednesday at 9:00 AM', description_parts: { ...NO_PARTS, kind: 'days', days: [0, 2], time: '09:00' },
    },
    {
        ...SCHEDULE_ROW, id: 's3', name: 'Inbox sweep', last_error: null, error_count: 0, session_id: null,
        description: 'Every 2 hours, 8:00 AM - 6:00 PM, weekdays',
        description_parts: { ...NO_PARTS, kind: 'window', count: 2, unit: 'hour', start_hour: 8, end_hour: 18, days: [0, 1, 2, 3, 4] },
    },
    {
        ...SCHEDULE_ROW, id: 's4', name: 'Long instructions', last_error: null, error_count: 0, session_id: null,
        prompt: 'لخّص رسائل البريد الإلكتروني غير المقروءة وأحداث التقويم لهذا اليوم، ثم رتّبها حسب الأهمية، وأضف إلى كل عنصر سطراً يوضّح الإجراء المطلوب منّي، وإن وجدت اجتماعات متعارضة فاذكرها أولاً مع اقتراح لحلّ التعارض، وأنهِ الملخص بقائمة قصيرة بما يمكن تأجيله إلى الأسبوع القادم دون أي ضرر على العمل. ثم أرسل الملخص إليّ في الصباح وذكّرني بأي موعد نهائي يقترب خلال الأيام الثلاثة القادمة، واقترح وقتاً هادئاً للتركيز في كل يوم، وراجع المهام المتأخرة من الأسبوع الماضي، واكتب لكل واحدة منها خطوة صغيرة تالية يمكنني إنجازها في أقل من ربع ساعة، ثم اختم بجملة واحدة تلخّص أهم ما يجب إنجازه اليوم.',
    },
];

/** Titles, labels and placeholders in the schedules dialog that carry no Arabic. */
const untranslatedAttributes = (page: Page): Promise<string[]> =>
    page.locator('.schedule-modal').evaluate((root) =>
        [root.closest('[role="dialog"]')!, ...root.querySelectorAll('[title]:not([dir="auto"]), [aria-label], [placeholder]')].flatMap((el) =>
            ['aria-label', 'placeholder', 'title']
                .map((a) => el.getAttribute(a) ?? '')
                .filter((v) => /[A-Za-z]{3}/.test(v) && !/[؀-ۿ]/.test(v))));

for (const locale of ['ar', 'en']) {
    test.describe(`scheduled tasks (${locale})`, () => {
        const openSchedules = async (page: Page, schedules?: unknown[], theme: 'light' | 'dark' = 'light') => {
            await open(page, '', locale, (p) => withSchedules(p, schedules), theme);
            const tools = page.locator('.sb-tools-toggle');
            await expect(tools).toBeVisible();
            if (await tools.getAttribute('aria-expanded') === 'false') await tools.click();
            await page.locator('.sb').getByRole('button', { name: locale === 'ar' ? /المجدولة/ : /^Scheduled$/ }).click();
            await expect(page.locator('.schedule-modal')).toBeVisible();
        };
        const check = async (page: Page, name: string) => {
            await shot(page, `schedules-${locale}-${name}`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') {
                expect(await untranslated(page, '.schedule-modal', '[dir="auto"], textarea')).toEqual([]);
                expect(await untranslatedAttributes(page)).toEqual([]);
            }
        };

        test('with what GAIA set up in chat', async ({ page }) => {
            await open(page, '', locale, async (p) => {
                await withSchedules(p, undefined);
                await withAutomations(p, AUTOMATIONS.slice(0, 2));
            });
            await page.locator('.sb-tools-toggle').click();
            await page.locator('.sb').getByRole('button', { name: locale === 'ar' ? /المجدولة/ : /^Scheduled$/ }).click();
            await expect(page.locator('.schedule-card.automation')).toHaveCount(2);
            await page.locator('.schedule-card.automation').first().scrollIntoViewIfNeeded();
            await check(page, 'automations');
        });

        test('empty', async ({ page }) => {
            await openSchedules(page, []);
            await expect(page.locator('.schedule-empty')).toBeVisible();
            await check(page, 'empty');
        });

        test('list with a failed run and its history open', async ({ page }) => {
            await openSchedules(page);
            await page.locator('.schedule-card').first().click();
            await expect(page.locator('.schedule-result-item')).toHaveCount(2);
            await check(page, 'list');
        });

        for (const width of [390, 1280]) {
            test(`a failed Run now says why in the interface language, at ${width} wide`, async ({ page }) => {
                // A rejection that is not an Error is the case the catalog's own wording covers.
                await page.addInitScript(() => {
                    const real = window.fetch.bind(window);
                    window.fetch = (input, init) =>
                        /\/api\/schedules\/[^/]+\/run/.test(String(input instanceof Request ? input.url : input))
                            ? Promise.reject('offline')
                            : real(input, init);
                });
                await page.setViewportSize({ width, height: 844 });
                await open(page, '', locale, (p) => withSchedules(p));
                if (width < 600) await page.getByRole('button', { name: locale === 'ar' ? /فتح الشريط الجانبي/ : 'Open sidebar' }).click();
                await page.locator('.sb-tools-toggle').click();
                await page.locator('.sb').getByRole('button', { name: locale === 'ar' ? /المجدولة/ : /^Scheduled$/ }).click();
                await expect(page.locator('.schedule-modal')).toBeVisible();
                await page.locator('.schedule-card').first().getByRole('button', { name: locale === 'ar' ? /تشغيل الآن/ : /Run now/ }).click();
                const error = page.locator('.schedule-action-error');
                await expect(error).toContainText(locale === 'ar' ? 'تعذّر تشغيل المهمة المجدولة الآن' : 'Could not run the schedule now');
                // The sidebar drawer waits behind the dialog at phone width; judge the dialog.
                await shot(page, `schedules-${locale}-run-failed-${width}`);
                expect((await audit(page)).filter((p) => p.includes('schedule') || p.includes('scrolls sideways'))).toEqual([]);
                if (locale === 'ar') expect(await untranslated(page, '.schedule-modal', '[dir="auto"], textarea')).toEqual([]);
            });
        }

        test('a long prompt stops at three lines inside its card', async ({ page }) => {
            await openSchedules(page);
            const card = page.locator('.schedule-card', { hasText: 'Long instructions' });
            const prompt = card.locator('.schedule-card-prompt');
            await expect(prompt).toBeVisible();
            const m = await prompt.evaluate((el) => ({
                scroll: el.scrollHeight, client: el.clientHeight,
                line: parseFloat(getComputedStyle(el).lineHeight) || parseFloat(getComputedStyle(el).fontSize) * 1.5,
                inside: el.getBoundingClientRect().bottom <= el.closest('.schedule-card')!.getBoundingClientRect().bottom + 1,
            }));
            expect(m.scroll).toBeGreaterThan(m.client);
            expect(m.client).toBeLessThanOrEqual(m.line * 3 + 2);
            expect(m.inside).toBe(true);
            await shot(page, `schedules-${locale}-long-prompt`);
        });

        test('the info line moves whole items to a new line instead of squeezing them into columns', async ({ page }) => {
            await openSchedules(page);
            const meta = page.locator('.schedule-card-meta').first();
            await expect(meta).toBeVisible();
            expect(await meta.evaluate((el) => getComputedStyle(el).flexWrap)).toBe('wrap');
        });

        if (locale === 'en') {
            test('a short Arabic prompt sits on the same edge as the card name', async ({ page }) => {
                await openSchedules(page, [{ ...SCHEDULE_ROW, id: 's7', name: 'ملخص الصباح', prompt: 'لخّص ملاحظاتي غير المقروءة.' }]);
                const card = page.locator('.schedule-card').first();
                const textLeft = (selector: string) => card.locator(selector).evaluate((el) => {
                    const range = document.createRange();
                    range.selectNodeContents(el);
                    return range.getBoundingClientRect().left;
                });
                expect(Math.abs((await textLeft('.schedule-card-prompt')) - (await textLeft('.schedule-card-name'))), 'the prompt jumped to the far side of the card').toBeLessThan(2);
            });
        }

        test('new schedule, nothing typed yet', async ({ page }) => {
            await openSchedules(page, []);
            await page.locator('.schedule-modal .btn-primary').click();
            await expect(page.locator('.schedule-nl-input')).toBeVisible();
            await check(page, 'form-empty');
        });

        test('new schedule with a "when" GAIA can read', async ({ page }) => {
            await openSchedules(page, []);
            await page.locator('.schedule-modal .btn-primary').click();
            await page.locator('.schedule-nl-input').fill('every 2m');
            await expect(page.locator('.schedule-parsed-preview.valid')).toBeVisible();
            await check(page, 'form-valid');
        });

        // A schedule couldn't be changed: you deleted it and typed it in again.
        test('editing a schedule', async ({ page }) => {
            await openSchedules(page);
            await page.locator('.schedule-card').first().getByRole('button', { name: locale === 'ar' ? /تعديل/ : /^Edit$/ }).click();
            await expect(page.locator('.schedule-form-title')).toBeVisible();
            await expect(page.locator('.schedule-nl-input')).toHaveValue('Weekdays at 8:00 AM');
            await expect(page.locator('.schedule-form-title')).toContainText(SCHEDULE_ROW.name);
            await expect(page.locator('.schedule-create-form input[readonly]')).toHaveCount(0);
            await expect(page.locator('.schedule-prompt-input')).toHaveValue(SCHEDULE_ROW.prompt);
            await check(page, 'form-edit');
        });

        test('a long name wraps inside the schedule edit heading', async ({ page }) => {
            const name = (locale === 'ar' ? 'ملخصالأسبوع' : 'WeeklyBrief').repeat(10);
            await openSchedules(page, [{ ...SCHEDULE_ROW, name }]);
            await page.locator('.schedule-card').getByRole('button', { name: locale === 'ar' ? /تعديل/ : /^Edit$/ }).click();
            const title = page.locator('.schedule-form-title');
            await expect(title).toContainText(name);
            expect(await title.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
            await check(page, 'form-edit-long-name');
        });

        test('new schedule with a "when" GAIA cannot read', async ({ page }) => {
            await openSchedules(page);
            await page.locator('.schedule-modal .btn-primary').click();
            await page.locator('.schedule-nl-input').fill('daily at 25:00');
            await expect(page.locator('.schedule-parsed-hint')).toBeVisible();
            await check(page, 'form-invalid');
        });

        test('new schedule with a "when" typed in Arabic', async ({ page }) => {
            await openSchedules(page, []);
            await page.locator('.schedule-modal .btn-primary').click();
            await page.locator('.schedule-nl-input').fill('كل يوم الساعة 8 صباحا');
            await expect(page.locator('.schedule-parsed-preview.invalid')).toBeVisible();
            await expect(page.locator('.schedule-field-hint')).toBeVisible();
            await expect(page.locator('.schedule-parsed-hint')).toHaveCount(0);
            await check(page, 'form-arabic-input');
        });

        // Deleting no longer asks first: the card goes, Undo is offered, and only
        // when its window runs out does the delete commit.
        for (const theme of ['light', 'dark'] as const) {
            test(`deleting a schedule offers Undo, and Undo restores it (${theme})`, async ({ page }) => {
                await openSchedules(page, undefined, theme);
                await page.locator('.schedule-card').first().locator('.btn-sm.danger').click();
                const notice = page.locator('.schedule-removed-notice');
                await expect(notice).toBeVisible();
                await expect(page.locator('.schedule-card')).toHaveCount(SCHEDULE_ROWS.length - 1);
                await expect(page.locator('.schedule-undo')).toBeFocused();
                await shot(page, `schedules-${locale}-deleted-undo-${theme}`);
                expect(await audit(page)).toEqual([]);
                if (locale === 'ar') expect(await untranslated(page, '.schedule-modal', '[dir="auto"], textarea, bdi')).toEqual([]);
                await page.locator('.schedule-undo').click();
                await expect(notice).toHaveCount(0);
                await expect(page.locator('.schedule-card')).toHaveCount(SCHEDULE_ROWS.length);
            });
        }

        test('the dialog keeps its top edge empty, populated, in a new form and editing', async ({ page }) => {
            const settledTop = async () => {
                const modal = page.locator('.schedule-modal');
                await modal.evaluate((el) => Promise.all(el.getAnimations().map((a) => a.finished)));
                return (await modal.boundingBox())!.y;
            };
            await openSchedules(page, []);
            await expect(page.locator('.schedule-empty')).toBeVisible();
            const topEmpty = await settledTop();
            await page.locator('.schedule-modal .btn-primary').click();
            await expect(page.locator('.schedule-nl-input')).toBeVisible();
            expect(Math.abs((await settledTop()) - topEmpty)).toBeLessThan(1);
            await page.keyboard.press('Escape');
            await expect(page.locator('.schedule-modal')).toHaveCount(0);
            await openSchedules(page);
            await expect(page.locator('.schedule-card')).toHaveCount(SCHEDULE_ROWS.length);
            expect(Math.abs((await settledTop()) - topEmpty)).toBeLessThan(1);
            await page.locator('.schedule-card').first().getByRole('button', { name: locale === 'ar' ? /تعديل/ : /^Edit$/ }).click();
            await expect(page.locator('.schedule-form-title')).toBeVisible();
            expect(Math.abs((await settledTop()) - topEmpty)).toBeLessThan(1);
            await check(page, 'pinned');
        });
    });
}

const LONG_ENGLISH = 'Run a short personal check-in that picks up where the last one left off, following up on what the user said they would do, '
    + 'asking what changed since then, noting anything new worth remembering, comparing it with last week, listing what moved and what stalled, '
    + 'naming anything surprising, and finishing with a single sentence I could read aloud at the Monday team meeting without any preparation at all.';

/** Every clamped block on screen that cut its text, and the direction it reads in. */
const clampedBlocks = (page: Page): Promise<string[]> =>
    page.evaluate(() => [...document.querySelectorAll('body *')]
        .filter((el) => getComputedStyle(el).getPropertyValue('-webkit-line-clamp') !== 'none' && el.checkVisibility() && el.scrollHeight > el.clientHeight + 1)
        .map((el) => `${String(el.className).split(' ')[0]} ${getComputedStyle(el).direction}`));

// "…one left off, following up" and "preparation a.": English clamped as if it were Arabic.
test.describe('clamped English in Arabic ends with its own "…"', () => {
    test('a skill description', async ({ page }) => {
        await open(page, '', 'ar', async (p) => {
            await withSettingsPanes(p);
            await p.route('**/api/skills', (route) => route.fulfill({
                json: { skills: [{ name: 'check-in', source: 'agent-bundled', description: LONG_ENGLISH, version: '1.0.0', always_on: false }], invalid: {} },
            }));
        });
        await page.getByRole('button', { name: /Settings/ }).first().click();
        await openSection(page.getByRole('dialog'), 'skills');
        await expect(page.locator('.skill-row-more')).toBeVisible();
        await shot(page, 'clamped-skill-ar');
        expect(await clampedBlocks(page)).toContain('skill-row-desc ltr');
        expect(await audit(page)).toEqual([]);
        // English in the Arabic UI fades at its own end, the right.
        expect(await page.locator('.skill-row-desc').first().evaluate((el) => getComputedStyle(el).maskImage)).toContain('to right');
    });

    test('a schedule prompt', async ({ page }) => {
        await open(page, '', 'ar', (p) => withSchedules(p, [{ ...SCHEDULE_ROW, id: 's9', name: 'qa-far-future', prompt: LONG_ENGLISH }]));
        await page.locator('.sb-tools-toggle').click();
        await page.locator('.sb').getByRole('button', { name: /المجدولة/ }).click();
        await expect(page.locator('.schedule-card-prompt')).toBeVisible();
        await shot(page, 'clamped-schedule-ar');
        expect(await clampedBlocks(page)).toContain('schedule-card-prompt ltr');
        expect(await audit(page)).toEqual([]);
    });

    test('an automation prompt', async ({ page }) => {
        await open(page, '', 'ar', (p) => withAutomations(p, [{ ...AUTOMATIONS[0], prompt: LONG_ENGLISH }]));
        await openAutomations(page);
        await expect(page.locator('.automation-detail')).toBeVisible();
        await shot(page, 'clamped-automation-ar');
        expect(await clampedBlocks(page)).toContain('automation-detail ltr');
        expect(await audit(page)).toEqual([]);
    });
});

const LOG_LINES = [
    { text: '2026-11-04 10:05:37.798 [Info] (main) Starting Lemonade Server...', severity: 'info', tag: 'main' },
    { text: '2026-11-04 10:05:37.799 [Info] (main)   Cache dir: C:\\Users\\you\\.gaia\\lemonade\\cache', severity: 'info', tag: 'main' },
    { text: '2026-11-04 10:06:11.730 [Warn] (FastFlowLM) NPU is busy with another process; retrying the load', severity: 'warning', tag: 'FastFlowLM' },
    { text: `2026-11-04 10:06:12.004 [Info] (Process) Tools JSON: [{"function":{"description":"${'List the skills installed on this machine. '.repeat(12)}"}}]`, severity: 'info', tag: 'Process' },
    { text: '2026-11-04 10:06:15.512 [Error] (FLM) flm serve exited with code 1: device or resource busy', severity: 'error', tag: 'FLM' },
];

const LOG_STATES: Array<[string, Record<string, unknown>]> = [
    ['gaia', { owner: 'gaia', base_url: 'http://127.0.0.1:56150/api/v1', source: 'file', available: true, lines: LOG_LINES, cursor: '900', reset: false, dropped: 1200, log_path: 'C:\\Users\\you\\.gaia\\lemonade\\lemond.log', server_answering: true, reason: null, detail: null }],
    ['gaia-down', { owner: 'gaia', base_url: 'http://127.0.0.1:56150/api/v1', source: 'file', available: true, lines: LOG_LINES, cursor: '900', reset: false, dropped: 0, log_path: 'C:\\Users\\you\\.gaia\\lemonade\\lemond.log', server_answering: false, reason: null, detail: null }],
    ['yours', { owner: 'user', base_url: 'http://localhost:13305/api/v1', source: 'stream', available: true, lines: LOG_LINES, cursor: '5', reset: false, dropped: 0, log_path: null, server_answering: true, reason: null, detail: null }],
    ['yours-down', { owner: 'user', base_url: 'http://localhost:13305/api/v1', source: null, available: false, lines: [], cursor: null, reset: false, dropped: 0, log_path: null, server_answering: false, reason: 'not_running', detail: 'Lemonade not reachable at http://localhost:13305/api/v1: connection refused' }],
    ['remote', { owner: 'remote', base_url: 'http://10.0.0.7:13305/api/v1', source: null, available: false, lines: [], cursor: null, reset: false, dropped: 0, log_path: null, server_answering: true, reason: 'remote', detail: 'ws://10.0.0.7:9000/logs/stream: ClientConnectorError' }],
];

const GAIA_LINES = [
    { text: '[2026-11-04 11:48:15,102] | INFO | gaia.ui.server | server.py:991 | Agent UI backend listening on 127.0.0.1:4200', severity: 'info', tag: null },
    { text: '[2026-11-04 11:48:16,311] | WARNING | gaia.llm.lemonade_client | lemonade_client.py:5828 | Model load took 41.2 s', severity: 'warning', tag: null },
    { text: "[2026-11-04 11:48:17,004] | ERROR | gaia.ui.routers.chat | chat.py:412 | Turn failed: Couldn't reach the local LLM", severity: 'error', tag: null },
    { text: 'Traceback (most recent call last):', severity: null, tag: null },
    { text: '  File "C:\\Users\\you\\gaia\\llm\\providers\\lemonade.py", line 450, in chat', severity: null, tag: null },
];

const LOG_FILES = {
    sources: [
        { id: 'model_server', files: [] },
        { id: 'gaia', files: [{ name: 'gaia.log', path: 'C:\\Users\\you\\.gaia\\gaia.log', size_bytes: 9_700_000, modified: 1 }] },
        { id: 'service', files: [{ name: 'daemon.log', path: 'C:\\Users\\you\\.gaia\\host\\daemon.log', size_bytes: 120_000, modified: 1 }] },
        {
            id: 'agent',
            files: [
                { name: 'gaia-agent.log', path: 'C:\\Users\\you\\.gaia\\logs\\gaia-agent.log', size_bytes: 2_048_000, modified: 2 },
                { name: 'gaia/sidecar-54747.log', path: 'C:\\Users\\you\\.gaia\\agents\\gaia\\logs\\sidecar-54747.log', size_bytes: 51_200, modified: 1 },
            ],
        },
        { id: 'desktop', files: [{ name: 'electron-main.log', path: 'C:\\Users\\you\\.gaia\\electron-main.log', size_bytes: 30_000, modified: 1 }] },
        { id: 'other', files: [] },
    ],
};

const fileRead = (path: string, lines: unknown[]) => ({
    owner: null, base_url: null, source: 'file', available: true, lines, cursor: '400', reset: false,
    dropped: 0, log_path: path, server_answering: null, reason: null, detail: null,
});

/** Every log route: each log whole once, then no new lines, so following doesn't repeat it. */
async function withLogs(page: Page, server: Record<string, unknown>): Promise<void> {
    await page.route('**/api/providers/local/status', (route) => route.fulfill({ json: LOCAL_STATUS }));
    await page.route(/\/api\/logs(\/|\?|$)/, (route) => {
        const url = new URL(route.request().url());
        const source = url.pathname.split('/api/logs/')[1];
        if (!source) return route.fulfill({ json: LOG_FILES });
        const body = source === 'model_server' ? server
            : source === 'gaia' ? fileRead('C:\\Users\\you\\.gaia\\gaia.log', GAIA_LINES)
            : source === 'agent' ? fileRead('C:\\Users\\you\\.gaia\\logs\\gaia-agent.log', GAIA_LINES)
            : { ...fileRead('', []), available: false, source: null, log_path: null, reason: 'no_file' };
        return route.fulfill({ json: url.searchParams.has('after') ? { ...body, lines: [], reset: false } : body });
    });
}

for (const locale of ['ar', 'en']) {
    for (const [state, body] of LOG_STATES) {
        test(`model server log from the model popover: ${state} (${locale})`, async ({ page }) => {
            await open(page, '', locale, (p) => withLogs(p, body));
            await page.locator('.sb-location').click();
            await page.locator('.popover .model-status').getByRole('button', { name: locale === 'ar' ? /سجلّ خادم النماذج/ : /Model server log/ }).click();
            const dialog = page.locator('.log-viewer');
            await expect(dialog).toBeVisible();
            await expect(dialog.locator('.spin')).toHaveCount(0);
            if (body.available) {
                const lines = dialog.locator('.log-viewer-lines');
                await expect(lines).toBeVisible();
                // Log text reads left to right in every language.
                expect(await lines.evaluate((el) => getComputedStyle(el).direction)).toBe('ltr');
            } else {
                await expect(dialog.locator('.log-viewer-warning')).toBeVisible();
                await expect(dialog.locator('.log-viewer-lines')).toHaveCount(0);
            }
            await shot(page, `log-viewer-${locale}-${state}`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.log-viewer', 'bdi, pre')).toEqual([]);
            // No sideways scroll: a long line wraps inside the box.
            expect(await dialog.evaluate((el) => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
        });
    }

    test(`model server log at phone width (${locale})`, async ({ page }) => {
        await page.setViewportSize({ width: 390, height: 844 });
        await open(page, '', locale, (p) => withLogs(p, LOG_STATES[1][1]));
        await showSidebar(page);
        await page.locator('.sb-location').click();
        await page.locator('.popover .model-status .btn-secondary').filter({ has: page.locator('svg.lucide-scroll-text') }).click();
        const dialog = page.locator('.log-viewer');
        await expect(dialog.locator('.log-viewer-lines')).toBeVisible();
        // Opens on the newest line, whole.
        await expect.poll(() => dialog.locator('.log-viewer-lines').evaluate((el) =>
            JSON.stringify({ gap: Math.round(el.scrollHeight - el.scrollTop - el.clientHeight), sh: el.scrollHeight, ch: el.clientHeight, st: el.scrollTop }))).toContain('"gap":0');
        await shot(page, `log-viewer-${locale}-phone`);
        expect(await audit(page)).toEqual([]);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
    });

    test(`GAIA's logs from Settings › Advanced, then the agent's files (${locale})`, async ({ page }) => {
        await open(page, '', locale, async (p) => { await withSettingsPanes(p); await withLogs(p, LOG_STATES[0][1]); });
        await page.getByRole('button', { name: /Settings/ }).first().click();
        await openSection(page.getByRole('dialog'), 'advanced');
        const card = page.getByRole('region', { name: locale === 'ar' ? /السجلات/ : 'Logs' });
        await expect(card).toBeVisible();
        await shot(page, `log-viewer-${locale}-settings-card`);
        expect(await audit(page)).toEqual([]);
        await card.getByRole('button', { name: locale === 'ar' ? /عرض السجلات/ : 'View logs' }).click();
        const dialog = page.locator('.log-viewer');
        await expect(dialog.getByRole('tab', { selected: true })).toHaveText(locale === 'ar' ? /GAIA/ : 'GAIA');
        await expect(dialog.locator('.log-viewer-lines')).toContainText('Turn failed');
        await shot(page, `log-viewer-${locale}-gaia-tab`);
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.log-viewer', 'bdi, pre')).toEqual([]);
        await dialog.getByRole('tab', { name: locale === 'ar' ? /الوكيل/ : 'Agent' }).click();
        await expect(dialog.getByRole('combobox')).toHaveValue('gaia-agent.log');
        await shot(page, `log-viewer-${locale}-agent-tab`);
        expect(await audit(page)).toEqual([]);
        await dialog.getByRole('tab', { name: locale === 'ar' ? /تطبيق سطح المكتب/ : 'Desktop app' }).click();
        await expect(dialog.locator('.log-viewer-warning')).toBeVisible();
        await shot(page, `log-viewer-${locale}-nothing-written`);
        expect(await audit(page)).toEqual([]);
        expect(await dialog.evaluate((el) => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
    });
}

const RAW_SERVER_ERROR = "The local model server is not reachable at http://127.0.0.1:59987/api/v1 (HTTPConnectionPool(host='127.0.0.1', port=59987): Max retries exceeded)";

for (const locale of ['ar', 'en']) {
    test(`model server down: one plain notice, no raw error on show (${locale})`, async ({ page }) => {
        await open(page, '', locale, async (p) => {
            await withModelPage(p, MODEL_LIST, SETUP_PLAN);
            await p.route(/\/api\/providers\/local\/(models|context)/, (route) =>
                route.fulfill({ status: 503, json: { detail: RAW_SERVER_ERROR } }));
            await p.route(/\/api\/providers(\?|$)/, (route) => route.fulfill({
                json: { providers: [{ id: 'local', name: 'Local', remote: false, privacy_notice: 'Runs on this PC.' }], lemonade_error: RAW_SERVER_ERROR },
            }));
        });
        await page.getByRole('button', { name: /Settings/ }).first().click();
        await openSection(page.getByRole('dialog'), 'model');
        const notice = page.locator('.settings-notice:not(.run-mode-card .settings-notice)');
        await expect(notice).toHaveCount(1);
        await expect(page.getByText('HTTPConnectionPool')).toBeHidden();
        await expect(notice.locator('.btn-secondary')).toBeVisible();
        await shot(page, `model-${locale}-server-down`);
        expect(await audit(page)).toEqual([]);
    });
}

/** The drive has no room left: the answer arrives, but the server could not save it. */
const DISK_FULL_ANSWER = "The disk is full (C:), so GAIA couldn't save this answer; copy it if you need it, then free some space and you can carry on.";
const DISK_FULL_SAVE = "The disk is full (C:), so GAIA couldn't save this; free some space on it and you can carry on.";
/** The turn finished fading in, so a screenshot shows it. */
const arrived = (reply: Locator) => expect.poll(() => reply.evaluate((el) => {
    let opacity = 1;
    for (let node: Element | null = el; node; node = node.parentElement) opacity *= Number(getComputedStyle(node).opacity);
    return opacity;
})).toBe(1);
const DISK_FULL_WORDS: Record<string, string> = { en: 'The disk is full', ar: 'ممتلئ', de: 'Der Datenträger ist voll' };

for (const locale of ['en', 'ar', 'de']) {
    test(`an answer a full disk kept from being saved says so (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await p.route('**/api/chat/send', (route) => {
                const done = { type: 'done', content: 'Fly on Friday and stay near the river.', not_saved: DISK_FULL_ANSWER };
                return route.fulfill({ status: 200, contentType: 'text/event-stream', body: `data: ${JSON.stringify(done)}\n\n` });
            });
        });
        const box = page.getByRole('textbox').first();
        await box.fill('Plan Lisbon');
        await box.press('Enter');
        const reply = page.locator('.msg-assistant').last();
        await expect(reply).toContainText('Fly on Friday');
        await expect(reply.locator('.msg-cut-off')).toContainText(DISK_FULL_WORDS[locale]);
        await arrived(reply);
        await shot(page, `disk-full-${locale}-answer`);
        expect(await audit(page)).toEqual([]);
    });

    test(`a message a full disk kept from being saved says so (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await p.route('**/api/chat/send', (route) => route.fulfill({
                status: 200, contentType: 'text/event-stream', body: `data: ${JSON.stringify({ type: 'error', content: DISK_FULL_SAVE })}\n\n`,
            }));
        });
        const box = page.getByRole('textbox').first();
        await box.fill('Plan Lisbon');
        await box.press('Enter');
        const reply = page.locator('.msg-assistant').last();
        await expect(reply).toContainText(DISK_FULL_WORDS[locale]);
        // Try again is the one way on; the model server's log has nothing to say about a disk.
        await expect(reply.locator('.msg-try-again')).toHaveCount(1);
        await arrived(reply);
        await shot(page, `disk-full-${locale}-message`);
        expect(await audit(page)).toEqual([]);
    });
}

const SERVER_DOWN_REPLY = 'The model call failed at step 1, so this request is unfinished. The local model server at 127.0.0.1:13305 '
    + "isn't answering, so the message never reached Fireworks AI.\n\nNothing had run yet.\n\nStart the model server, then send the message again.";
const SERVER_DOWN_TOOLS_REPLY = 'The model call failed at step 1, so this request is unfinished. The local model server at 127.0.0.1:13305 '
    + "isn't answering, so the message never reached Fireworks AI.\n\nDone before it stopped: 3 tool calls (read_file 2x, run_shell_command 1x); what they changed is kept.\n\nStart the model server, then send the message again.";

/** The send fails on a stopped model server, and the server's saved copy of the chat then holds that reply. */
async function withServerDown(page: Page, reply: string = SERVER_DOWN_REPLY): Promise<void> {
    let sent = false;
    await page.route('**/api/chat/send', (route) => {
        sent = true;
        const done = { type: 'done', message_id: 42, content: reply, failed: true, failure: 'model_server_down' };
        return route.fulfill({ status: 200, contentType: 'text/event-stream', body: `data: ${JSON.stringify(done)}\n\n` });
    });
    await page.route(new RegExp(`/api/sessions/${ANSWER_SESSION}/messages(\\?|$)`), (route) => (sent
        ? route.fulfill({
            json: {
                messages: [
                    { id: 41, session_id: ANSWER_SESSION, role: 'user', content: 'Summarize the minutes', created_at: NOW.toISOString(), rag_sources: null },
                    { id: 42, session_id: ANSWER_SESSION, role: 'assistant', content: reply, created_at: NOW.toISOString(), rag_sources: null, failed: true, failure: 'model_server_down' },
                ],
                total: 2,
            },
        })
        : route.fallback()));
    await page.route('**/api/providers/local/status', (route) => route.fulfill({
        json: {
            state: 'stopped', active_model: 'fireworks.glm-5', active_display_name: 'glm-5', active_remote: true, model: null,
            display_name: null, placement: null, ctx_size: null, memory: null, memory_error: null,
            error: "The model server isn't answering at http://127.0.0.1:13305/api/v1. Restart starts it.",
            base_url: 'http://127.0.0.1:13305/api/v1', owner: 'gaia', busy: false, restarting: false, restart_error: null,
        },
    }));
}

for (const locale of ['ar', 'en']) {
    test(`a turn the stopped model server ended offers to start it (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withServerDown);
        const box = page.getByRole('textbox').first();
        await box.fill('Summarize the minutes');
        await box.press('Enter');
        const notice = page.locator('.server-down-notice');
        await expect(notice).toHaveCount(1);
        await expect(notice.getByRole('button', { name: locale === 'ar' ? /تشغيل خادم النماذج/ : /Start the model server/ })).toBeVisible();
        await expect(notice).not.toContainText('gaia ');
        const reply = page.locator('.msg-assistant').last();
        const replyRaw = await reply.innerText();
        const replyText = stripIsolates(replyRaw);
        if (locale === 'en') {
            expect(replyText).toContain(SERVER_DOWN_REPLY);
        } else {
            expect(replyText).toContain('فشل استدعاء النموذج عند الخطوة 1، لذلك هذا الطلب غير مكتمل.');
            expect(replyText).toContain('خادم النماذج المحلي على 127.0.0.1:13305 لا يستجيب، لذلك لم تصل الرسالة إلى Fireworks AI');
            expect(replyText).toContain('لم يعمل شيء بعد.');
            expect(replyText).toContain('شغّل خادم النماذج، ثم أرسل رسالتك مرة أخرى.');
            // The address rides in its own left-to-right isolate, in reading order.
            expect(replyRaw).toContain('\u2068127.0.0.1:13305\u2069');
            const addressBox = await reply.evaluate((el) => {
                const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
                for (let node = walker.nextNode(); node; node = walker.nextNode()) {
                    const at = node.textContent?.indexOf('127.0.0.1:13305') ?? -1;
                    if (at < 0) continue;
                    const range = document.createRange();
                    range.setStart(node, at);
                    range.setEnd(node, at + '127.0.0.1:13305'.length);
                    const rect = range.getBoundingClientRect();
                    return { left: rect.left, right: rect.right, width: rect.width };
                }
                return null;
            });
            expect(addressBox).not.toBeNull();
            expect(addressBox!.width).toBeGreaterThan(0);
            expect(addressBox!.right).toBeGreaterThan(addressBox!.left);
        }
        await shot(page, `server-down-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

for (const locale of ['ar', 'en']) {
    test(`a turn the stopped model server ended after tools ran, in the UI language (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, (p) => withServerDown(p, SERVER_DOWN_TOOLS_REPLY));
        const box = page.getByRole('textbox').first();
        await box.fill('Summarize the minutes');
        await box.press('Enter');
        const notice = page.locator('.server-down-notice');
        await expect(notice).toHaveCount(1);
        const reply = page.locator('.msg-assistant').last();
        const replyRaw = await reply.innerText();
        const replyText = stripIsolates(replyRaw);
        if (locale === 'en') {
            expect(replyText).toContain(SERVER_DOWN_TOOLS_REPLY);
        } else {
            expect(replyText).toContain('أُنجز قبل التوقف: 3 من استدعاءات الأدوات (read_file 2x, run_shell_command 1x)؛ وما غيّرته بقي محفوظًا.');
            expect(replyRaw).toContain('\u2068read_file 2x, run_shell_command 1x\u2069');
            expect(replyRaw).toContain('\u2068127.0.0.1:13305\u2069');
        }
        await shot(page, `server-down-tools-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}


/** GAIA answered once that this chat was running, then stopped listening. */
async function withGaiaStoppedMidAnswer(page: Page): Promise<void> {
    let polls = 0;
    await page.route('**/api/chat/active', (route) => (polls++ === 0
        ? route.fulfill({ json: { session_ids: [ANSWER_SESSION], queued: [], awaiting_user: {} } })
        : route.abort('connectionrefused')));
    await page.route(/\/api\/(chat\/attach|sessions\/[^/]+\/(changes|outputs))/, (route) => route.abort('connectionrefused'));
}

for (const locale of ['ar', 'en']) {
    test(`GAIA stopped mid-answer: plain words, a retry, no raw error, not running (${locale})`, async ({ page }) => {
        test.setTimeout(60_000);
        await open(page, `#${ANSWER_SESSION}`, locale, withGaiaStoppedMidAnswer);
        const stopped = locale === 'ar' ? 'توقّف GAIA قبل أن يُكمل هذه الإجابة' : 'GAIA stopped before it finished this answer';
        // Three re-attaches, the last 10 s after the second.
        await expect(page.getByText(stopped)).toBeVisible({ timeout: 30_000 });
        await expect(page.getByText(/Failed to fetch/)).toHaveCount(0);
        await expect(page.getByText(/may still finish/)).toHaveCount(0);
        await expectVisibleTryAgain(page, locale);
        await expect(page.locator('.sb .status-ring.is-working')).toHaveCount(0);
        await shot(page, `gaia-stopped-mid-answer-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

for (const locale of ['ar', 'en']) {
    test(`a crashed backend says it is restarting, with a timer, and no raw error (${locale})`, async ({ page }) => {
        await open(page, '', locale, (p) => withCrashedBackend(p, 'restarting', NOW.getTime() - 75_000));
        const banner = page.locator('.connection-banner');
        await expect(banner).toContainText(locale === 'ar' ? 'يُعاد تشغيله' : 'is restarting');
        await expect(banner.locator('bdi')).toHaveText('1:15');
        await expect(page.getByText(/Failed to fetch|still running/)).toHaveCount(0);
        await shot(page, `backend-restarting-${locale}`);
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.connection-banner')).toEqual([]);
    });

    test(`restarts ran out: a plain message and Restart GAIA (${locale})`, async ({ page }) => {
        await open(page, '', locale, (p) => withCrashedBackend(p, 'stopped', NOW.getTime() - 300_000));
        const banner = page.locator('.connection-banner');
        await expect(banner.getByRole('button', { name: locale === 'ar' ? /إعادة تشغيل GAIA/ : /Restart GAIA/ })).toBeVisible();
        await expect(page.getByText(/Failed to fetch|still running/)).toHaveCount(0);
        await shot(page, `backend-stopped-${locale}`);
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.connection-banner')).toEqual([]);
    });

    for (const kind of ['chats', 'settings'] as const) {
        test(`a damaged ${kind} file: named, repaired on a click, and where the old one is (${locale})`, async ({ page }) => {
            await open(page, '', locale, async (p) => {
                await withCrashedBackend(p, 'stopped', NOW.getTime());
                await p.addInitScript((which) => {
                    const bridge = (window as unknown as { gaiaAPI: { backend: Record<string, () => Promise<Record<string, unknown>>> } }).gaiaAPI.backend;
                    const read = bridge.getState;
                    const file = which === 'chats' ? 'chat\\gaia_chat' : 'config';
                    const ext = which === 'chats' ? 'db' : 'json';
                    const home = 'C:\\Users\\you\\.gaia\\';
                    const damagedFile = { kind: which, path: `${home}${file}.${ext}`, reason: 'database disk image is malformed' };
                    bridge.getState = async () => ({ ...(await read()), lastExit: null, damagedFile });
                    let tries = 0;
                    bridge.repairDamaged = async () => {
                        tries += 1;
                        if (tries === 1) throw new Error(`Could not set ${damagedFile.path} aside: another program may have it open.`);
                        return { kind: which, keptAt: `${home}${file}.damaged-20261221-131500.${ext}`, chats: 12, messages: 340 };
                    };
                }, kind);
                await p.route('**/api/**', (route) => route.abort('connectionrefused'));
            });
            const screen = page.locator('.startup--failed');
            const button = screen.locator('.btn-primary');
            await expect(button).toBeVisible();
            await screen.locator('summary').click();
            await shot(page, `damaged-${kind}-${locale}`);
            expect(await audit(page)).toEqual([]);
            await button.click();
            await expect(screen.locator('.startup-failed-error')).toBeVisible();
            await shot(page, `damaged-${kind}-failed-${locale}`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.startup--failed', 'pre, .startup-failed-error bdi')).toEqual([]);
            await button.click();
            await expect(screen.locator('pre')).toContainText('.damaged-20261221-131500.');
            await shot(page, `damaged-${kind}-done-${locale}`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.startup--failed', 'pre')).toEqual([]);
        });
    }

    test(`a backend that never started: a plain heading, Restart GAIA, and the reason under Details (${locale})`, async ({ page }) => {
        const missing = "GAIA's backend program is missing, so GAIA can't start: the app's files are incomplete. Reinstall GAIA from https://amd-gaia.ai/#install. Looked for /Applications/GAIA.app/Contents/Resources/core/gaia, /Users/you/.gaia/venv/bin/gaia and for gaia on PATH.";
        await open(page, '', locale, async (p) => {
            await withCrashedBackend(p, 'stopped', NOW.getTime());
            await p.addInitScript((lastError) => {
                const bridge = (window as unknown as { gaiaAPI: { backend: { getState: () => Promise<Record<string, unknown>> } } }).gaiaAPI.backend;
                const read = bridge.getState;
                bridge.getState = async () => ({ ...(await read()), lastExit: null, lastError });
            }, missing);
            await p.route('**/api/**', (route) => route.abort('connectionrefused'));
        });
        const screen = page.locator('.startup--failed');
        await expect(screen.getByRole('heading')).toHaveText(locale === 'ar' ? /لم تبدأ خدمة GAIA/ : "GAIA's background service didn't start");
        await expect(screen.getByRole('button', { name: locale === 'ar' ? /إعادة تشغيل GAIA/ : /Restart GAIA/ })).toBeVisible();
        await expect(screen.locator('pre')).toBeHidden();
        await screen.locator('summary').click();
        await expect(screen.locator('pre')).toContainText('backend program is missing');
        await shot(page, `backend-never-started-${locale}`);
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.startup--failed', 'pre')).toEqual([]);
    });
}

/** The reply's text asks the user to press Try again, so the button must be on screen, labelled, without a hover. */
async function expectVisibleTryAgain(page: Page, locale: string): Promise<void> {
    const retry = page.getByRole('button', { name: /Try again/ });
    await expect(retry).toHaveCount(1);
    await expect(retry).toHaveText(locale === 'ar' ? /حاول مجددًا/ : /Try again/);
    // The answer fades in; judge it once it has arrived.
    await retry.evaluate((el) => Promise.all(el.closest('.msg')!.getAnimations().map((a) => a.finished)));
    const opacity = await retry.evaluate((el) => {
        let o = 1;
        for (let at: Element | null = el; at; at = at.parentElement) o *= Number(getComputedStyle(at).opacity);
        return o;
    });
    expect(opacity).toBeGreaterThan(0.99);
}

const FAILED_WITH_REPORT =
    "The model call failed at step 1, so this request is unfinished. Couldn't reach the local LLM.\n\n"
    + 'Nothing had run yet.\n\n'
    + 'A problem report for this was saved on this PC as GF-20261104-192233-3f2a; nothing was sent anywhere.';

/** A chat whose last turn failed and named the problem report GAIA saved for it. */
async function withFailureReport(page: Page): Promise<void> {
    await page.route(new RegExp(`/api/sessions/${ANSWER_SESSION}/messages(\\?|$)`), (route) => route.fulfill({
        json: {
            messages: [
                { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'Summarize the minutes', created_at: '2026-11-04T19:22:00Z', rag_sources: null },
                { id: 2, session_id: ANSWER_SESSION, role: 'assistant', content: FAILED_WITH_REPORT, created_at: '2026-11-04T19:22:33Z', rag_sources: null },
            ],
            total: 2,
        },
    }));
}

for (const locale of ['ar', 'en']) {
    test(`a failed answer offers its troubleshooting report (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withFailureReport);
        const report = page.locator('.msg-report');
        await expect(report.getByRole('button')).toHaveText(locale === 'ar' ? /حفظ تقرير لاستكشاف الأخطاء/ : /Save a troubleshooting report/);
        await expect(report.locator('.msg-report-hint')).toContainText(locale === 'ar' ? 'لا يُرسَل شيء' : 'nothing is sent');
        // The same failure offers to tell the team in one click.
        await expect(page.getByRole('button', { name: locale === 'ar' ? /الإبلاغ عن هذا/ : 'Report this' })).toBeVisible();
        await report.scrollIntoViewIfNeeded();
        await shot(page, `failed-answer-report-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

const PARTIAL_ANSWER = 'Coral reefs cover less than one percent of the ocean floor.';
const INTERRUPTED_NOTICE = 'This answer was interrupted when GAIA closed. Send again to retry.';

/** What a reopened chat holds after GAIA restarted: the saved part of the answer, closed by the server's notice. */
async function withInterruptedAnswer(page: Page): Promise<void> {
    await page.route(new RegExp(`/api/sessions/${ANSWER_SESSION}/messages(\\?|$)`), (route) => route.fulfill({
        json: {
            messages: [
                { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'Write a 1500-word essay about coral reefs.', created_at: '2026-06-10T00:00:00Z', rag_sources: null },
                { id: 2, session_id: ANSWER_SESSION, role: 'assistant', content: `${PARTIAL_ANSWER}\n\n${INTERRUPTED_NOTICE}`, created_at: '2026-06-10T00:00:05Z', rag_sources: null },
            ],
            total: 2,
        },
    }));
}

for (const locale of ['ar', 'en']) {
    test(`after GAIA restarts, a cut-off answer says so in plain words and offers Try again (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withInterruptedAnswer);
        await expect(page.getByText(PARTIAL_ANSWER)).toBeVisible();
        if (locale === 'ar') await expect(page.getByText('انقطعت هذه الإجابة عندما أُغلق GAIA')).toBeVisible();
        await expect(page.getByText(/Send again to retry/)).toHaveCount(0);
        await expectVisibleTryAgain(page, locale);
        await shot(page, `gaia-restarted-interrupted-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

/** The chat after GAIA closed while a turn checked on a job it had started: its steps kept, and the server's record of its commands. */
async function withInterruptedCommands(page: Page): Promise<void> {
    const started = 'Started run 2026-12-12-code-hunt-u2sr\nDashboard: http://127.0.0.1:53770/#run=u2sr';
    const shell = (id: number, command: string, over: Record<string, unknown> = {}) => ({
        id, type: 'tool', tool: 'run_shell_command', label: 'Using run_shell_command', detail: `command: ${command}`,
        command, success: true, active: false, timestamp: id, ...over,
    });
    const record = 'Before it stopped, it ran these commands, and what they started may still be running:\n\n'
        + '```text\n$ armada code start .\n' + started + '\n\n$ armada answers u2sr --wait 60\n(still running when GAIA closed)\n```';
    await page.route(new RegExp(`/api/sessions/${ANSWER_SESSION}/messages(\\?|$)`), (route) => route.fulfill({
        json: {
            messages: [
                { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'Hunt for bugs in the mobile connection with Armada.', created_at: '2026-06-10T00:00:00Z', rag_sources: null },
                {
                    id: 2, session_id: ANSWER_SESSION, role: 'assistant', created_at: '2026-06-10T00:00:05Z', rag_sources: null,
                    content: `${record}\n\nBefore it stopped, it had started these tools: run_shell_command.\n\n${INTERRUPTED_NOTICE}`,
                    agent_steps: [
                        shell(1, 'armada code start .', {
                            commandOutput: { command: 'armada code start .', stdout: started, stderr: '', return_code: 0, cwd: null, duration_seconds: 2.2, truncated: false },
                        }),
                        shell(2, 'armada answers u2sr --wait 60', { success: undefined }),
                    ],
                },
            ],
            total: 2,
        },
    }));
}

for (const locale of ['ar', 'en']) {
    test(`a turn cut off after running commands keeps its steps and offers Continue (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withInterruptedCommands);
        await expectVisibleTryAgain(page, locale);
        await expect(page.getByRole('button', { name: locale === 'ar' ? /متابعة/ : /Continue/ })).toBeVisible();
        // The record is for the model; the steps already show the commands.
        await expect(page.getByText('(still running when GAIA closed)')).toHaveCount(0);
        if (locale === 'en') await expect(page.getByText(/What its commands started may still be running/)).toBeVisible();
        await shot(page, `gaia-restarted-interrupted-commands-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

for (const locale of ['ar', 'en']) {
    test(`a stopped server's hint wraps inside its row and names no command (${locale})`, async ({ page }) => {
        await open(page, '', locale, async (p) => {
            await withSettingsPanes(p);
            await p.route('**/api/system/status', (route) => route.fulfill({
                json: { ...SYSTEM_STATUS, initialized: false, lemonade_running: false, model_loaded: null, start_command: 'gaia init', start_instruction: 'Lemonade Server is not installed. Run `gaia init` to install it.' },
            }));
        });
        await page.getByRole('button', { name: /Settings/ }).first().click();
        await openSection(page.getByRole('dialog'), 'advanced');
        const row = page.locator('.status-row--has-hint').first();
        await expect(row).toBeVisible();
        await expect(row).not.toContainText('gaia init');
        const clipped = await page.locator('.status-hint').evaluateAll((els) => els.filter((el) => {
            const box = el.getBoundingClientRect();
            const card = (el.closest('.status-row') as Element).getBoundingClientRect();
            return box.left < card.left || box.right > card.right;
        }).length);
        expect(clipped).toBe(0);
        await shot(page, `advanced-${locale}-stopped`);

        // No server installed is never a dead end: setup reopens, and can be left again.
        await withSetup(page);
        await page.getByRole('dialog').locator('.settings-card .btn-primary').first().click();
        const back = page.locator('.setup-close');
        await expect(back).toBeVisible();
        await shot(page, `setup-${locale}-reopened`);
        expect(await audit(page)).toEqual([]);
        await back.click();
        await expect(page.locator('.setup')).toHaveCount(0);
        const banner = page.locator('.connection-banner');
        await expect(banner.locator('button.connection-banner__retry')).toHaveCount(2);
        await shot(page, `banner-${locale}-not-installed`);
        expect(await audit(page)).toEqual([]);
    });

    test(`a chosen server that isn't answering says so in Advanced and Setup (${locale})`, async ({ page }) => {
        await open(page, '', locale, async (p) => {
            await withSettingsPanes(p);
            await p.route('**/api/system/status', (route) => route.fulfill({
                json: { ...SYSTEM_STATUS, initialized: true, lemonade_running: false, lemonade_probe: 'down', model_loaded: null, start_command: null, start_instruction: "GAIA doesn't run this model server, so it can't start it. Start it the way you usually do." },
            }));
        });
        await page.getByRole('button', { name: /Settings/ }).first().click();
        await openSection(page.getByRole('dialog'), 'advanced');
        const row = page.locator('.status-row--has-hint').first();
        await expect(row).toBeVisible();
        await expect(row).not.toContainText(/gaia init|Cloud providers still work/);
        // The backend's sentence is worded in the app's language, in the row and in the banner.
        if (locale === 'ar') {
            await expect(row).toContainText('لا يشغّل خادم النماذج هذا');
            await expect(page.locator('.connection-banner')).toContainText('لا يشغّل خادم النماذج هذا');
        }
        await expect(page.getByRole('dialog').locator('.settings-card .btn-primary')).toHaveCount(0);
        await expect(page.locator('.connection-banner')).not.toContainText('gaia init');
        await shot(page, `advanced-${locale}-server-down`);
        expect(await audit(page)).toEqual([]);
        await withSetup(page);
        await openSection(page.getByRole('dialog'), 'setup');
        await expect(page.locator('.settings-setup-status strong')).not.toHaveText(locale === 'en' ? 'Ready' : 'جاهز');
        await shot(page, `setup-${locale}-server-down`);
        expect(await audit(page)).toEqual([]);
    });

    test(`GAIA's own server that isn't answering names no command (${locale})`, async ({ page }) => {
        await open(page, '', locale, async (p) => {
            await withSettingsPanes(p);
            await p.route('**/api/system/status', (route) => route.fulfill({
                json: { ...SYSTEM_STATUS, initialized: true, lemonade_running: false, lemonade_probe: 'down', model_loaded: null, start_command: null, start_instruction: null },
            }));
        });
        await page.getByRole('button', { name: /Settings/ }).first().click();
        await openSection(page.getByRole('dialog'), 'advanced');
        const card = page.getByRole('dialog').locator('.settings-card').first();
        await expect(card.locator('.status-row--has-hint')).toHaveCount(2);
        await expect(card).not.toContainText(/gaia |first message|أول رسالة/);
        await expect(page.locator('.connection-banner')).not.toContainText(/gaia |run /);
        await shot(page, `advanced-${locale}-own-server-down`);
        expect(await audit(page)).toEqual([]);
    });
}

for (const locale of ['ar', 'en'] as const) {
    for (const running of [...SYSTEM_STATUS.init_tasks, { name: 'Warming the flux capacitor', step: 'warm_flux_capacitor' }]) {
        test(`the start-up banner says "${running.step}" in the interface language, not the server's label (${locale})`, async ({ page }) => {
            await open(page, '', locale, async (p) => {
                await p.route('**/api/system/status', (route) => route.fulfill({
                    json: {
                        ...SYSTEM_STATUS, init_state: 'initializing', model_loaded: null,
                        init_tasks: SYSTEM_STATUS.init_tasks.map((task) => ({ ...task, status: task.step === running.step ? 'running' : 'done' }))
                            .concat(SYSTEM_STATUS.init_tasks.some((task) => task.step === running.step) ? [] : [{ ...running, status: 'running' }]),
                    },
                }));
            });
            const banner = page.locator('.connection-banner--init');
            await expect(banner).toBeVisible();
            await expect(banner).not.toContainText(running.name);
            await expect(banner).not.toContainText(/LLM|ML librar|AI model|AI system/);
            await shot(page, `startup-${running.step}-${locale}`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.connection-banner')).toEqual([]);
        });
    }
}

const MODEL_SERVER_STATES = [
    { name: 'hung', status: { lemonade_error: 'Lemonade did not answer in time' }, hint: { ar: 'فأعد تشغيله', en: 'restart it:' } },
    { name: 'stopped', status: { lemonade_error: null }, hint: { ar: 'لتشغيله يدويًا', en: 'To start it by hand' } },
] as const;

for (const locale of ['ar', 'en'] as const) {
    for (const { name, status, hint } of MODEL_SERVER_STATES) {
        test(`a ${name} model server's banner reads in the interface language, its command left to right (${locale})`, async ({ page }) => {
            await open(page, '', locale, async (p) => {
                await p.route('**/api/system/status', (route) => route.fulfill({
                    json: { ...SYSTEM_STATUS, lemonade_running: false, model_loaded: null, start_command: 'C:\\Program Files\\Lemonade\\lemond.exe', ...status },
                }));
            });
            const banner = page.locator('.connection-banner');
            await expect(banner).toContainText(hint[locale]);
            await expect(banner).not.toContainText('did not answer in time');
            const code = banner.locator('code');
            await expect(code).toHaveText('C:\\Program Files\\Lemonade\\lemond.exe');
            expect(await code.evaluate((el) => getComputedStyle(el).direction)).toBe('ltr');
            await shot(page, `model-server-${name}-${locale}`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.connection-banner', 'code')).toEqual([]);
        });
    }
}

for (const locale of ['ar', 'en'] as const) {
    test(`a model server with no start command words its hint in the interface language (${locale})`, async ({ page }) => {
        await open(page, '', locale, async (p) => {
            await p.route('**/api/system/status', (route) => route.fulfill({
                json: {
                    ...SYSTEM_STATUS, lemonade_running: false, lemonade_probe: 'down', model_loaded: null, start_command: null,
                    start_instruction: "Start Lemonade Server from the Lemonade tray icon, or search for 'Lemonade' in the Start menu.",
                    start_hint_key: 'windows_tray', start_hint_params: {},
                },
            }));
        });
        const banner = page.locator('.connection-banner');
        await expect(banner).toContainText(locale === 'ar' ? 'شغّل خادم Lemonade من أيقونة Lemonade' : 'Start Lemonade Server from the Lemonade tray icon');
        await shot(page, `banner-no-start-command-${locale}`);
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.connection-banner')).toEqual([]);
    });
}

for (const locale of ['ar', 'en']) {
    test(`a server LEMONADE_BASE_URL picks offers GAIA's own and names no command (${locale})`, async ({ page }) => {
        await open(page, '', locale, async (p) => {
            await withSettingsPanes(p);
            await p.route('**/api/lemonade/target', (route) => route.fulfill({
                json: {
                    mode: 'external', saved_mode: null, source: 'env', base_url: 'http://127.0.0.1:59999/api/v1', saved_base_url: null,
                    api_key_stored: false, gaia_installed: true, offer: false, env_override: null, env_url_ignored: null, what_gaia_does: '',
                },
            }));
        });
        await page.getByRole('button', { name: /Settings/ }).first().click();
        await openSection(page.getByRole('dialog'), 'advanced');
        const section = page.locator('section[aria-label]').filter({ has: page.locator('.model-override-desc[role="status"]') }).last();
        const disclosure = page.locator('.settings-disclosure').filter({ has: section });
        if (!(await disclosure.getAttribute('open'))) await disclosure.locator('> summary').click();
        await expect(section.locator('.setting-actions .btn-secondary')).toBeVisible();
        await expect(section).not.toContainText(/unset|restart GAIA|gaia init|gaia config/i);
        await section.scrollIntoViewIfNeeded();
        await shot(page, `advanced-${locale}-env-server`);
        expect(await audit(page)).toEqual([]);
    });
}

test('a keyboard user can reach and open a section, and sees where focus is'
, async ({ page }) => {
    await open(page, '', 'en', withSettingsPanes);
    await page.getByRole('button', { name: /Settings/ }).first().click();
    await openSection(page.getByRole('dialog'), 'advanced');
    const summary = page.locator('.settings-disclosure > summary').first();
    await expect(summary).toBeVisible();
    await summary.focus();
    await page.keyboard.press('Tab');
    await page.keyboard.press('Shift+Tab');
    expect(await page.evaluate(() => {
        const el = document.activeElement as Element;
        const style = getComputedStyle(el);
        return `${el.tagName} ${el.matches(':focus-visible')} ${style.outlineStyle} ${style.outlineWidth}`;
    })).toMatch(/^SUMMARY true solid [23]px$/);
    await page.keyboard.press('Enter');
    await expect(page.locator('.settings-disclosure').first()).toHaveAttribute('open', '');
    await page.keyboard.press('Space');
    await expect(page.locator('.settings-disclosure').first()).not.toHaveAttribute('open', '');
});

test('every disclosure is a comfortable target', async ({ page }) => {
    await open(page, '', 'en', withSettingsPanes);
    await page.getByRole('button', { name: /Settings/ }).first().click();
    for (const section of ['general', 'permissions', 'skills', 'privacy', 'advanced'] as const) {
        await openSection(page.getByRole('dialog'), section);
        await expect(page.locator(PAGE_TITLE)).toBeVisible();
        const small = await page.locator('.settings-disclosure > summary, .settings-more > summary').evaluateAll((els) =>
            els.filter((el) => el.checkVisibility() && el.getBoundingClientRect().height < 24).map((el) => el.textContent));
        expect(small).toEqual([]);
    }
});

test('a long data folder wraps at phone width instead of scrolling sideways', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await open(page, '', 'en', async (p) => {
        await withSettingsPanes(p);
        await p.route('**/api/system/status', (route) => route.fulfill({
            json: { ...SYSTEM_STATUS, data_dir: `C:/Users/you/${'a-very-long-folder-name/'.repeat(5)}.gaia/chat` },
        }));
    });
    await page.getByRole('button', { name: /Open sidebar/ }).click();
    await page.getByRole('button', { name: /Settings/ }).first().click();
    await openSection(page.getByRole('dialog'), 'privacy');
    await expect(page.locator('.setting-path').first()).toBeVisible();
    const overflow = await page.locator('.settings-scroll').evaluate((el) => el.scrollWidth - el.clientWidth);
    expect(overflow).toBeLessThanOrEqual(0);
    expect(await audit(page)).toEqual([]);
});

/** A Strix Halo on first run: Qwen won't fit 16 GB, an FLM model is installed, the disk is tight. */
const SETUP_ENTRY = (over: Record<string, unknown>) => ({
    roles: ['chat'], purpose: '', if_skipped: null, recipe: 'llamacpp', size_gb: 1, full_size_gb: 1, partial: false,
    partial_gb: 0, downloaded: false, in_lemonade: true, recommended: false, planned: false, gaia_model: true,
    selected: false, skipped: false, chat_choice: true, fits: true, need_gb: 2, capacity_gb: 16, fit_reason: null, ...over,
});
const SETUP_CATALOG = [
    SETUP_ENTRY({ id: 'Gemma-4-E4B-it-GGUF', name: 'Gemma 4 E4B (Multimodal)', roles: ['chat', 'vision'], size_gb: 5.97, full_size_gb: 5.97, recommended: true, planned: true, selected: true, need_gb: 8.3 }),
    SETUP_ENTRY({ id: 'user.embeddinggemma-300m-GGUF', name: 'EmbeddingGemma 300M', roles: ['embedding'], size_gb: 0.33, full_size_gb: 0.33, recommended: true, planned: true, selected: true, chat_choice: false, need_gb: 1.3 }),
    SETUP_ENTRY({ id: 'Qwen3.6-35B-A3B-GGUF', name: 'Qwen3.6 35B A3B (Multimodal)', size_gb: 23.3, full_size_gb: 23.3, fits: false, need_gb: 26.8 }),
    SETUP_ENTRY({ id: 'gemma4-it-e2b-FLM', name: 'Gemma 4 E2B (NPU)', recipe: 'flm', size_gb: 0, downloaded: true, gaia_model: false, fits: null, need_gb: null, capacity_gb: null }),
];
const SETUP_PLAN = {
    profile: 'gaia', lemonade: { mode: 'gaia', url: 'http://127.0.0.1:13305/api/v1', reachable: true },
    chat_model: { id: 'Gemma-4-E4B-it-GGUF', user_set: false, size_gb: 5.97, downloaded: false },
    recommended_model: 'Gemma-4-E4B-it-GGUF', decided_after_server: false, memory_gb: 16, memory_source: 'AMD iGPU',
    capacity_gb: 16, disk: { path: 'C:\\Users\\you\\.cache\\huggingface\\hub', free_gb: 25.3, reserve_gb: 10, source: 'lemonade' },
    download_gb: 6.3, disk_warning: null, skipped_models: [], options: [], models: [], catalog: SETUP_CATALOG,
};
const SETUP_GPU = {
    applies: true, show_in_setup: true, hidden_reason: null, os: 'windows', method: 'guided',
    method_reason: 'On Windows this is set in AMD Software.', total_gb: 128, gpu_gb: 16, cpu_gb: 112,
    setting: { name: 'Variable Graphics Memory', current_gb: 16, min_gb: 4, max_gb: 96 }, reserve_gb: 16,
    needs_admin: true, needs_restart: true,
    presets: [{ setting_gb: 32, gpu_gb: 32, unlocks: ['Qwen3.6-35B-A3B-GGUF'] }, { setting_gb: 48, gpu_gb: 48, unlocks: ['Qwen3.6-35B-A3B-GGUF'] }],
    recommended_setting_gb: 32, models: [], pending: null, revert: { available: false, previous_setting_gb: null },
    guided_steps: ['Open AMD Software.', 'Set Variable Graphics Memory to 30 GiB.'],
};
const SETUP_ROW = (id: string, roles: string[], state: string, done: number, total: number, extra: Record<string, unknown> = {}) => ({
    id, roles, state, bytes_done: done, bytes_total: total, speed_bps: 0, eta_s: null, error: null, error_kind: null,
    can_retry: state === 'failed', retrying_until: null, downloaded_before_gb: null, ...extra,
});
const SETUP_RUNNING = {
    state: 'running', text: 'Downloading the models', chat_model: 'Gemma-4-E4B-it-GGUF', skip_chat_model: false,
    steps: [], log_tail: [], command: 'gaia init --profile gaia',
    models: [
        SETUP_ROW('user.embeddinggemma-300m-GGUF', ['embedding'], 'verifying', 330e6, 330e6),
        SETUP_ROW('Gemma-4-E4B-it-GGUF', ['chat', 'vision'], 'failed', 2e9, 5.97e9, { error: 'Connection reset by peer', error_kind: 'network' }),
        SETUP_ROW('Qwen3.6-35B-A3B-GGUF', ['chat'], 'downloading', 7.6e9, 23.3e9),
    ],
    overall: { bytes_done: 9.93e9, bytes_total: 29.6e9, speed_bps: 0, eta_s: null, percent: 33, failed: 1 },
};

for (const locale of ['ar', 'en']) {
    test.describe(`first-run setup (${locale})`, () => {
        for (const s of SETUP_SCENES) {
            test(s.name, async ({ page }) => {
                await open(page, '', locale, (p) => withSetup(p, s.answers));
                await s.reach(page);
                await shot(page, `setup-${locale}-${s.name}`);
                expect(await audit(page)).toEqual([]);
            });
        }

        for (const name of NARROW_SCENES) {
            test(`${name} at phone width`, async ({ page }) => {
                await page.setViewportSize({ width: 390, height: 844 });
                const s = scene(name);
                await open(page, '', locale, (p) => withSetup(p, s.answers));
                await s.reach(page);
                await shot(page, `setup-${locale}-${name}-390`);
                expect(await audit(page)).toEqual([]);
            });
        }

        test('short window: the download summary scrolls with the list', async ({ page }) => {
            await page.setViewportSize({ width: 800, height: 600 });
            const s = scene('models');
            await open(page, '', locale, (p) => withSetup(p, s.answers));
            await s.reach(page);
            await expect(page.locator('.setup-models-footer')).toHaveCSS('position', 'static');
        });

        test('narrow window: no sideways scroll', async ({ page }) => {
            await page.setViewportSize({ width: 320, height: 720 });
            const s = scene('models');
            await open(page, '', locale, (p) => withSetup(p, s.answers));
            await s.reach(page);
            expect(await audit(page)).toEqual([]);
        });
    });
}

for (const locale of ['ar', 'en']) {
    test(`a long model name stays inside the Test step's failure card (${locale})`, async ({ page }) => {
        const s = scene('test-long');
        await open(page, '', locale, (p) => withSetup(p, s.answers));
        await s.reach(page);
        const clipped = await page.locator('.setup-failure').evaluate((card) => {
            const box = card.getBoundingClientRect();
            return [...card.querySelectorAll('button')].filter((b) => {
                const r = b.getBoundingClientRect();
                return r.right > box.right + 1 || r.left < box.left - 1;
            }).map((b) => b.textContent);
        });
        expect(clipped).toEqual([]);
    });
}

for (const locale of ['ar', 'en']) {
    test(`a chat that failed on gaiacpp names the agent and offers retry (${locale})`, async ({ page }) => {
        const s = scene('test-failed-agent-gaiacpp');
        await open(page, '', locale, (p) => withSetup(p, s.answers));
        await s.reach(page);
        const failed = page.locator('.setup-result.is-failed');
        await expect(failed).toContainText('Fast and light');
        // The agent's own words are in view, read left to right, inside the row.
        const said = failed.locator('.setup-result-error-said bdi');
        await expect(said).toBeVisible();
        expect(await said.evaluate((el) => getComputedStyle(el).direction)).toBe('ltr');
        const [rowBox, saidBox] = [await failed.boundingBox(), await said.boundingBox()];
        expect(saidBox!.x).toBeGreaterThanOrEqual(rowBox!.x - 1);
        expect(saidBox!.x + saidBox!.width).toBeLessThanOrEqual(rowBox!.x + rowBox!.width + 1);
        await expect(page.locator('.setup-footer-row button')).toHaveCount(1);
        await expect(page.locator('.setup-footer-row .btn-primary')).toHaveCount(1);
        if (locale === 'ar') expect(await leftoverEnglish(page)).toEqual([]);
    });
}

test.describe('first-run setup in the dark theme', () => {
    for (const s of SETUP_SCENES) {
        test(s.name, async ({ page }) => {
            await open(page, '', 'ar', (p) => withSetup(p, s.answers), 'dark');
            await s.reach(page);
            expect(await audit(page)).toEqual([]);
        });
    }
});

test.describe('first-run setup leaves no English in Arabic', () => {
    for (const s of SETUP_SCENES) {
        test(s.name, async ({ page }) => {
            await open(page, '', 'ar', (p) => withSetup(p, s.answers));
            await s.reach(page);
            expect(await leftoverEnglish(page)).toEqual([]);
        });
    }
});

/** The desktop app's install bridge, stuck on one status. */
async function withInstall(page: Page, status: object): Promise<void> {
    await page.addInitScript((initial) => {
        Object.assign(window, {
            gaiaInstall: {
                onProgress: () => () => {},
                status: async () => initial,
                retry: async () => true,
                openLogFile: async () => ({ ok: true, message: null }),
            },
        });
    }, status);
}

const INSTALL_RUNNING = { phase: 'running', stage: 'install-package', percent: 42, message: '', error: null };
const INSTALL_REFRESHING = { ...INSTALL_RUNNING, stage: 'agent-refresh', percent: null };
const INSTALL_FAILED = {
    ...INSTALL_RUNNING,
    phase: 'failed',
    error: {
        stage: 'install-package',
        reason: 'network',
        message: 'Failed to install amd-gaia[ui]==0.25.4 (pip exit 1).',
        logTail: ['$ uv pip install amd-gaia[ui]==0.25.4', '  [pip] error: Failed to fetch https://pypi.org/simple/numpy/', '  exit code: 1'],
    },
};
const INSTALL_LOCKED = {
    ...INSTALL_FAILED,
    error: {
        ...INSTALL_FAILED.error,
        reason: 'locked',
        message: "GAIA couldn't replace its own files because another program has them open (gaia.exe).",
        lockedBy: [{
            pid: 32852, name: 'gaia.exe', isGaia: true,
            path: 'C:\\Users\\kalin.ovtcharov\\Work\\demo-projects\\customer-showcase-home\\.gaia\\venv\\Scripts\\gaia.exe',
            folder: 'C:\\Users\\kalin.ovtcharov\\Work\\demo-projects\\customer-showcase-home',
        }],
    },
};
const INSTALL_LOCKED_OTHER = {
    ...INSTALL_LOCKED,
    error: {
        ...INSTALL_LOCKED.error,
        lockedBy: [{
            pid: 4100, name: 'Code.exe', isGaia: false,
            path: 'C:\\Users\\kalin.ovtcharov\\AppData\\Local\\Programs\\Microsoft VS Code\\Code.exe',
            folder: 'C:\\Users\\kalin.ovtcharov\\AppData\\Local\\Programs\\Microsoft VS Code',
        }],
    },
};
const INSTALL_DAEMON = {
    ...INSTALL_FAILED,
    error: {
        ...INSTALL_FAILED.error,
        stage: 'create-venv',
        reason: 'daemon',
        message: "GAIA's background service (the GAIA daemon) did not stop within 120 seconds, so its files can't be updated.",
    },
};

for (const locale of ['ar', 'en']) {
    test.describe(`engine install (${locale})`, () => {
        for (const theme of ['light', 'dark'] as const) {
            test(`running, ${theme}`, async ({ page }) => {
                await open(page, '?engine=install', locale, (p) => withInstall(p, INSTALL_RUNNING), theme);
                await expect(page.locator('progress')).toHaveAttribute('value', '42');
                expect(await audit(page)).toEqual([]);
            });

            test(`agent refresh, ${theme}`, async ({ page }) => {
                await open(page, '?engine=install', locale, (p) => withInstall(p, INSTALL_REFRESHING), theme);
                await expect(page.locator('progress')).not.toHaveAttribute('value', /./);
                expect(await audit(page)).toEqual([]);
            });

            test(`failed with Details open, ${theme}`, async ({ page }) => {
                await open(page, '?engine=install', locale, (p) => withInstall(p, INSTALL_FAILED), theme);
                await page.locator('.engine-details summary').click();
                await expect(page.locator('.engine-log')).toBeVisible();
                expect(await audit(page)).toEqual([]);
            });
        }

        test('failed on a file another copy of GAIA holds open', async ({ page }) => {
            await open(page, '?engine=install', locale, (p) => withInstall(p, INSTALL_LOCKED));
            await expect(page.locator('.engine-retry')).toHaveCount(2);
            expect(await audit(page)).toEqual([]);
            await shot(page, `engine-locked-gaia-${locale}`);
        });

        test('failed on a file another program holds open', async ({ page }) => {
            await open(page, '?engine=install', locale, (p) => withInstall(p, INSTALL_LOCKED_OTHER));
            await expect(page.locator('.engine-retry')).toHaveCount(1);
            expect(await audit(page)).toEqual([]);
            await shot(page, `engine-locked-other-${locale}`);
        });

        test('failed because the GAIA daemon would not stop', async ({ page }) => {
            await open(page, '?engine=install', locale, (p) => withInstall(p, INSTALL_DAEMON));
            await expect(page.locator('.engine-retry')).toHaveCount(1);
            expect(await audit(page)).toEqual([]);
            await shot(page, `engine-daemon-${locale}`);
        });

        test('narrow window: no sideways scroll', async ({ page }) => {
            await page.setViewportSize({ width: 320, height: 720 });
            await open(page, '?engine=install', locale, (p) => withInstall(p, INSTALL_FAILED));
            await page.locator('.engine-details summary').click();
            expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
            expect(await audit(page)).toEqual([]);
        });
    });
}

test('a browser never shows the install screen, even when the URL asks', async ({ page }) => {
    await open(page, '?engine=install');
    await expect(page.locator('.engine')).toHaveCount(0);
    await expect(page.locator('.sb')).toBeVisible();
});

/** The Windows desktop frame: the window controls are drawn over the app's top-right corner. */
async function withWindowsControls(page: Page): Promise<void> {
    await page.addInitScript(() => {
        const calls: unknown[] = [];
        Object.assign(window, {
            __colors: calls,
            gaiaWindow: {
                titleBar: 'overlay',
                setColors: async (colors: unknown) => {
                    calls.push(colors);
                    return true;
                },
            },
        });
    });
}

for (const [locale, settings, beneath] of [['ar', /الإعدادات/, '--bg-sidebar'], ['en', /^Settings$/, '--bg-primary']] as const) {
    test(`window controls take the color beneath them and dim with a modal (${locale})`, async ({ page }) => {
        await open(page, '', locale, withWindowsControls);
        const behind = await page.evaluate((token) => getComputedStyle(document.documentElement).getPropertyValue(token).trim(), beneath);
        await expect.poll(() => lastColor(page)).toBe(behind);

        await page.locator('.sb').getByRole('button', { name: settings }).first().click();
        await expect(page.locator('.settings-overlay')).toBeVisible();
        await expect.poll(async () => brightness(await lastColor(page))).toBeLessThan(brightness(behind));

        await page.keyboard.press('Escape');
        await expect(page.locator('.settings-overlay')).toHaveCount(0);
        await expect.poll(() => lastColor(page)).toBe(behind);
        expect(await refusedColors(page)).toEqual([]);
    });
}

test('window controls dim under the missing-model dialog too', async ({ page }) => {
    await open(page, '', 'en', async (p) => {
        await withWindowsControls(p);
        await withMissingModel(p);
    });
    const canvas = await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--bg-primary').trim());
    await page.locator('textarea').first().fill('hello');
    await page.keyboard.press('Enter');
    await expect(page.locator('.model-needed')).toBeVisible();
    await expect.poll(async () => brightness(await lastColor(page))).toBeLessThan(brightness(canvas));
    expect(await refusedColors(page)).toEqual([]);
});

const LONG_TITLE = 'Quarterly budget review with finance, engineering and the regional leads, including the follow-up on the September numbers';
const MANY_ATTENDEES = Array.from({ length: 30 }, (_, i) => `person.number.${i + 1}@example.com`);
const CALENDAR_PROMPTS = {
    create: { title: LONG_TITLE, start: '2026-11-03T09:00:00-05:00', end: '2026-11-03T10:00:00-05:00', notify_attendees: MANY_ATTENDEES, calendar_account: 'me@example.com', location: 'Room 4', description: 'Bring the Q3 numbers.' },
    update: { event_id: 'abc', expected_title: LONG_TITLE, expected_start: '2026-11-03T14:00:00Z', notify_attendees: ['dana@example.com'], new_title: 'Budget sync', new_start: '2026-11-04T14:00:00Z', new_end: '2026-11-04T15:00:00Z' },
    cancel: { event_id: 'abc', expected_title: 'اجتماع الميزانية', expected_start: '2026-11-03T14:00:00Z', notify_attendees: [] },
} as const;

/** A reply that asks one calendar approval and stays open: a closed stream dismisses the prompt. */
async function replyWithCalendarApproval(page: Page, kind: keyof typeof CALENDAR_PROMPTS): Promise<void> {
    const label = { create: 'creating', update: 'changing', cancel: 'cancelling' }[kind];
    const event = JSON.stringify({ type: 'permission_request', tool: `calendar/${kind}_calendar_event`, tool_label: `${label} calendar event`, args: CALENDAR_PROMPTS[kind], confirm_id: `perm-${kind}` });
    await page.addInitScript((line) => {
        const realFetch = window.fetch;
        window.fetch = (input, init) => (String(input).endsWith('/chat/send')
            ? Promise.resolve(new Response(new ReadableStream({
                start: (out) => out.enqueue(new TextEncoder().encode(`data: ${line}\n\n`)),
            }), { headers: { 'Content-Type': 'text/event-stream' } }))
            : realFetch(input, init));
    }, event);
}

for (const locale of ['ar', 'en'] as const) {
    for (const kind of ['create', 'update', 'cancel'] as const) {
        test(`calendar approval, ${kind} (${locale})`, async ({ page }, info) => {
            await open(page, `#${ANSWER_SESSION}`, locale, (p) => replyWithCalendarApproval(p, kind));
            await page.locator('textarea').first().fill('Handle my calendar');
            await page.keyboard.press('Enter');
            const facts = page.getByTestId('perm-calendar');
            await expect(facts).toBeVisible();
            // The buttons stay reachable however many people are on the event.
            await expect(page.locator('.perm-card-actions')).toBeInViewport();
            // Dates follow the UI's language, so Arabic shows no English month names.
            if (locale === 'ar') await expect(facts).not.toContainText(/Nov|AM|PM/);
            else await expect(facts).toContainText('Nov');
            await page.locator('.perm-card').screenshot({ path: info.outputPath(`calendar-${kind}-${locale}.png`) });
            await page.screenshot({ path: info.outputPath(`calendar-${kind}-${locale}-page.png`) });
            expect(await audit(page)).toEqual([]);
        });
    }
}

test('calendar approval fits a phone (ar)', async ({ page }, info) => {
    await page.setViewportSize({ width: 390, height: 780 });
    await open(page, `#${ANSWER_SESSION}`, 'ar', (p) => replyWithCalendarApproval(p, 'create'));
    await page.locator('textarea').first().fill('Handle my calendar');
    await page.keyboard.press('Enter');
    await expect(page.getByTestId('perm-calendar')).toBeVisible();
    await page.screenshot({ path: info.outputPath('calendar-create-ar-phone.png') });
    const offScreen = await page.locator('.perm-card *').evaluateAll((els) =>
        els.filter((el) => {
            const box = el.getBoundingClientRect();
            return box.width > 0 && (box.left < -1 || box.right > innerWidth + 1);
        }).length,
    );
    expect(offScreen).toBe(0);
    const actions = page.locator('.perm-card-actions');
    await actions.scrollIntoViewIfNeeded();
    await expect(actions).toBeInViewport();
});

/** Colors the desktop window would refuse: main.cjs takes only #rrggbb. */
const refusedColors = (page: Page): Promise<string[]> =>
    page.evaluate(() =>
        (window as unknown as { __colors: { color: string; symbolColor: string }[] }).__colors
            .flatMap((c) => [c.color, c.symbolColor])
            .filter((c) => !/^#[\da-f]{6}$/i.test(c)),
    );

/** The width Windows 11 gives minimize, maximize and close; a browser reports no controls. */
const WINDOW_CONTROLS_W = 138;

for (const locale of ['ar', 'en']) {
    test(`the top notice keeps its action clear of the window controls (${locale})`, async ({ page }) => {
        await open(page, '', locale, async (p) => {
            await withWindowsControls(p);
            await withoutFlagship(p);
            await p.addInitScript((w) => document.documentElement.style.setProperty('--titlebar-controls-w', `${w}px`), WINDOW_CONTROLS_W);
        });
        await page.evaluate((w) => document.documentElement.style.setProperty('--titlebar-controls-w', `${w}px`), WINDOW_CONTROLS_W);
        // Every notice the overlay margin covers, not only the first: a
        // setup-error notice can precede the flagship one in the DOM, and
        // each of them must keep its action clear.
        const notice = page.locator('.main-content > .app-notice, .main-content > .presence .app-notice');
        await expect(notice.first().getByRole('button')).toBeVisible();
        // The marker lands with the app's first module; measure only once it
        // is on the root, so the overlay margin above is in effect.
        await expect.poll(() => page.evaluate(() => document.documentElement.dataset.titlebar)).toBe('overlay');
        await expect.poll(() => page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--titlebar-controls-w').trim())).toBe('138px');
        // In English the margin itself must land; in Arabic the rule is
        // not applied and the notice's own layout keeps it clear.
        if (locale === 'en') {
            await expect.poll(() => notice.first().evaluate((el) => getComputedStyle(el).marginRight)).toBe('146px');
        }
        const controls = { left: 1400 - WINDOW_CONTROLS_W, bottom: 48 };
        const boxes = await notice.evaluateAll((els) =>
            els.flatMap((el) =>
                [el, ...el.querySelectorAll('button, a')].map((n) => {
                    const box = n.getBoundingClientRect();
                    return { right: box.right, top: box.top };
                }),
            ),
        );
        for (const box of boxes) {
            expect(box.right > controls.left && box.top < controls.bottom, JSON.stringify(box)).toBe(false);
        }
        expect(await audit(page)).toEqual([]);
    });
}

for (const locale of ['ar', 'en']) {
    test(`the chat-create error sits below the window controls and is not a drag handle (${locale})`, async ({ page }) => {
        await open(page, '', locale, async (p) => {
            await withWindowsControls(p);
            await p.route((u) => u.pathname === '/api/sessions', async (route) => {
                if (route.request().method() === 'POST') return route.fulfill({ json: SESSIONS[0] });
                return route.fallback();
            });
            await p.route(`**/api/chat/permissions/${SESSIONS[0].id}`, async (route) => {
                if (route.request().method() === 'GET') return route.fallback();
                return route.fulfill({ status: 500, json: { detail: 'The permission service did not answer' } });
            });
        });
        await page.evaluate((w) => document.documentElement.style.setProperty('--titlebar-controls-w', `${w}px`), WINDOW_CONTROLS_W);
        await page.locator('textarea').first().fill('hello');
        await page.keyboard.press('Enter');
        const error = page.locator('.toast-dismissible');
        await expect(error).toBeVisible();
        const { top, region } = await error.evaluate((el) => ({
            top: el.getBoundingClientRect().top,
            region: getComputedStyle(el).getPropertyValue('-webkit-app-region'),
        }));
        expect(top).toBeGreaterThanOrEqual(48);
        expect(region).toBe('no-drag');
        expect(await audit(page)).toEqual([]);
    });
}

for (const [locale, theme] of [['ar', 'light'], ['en', 'light'], ['ar', 'dark']] as const) {
    // At 390 px its buttons once kept their width and squeezed the sentence to one word a line, 1,437 px tall.
    test(`the model-server-down notice wraps its buttons under its words on a phone (${locale}, ${theme})`, async ({ page }) => {
        await page.setViewportSize({ width: 390, height: 844 });
        await open(page, '', locale, async (p) => {
            await p.route('**/api/setup/check*', (route) => route.fulfill({
                json: { ready: false, stage: 'server', initialized: true, steps: [] },
            }));
        }, theme);
        const notice = page.locator('.app-notice');
        await expect(notice.getByRole('button')).toHaveCount(2);
        await shot(page, `server-down-notice-390-${locale}-${theme}`);
        const m = await notice.evaluate((el) => {
            const box = el.getBoundingClientRect();
            const words = el.querySelector(':scope > span')!.getBoundingClientRect();
            const buttons = [...el.querySelectorAll('button')].map((b) => b.getBoundingClientRect());
            return { height: box.height, wordsShare: words.width / box.width, below: buttons.every((b) => b.top >= words.bottom - 1) };
        });
        expect(m.height, 'the notice hides the chat').toBeLessThan(200);
        expect(m.wordsShare, 'the words get most of the row').toBeGreaterThan(0.6);
        expect(m.below, 'the buttons sit under the words').toBe(true);
        // The closed drawer waits off screen by design; this test is about the notice.
        await page.addStyleTag({ content: '.sb:not(.is-open) { display: none; }' });
        expect(await audit(page)).toEqual([]);
    });
}

/** GAIA put this PC on Light by itself and hasn't said so; Keep marks it seen, Use everything answers *put*. */
async function withHarnessNotice(page: Page, put: { status: number; json: unknown } = { status: 200, json: harness('full') }): Promise<void> {
    await withHarness(page, { ...AUTO_LIGHT_16GB, notice: true }, put);
    await page.route('**/api/harness/notice', (route) => route.fulfill({ json: { ...AUTO_LIGHT_16GB, notice: false } }));
}

/** Text in `selector` holding a digit outside a `<bdi>`, where an Arabic line would reorder its units. */
const looseNumbers = (page: Page, selector: string): Promise<string[]> => page.locator(selector).evaluate((root) => {
    const loose: string[] = [];
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
        const text = n.textContent ?? '';
        if (/\d/.test(text) && !n.parentElement?.closest('bdi, .i18n-gloss')) loose.push(text.trim().slice(0, 60));
    }
    return loose;
});

for (const locale of ['ar', 'en']) {
    for (const width of [0, 390]) {
        const at = width ? '-phone' : '';
        test(`the Features mode notice says what GAIA picked and what is off (${locale}${width ? ', phone width' : ''})`, async ({ page }) => {
            if (width) await page.setViewportSize({ width, height: 844 });
            await open(page, '', locale, (p) => withHarnessNotice(p));
            const notice = page.locator('.harness-notice');
            await expect(notice).toBeVisible();
            await expect(notice.getByRole('button')).toHaveCount(3);
            await expect(notice.locator('.harness-notice-off')).toBeVisible();
            if (locale === 'en') {
                await expect(notice).toContainText('GAIA is running in Light on this PC to save memory.');
                await expect(notice.locator('.harness-notice-off')).toHaveText('Turned off: Memory, Document search, Image reading, Skills, Pictures and sound, Helper agents.');
            }
            await shot(page, `harness-notice-${locale}${at}`);
            if (width) {
                const m = await notice.evaluate((el) => {
                    const box = el.getBoundingClientRect();
                    const words = el.querySelector(':scope > span')!.getBoundingClientRect();
                    const buttons = [...el.querySelectorAll(':scope > button')].map((b) => b.getBoundingClientRect());
                    return { height: box.height, wordsShare: words.width / box.width, below: buttons.every((b) => b.top >= words.bottom - 1) };
                });
                expect(m.height, 'the notice hides the chat').toBeLessThan(260);
                expect(m.wordsShare, 'the words get most of the row').toBeGreaterThan(0.6);
                expect(m.below, 'the buttons sit under the words').toBe(true);
                // The closed drawer waits off screen by design; this test is about the notice.
                await page.addStyleTag({ content: '.sb:not(.is-open) { display: none; }' });
            }
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.harness-notice')).toEqual([]);
            expect(await looseNumbers(page, '.harness-notice')).toEqual([]);
        });

        test(`the Features mode notice refused while a chat answers stays open in the UI words (${locale}${width ? ', phone width' : ''})`, async ({ page }) => {
            if (width) await page.setViewportSize({ width, height: 844 });
            await open(page, '', locale, (p) => withHarnessNotice(p, {
                status: 409, json: { detail: { status: 'features_chat_busy', message: 'Server sentence that must not show.' } },
            }));
            const notice = page.locator('.harness-notice');
            await notice.getByRole('button').first().click();
            const alert = notice.locator('[role="alert"]');
            await expect(alert).toBeVisible();
            await expect(alert).not.toContainText('Server sentence');
            await shot(page, `harness-notice-${locale}-refused${at}`);
            if (width) await page.addStyleTag({ content: '.sb:not(.is-open) { display: none; }' });
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.harness-notice')).toEqual([]);
        });
    }

    test(`Keep marks the Features mode notice seen, and Settings opens Features (${locale})`, async ({ page }) => {
        await open(page, '', locale, (p) => withHarnessNotice(p));
        const notice = page.locator('.harness-notice');
        await notice.locator('.harness-notice-settings').click();
        await expect(page.locator('.features-mode').first()).toBeVisible();
        await page.keyboard.press('Escape');
        await expect(notice).toBeVisible();
        await notice.getByRole('button').nth(1).click();
        await expect(notice).toHaveCount(0);
    });
}

/** The first start after an update to 0.28.0: the list from its release notes, in English. */
async function withWhatsNew(page: Page): Promise<void> {
    await page.route('**/api/whats-new', (route) => route.fulfill({ json: {
        due: true,
        version: '0.28.0',
        earlier: 0,
        releases_url: 'https://amd-gaia.ai/docs/releases',
        releases: [{
            version: '0.28.0',
            url: 'https://amd-gaia.ai/docs/releases/v0.28.0',
            new: [
                'Choose Local or Cloud instead of a model',
                'Ask GAIA how to use GAIA',
                'Documents GAIA writes open beside the chat',
                "GAIA's eyes replace the step spinner",
                'Fast and light searches the web again',
            ],
            fixed: [
                'gaia -p keeps an answer it reached after a denied step',
                'The installed packages start the GAIA agent',
                'A leftover %VAR% in a Windows PATH no longer gates every read-only command',
            ],
            more: 28,
        }],
    } }));
    await page.route('**/api/whats-new/shown', (route) => route.fulfill({ json: { shown: true } }));
}

for (const locale of ['ar', 'en']) {
    for (const width of [0, 390]) {
        const at = width ? '-phone' : '';
        test(`What's new lists the update's highlights once the app is idle (${locale}${width ? ', phone width' : ''})`, async ({ page }) => {
            if (width) await page.setViewportSize({ width, height: 844 });
            await open(page, '', locale, withWhatsNew);
            const dialog = page.locator('.whats-new');
            // It waits a few seconds after the app opens.
            await expect(dialog).toBeVisible({ timeout: 15_000 });
            await expect(dialog.locator('.whats-new-list li')).toHaveCount(8);
            await expect(dialog.getByRole('link')).toHaveAttribute('href', 'https://amd-gaia.ai/docs/releases/v0.28.0');
            if (locale === 'en') {
                await expect(dialog.locator('.whats-new-note')).toHaveCount(0);
            } else {
                await expect(dialog.locator('.whats-new-note')).toBeVisible();
                // The English items keep their own direction in the Arabic list.
                expect(await dialog.locator('.whats-new-list bdi').first().evaluate((el) => getComputedStyle(el).direction)).toBe('ltr');
            }
            await shot(page, `whats-new-${locale}${at}`);
            if (width) await page.addStyleTag({ content: '.sb:not(.is-open) { display: none; }' });
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.whats-new', 'bdi')).toEqual([]);
            expect(await looseNumbers(page, '.whats-new')).toEqual([]);
            await dialog.getByRole('button').click();
            await expect(dialog).toHaveCount(0);
        });
    }
}

/** An update that skipped releases: three grouped under their own titles, and a link to the rest. */
async function withWhatsNewGrouped(page: Page): Promise<void> {
    const release = (version: string, items: string[], fixed: string[]) => ({
        version,
        url: `https://amd-gaia.ai/docs/releases/v${version}`,
        new: items,
        fixed,
        more: 4,
    });
    await page.route('**/api/whats-new', (route) => route.fulfill({ json: {
        due: true,
        version: '0.28.0',
        earlier: 2,
        releases_url: 'https://amd-gaia.ai/docs/releases',
        releases: [
            release('0.28.0', ['Choose Local or Cloud instead of a model', 'Ask GAIA how to use GAIA'], ['The installed packages start the GAIA agent']),
            release('0.27.2', ['Documents GAIA writes open beside the chat'], ['gaia -p keeps an answer it reached after a denied step']),
            release('0.27.1', ["GAIA's eyes replace the step spinner"], ['A leftover %VAR% in a Windows PATH no longer gates every read-only command']),
        ],
    } }));
    await page.route('**/api/whats-new/shown', (route) => route.fulfill({ json: { shown: true } }));
}

for (const locale of ['ar', 'en']) {
    test(`What's new groups the releases an update skipped and links the rest (${locale})`, async ({ page }) => {
        await open(page, '', locale, withWhatsNewGrouped);
        const dialog = page.locator('.whats-new');
        await expect(dialog).toBeVisible({ timeout: 15_000 });
        await expect(dialog.locator('.whats-new-release-title')).toHaveCount(3);
        await expect(dialog.locator('.whats-new-list li')).toHaveCount(7);
        await expect(dialog.locator('.whats-new-note a')).toHaveAttribute('href', 'https://amd-gaia.ai/docs/releases');
        await shot(page, `whats-new-grouped-${locale}`);
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.whats-new', 'bdi')).toEqual([]);
        expect(await looseNumbers(page, '.whats-new')).toEqual([]);
    });
}

/** No GAIA agent until the notice installs it; until then a new chat is refused as the backend refuses it. */
async function withAgentToInstall(page: Page): Promise<void> {
    let installed = false;
    await page.route('**/api/agents', (route) => route.fulfill({ json: installed
        ? { agents: [{ id: 'gaia', name: 'GAIA', description: '', source: 'installed', conversation_starters: [], models: [] }], total: 1 }
        : { agents: [], total: 0 } }));
    await page.route((url) => url.pathname === '/api/sessions', (route) => (route.request().method() === 'POST'
        ? route.fulfill({ status: 422, json: { detail: "Unknown agent_type 'gaia'. Registered agent ids: chat." } })
        : route.fallback()));
    await page.route('**/api/agents/install', (route) => route.fulfill({ status: 202, json: { id: 'gaia', status: 'running' } }));
    await page.route('**/api/agents/gaia/install-status', (route) => {
        installed = true;
        return route.fulfill({ json: { id: 'gaia', status: 'completed', percent: 100, error: null } });
    });
}

/** The refused message waits in the New chat box under the one translated hint, which goes once the notice does. */
async function expectHintLeavesWithNotice(page: Page, locale: string, entry: string, sent: string | RegExp): Promise<void> {
    const hint = page.locator('.new-chat-error');
    await expect(hint).toBeVisible();
    await expect(hint).toHaveCount(1);
    if (locale === 'ar') await expect(hint).toContainText(/\p{Script=Arabic}/u);
    // Personalize, setup and the file browser once put the English sentence in a toast instead.
    await expect(page.locator('.toast')).toHaveCount(0);
    await expect(page.locator('.new-chat textarea').first()).toHaveValue(sent);
    await expect(page.locator('.app-notice')).toBeVisible();
    await shot(page, `agent-missing-hint-${entry}-${locale}`);
    expect(await audit(page)).toEqual([]);
    await page.locator('.app-notice').getByRole('button').click();
    await expect(page.locator('.app-notice')).toHaveCount(0);
    await expect(hint).toHaveCount(0);
    await shot(page, `agent-installed-${entry}-${locale}`);
}

for (const locale of ['ar', 'en']) {
    test.describe(`the "install it from the notice above" line leaves with the notice (${locale})`, () => {
        test('from the New chat box', async ({ page }) => {
            await open(page, '', locale, withAgentToInstall);
            await page.locator('.new-chat textarea').first().fill('Give me a banana bread recipe');
            await page.keyboard.press('Enter');
            await expectHintLeavesWithNotice(page, locale, 'new-chat', 'Give me a banana bread recipe');
        });

        test("from a connector's Personalize", async ({ page }) => {
            await open(page, '', locale, async (p) => { await withConnectors(p); await withAgentToInstall(p); });
            await page.getByRole('button', { name: /Settings/ }).first().click();
            await openSection(page.getByRole('dialog'), 'connectors');
            await expect(page.locator('.connectors-loading')).toHaveCount(0);
            await page.locator('.connector-tile-header', { hasText: 'Google' }).click();
            await page.locator('.connector-detail .connector-personalize button').click();
            await expectHintLeavesWithNotice(page, locale, 'personalize', /^I just connected Google\./);
        });

        test('from the first task picked at the end of setup', async ({ page }) => {
            const s = scene('ready');
            await open(page, '', locale, async (p) => {
                await withSetup(p, s.answers);
                await p.route('**/api/onboarding/start', (route) => route.fulfill({ json: {
                    cards: [{ skill: 'summarize', title: 'Summarize my notes', note: 'From your documents', prompt: 'Summarize the notes in my documents folder.', needs_input: false }],
                    working_folder: { path: '/home/you', name: 'you', gaia_folder: false, choosable: true },
                } }));
                // Setup ends by choosing its chat model.
                await p.route('**/api/providers/select', (route) => route.fulfill({
                    json: { provider: 'local', model: 'Gemma-4-E4B-it-GGUF', label: 'Gemma-4-E4B-it-GGUF · local', remote: false, is_default: true },
                }));
                await withAgentToInstall(p);
            });
            await s.reach(page);
            await page.locator('.start-card').first().click();
            await expectHintLeavesWithNotice(page, locale, 'setup-card', 'Summarize the notes in my documents folder.');
        });

        test("from the file browser's Ask GAIA", async ({ page }) => {
            await open(page, '', locale, async (p) => {
                await withOldFile(p);
                await p.route('**/api/documents/upload-path', (route) => route.fulfill({ json: {
                    id: 'd1', filename: OLD_FILE.name, filepath: OLD_FILE.path, file_size: OLD_FILE.size, chunk_count: 40,
                    indexed_at: OLD_FILE.at, last_accessed_at: null, sessions_using: 0, indexing_status: 'complete',
                } }));
                await p.route('**/api/setup/needs/embedding', (route) => route.fulfill({
                    json: { job: 'embedding', needed: false, model: null, disk_free_gb: null },
                }));
                await withAgentToInstall(p);
            });
            await page.locator('.sb').getByRole('button', { name: /Documents/ }).click();
            await page.getByRole('button', { name: /Browse files/ }).click();
            await page.locator('.fb-entry').first().click();
            await page.locator('.fb-action-btn.primary').click();
            await expect(page.getByRole('dialog')).toHaveCount(0);
            await expectHintLeavesWithNotice(page, locale, 'files', `Please analyze this document for me: ${OLD_FILE.name}`);
        });
    });
}

const arabicText = /\p{Script=Arabic}/u;

test.describe('labels once left in English are in Arabic', () => {
    test('the phone sidebar button', async ({ page }) => {
        await page.setViewportSize({ width: 390, height: 844 });
        await open(page, '', 'ar');
        await expect(page.locator('.sidebar-toggle')).toHaveAttribute('aria-label', arabicText);
    });

    test("the featured skills library's tooltip", async ({ page }) => {
        await open(page, '', 'ar', withSettingsPanes);
        await page.getByRole('button', { name: /Settings/ }).first().click();
        await openSection(page.getByRole('dialog'), 'skills');
        const chip = page.locator('.skill-link-chip');
        await expect(chip).toHaveAttribute('title', arabicText);
        // The English description belongs in the bracketed English half only.
        const aria = (await chip.getAttribute('aria-label')) ?? '';
        expect(aria.split('Engineering workflows').length - 1).toBeLessThanOrEqual(1);
    });

    test("the AMD gateway is left out of Settings off the network", async ({ page }) => {
        await open(page, '', 'ar', async (p) => {
            await withModelPage(p, MODEL_LIST, SETUP_PLAN);
            await p.route(/\/api\/providers(\?|$)/, (route) => route.fulfill({ json: { providers: [
                { id: 'local', name: 'Local', remote: false, privacy_notice: 'Runs on this PC.' },
                { id: 'amd', name: 'AMD LLM Gateway', remote: true, privacy_notice: '', network: { reachable: false, detail: "Can't reach llm-api.amd.com. It needs AMD's network or VPN" } },
            ] } }));
        });
        await page.getByRole('button', { name: /Settings/ }).first().click();
        await openSection(page.getByRole('dialog'), 'model');
        await expect(page.getByRole('radio').first()).toBeVisible();
        await expect(page.getByRole('radio', { name: /AMD/ })).toHaveCount(0);
    });

    test("a memory's context and source in the Advanced table", async ({ page }) => {
        await openMemory(page, 'ar');
        await memoryTab(page, /Advanced/);
        await expect(page.locator('.mem-knowledge-table tbody tr').first()).toBeVisible();
        const english = await page.locator('.mem-knowledge-table tbody tr').evaluateAll((rows) => rows
            .flatMap((row) => [row.children[2], row.children[5]].map((cell) => cell?.textContent?.trim() ?? ''))
            .filter((text) => !/[؀-ۿ]/.test(text)));
        expect(english, 'context and source cells left in English').toEqual([]);
    });
});

test('the agent notice and the private-chat switch are in Arabic', async ({ page }) => {
    await open(page, '', 'ar', withoutFlagship);
    await expect(page.locator('.app-notice')).toContainText('غير مثبّت');
    await page.locator('.composer-add').click();
    const item = page.locator('.add-menu [data-add="private"]');
    await expect(item).toContainText('محادثة خاصة');
    await expect(item.locator('.popover-item-note')).toContainText(/\p{Script=Arabic}/u);
});

for (const [state, label] of [['on', 'composer.memoryOn'], ['off', 'composer.memoryOff'], ['unknown', 'composer.memoryUnknown']] as const) {
    for (const width of [1440, 390]) {
        for (const locale of width === 390 ? ['en', 'ar', 'de', 'es-419', 'pt-BR'] : ['en', 'ar']) {
            test(`a new chat says whether it will be remembered: ${state} (${locale}, ${width}px)`, async ({ page }) => {
                await page.setViewportSize({ width, height: 844 });
                await open(page, '', locale, (p) => p.route('**/api/memory/settings', (route) => (state === 'unknown'
                    ? route.fulfill({ status: 500, json: { detail: 'unreadable' } })
                    : route.fulfill({ json: { memory_enabled: state === 'on', mcp_memory_enabled: false, system_discovery_consent: false } }))));
                const chip = page.locator('.composer-status .composer-chip-memory');
                const words = chip.locator('.composer-chip-label');
                await expect(words).toBeVisible();
                const visible = state === 'unknown' ? translateBare(locale, label)
                    : `${translateBare(locale, 'sidebar.memory')} · ${translateBare(locale, state === 'on' ? 'env.on' : 'env.off')}`;
                expect(stripIsolates((await words.textContent())!)).toContain(stripIsolates(visible));
                expect(stripIsolates((await chip.getAttribute('aria-label'))!)).toContain(stripIsolates(translateBare(locale, label)));
                expect(await words.evaluate((e) => e.scrollWidth - e.clientWidth), 'the words are cut').toBeLessThanOrEqual(1);
                await shot(page, `new-chat-memory-${state}-${width}-${locale}`);
                // The closed sidebar waits off a phone's screen, so check the box itself there.
                if (width > 700) expect(await audit(page)).toEqual([]);
                const box = (await chip.boundingBox())!;
                expect(box.x >= 0 && box.x + box.width <= width, 'the item leaves the window').toBe(true);
            });
        }
    }
}

/** POST /api/chat/send streams `events`, then stays open, as a turn waiting on the user does. */
function streamThenWait(events: unknown[]): void {
    const realFetch = window.fetch.bind(window);
    window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
        if (!url.includes('/api/chat/send')) return realFetch(input, init);
        const encoder = new TextEncoder();
        const body = new ReadableStream<Uint8Array>({
            start(controller) {
                const push = (event: unknown) => controller.enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`));
                events.forEach(push);
                (window as unknown as { pushEvent: typeof push }).pushEvent = push;
            },
        });
        return new Response(body, { status: 200, headers: { 'content-type': 'text/event-stream' } });
    };
}

for (const locale of ['en', 'ar']) {
    test(`Stop keeps the queue as a draft after leaving the chat (${locale})`, async ({ page }) => {
        const queued = locale === 'ar' ? 'أضف ملاحظات الاجتماع إلى المسودة' : 'Add the meeting notes to the draft';
        const sent: string[] = [];
        let active = false;
        let cancelled = false;
        await page.exposeFunction('recordQueueTestSend', (message: string) => {
            sent.push(message);
            active = sent.length === 1;
        });
        await page.addInitScript(() => {
            const record = (window as unknown as { recordQueueTestSend: (message: string) => Promise<void> }).recordQueueTestSend;
            const fetchApi = window.fetch.bind(window);
            window.fetch = async (input, init) => {
                if (typeof input !== 'string' || !input.endsWith('/api/chat/send')) return fetchApi(input, init);
                await record(JSON.parse(String(init?.body)).message);
                return new Response(new ReadableStream({
                    start(controller) {
                        controller.enqueue(new TextEncoder().encode('data: {"type":"status","phase":"working"}\n\n'));
                    },
                }), { headers: { 'Content-Type': 'text/event-stream' } });
            };
        });
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await p.route('**/api/chat/active', (route) => route.fulfill({
                json: { session_ids: active ? [ANSWER_SESSION] : [], queued: [], awaiting_user: {} },
            }));
            await p.route('**/api/chat/cancel', (route) => {
                cancelled = true;
                return route.fulfill({ json: { cancelled: true } });
            });
            await p.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}`, (route) =>
                route.fulfill({ json: SESSIONS[0] }));
            await p.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) => route.fulfill({
                json: sent.length < 2 ? MESSAGES : {
                    messages: [...MESSAGES.messages, { ...MESSAGES.messages[0], id: 3, content: queued }], total: 3,
                },
            }));
        });

        const box = page.getByRole('textbox', { name: translateBare(locale, 'composer.message') });
        const start = locale === 'ar' ? 'لخّص محضر الاجتماع' : 'Summarize the meeting minutes';
        await box.fill(start);
        await box.press('Enter');
        await expect.poll(() => sent).toEqual([start]);
        await box.fill(queued);
        await box.press('Enter');
        await expect(page.locator('.queued-messages')).toContainText(queued);
        await page.locator('.composer-send.is-stop').click();
        await expect.poll(() => cancelled).toBe(true);
        await page.locator('.sb-nav-item').filter({ hasText: translateBare(locale, 'sidebar.newChat') }).click();
        await expect(page.locator('.new-chat')).toBeVisible();
        // The queue is stored across app reloads, so the decision to stop it must be too.
        if (locale === 'ar') await page.reload();

        const idlePoll = page.waitForResponse((response) => response.url().endsWith('/api/chat/active'));
        active = false;
        await idlePoll;
        await nextFrames(page);
        await page.locator('.sb-row-main').filter({ hasText: SESSIONS[0].title }).click();
        await expect(box).toBeVisible();
        await expect(page.locator('.queued-messages')).toHaveCount(0);
        try {
            await expect(box).toHaveValue(queued);
            expect(sent).toEqual([start]);
        } finally {
            await nextFrames(page);
            await shot(page, `stop-queue-returned-${locale}`);
        }
    });
}

const SPEECH_NPU_PART = [
    { type: 'tool_start', tool: 'transcribe_media', detail: 'standup.wav' },
    { type: 'status', phase: 'speech_model_download', message: "Downloading the speech model's NPU part (0.7 GB), no progress shown" },
];
const SPEECH_DOWNLOADED = [
    ...SPEECH_NPU_PART,
    { type: 'status', phase: 'speech_model_downloaded', message: 'Downloaded the speech model (2.4 GB)' },
    { type: 'status', phase: 'recording', message: 'Transcribing 14s of audio' },
];

for (const locale of ['ar', 'en']) {
    test(`the speech model's NPU part says why it has no percent (${locale})`, async ({ page }) => {
        await page.addInitScript(streamThenWait, SPEECH_NPU_PART);
        await open(page, `#${ANSWER_SESSION}`, locale);
        await page.locator('textarea').first().fill('Transcribe this recording');
        await page.keyboard.press('Enter');
        await expect(page.locator('.streaming-bubble')).toContainText(/no progress shown|دون عرض للتقدّم/);
        await shot(page, `speech-npu-part-${locale}`);
        expect(await audit(page)).toEqual([]);
    });

    test(`a finished speech model download sits above the transcription still running (${locale})`, async ({ page }) => {
        await page.addInitScript(streamThenWait, SPEECH_DOWNLOADED);
        await open(page, `#${ANSWER_SESSION}`, locale);
        await page.locator('textarea').first().fill('Transcribe this recording');
        await page.keyboard.press('Enter');
        const live = page.locator('.streaming-bubble');
        await live.locator('.flow-live-row').click();
        await expect(live.locator('.flow-done')).toBeVisible();
        // In time order (#7865): the download finished first, so it is drawn first.
        await expect(live.locator('.flow-tool.active').first()).toBeVisible();
        // Both read in one frame: the page may still be scrolling to the new row.
        const [done, running] = await live.evaluate((el) => ['.flow-done', '.flow-tool.active'].map((row) => el.querySelector(row)!.getBoundingClientRect().top));
        expect(done).toBeLessThan(running);
        await shot(page, `speech-downloaded-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

const PYTHON_PROMPT = [{
    type: 'permission_request', tool: 'run_python', tool_label: 'running python', confirm_id: 'c-rtl',
    args: { code: 'p = r"C:\\Users\\you\\notes.txt"\nt = open(p, encoding="utf-8").read()\nprint(len(t))' },
}];

for (const locale of ['en', 'ar']) {
    test(`voice mode keeps its state word 12px clear of the permission card at 1280x800 (${locale})`, async ({ page }) => {
        await page.setViewportSize({ width: 1280, height: 800 });
        await page.addInitScript(streamThenWait, PYTHON_PROMPT);
        await page.addInitScript(() => {
            // A silent microphone: the test never needs a real device.
            navigator.mediaDevices.getUserMedia = async () => {
                const ctx = new AudioContext();
                return ctx.createMediaStreamDestination().stream;
            };
        });
        await page.routeWebSocket(/\/api\/voice\/session/, (ws) => {
            ws.onMessage((raw) => {
                if (typeof raw !== 'string' || JSON.parse(raw).type !== 'start') return;
                ws.send(JSON.stringify({ type: 'ready', speech: true }));
                ws.send(JSON.stringify({ type: 'final', text: 'count the characters in my notes' }));
            });
        });
        await open(page, `#${ANSWER_SESSION}`, locale, undefined, 'dark');
        await page.getByRole('button', { name: locale === 'ar' ? 'وضع الصوت' : 'Voice mode' }).click();
        const card = page.locator('.voice-screen .perm-card');
        await expect(card).toBeVisible();
        const state = page.locator('.voice-screen .vs-state');
        await expect(state).toHaveText(locale === 'ar' ? 'بانتظارك' : 'Waiting for you');
        const [a, b] = await Promise.all([state.boundingBox(), card.boundingBox()]);
        const gap = b!.y - (a!.y + a!.height);
        expect(gap, `state ${JSON.stringify(a)} is ${gap}px above card ${JSON.stringify(b)}`).toBeGreaterThanOrEqual(12);
        await shot(page, `voice-permission-${locale}`);
    });
}

const VOICE_QUESTION = {
    en: {
        question: 'I found several lists that could be the one you mean. Before I change anything, which of these should I use for this weekend, keeping in mind that I will only edit that one and leave the others as they are?',
        options: ['The garden planting list for spring', 'The weekend shopping list', 'The packing list for the camping trip', 'The list of repairs around the house'],
    },
    ar: {
        question: 'وجدت عدة قوائم قد تكون هي المقصودة. قبل أن أغيّر أي شيء، أي قائمة منها أستخدم لعطلة نهاية هذا الأسبوع، علمًا بأنني سأعدّل تلك القائمة وحدها وأترك البقية كما هي؟',
        options: ['قائمة زراعة الحديقة لفصل الربيع', 'قائمة تسوّق نهاية الأسبوع', 'قائمة أمتعة رحلة التخييم', 'قائمة الإصلاحات في المنزل'],
    },
};
const questionStream = (locale: 'en' | 'ar', timeoutSeconds = 300) => [{
    type: 'needs_input', request_id: 'q-voice', question: VOICE_QUESTION[locale].question,
    options: VOICE_QUESTION[locale].options.map((label, i) => ({ value: `list-${i}`, label, description: '' })),
    allow_free_text: true, sensitive: false, timeout_seconds: timeoutSeconds,
}];

/** Voice mode with a silent microphone, hearing one request that GAIA answers with a question. */
async function openVoiceQuestion(page: Page, locale: 'en' | 'ar', events: unknown[], besideDocument = false) {
    await page.addInitScript(streamThenWait, events);
    await page.addInitScript(() => {
        navigator.mediaDevices.getUserMedia = async () => new AudioContext().createMediaStreamDestination().stream;
    });
    await page.routeWebSocket(/\/api\/voice\/session/, (ws) => {
        ws.onMessage((raw) => {
            if (typeof raw !== 'string' || JSON.parse(raw).type !== 'start') return;
            ws.send(JSON.stringify({ type: 'ready', speech: true }));
            ws.send(JSON.stringify({ type: 'final', text: locale === 'ar' ? 'حدّث قائمتي' : 'Update my list for the weekend' }));
        });
    });
    await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
        if (besideDocument) await withDocument(p);
        await p.route('**/api/chat/user-input', (route) => route.fulfill({ json: { status: 'ok', request_id: 'q-voice' } }));
    }, 'dark');
    if (besideDocument) await page.locator('.doc-card').click();
    await page.getByRole('button', { name: locale === 'ar' ? 'وضع الصوت' : 'Voice mode' }).click();
}

for (const [locale, width, height] of [['en', 1280, 800], ['ar', 1280, 800], ['en', 390, 844]] as const) {
    test(`voice mode shows a question between its state word and Stop (${locale}, ${width}x${height})`, async ({ page }) => {
        await page.setViewportSize({ width, height });
        await openVoiceQuestion(page, locale, questionStream(locale));
        const card = page.locator('.voice-screen .render-needs-input');
        await expect(card).toBeVisible();
        await expect(page.locator('.render-needs-input')).toHaveCount(1);
        const [state, prompt, stop] = await Promise.all(['.vs-state', '.vs-prompt', '.vs-big']
            .map((selector) => page.locator(`.voice-screen ${selector}`).boundingBox()));
        expect(prompt!.y - (state!.y + state!.height)).toBeGreaterThanOrEqual(12);
        expect(stop!.y - (prompt!.y + prompt!.height)).toBeGreaterThanOrEqual(0);
        await shot(page, `voice-question-${locale}-${width}`);
    });
}

for (const [width, height] of [[390, 844], [1280, 600], [320, 568]] as const) {
    test(`voice mode keeps Send in view under a long question (en, ${width}x${height})`, async ({ page }) => {
        await page.setViewportSize({ width, height });
        await openVoiceQuestion(page, 'en', questionStream('en'));
        const card = page.locator('.voice-screen .render-needs-input');
        const send = card.locator('.render-needs-input__free-text-submit');
        await expect(send).toBeInViewport({ ratio: 1 });
        await expect(card.locator('.render-needs-input__foot')).toBeInViewport({ ratio: 1 });
        // Only the scroll area may cut anything, and it fades where it does.
        const cut = await page.locator('.voice-screen .vs-prompt').evaluate((prompt) => {
            const scroll = prompt.querySelector('.render-needs-input__scroll')!;
            return {
                prompt: prompt.scrollHeight - prompt.clientHeight,
                unfaded: scroll.scrollHeight > scroll.clientHeight + 1 && getComputedStyle(scroll).maskImage === 'none',
            };
        });
        expect(cut.prompt).toBeLessThanOrEqual(1);
        expect(cut.unfaded).toBe(false);
        await shot(page, `voice-question-pinned-${width}x${height}`);
    });
}

/** Voice mode in a turn, with events for the test to send as it goes. */
async function openVoicePermission(page: Page, locale: 'en' | 'ar', events: unknown[]) {
    await openVoiceQuestion(page, locale, events);
    await page.route('**/api/chat/confirm-tool', (route) => route.fulfill({ json: { status: 'ok' } }));
    await page.waitForFunction(() => 'pushEvent' in window);
    return (event: unknown) => page.evaluate((sent) => (window as unknown as { pushEvent: (e: unknown) => void }).pushEvent(sent), event);
}
const permissionEvent = (id: string) => ({ ...PYTHON_PROMPT[0], confirm_id: id });

for (const touch of [false, true]) {
    test.describe(`voice mode, a permission over a question, by ${touch ? 'touch' : 'mouse'}`, () => {
        test.use({ hasTouch: touch });
        for (const locale of ['en', 'ar'] as const) {
            for (const [width, height] of [[400, 250], [533, 270], [900, 300]] as const) {
                test(`shows the permission alone, and the question after it (${locale}, ${width}x${height})`, async ({ page }) => {
                    await page.setViewportSize({ width, height });
                    const push = await openVoicePermission(page, locale, questionStream(locale));
                    const card = page.locator('.voice-screen .render-needs-input');
                    const field = card.locator('.render-needs-input__free-text-input');
                    await field.fill('the shed list');
                    const perm = page.locator('.voice-screen .perm-card');
                    for (const [id, choice] of [['c-allow', 'first'], ['c-deny', 'last']] as const) {
                        await push(permissionEvent(id));
                        await expect(perm).toBeVisible();
                        await expect(card).toBeHidden();
                        const button = choice === 'first' ? perm.locator('.perm-btn.is-primary') : perm.locator('.perm-btn').last();
                        await (touch ? button.tap() : button.click());
                        await expect(perm).toHaveCount(0);
                        await expect(card).toBeVisible();
                        await expect(field).toHaveValue('the shed list');
                    }
                });
            }
        }
    });
}

for (const [width, height] of [[1280, 600], [390, 844], [320, 568]] as const) {
    test(`voice mode never moves a permission card for the question behind it (en, ${width}x${height})`, async ({ page }) => {
        await page.setViewportSize({ width, height });
        const push = await openVoicePermission(page, 'en', []);
        const perm = page.locator('.voice-screen .perm-card');
        await push(permissionEvent('c1'));
        await expect(perm).toBeVisible();
        const boxes = async () => {
            await page.waitForTimeout(500);
            return Promise.all([perm, ...await perm.locator('.perm-btn').all()].map((el) => el.boundingBox()));
        };
        const alone = await boxes();
        await push(questionStream('en', 8)[0]);
        const line = page.locator('.voice-screen .vs-after-line');
        await expect(line).toContainText('GAIA has a question after this');
        await expect(line).toBeVisible();
        expect(await boxes()).toEqual(alone);
        await shot(page, `voice-permission-waiting-${width}x${height}`);
        // The fixture's clock stands still; move it past the deadline for the wait to count as run out.
        await page.clock.setFixedTime(await page.evaluate(() => Date.now() + 8_000));
        await expect(line).toHaveText('', { timeout: 15_000 });
        expect(await boxes()).toEqual(alone);
        await perm.locator('.perm-btn.is-primary').click();
        await expect(page.locator('.voice-screen .render-needs-input__expired-note')).toBeVisible();
        await page.waitForTimeout(500);
        await shot(page, `voice-permission-timed-out-${width}x${height}`);
    });
}

for (const [width, height] of [[1280, 600], [390, 844]] as const) {
    test(`voice mode returns a question with its text and time left (en, ${width}x${height})`, async ({ page }) => {
        await page.setViewportSize({ width, height });
        const push = await openVoicePermission(page, 'en', questionStream('en'));
        const card = page.locator('.voice-screen .render-needs-input');
        await card.locator('.render-needs-input__free-text-input').fill('the shed list');
        await push(permissionEvent('c1'));
        await expect(card).toBeHidden();
        await expect(page.locator('.voice-screen .vs-after-line')).toContainText('5 min left');
        await page.waitForTimeout(600);
        await shot(page, `voice-permission-over-question-${width}x${height}`);
        await page.locator('.voice-screen .perm-btn.is-primary').click();
        await expect(card).toBeVisible();
        await expect(card).toContainText('5 min more');
        await page.waitForTimeout(600);
        await shot(page, `voice-question-returned-${width}x${height}`);
    });
}

const boxOf = async (page: Page, selector: string) => (await page.locator(selector).boundingBox())!;

for (const locale of ['en', 'ar'] as const) {
    for (const open_ of ['nothing', 'permission', 'question'] as const) {
        test(`voice mode beside a document fits its own width, ${open_} open (${locale}, 1280x800)`, async ({ page }) => {
            await page.setViewportSize({ width: 1280, height: 800 });
            await openVoiceQuestion(page, locale, open_ === 'nothing' ? [] : open_ === 'permission' ? PYTHON_PROMPT : questionStream(locale), true);
            if (open_ !== 'nothing') await expect(page.locator(open_ === 'permission' ? '.voice-screen .perm-card' : '.voice-screen .render-needs-input')).toBeVisible();
            await expect(page.locator('.document-pane.is-docked')).toBeVisible();
            await expect(page.locator('.voice-screen.has-log')).toBeVisible();
            await page.waitForTimeout(600);
            const main = await boxOf(page, '.voice-screen .vs-main');
            for (const button of await page.locator('.voice-screen .vs-acts button').all()) {
                const box = (await button.boundingBox())!;
                expect(box.x).toBeGreaterThanOrEqual(main.x);
                expect(box.x + box.width).toBeLessThanOrEqual(main.x + main.width);
            }
            expect((await boxOf(page, '.voice-screen .vs-pill')).height).toBeLessThan(34);
            const log = page.locator('.voice-screen .vs-log');
            if (open_ === 'nothing') {
                await expect(log).toBeVisible();
                expect((await log.boundingBox())!.y).toBeGreaterThanOrEqual(main.y + main.height - 1);
            } else {
                await expect(log).toBeHidden();
            }
            const buttons = open_ === 'permission' ? '.voice-screen .perm-btn'
                : open_ === 'question' ? '.voice-screen .render-needs-input__free-text-submit' : '.voice-screen .vs-big';
            for (const button of await page.locator(buttons).all()) await expect(button).toBeInViewport({ ratio: 1 });
            await shot(page, `voice-beside-document-${open_}-${locale}`);
        });
    }

    test(`voice mode keeps the log beside the shape when it has the width (${locale}, 1280x800)`, async ({ page }) => {
        await page.setViewportSize({ width: 1280, height: 800 });
        await openVoiceQuestion(page, locale, []);
        await expect(page.locator('.voice-screen.has-log')).toBeVisible();
        await page.waitForTimeout(600);
        const [main, log] = [await boxOf(page, '.voice-screen .vs-main'), await boxOf(page, '.voice-screen .vs-log')];
        expect(log.y).toBe(main.y);
        if (locale === 'ar') expect(log.x + log.width).toBeLessThanOrEqual(main.x + 1);
        else expect(log.x).toBeGreaterThanOrEqual(main.x + main.width - 1);
    });

    test(`voice mode keeps Stop in view in a low window (${locale}, 900x300)`, async ({ page }) => {
        await page.setViewportSize({ width: 900, height: 300 });
        await openVoiceQuestion(page, locale, []);
        await expect(page.locator('.voice-screen.has-log')).toBeVisible();
        await page.waitForTimeout(600);
        await expect(page.locator('.voice-screen .vs-big')).toBeInViewport({ ratio: 1 });
    });
}

for (const [width, height] of [[1280, 600], [390, 844]] as const) {
    test(`voice mode: a double click on Allow doesn't answer the question after it (en, ${width}x${height})`, async ({ page }) => {
        await page.setViewportSize({ width, height });
        const answers: string[] = [];
        page.on('request', (request) => { if (request.url().includes('/api/chat/user-input')) answers.push(request.url()); });
        const push = await openVoicePermission(page, 'en', questionStream('en'));
        const field = page.locator('.voice-screen .render-needs-input__free-text-input');
        await field.fill('the shed list');
        await push(permissionEvent('c1'));
        const allow = page.locator('.voice-screen .perm-btn.is-primary');
        await expect(allow).toBeVisible();
        await page.waitForTimeout(600);
        const box = (await allow.boundingBox())!;
        const [x, y] = [box.x + box.width / 2, box.y + box.height / 2];
        await page.mouse.click(x, y);
        await expect(page.locator('.voice-screen .perm-card')).toHaveCount(0);
        // The second click of the double click.
        await page.waitForTimeout(100);
        await page.mouse.down({ clickCount: 2 });
        await page.mouse.up({ clickCount: 2 });
        await page.waitForTimeout(600);
        expect(answers).toEqual([]);
        await expect(field).toHaveValue('the shed list');
        // The choice under the still pointer shows no hover until the pointer moves.
        const look = () => page.evaluate(([px, py]) => {
            const under = document.elementFromPoint(px, py)!.closest('.render-needs-input__option');
            const other = Array.from(document.querySelectorAll('.voice-screen .render-needs-input__option')).find((o) => o !== under)!;
            return under && getComputedStyle(under).backgroundColor !== getComputedStyle(other).backgroundColor ? 'hover' : under ? 'plain' : 'no choice';
        }, [x, y]);
        expect(await look()).toBe('plain');
        await page.mouse.move(x + 2, y);
        await expect.poll(look).toBe('hover');
        // The same spot answers once the hold is over, so a choice really was under the pointer.
        await page.mouse.click(x + 2, y);
        await expect.poll(() => answers.length).toBe(1);
    });

    for (const key of ['Enter', 'Space']) {
        test(`voice mode: ${key} held on Allow past the hold doesn't answer the question (en, ${width}x${height})`, async ({ page }) => {
            await page.setViewportSize({ width, height });
            const answers: string[] = [];
            page.on('request', (request) => { if (request.url().includes('/api/chat/user-input')) answers.push(request.url()); });
            const push = await openVoicePermission(page, 'en', questionStream('en'));
            const field = page.locator('.voice-screen .render-needs-input__free-text-input');
            await field.fill('the shed list');
            await push(permissionEvent('c1'));
            const allow = page.locator('.voice-screen .perm-btn.is-primary');
            await allow.focus();
            const perm = page.locator('.voice-screen .perm-card');
            await page.keyboard.down(key);
            await page.waitForTimeout(700);
            // Enter allows on the way down, Space on the way up.
            if (key === 'Enter') await expect(perm).toHaveCount(0);
            await page.keyboard.down(key);
            await page.keyboard.up(key);
            await expect(perm).toHaveCount(0);
            await page.waitForTimeout(700);
            expect(await page.evaluate(() => document.activeElement?.closest('.vs-held') ?? null)).toBeNull();
            // A held key that reaches a choice all the same sends nothing.
            const choice = page.locator('.voice-screen .render-needs-input__option').first();
            await page.keyboard.down(key);
            await choice.focus();
            await page.keyboard.down(key);
            await page.keyboard.up(key);
            await page.waitForTimeout(300);
            expect(answers).toEqual([]);
            await expect(field).toHaveValue('the shed list');
            await choice.press('Enter');
            await expect.poll(() => answers.length).toBe(1);
        });
    }
}

test('voice mode leaves a timed-out question note whole above the message box (en, 390x844)', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await openVoiceQuestion(page, 'en', questionStream('en', 3));
    const held = page.locator('.voice-screen .render-needs-input');
    await expect(held).toBeVisible();
    await expect(held).toHaveCount(0, { timeout: 10_000 });
    await page.keyboard.press('Escape');
    const note = page.locator('.render-needs-input__expired-note');
    await expect(note).toBeVisible();
    await expect.poll(async () => {
        const [box, composer] = await Promise.all([note.boundingBox(), page.locator('.input-area').boundingBox()]);
        return box!.y + box!.height - composer!.y;
    }).toBeLessThanOrEqual(0);
});

test('voice mode sends what was said during a turn once that turn ends (en)', async ({ page }) => {
    const FIRST = 'Please read the garden list file in my documents folder.';
    const HELD = 'What should I do first?';
    const sent: string[] = [];
    await page.exposeFunction('recordVoiceSend', (message: string) => { sent.push(message); });
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.addInitScript(() => {
        navigator.mediaDevices.getUserMedia = async () => new AudioContext().createMediaStreamDestination().stream;
        const w = window as unknown as { recordVoiceSend: (m: string) => Promise<void>; endVoiceTurn?: () => void };
        const fetchApi = window.fetch.bind(window);
        window.fetch = async (input, init) => {
            const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
            if (!url.includes('/api/chat/send')) return fetchApi(input, init);
            await w.recordVoiceSend(JSON.parse(String(init?.body)).message);
            const enc = new TextEncoder();
            const line = (event: object) => enc.encode(`data: ${JSON.stringify(event)}\n\n`);
            return new Response(new ReadableStream({
                start(controller) {
                    controller.enqueue(line({ type: 'status', phase: 'working' }));
                    w.endVoiceTurn = () => {
                        const content = '<spoken>Here it is.</spoken> The garden list.';
                        controller.enqueue(line({ type: 'answer', content }));
                        controller.enqueue(line({ type: 'done', message_id: 901, content }));
                        controller.close();
                    };
                },
            }), { headers: { 'Content-Type': 'text/event-stream' } });
        };
    });
    const voice: { ws?: { send: (m: string) => void } } = {};
    await page.routeWebSocket(/\/api\/voice\/session/, (ws) => {
        voice.ws = ws;
        ws.onMessage((raw) => {
            if (typeof raw !== 'string' || JSON.parse(raw).type !== 'start') return;
            ws.send(JSON.stringify({ type: 'ready', speech: true }));
            ws.send(JSON.stringify({ type: 'final', text: FIRST }));
        });
    });
    await open(page, `#${ANSWER_SESSION}`, 'en', undefined, 'dark');
    await page.getByRole('button', { name: 'Voice mode' }).click();
    await expect.poll(() => sent).toEqual([FIRST]);
    voice.ws!.send(JSON.stringify({ type: 'final', text: HELD }));
    await expect(page.locator('.voice-screen')).toContainText(HELD);
    await page.waitForTimeout(300);
    expect(sent, 'nothing goes while GAIA is still working').toEqual([FIRST]);
    await page.evaluate(() => (window as unknown as { endVoiceTurn: () => void }).endVoiceTurn());
    await expect.poll(() => sent).toEqual([FIRST, HELD]);
    await page.waitForTimeout(300);
    expect(sent, 'sent once').toEqual([FIRST, HELD]);
    await shot(page, 'voice-held-sent-en');
});

for (const locale of ['ar', 'en']) {
    test(`a permission prompt's code reads left to right (${locale})`, async ({ page }) => {
        await page.addInitScript(streamThenWait, PYTHON_PROMPT);
        await open(page, `#${ANSWER_SESSION}`, locale);
        await page.locator('textarea').first().fill('count the characters in my notes');
        await page.keyboard.press('Enter');
        const code = page.getByTestId('perm-code');
        await expect(code).toBeVisible();
        const style = await code.evaluate((el) => {
            const s = getComputedStyle(el);
            return { direction: s.direction, textAlign: s.textAlign };
        });
        expect(style.direction).toBe('ltr');
        expect(['left', 'start']).toContain(style.textAlign);
        // The first line's text starts at the block's left edge, not its right.
        const gap = await code.evaluate((el) => {
            const range = document.createRange();
            range.selectNodeContents(el.firstChild!);
            return range.getClientRects()[0].left - el.getBoundingClientRect().left;
        });
        expect(gap).toBeLessThan(16);
        const title = page.locator('.perm-card-title');
        if (locale === 'ar') await expect(title).toContainText('هل تريد تشغيل نص Python');
        else await expect(title).toHaveText('Run this Python script?');
        await expect(page.getByRole('button', { name: /Allow once/ })).toContainText(locale === 'ar' ? 'السماح مرة واحدة' : 'Allow once');
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.perm-card', 'bdi, pre')).toEqual([]);
        await shot(page, `permission-python-${locale}`);
    });
}

for (const [locale, left] of [['en', /^10:00 left$|^9:5\d left$/], ['de', /^noch (10:00|9:5\d)$/], ['ar', /^يتبقى (10:00|9:5\d)( \(.*\))?$/]] as const) {
    test(`a permission prompt's countdown says it is time left, not a clock time (${locale})`, async ({ page }) => {
        await page.addInitScript(streamThenWait, [{ ...PYTHON_PROMPT[0], timeout_seconds: 600 }]);
        await open(page, `#${ANSWER_SESSION}`, locale);
        await page.locator('textarea').first().fill('count the characters in my notes');
        await page.keyboard.press('Enter');
        const timer = page.locator('.perm-card-timer');
        await expect(timer).toBeVisible();
        expect((await timer.textContent())!.replace(/[\u2066-\u2069]/g, '')).toMatch(left);
        // On one line, inside the card's head.
        const [box, head] = [(await timer.boundingBox())!, (await page.locator('.perm-card-head').boundingBox())!];
        expect(box.height).toBeLessThan(24);
        expect(box.x >= head.x && box.x + box.width <= head.x + head.width + 0.5).toBe(true);
        expect(await audit(page)).toEqual([]);
        await page.locator('.perm-card').screenshot({ path: `visual/test-results/permission-countdown-${locale}.png` });
    });
}

for (const locale of ['ar', 'en'] as const) {
    test(`a prompt that timed out while its chat was out of view asks for nothing any more (${locale})`, async ({ page }) => {
        await page.addInitScript(streamThenWait, [{
            type: 'permission_request', tool: 'write_file', tool_label: 'writing file', confirm_id: 'c-dead', timeout_seconds: 600,
            args: { file_path: 'C:\\Users\\you\\Desktop\\project\\tip.py', content: 'print(1)' },
        }]);
        const chatA = SESSIONS[0];
        let turn: 'none' | 'waiting' | 'over' = 'none';
        const write = (id: number, extra: object) => ({
            id, type: 'tool', label: 'Using write_file', tool: 'write_file', active: false, timestamp: id * 1000,
            narration: `Writing file: tip${id}.py`, detail: `path: tip${id}.py`, ...extra,
        });
        const steps = [
            write(1, { success: false, result: 'Disk full' }), write(2, { success: false, result: 'Disk full' }),
            write(3, { success: false, timedOut: true, result: 'Timed out with no answer. Nothing ran.' }), write(4, {}),
        ];
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await p.route('**/api/chat/active', (route) => route.fulfill({
                json: turn !== 'waiting' ? { session_ids: [], queued: [], awaiting_user: {} }
                    : { session_ids: [ANSWER_SESSION], queued: [], awaiting_user: { [ANSWER_SESSION]: 'permission' } },
            }));
            const chat = () => ({ ...chatA, ...(turn === 'over' ? { last_run_status: 'failed' } : {}) });
            await p.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}`, (route) => route.fulfill({ json: chat() }));
            await p.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) => route.fulfill({
                json: turn !== 'over' ? MESSAGES : { messages: [
                    { ...MESSAGES.messages[0], content: 'Write the two files and test them' },
                    { ...MESSAGES.messages[1], content: 'This answer was interrupted when GAIA closed. Send again to retry.', agent_steps: steps },
                ], total: 2 },
            }));
        });
        await page.locator('textarea').first().fill('Write the two files and test them');
        turn = 'waiting';
        await page.keyboard.press('Enter');
        await expect(page.locator('.perm-card')).toBeVisible();
        await page.locator('.sb-nav-item').filter({ hasText: translateBare(locale, 'sidebar.newChat') }).click();
        await expect(page.locator('.new-chat')).toBeVisible();
        const waiting = page.locator('.sb .status-ring.is-needs');
        await expect(waiting).toHaveCount(1);

        await page.clock.setFixedTime(new Date(NOW.getTime() + 11 * 60_000));
        turn = 'over';
        await page.waitForResponse((response) => response.url().endsWith('/api/chat/active'));
        await nextFrames(page);
        try {
            await expect(waiting).toHaveCount(0);
        } finally {
            await shot(page, `dead-prompt-sidebar-${locale}`);
        }
        expect(await audit(page)).toEqual([]);

        await page.locator('.sb-row-main').filter({ hasText: chatA.title }).click();
        await page.locator('.flow-steps-summary').first().click();
        await expect(page.locator('.flow-tool.declined')).toHaveCount(1);
        await expect(page.locator('.perm-card')).toHaveCount(0);
        await shot(page, `dead-prompt-chat-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

const SCRIPT_PATH = 'C:\\Users\\you\\AppData\\Local\\Temp\\gaia-scratch-e521a62e2608\\build_recon.py';
const SCRIPT_PROMPTS = {
    capped: { text: Array.from({ length: 40 }, (_, i) => `rows.append(build_row(${i}))`).join('\n'), hidden_lines: 260 },
    missing: { unreadable: 'missing' },
};

for (const locale of ['ar', 'en']) {
    for (const [state, script] of Object.entries(SCRIPT_PROMPTS)) {
        test(`a prompt to run a Python file shows the script or says why not (${state}, ${locale})`, async ({ page }) => {
            await page.addInitScript(streamThenWait, [{
                type: 'permission_request', tool: 'execute_python_file', tool_label: 'running python file', confirm_id: 'c-script',
                args: { file_path: SCRIPT_PATH, _script: script, _scratch_dir: 'C:\\Users\\you\\AppData\\Local\\Temp\\gaia-scratch-e521a62e2608' },
            }]);
            await open(page, `#${ANSWER_SESSION}`, locale);
            await page.locator('textarea').first().fill('build the reconciliation workbook');
            await page.keyboard.press('Enter');
            const note = page.getByTestId(state === 'capped' ? 'perm-script-more' : 'perm-script-unreadable');
            await expect(note).toBeVisible();
            if (state === 'capped') {
                await expect(page.getByTestId('perm-code')).toContainText('rows.append(build_row(0))');
                await expect(note).toContainText('260');
            } else {
                await expect(page.getByTestId('perm-code')).toHaveCount(0);
            }
            await expect(page.locator('.perm-card-actions')).toBeInViewport();
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.perm-card', 'bdi, pre')).toEqual([]);
            await shot(page, `permission-script-${state}-${locale}`);
        });
    }
}

for (const locale of ['ar', 'en'] as const) {
    test(`a file-write prompt words its heading and always button in the UI language (${locale})`, async ({ page }) => {
        await page.addInitScript(streamThenWait, [{
            type: 'permission_request', tool: 'write_file', tool_label: 'writing file', confirm_id: 'c-always',
            args: { file_path: '/private/tmp/plans/weekly-grocery-plan.md', content: '# Weekly grocery plan\n' },
            always_scope: 'changes to files in /private/tmp/plans', always_label: 'changing files in /private/tmp/plans',
        }]);
        await open(page, `#${ANSWER_SESSION}`, locale);
        await page.locator('textarea').first().fill('save my grocery plan');
        await page.keyboard.press('Enter');
        const card = page.locator('.perm-card');
        await expect(card).toBeVisible();
        if (locale === 'ar') {
            await expect(card.locator('.perm-card-title')).toContainText('كتابة ملف');
            await expect(card.locator('.perm-btn').nth(1)).toContainText('السماح دائمًا بـ');
            expect(await untranslated(page, '.perm-card', 'bdi, pre, code')).toEqual([]);
        } else {
            await expect(card.locator('.perm-card-title')).toHaveText('Allow writing file?');
        }
        await shot(page, `permission-always-${locale}`);
        // "Keep for every chat" rewords the always button; it is never left in English.
        await card.getByRole('checkbox').check();
        await expect(card.locator('.perm-btn').nth(1)).toContainText(locale === 'ar' ? 'في كل المحادثات' : 'in every chat');
        if (locale === 'ar') expect(await untranslated(page, '.perm-card', 'bdi, pre, code')).toEqual([]);
        await shot(page, `permission-always-everywhere-${locale}`);
    });

    test(`a new draft shows its text and offers "always" for this chat only (${locale})`, async ({ page }) => {
        await page.addInitScript(streamThenWait, [{
            type: 'permission_request', tool: 'send-email/create_draft', tool_label: 'send-email/create draft', confirm_id: 'c-draft',
            args: { _exact_text: 'Save this draft from you@example.com\nTo: dana@example.com\nSubject: Saturday\n\nCould you bring the ladder?' },
            always_scope: 'run_skill_tool:send-email/create_draft', always_label: 'new drafts in your mailbox',
        }]);
        await open(page, `#${ANSWER_SESSION}`, locale);
        await page.locator('textarea').first().fill('draft a note to Dana');
        await page.keyboard.press('Enter');
        const card = page.locator('.perm-card');
        await expect(card).toContainText('dana@example.com');
        await expect(card).toContainText('Could you bring the ladder?');
        await expect(card.locator('.perm-btn').nth(1)).toContainText(translateBare(locale, 'prompt.always.drafts'));
        await expect(card.getByRole('checkbox')).toHaveCount(0);
        await shot(page, `permission-draft-${locale}`);
        expect(await audit(page)).toEqual([]);
    });

    // #7116: a backend warning with a key renders in the UI language, params kept.
    test(`a structured backend warning renders in the UI language (${locale})`, async ({ page }) => {
        await page.addInitScript(streamThenWait, [{
            type: 'status', status: 'warning',
            message: "Memory is unavailable this session: the embedding model 'embed-model' has not been pulled into Lemonade — Lemonade itself is running and reachable. Restart the agent to retry the download — a running session cannot recover memory on its own. See https://amd-gaia.ai/docs/reference/troubleshooting.",
            key: 'chat.memoryNotPulledRetry',
            params: { model: 'embed-model', detailSuffix: '', url: 'https://amd-gaia.ai/docs/reference/troubleshooting' },
        }]);
        await open(page, `#${ANSWER_SESSION}`, locale);
        await page.locator('textarea').first().fill('what do you remember about me');
        await page.keyboard.press('Enter');
        const bubble = page.locator('.streaming-bubble');
        await expect(bubble).toContainText(locale === 'ar' ? 'الذاكرة غير متاحة في هذه الجلسة' : 'Memory is unavailable this session');
        await expect(bubble).toContainText('embed-model');
        expect(await audit(page)).toEqual([]);
        await shot(page, `structured-warning-${locale}`);
    });

    // Read "Allow Creating an automation?" from the backend's step label (#9585).
    test(`an automation prompt asks in plain words (${locale})`, async ({ page }) => {
        await page.addInitScript(streamThenWait, [{
            type: 'permission_request', tool: 'create_automation', tool_label: 'Creating automation', confirm_id: 'c-automation',
            args: { name: 'Water the plants', at: 'tomorrow 9am', prompt: 'Remind me to water the plants.' },
        }]);
        await open(page, `#${ANSWER_SESSION}`, locale);
        await page.locator('textarea').first().fill('remind me tomorrow at 9am to water the plants');
        await page.keyboard.press('Enter');
        const card = page.locator('.perm-card');
        await expect(card).toBeVisible();
        if (locale === 'ar') {
            await expect(card.locator('.perm-card-title')).toContainText('إنشاء مهمة تلقائية');
            expect(await untranslated(page, '.perm-card', 'bdi, pre, code')).toEqual([]);
        } else {
            await expect(card.locator('.perm-card-title')).toHaveText('Allow creating an automation?');
        }
        await shot(page, `permission-automation-${locale}`);
        expect(await audit(page)).toEqual([]);
    });

    // Read "Allow Creating an automation?" from the backend's step label (#9585).
}

// Fast and light, a document it can't read, then a command it can't check: its English risk note and
// the attach step's English narration both read in Arabic.
const UNCHECKED_NOTE = "GAIA can't check where this command reads or writes: python3 runs code, which can read and write anywhere you can. It can reach files outside the folders this chat may use.";
const PDF_CHECK = `python3 -c "import pypdf; print('ok')" 2>&1 || echo "no pdf library"`;

for (const locale of ['ar', 'en'] as const) {
    test(`Fast and light's unchecked-command card and its attach step read in the UI's language (${locale})`, async ({ page }) => {
        await page.addInitScript(streamThenWait, [
            { type: 'tool_start', tool: 'index_documents', detail: 'documents: report-q3.pdf', narration: 'Indexing documents' },
            { type: 'tool_end', success: true },
            {
                type: 'permission_request', tool: 'run_shell_command', tool_label: 'Running a shell command', confirm_id: 'c-unchecked',
                args: { command: PDF_CHECK, working_directory: '/Users/you/.gaia/documents', _risk_note: UNCHECKED_NOTE },
            },
        ]);
        await open(page, `#${ANSWER_SESSION}`, locale);
        await page.locator('textarea').first().fill('summarize this report in three points');
        await page.keyboard.press('Enter');
        const risk = page.locator('.perm-card-risk');
        await expect(risk).toBeVisible();
        await page.locator('.flow-live-row').click();
        const step = page.locator('.flow-tool-label').filter({ hasText: /documents|المستندات/ }).first();
        if (locale === 'ar') {
            await expect(risk).toContainText('لا يستطيع GAIA التحقق');
            await expect(risk).toContainText('يشغّل تعليمات برمجية');
            await expect(risk).not.toContainText('[U+');
            await expect(step).toContainText('أضاف المستندات');
        } else {
            await expect(risk).toHaveText(UNCHECKED_NOTE);
            await expect(step).toHaveText('Added documents');
        }
        expect(await audit(page)).toEqual([]);
        await shot(page, `permission-unchecked-native-${locale}`);
    });
}

const LONG_COMMAND = `python -c "${Array.from({ length: 300 }, (_, i) => `rows.append(build_row(${i}))`).join('\n')}"`;

for (const withNote of [true, false]) {
    test(`a very long command leaves the prompt's buttons and the composer on screen (${withNote ? 'risk note' : 'no note'})`, async ({ page }) => {
        await page.setViewportSize({ width: 1280, height: 720 });
        await page.addInitScript(streamThenWait, [{
            type: 'permission_request', tool: 'run_shell_command', tool_label: 'running a shell command', confirm_id: 'c-long',
            args: { command: LONG_COMMAND, working_directory: 'C:\\Users\\you\\project', ...(withNote ? { _risk_note: 'Can run any code with your permissions.' } : {}) },
        }]);
        await open(page, `#${ANSWER_SESSION}`, 'en');
        await page.locator('textarea').first().fill('build the workbook');
        await page.keyboard.press('Enter');
        await expect(page.locator('.perm-card')).toContainText('build_row(299)');
        await expect(page.locator('.perm-card-actions')).toBeInViewport();
        await expect(page.locator('.perm-card').getByRole('button', { name: 'Deny' })).toBeInViewport();
        await expect(page.locator('textarea').first()).toBeInViewport();
        // Nothing is cut: the command scrolls inside the card, down to its last line.
        const lastLine = await page.locator('.perm-card-head').evaluate((el) => {
            el.scrollTop = el.scrollHeight;
            const pre = [...el.querySelectorAll('pre, code')].find((n) => n.textContent?.includes('build_row(299)'))!;
            const text = pre.firstChild!;
            const range = document.createRange();
            const at = text.textContent!.indexOf('build_row(299)');
            range.setStart(text, at);
            range.setEnd(text, at + 'build_row(299)'.length);
            const line = range.getBoundingClientRect();
            const box = el.getBoundingClientRect();
            return { scrolls: el.scrollHeight > el.clientHeight, inside: line.top >= box.top && line.bottom <= box.bottom + 1 };
        });
        expect(lastLine).toEqual({ scrolls: true, inside: true });
        await shot(page, `permission-long-command-${withNote ? 'note' : 'plain'}`);
    });
}

// Fast and light, a web read that hands another address to a site: the card says so, and names no folder.
const FORWARD_URL = 'http://example.com/lookup?url=http://example.org/private-report';
const FORWARD_NOTE = 'This sends http://example.org/private-report to example.com, another site.';

for (const locale of ['ar', 'en'] as const) {
    test(`a web read that sends an address to another site says so on its card (${locale})`, async ({ page }) => {
        await page.addInitScript(streamThenWait, [
            {
                type: 'permission_request', tool: 'fetch_page', tool_label: 'Reading web page', confirm_id: 'c-forward',
                risk: 'read', args: { url: FORWARD_URL, working_directory: '/Users/you/chat', _risk_note: FORWARD_NOTE },
            },
        ]);
        await open(page, `#${ANSWER_SESSION}`, locale);
        await page.locator('textarea').first().fill('what is the title of example.org');
        await page.keyboard.press('Enter');
        const risk = page.locator('.perm-card-risk');
        await expect(risk).toBeVisible();
        if (locale === 'ar') {
            await expect(risk).toContainText('موقع آخر');
        } else {
            await expect(risk).toHaveText(FORWARD_NOTE);
        }
        await expect(risk).toContainText('http://example.org/private-report');
        // The translation's own direction marks are not hidden characters to show as codes.
        await expect(risk).not.toContainText('[U+');
        await expect(page.locator('.perm-card')).not.toContainText('/Users/you/chat');
        expect(await audit(page)).toEqual([]);
        await shot(page, `permission-forwarding-native-${locale}`);
    });
}

// gaiacpp's grant for a chained command: both ends of it on the button, the whole command on hover, and a caret that is grep's, not cmd.exe's.
const CHAINED = "cd /Users/you/repo && python3 -m pytest tests/test_requirements.py::TestRequirementBehaviour::test_str_and_repr -x --tb=short 2>&1 | grep -n '^FAILED' | head -80";

for (const locale of ['ar', 'en'] as const) {
    test(`a command prompt names its always button by the command and says nothing about Windows on a Mac (${locale})`, async ({ page }) => {
        await page.addInitScript(streamThenWait, [{
            type: 'permission_request', tool: 'run_shell_command', tool_label: 'Running a shell command', confirm_id: 'c-chained',
            args: { command: CHAINED },
            always_scope: `bash_execute:exact:${CHAINED}`, always_label: `Run \`${CHAINED}\``,
        }]);
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await p.route('**/api/system/status', (route) => route.fulfill({ json: { ...SYSTEM_STATUS, host_os: 'macos' } }));
        });
        await page.locator('textarea').first().fill('run the failing test');
        await page.keyboard.press('Enter');
        const card = page.locator('.perm-card');
        await expect(card).toBeVisible();
        const always = card.locator('.perm-btn').nth(1);
        // A long command keeps both ends on the button; the whole of it is in the tooltip.
        await expect(always).toContainText('cd /Users/you/repo && python3 -m pytest');
        await expect(always).toContainText('head -80');
        expect(await always.getAttribute('title')).toContain(CHAINED);
        await expect(card.getByTestId('perm-cmd-reading')).toHaveCount(0);
        await expect(card).not.toContainText('Windows');
        // The long label wraps inside the card.
        const [box, button] = await Promise.all([card.boundingBox(), always.boundingBox()]);
        expect(button!.x).toBeGreaterThanOrEqual(box!.x);
        expect(button!.x + button!.width).toBeLessThanOrEqual(box!.x + box!.width + 1);
        expect(await audit(page)).toEqual([]);
        await shot(page, `permission-command-always-${locale}`);
    });
}

// Inline code: the button names the language, and the card says how far that reaches.
const INLINE_CODE = 'python -c "\nimport csv\nrows=[]\nwith open(\'co2.csv\') as f:\n    rows=list(csv.DictReader(f))\nfor x in rows[:6]: print(x)\n"';

for (const [locale, theme] of [['en', 'light'], ['en', 'dark'], ['ar', 'light'], ['de', 'light']] as const) {
    test(`a permission card for inline code says its always button in words (${theme}, ${locale})`, async ({ page }) => {
        await page.addInitScript(streamThenWait, [{
            type: 'permission_request', tool: 'run_shell_command', tool_label: 'Running a shell command', confirm_id: 'c-inline',
            timeout_seconds: 600, args: { command: INLINE_CODE },
            always_scope: 'bash_execute:chat:python', always_label: 'Run Python code',
        }]);
        await open(page, `#${ANSWER_SESSION}`, locale, undefined, theme);
        await page.locator('textarea').first().fill('which country is highest');
        await page.keyboard.press('Enter');
        const always = page.getByTestId('perm-always');
        await expect(always).toContainText('Python');
        await expect(always).not.toContainText('import csv');
        await expect(page.locator('.perm-card-command')).toContainText('import csv');
        await expect(page.getByTestId('perm-everywhere')).toHaveCount(0);
        await expect(page.getByTestId('perm-code-reach')).toBeVisible();
        await expect(page.locator('.perm-card-timer')).toBeVisible();
        expect(await audit(page)).toEqual([]);
        await shot(page, `permission-inline-code-${theme}-${locale}`);
    });
}

const FOLDER = 'C:\\Users\\you\\Documents\\uxa';
const STEPS_THEN_PROMPT = [
    ...['expenses_oct.csv', 'expenses_nov.csv', 'notes.txt', 'draft_old.txt', 'a.txt', 'b.txt', 'c.txt', 'd.txt'].flatMap((f) => [
        { type: 'tool_start', tool: 'read_file', detail: `file_path: ${f}`, narration: `Reading file: ${f}` },
        { type: 'tool_end', success: true },
    ]),
    {
        type: 'permission_request', tool: 'write_file', tool_label: 'writing file', confirm_id: 'c-folder',
        args: { file_path: `${FOLDER}\\summary.md`, content: '# Summary\n' },
        always_scope: `changes to files in ${FOLDER}`, always_label: `changing files in ${FOLDER}`,
    },
];

for (const locale of ['ar', 'en'] as const) {
    test(`a permission card names a granted folder briefly (${locale})`, async ({ page }) => {
        await page.setViewportSize({ width: 1400, height: 700 });
        await page.addInitScript(streamThenWait, STEPS_THEN_PROMPT);
        await open(page, `#${ANSWER_SESSION}`, locale);
        await page.locator('textarea').first().fill('summarize the folder');
        await page.keyboard.press('Enter');
        const card = page.locator('.perm-card');
        await expect(card).toBeVisible();
        const always = card.locator('.perm-btn').nth(1);
        if (locale === 'en') {
            await expect(always).toHaveAttribute('title', `changing files in ${FOLDER}`);
            await expect(always).toHaveText('Always allow changing files in uxa in this chat');
        } else {
            const title = await always.getAttribute('title');
            expect(title?.replace(/[\u2066-\u2069]/g, '')).toBe(`تغيير الملفات في ${FOLDER}`);
            await expect(always).not.toContainText('Documents');
            expect(await untranslated(page, '.perm-card', 'bdi, pre, code')).toEqual([]);
        }
        expect(await audit(page)).toEqual([]);
        await shot(page, `permission-folder-${locale}`);
    });
}

const TABS = 'C:\\Harbour\\reports';
const OUTSIDE_NEW = "This is outside this chat's folders. Allowing it once covers only what is shown here, and reading it back.";
const NEW_FILES = ['summary', 'budget', 'risks', 'timeline', 'people', 'sources', 'questions', 'next-steps'].map((name) => ({
    path: `${TABS}\\${name}.md`, content: `# ${name}\n\nWritten from the harbour notes.\n`,
}));
const FILE_CARDS = {
    list: {
        tool: 'write_files', tool_label: 'Writing files', args: { folder: TABS, files: NEW_FILES, _risk_note: OUTSIDE_NEW },
        always_scope: `new files in ${TABS}`, changes_scope: `changes to files in ${TABS}`,
    },
    new: {
        tool: 'write_file', tool_label: 'writing file', args: { file_path: NEW_FILES[0].path, content: NEW_FILES[0].content, _risk_note: OUTSIDE_NEW },
        always_scope: `new files in ${TABS}`, changes_scope: `changes to files in ${TABS}`,
    },
    replace: {
        tool: 'write_file', tool_label: 'writing file',
        args: {
            file_path: NEW_FILES[1].path, content: NEW_FILES[1].content,
            _risk_note: "This file is already there, outside this chat's folders. Allowing it once covers only this change.",
        },
        always_scope: `changes to files in ${TABS}`, always_label: `changing files in ${TABS}`,
    },
    read: {
        tool: 'allow_path_access', tool_label: 'allowing path access', args: { kind: 'files', paths: NEW_FILES.map((f) => f.path) },
        always_scope: `reading files in ${TABS}`,
    },
} as const;

for (const theme of ['light', 'dark'] as const) {
    for (const [kind, event] of Object.entries(FILE_CARDS)) {
        for (const locale of theme === 'light' ? ['en', 'ar'] : ['en']) {
            test(`one permission card for files, ${kind} (${theme}, ${locale})`, async ({ page }) => {
                await page.setViewportSize({ width: 1200, height: 820 });
                await page.addInitScript(streamThenWait, [{ type: 'permission_request', confirm_id: `c-${kind}`, risk: 'write', ...event }]);
                await open(page, `#${ANSWER_SESSION}`, locale, undefined, theme);
                await page.locator('textarea').first().fill('write the reports');
                await page.keyboard.press('Enter');
                const card = page.locator('.perm-card');
                await expect(card).toBeVisible();
                await expect(card.locator('.perm-card-actions .perm-btn')).toHaveCount(3);
                expect(await audit(page)).toEqual([]);
                await shot(page, `permission-files-${kind}-${theme}-${locale}`);
                if (kind === 'list') {
                    // Every file and its text is reachable, and the buttons stay on screen.
                    await card.locator('.perm-files + .perm-card-args-toggle').click();
                    await expect(card.locator('.perm-file')).toHaveCount(8);
                    await card.locator('.perm-file').nth(1).click();
                    await expect(card.getByTestId('perm-file-content')).toContainText('Written from the harbour notes.');
                    await card.locator('.perm-card-more > .perm-card-args-toggle').click();
                    await expect(card.getByTestId('perm-always-changes')).toBeInViewport();
                    await expect(card.locator('.perm-card-actions .perm-btn').last()).toBeInViewport();
                    expect(await audit(page)).toEqual([]);
                    await shot(page, `permission-files-list-open-${theme}-${locale}`);
                }
                if (locale === 'ar') expect(await untranslated(page, '.perm-card', 'bdi, pre, code')).toEqual([]);
            });
        }
    }
}

const LIST_THEN_TABLE = [
    { type: 'chunk', content: 'Some vegetables:\n\n- **Kale** — a leaf.\n- **Leek** — an allium.\n\n| Crop | Days |\n|---|---|\n| Radish | 25 |\n\nAnd more' },
];

for (const locale of ['ar', 'en']) {
    test(`a list keeps its indent while the answer streams (${locale})`, async ({ page }) => {
        await page.addInitScript(streamThenWait, LIST_THEN_TABLE);
        await open(page, `#${ANSWER_SESSION}`, locale);
        await page.locator('textarea').first().fill('list vegetables');
        await page.keyboard.press('Enter');
        const live = page.locator('.streaming-bubble');
        await expect(live.locator('.cursor')).toBeVisible();
        // The cursor follows the final words without changing the list or table layout.
        const shape = await live.evaluate((el) => {
            const ul = el.querySelector('.md-ul')!;
            const li = ul.querySelector('.md-li')!;
            const indent = getComputedStyle(ul).direction === 'rtl'
                ? ul.getBoundingClientRect().right - li.getBoundingClientRect().right
                : li.getBoundingClientRect().left - ul.getBoundingClientRect().left;
            return { indent: Math.round(indent), ul: getComputedStyle(ul).display, table: getComputedStyle(el.querySelector('table')!.closest('.md-content > *')!).display };
        });
        expect(shape).toEqual({ indent: 26, ul: 'block', table: 'block' });
    });
}

const NO_VISION_MODEL = [
    { type: 'tool_start', tool: 'answer_question_about_image', narration: 'Looking at the image' },
    { type: 'tool_result', success: false, needs_model: 'vision', summary: "Vision model 'Gemma-4-E4B-it-GGUF' is not downloaded (about 6 GB)" },
    { type: 'tool_end', success: false },
    { type: 'thinking', content: 'Tell the user the vision model is needed.' },
];

for (const locale of ['ar', 'en'] as const) {
    test(`an image step with no vision model offers it (${locale})`, async ({ page }) => {
        await page.addInitScript(streamThenWait, NO_VISION_MODEL);
        await open(page, `#${ANSWER_SESSION}`, locale);
        await page.locator('textarea').first().fill('what colour is the picture?');
        await page.keyboard.press('Enter');
        const offer = page.locator('.flow-tool-offer');
        await expect(offer).toBeVisible();
        await expect(offer.getByRole('button')).toContainText(locale === 'ar' ? 'تنزيل نموذج الرؤية' : 'Get the vision model');
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.flow-tool-offer', 'bdi, code')).toEqual([]);
        await shot(page, `vision-offer-${locale}`);
    });
}

/** A finished turn, reopened: a document step and an image step that found no vision model. */
async function withSavedVisionOffer(page: Page): Promise<void> {
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                messages: [
                    { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'What colour is the attached image?', created_at: NOW.toISOString(), rag_sources: null },
                    {
                        id: 2, session_id: ANSWER_SESSION, role: 'assistant', created_at: NOW.toISOString(), rag_sources: null,
                        content: 'I can\'t see the image yet: GAIA needs its vision model to read images.',
                        agent_steps: [
                            { id: 1, type: 'tool', label: 'Using tool', tool: 'index_document', detail: 'notes.txt', result: 'Indexed 1 chunk', active: false, success: true },
                            {
                                id: 2, type: 'tool', label: 'Using tool', tool: 'answer_question_about_image', active: false, success: false, needsModel: 'vision',
                                result: "error: Vision extraction failed for page 1, image 1: Vision model 'Gemma-4-E4B-it-GGUF' is not downloaded",
                            },
                        ],
                    },
                ],
                total: 2,
            },
        }),
    );
}

for (const locale of ['ar', 'en'] as const) {
    test(`a reopened chat still offers the vision model, with its steps folded (${locale})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withSavedVisionOffer);
        const reply = page.locator('.msg-assistant').last();
        await expect(reply.locator('.agent-activity.folded')).toBeVisible();
        await expect(reply.locator('.flow-tool-offer')).toHaveCount(1);
        await expect(reply.locator('.flow-tool-offer').getByRole('button')).toBeVisible();
        await expect(reply).not.toContainText('Gemma-4-E4B-it-GGUF');
        expect(await audit(page)).toEqual([]);
        await reply.screenshot({ path: info.outputPath(`vision-offer-folded-${locale}.png`) });
        await reply.locator('.flow-steps-summary').click();
        await expect(reply.locator('.flow-tool-offer')).toHaveCount(1);
        await expect(reply.locator('.flow-tool-failure')).toHaveCount(0);
        expect(await audit(page)).toEqual([]);
        await reply.screenshot({ path: info.outputPath(`vision-offer-open-${locale}.png`) });
    });
}

/** Four commands, then a fifth still running: the turn shows as one live line. */
const LOOK_COMMANDS = ['ls -la', 'git log --oneline -20', 'find . -name "*.py" | wc -l', 'cat README.md'];
const shellEvents = (command: string, done = true) => [
    { type: 'tool_start', tool: 'run_shell_command', narration: `Running command: ${command}` },
    { type: 'tool_args', tool: 'run_shell_command', args: { command }, detail: `command: ${command}`, narration: `Running command: ${command}` },
    ...(done ? [{ type: 'tool_result', success: true, summary: 'ok' }, { type: 'tool_end', success: true }] : []),
];
const LOOKING_AROUND = [...LOOK_COMMANDS.flatMap((command) => shellEvents(command)), ...shellEvents('cat src/app.py', false)];

for (const locale of ['ar', 'en'] as const) {
    test(`a running turn shows one line that opens to its steps so far (${locale})`, async ({ page }) => {
        await page.addInitScript(streamThenWait, LOOKING_AROUND);
        await open(page, `#${ANSWER_SESSION}`, locale);
        await page.locator('textarea').first().fill('look around this project');
        await page.keyboard.press('Enter');
        const line = page.locator('.flow-live-row');
        await expect(line.locator('.flow-live-title')).toContainText('cat src/app.py');
        await expect(line).toHaveAttribute('aria-expanded', 'false');
        await expect(page.locator('.agent-activity .flow-tool')).toHaveCount(0);
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.flow-live-row', 'bdi, code')).toEqual([]);
        await shot(page, `steps-live-${locale}`);
        await line.click();
        await expect(line).toHaveAttribute('aria-expanded', 'true');
        const rows = page.locator('.agent-activity.active .flow-steps-window .flow-tool');
        await expect(rows).toHaveCount(5);
        // The running step is last.
        await expect(rows.last()).toHaveClass(/active/);
        expect(await audit(page)).toEqual([]);
        await shot(page, `steps-live-open-${locale}`);
    });
}

/** A finished turn reopened: four looks, one change, and the time it took. */
async function withSavedLongTurn(page: Page): Promise<void> {
    const shell = (id: number, command: string) => ({
        id, type: 'tool', tool: 'run_shell_command', label: 'Using run_shell_command', detail: `command: ${command}`,
        narration: `Running command: ${command}`, success: true, active: false, timestamp: NOW.getTime() + id * 1000, latencyMs: 300,
        result: `ran ${command}`,
    });
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, json({
        messages: [
            { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'Look around this project and make an out folder', created_at: NOW.toISOString(), rag_sources: null },
            {
                id: 2, session_id: ANSWER_SESSION, role: 'assistant', created_at: NOW.toISOString(), rag_sources: null,
                content: 'It is a small recipe app with four commits. I made the out folder.',
                stats: { seconds: 130 },
                agent_steps: [...LOOK_COMMANDS.map((command, i) => shell(i + 1, command)), shell(5, 'mkdir out')],
            },
        ],
        total: 2,
    }));
}

for (const locale of ['ar', 'en'] as const) {
    test(`a finished turn folds to one quiet line that opens to a card of its steps (${locale})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withSavedLongTurn);
        const reply = page.locator('.msg-assistant').last();
        const line = reply.locator('.flow-steps-summary');
        await expect(reply.locator('.agent-activity.folded')).toBeVisible();
        await expect(line).toContainText(locale === 'ar' ? 'نفّذ أوامر' : 'Ran 5 commands');
        await expect(line).toContainText('2m 10s');
        await expect(line).not.toContainText('×');
        await expect(line).toHaveAttribute('aria-expanded', 'false');
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.flow-steps-summary', 'bdi, code')).toEqual([]);
        await reply.screenshot({ path: info.outputPath(`turn-folded-${locale}.png`) });
        await line.click();
        const card = reply.locator('.flow-card');
        // The card is the group: one row per step, nothing nested.
        await expect(card.locator(':scope > .flow-tool')).toHaveCount(5);
        await expect(card.locator('.flow-card')).toHaveCount(0);
        expect(await audit(page)).toEqual([]);
        await reply.screenshot({ path: info.outputPath(`turn-open-${locale}.png`) });
        await card.locator('.flow-tool-header', { hasText: 'cat README.md' }).click();
        await expect(card.locator('.flow-io-in')).toHaveText('cat README.md');
        await expect(card.locator('.flow-io-in')).toHaveCSS('direction', 'ltr');
        await expect(card.locator('.flow-io-out')).toContainText('ran cat README.md');
        // English output keeps its own order and starts at the left, even in Arabic.
        const out = card.locator('.flow-io-out .detail-result-content');
        await expect(out).toHaveCSS('unicode-bidi', 'plaintext');
        const [textLeft, boxLeft] = await out.evaluate((el) => {
            const range = document.createRange();
            range.selectNodeContents(el);
            return [range.getBoundingClientRect().left, el.getBoundingClientRect().left];
        });
        expect(textLeft - boxLeft).toBeLessThan(4);
        await expect(card.locator('.flow-details-toggle')).toHaveAttribute('aria-expanded', 'false');
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.flow-card', 'bdi, code, pre, .flow-io')).toEqual([]);
        await reply.screenshot({ path: info.outputPath(`turn-step-open-${locale}.png`) });
    });
}

const CHANGE_PROMPTS = {
    write: {
        type: 'permission_request', tool: 'write_file', tool_label: 'writing file', confirm_id: 'c-write',
        args: { file_path: 'C:\\Users\\you\\Documents\\uxa\\summary.md', content: '# Expenses Summary\n\n| Month | Total |\n|---|---|\n| October | 412.50 |\n| November | 388.10 |\n\nGrand total: 800.60\n' },
    },
    edit: {
        type: 'permission_request', tool: 'edit_file', tool_label: 'editing file', confirm_id: 'c-edit',
        args: { file_path: 'C:\\Users\\you\\Documents\\uxa\\notes.txt', old_content: '- owner: Dana\n', new_content: '- owner: Dana\nreviewed\n' },
    },
    // A right-to-left override would draw the line reversed; it shows as a code instead.
    hidden: {
        type: 'permission_request', tool: 'write_file', tool_label: 'writing file', confirm_id: 'c-hidden',
        args: { file_path: 'C:\\Users\\you\\Documents\\uxa\\run.py', content: 'ok = 1\n# \u202Eevil()\n' },
    },
    // A right-to-left mark before each statement would draw them in reverse order.
    rlm: {
        type: 'permission_request', tool: 'write_file', tool_label: 'writing file', confirm_id: 'c-rlm',
        args: { file_path: 'C:\\Users\\you\\Documents\\uxa\\run.py', content: 'title = "مرحبا"\n\u200Fsafe_step(); \u200Fdelete_everything();\n' },
    },
};

/** Left edge of `needle` as drawn inside `selector`, so a test can check visual order. */
async function drawnLeft(page: Page, selector: string, needle: string): Promise<number> {
    return page.locator(selector).evaluate((el, word) => {
        const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
        for (let node = walker.nextNode(); node; node = walker.nextNode()) {
            const at = node.textContent?.indexOf(word) ?? -1;
            if (at < 0) continue;
            const range = document.createRange();
            range.setStart(node, at);
            range.setEnd(node, at + word.length);
            return range.getBoundingClientRect().left;
        }
        throw new Error(`${word} not drawn`);
    }, needle);
}

for (const locale of ['ar', 'en'] as const) {
    for (const [kind, prompt] of Object.entries(CHANGE_PROMPTS)) {
        test(`a ${kind} prompt shows what will land in the file (${locale})`, async ({ page }) => {
            await page.addInitScript(streamThenWait, [prompt]);
            await open(page, `#${ANSWER_SESSION}`, locale);
            await page.locator('textarea').first().fill('update my notes');
            await page.keyboard.press('Enter');
            const preview = page.locator('.perm-card-change');
            await expect(preview).toBeVisible();
            await expect(page.locator('.perm-card-pre').filter({ hasText: '"file_path"' })).toHaveCount(0);
            if (kind === 'rlm') {
                const shown = '[data-testid="perm-write-preview"]';
                await expect(page.locator(shown)).toContainText('[U+200F]safe_step(); [U+200F]delete_everything();');
                await expect(page.getByTestId('perm-change-unseen')).toBeVisible();
                expect(await drawnLeft(page, shown, 'safe_step')).toBeLessThan(await drawnLeft(page, shown, 'delete_everything'));
            }
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.perm-card', 'bdi, pre, code')).toEqual([]);
            await shot(page, `permission-${kind}-${locale}`);
        });
    }
}

// #7545: numbers after plain RTL text used to be drawn backwards.
const BIDI_ORDER_PROMPTS: Record<string, { content: string; order: string[] }> = {
    'arabic-then-european': { content: 'x = ع 10 - 3\n', order: ['ع', '10', '3'] },
    'arabic-indic-digits': { content: 'x = ١٠ - ٣\n', order: ['x', '١٠', '٣'] },
    'hebrew-then-european': { content: 'x = ע 10 - 3\n', order: ['ע', '10', '3'] },
    'arabic-with-arabic-indic': { content: 'ع١٠ - 3\n', order: ['ع', '١٠', '3'] },
    // An Arabic sentence reads right to left as one phrase, number inside it.
    'arabic-sentence-european': { content: 'السعر 10 دولار\n', order: ['دولار', '10', 'السعر'] },
    'arabic-sentence-indic': { content: 'السعر ١٠ دولار\n', order: ['دولار', '١٠', 'السعر'] },
};

for (const locale of ['ar', 'en'] as const) {
    for (const [kind, { content, order }] of Object.entries(BIDI_ORDER_PROMPTS)) {
        test(`a ${kind} write preview keeps its numbers in order (${locale})`, async ({ page }) => {
            const prompt = {
                type: 'permission_request', tool: 'write_file', tool_label: 'writing file', confirm_id: `c-bidi-${kind}`,
                args: { file_path: 'C:\\Users\\you\\Documents\\uxa\\notes.py', content },
            };
            await page.addInitScript(streamThenWait, [prompt]);
            await open(page, `#${ANSWER_SESSION}`, locale);
            await page.locator('textarea').first().fill('update my notes');
            await page.keyboard.press('Enter');
            await expect(page.locator('.perm-card-change')).toBeVisible();
            const shown = '[data-testid="perm-write-preview"]';
            let previous = -Infinity;
            for (const token of order) {
                const left = await drawnLeft(page, shown, token);
                expect(left, token).toBeGreaterThan(previous);
                previous = left;
            }
            expect(await audit(page)).toEqual([]);
            await shot(page, `permission-bidi-${kind}-${locale}`);
        });
    }
}

const DECLINED_STEPS = [
    { type: 'tool_start', tool: 'answer_question_about_image', narration: 'Looking at the image' },
    { type: 'tool_result', success: false, summary: "Vision model 'Gemma-4-E4B-it-GGUF' is not downloaded" },
    { type: 'tool_end', success: false },
    { type: 'tool_start', tool: 'run_python', narration: 'Running Python' },
    { type: 'tool_result', success: false, status: 'denied', summary: "Tool 'run_python' was denied by the user." },
    { type: 'tool_end', success: false },
    { type: 'tool_start', tool: 'request_user_input', narration: 'Asking you a question' },
];

for (const locale of ['ar', 'en'] as const) {
    test(`steps name the action, and a declined call says so (${locale})`, async ({ page }) => {
        await page.addInitScript(streamThenWait, DECLINED_STEPS);
        await open(page, `#${ANSWER_SESSION}`, locale);
        await page.locator('textarea').first().fill('what colour is the picture?');
        await page.keyboard.press('Enter');
        await page.locator('.flow-live-row').click();
        const rows = page.locator('.agent-activity.active .flow-card .flow-tool');
        await expect(rows).toHaveCount(3);
        await expect(rows.nth(1)).toHaveClass(/declined/);
        if (locale === 'en') await expect(rows.nth(1).locator('.flow-tool-label')).toHaveText('You declined: Running Python');
        await expect(page.locator('.flow-tool-label').filter({ hasText: /run python|request user input/ })).toHaveCount(0);
        expect(await audit(page)).toEqual([]);
        await shot(page, `declined-steps-${locale}`);
    });
}

const REFUSED_STEPS = [
    { type: 'tool_start', tool: 'run_shell_command', narration: 'Running git clone' },
    {
        type: 'tool_result', success: false, status: 'denied', denied_by: 'policy',
        summary: 'Not run: this reaches github.com, and `git clone` was refused earlier in this request.',
    },
    { type: 'tool_end', success: false },
    { type: 'tool_start', tool: 'request_user_input', narration: 'Asking you a question' },
];

for (const locale of ['ar', 'en'] as const) {
    test(`a call GAIA blocked is not shown as the user's no (${locale})`, async ({ page }) => {
        await page.addInitScript(streamThenWait, REFUSED_STEPS);
        await open(page, `#${ANSWER_SESSION}`, locale);
        await page.locator('textarea').first().fill('clone the repo');
        await page.keyboard.press('Enter');
        await page.locator('.flow-live-row').click();
        const rows = page.locator('.agent-activity.active .flow-card .flow-tool');
        await expect(rows).toHaveCount(2);
        await expect(rows.nth(0)).toHaveClass(/declined/);
        if (locale === 'en') await expect(rows.nth(0).locator('.flow-tool-label')).toHaveText('Blocked by GAIA: Running git clone');
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') await expect(rows.nth(0).locator('.flow-tool-label')).toContainText('حظرها GAIA');
        await shot(page, `refused-step-${locale}`);
    });
}

// A call GAIA turned down itself, for a request that only asked to translate.
const AUTO_DECLINED_STEPS = [
    { type: 'tool_start', tool: 'run_shell_command', narration: 'Running a command' },
    {
        type: 'tool_result', success: false, status: 'denied', declined_by: 'agent',
        summary: 'Not run: the request only asks for text in the reply.',
    },
    { type: 'tool_end', success: false },
    { type: 'tool_start', tool: 'request_user_input', narration: 'Asking you a question' },
];

for (const locale of ['ar', 'en'] as const) {
    test(`a call GAIA turned down itself reads as not needed, not as declined (${locale})`, async ({ page }) => {
        await page.addInitScript(streamThenWait, AUTO_DECLINED_STEPS);
        await open(page, `#${ANSWER_SESSION}`, locale);
        await page.locator('textarea').first().fill('translate "Good morning" to French');
        await page.keyboard.press('Enter');
        await page.locator('.flow-live-row').click();
        const row = page.locator('.agent-activity.active .flow-card .flow-tool').first();
        await expect(row).toBeVisible();
        if (locale === 'en') await expect(row.locator('.flow-tool-label')).toHaveText(/^Not run, not needed for this request: /);
        await expect(row.locator('.flow-tool-label')).not.toContainText('You declined');
        expect(await audit(page)).toEqual([]);
        await shot(page, `auto-declined-step-${locale}`);
    });
}

const PATH_PROMPT = [{
    type: 'permission_request', tool: 'allow_path_access', tool_label: 'allowing path access', confirm_id: 'c-path',
    args: { path: 'C:\\Users\\you\\Documents\\sales_data_2025.csv', kind: 'file' },
}];

for (const locale of ['ar', 'en']) {
    test(`a path-access prompt asks in the UI language, the path left to right (${locale})`, async ({ page }) => {
        await page.addInitScript(streamThenWait, PATH_PROMPT);
        await open(page, `#${ANSWER_SESSION}`, locale);
        await page.locator('textarea').first().fill('summarize my sales data');
        await page.keyboard.press('Enter');
        const title = page.locator('.perm-card-title');
        await expect(title).toBeVisible();
        const question = page.locator('.perm-card-question');
        if (locale === 'ar') {
            await expect(title).toContainText('هل تسمح لـ GAIA باستخدام هذا الملف؟');
            await expect(question).toContainText('يريد GAIA استخدام الملف');
        } else {
            await expect(title).toHaveText('Let GAIA use this file?');
            await expect(question).toContainText("GAIA wants to use the file");
        }
        await expect(question.locator('bdi[dir="ltr"]').first()).toHaveText('C:\\Users\\you\\Documents\\sales_data_2025.csv');
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.perm-card', 'bdi, pre')).toEqual([]);
        await shot(page, `permission-path-${locale}`);
    });

    test(`a path-access prompt for a file the user removed says so (${locale})`, async ({ page }) => {
        const removed = { path: '/Users/you/.gaia/chat/uploads/warehouse-policy.md', kind: 'file', removed: true };
        await page.addInitScript(streamThenWait, [{ ...PATH_PROMPT[0], args: removed }]);
        await open(page, `#${ANSWER_SESSION}`, locale);
        await page.locator('textarea').first().fill('look in warehouse-policy.md');
        await page.keyboard.press('Enter');
        const question = page.locator('.perm-card-question');
        await expect(question).toBeVisible();
        await expect(question).toContainText(locale === 'ar' ? 'أزلت' : 'You removed');
        await expect(question.locator('bdi[dir="ltr"]').first()).toHaveText('warehouse-policy.md');
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.perm-card', 'bdi, pre')).toEqual([]);
        await shot(page, `permission-path-removed-${locale}`);
    });

    test(`a path-access prompt keeps a path's double spaces (${locale})`, async ({ page }) => {
        await page.addInitScript(streamThenWait, [{ ...PATH_PROMPT[0], args: { path: QUOTED_PATH, kind: 'file' } }]);
        await open(page, `#${ANSWER_SESSION}`, locale);
        await page.locator('textarea').first().fill('index my budget');
        await page.keyboard.press('Enter');
        const shown = page.locator('.perm-card-question bdi[dir="ltr"]').first();
        await expect(shown).toBeVisible();
        expect(await shown.evaluate((el) => (el as HTMLElement).innerText)).toBe(QUOTED_PATH);
        expect(await audit(page)).toEqual([]);
        await shot(page, `permission-path-spaced-${locale}`);
    });
}

const REPEATED_PROMPTS = ['c1', 'c2', 'c3'].map((id) => ({
    ...PYTHON_PROMPT[0], confirm_id: id, always_scope: 'Python snippets', risk: 'execute',
}));

for (const locale of ['ar', 'en']) {
    test(`the third identical prompt counts two earlier allows (${locale})`, async ({ page }) => {
        await page.addInitScript(streamThenWait, REPEATED_PROMPTS);
        await open(page, `#${ANSWER_SESSION}`, locale, (p) =>
            p.route('**/api/chat/confirm-tool', (route) => route.fulfill({ json: { status: 'ok', approved: true, granted: null } })));
        await page.locator('textarea').first().fill('count the characters in my notes');
        await page.keyboard.press('Enter');
        for (const answered of [1, 2]) {
            await page.getByRole('button', { name: /Allow once/ }).click();
            await expect(page.locator('.perm-card-hint')).toBeVisible();
            if (answered === 1) await expect(page.locator('.perm-card-hint')).toContainText(locale === 'ar' ? 'مرة واحدة' : 'once already');
        }
        await expect(page.locator('.perm-card-hint')).toContainText(locale === 'ar' ? 'من قبل: 2.' : 'allowed this 2 times');
        expect(await audit(page)).toEqual([]);
        await shot(page, `permission-repeated-${locale}`);
    });
}

const PANEL_EVENTS = [
    { ...PYTHON_PROMPT[0], confirm_id: 'n-denied' },
    { ...PATH_PROMPT[0], confirm_id: 'n-pending' },
    {
        type: 'policy_alert', tool: 'run_shell_command', decision: 'BLOCK', reason: 'Shell commands are blocked here.',
        rule_ids: ['no-shell'], policy_version: 'v7', receipt_id: 'rcpt-7',
    },
];

for (const locale of ['ar', 'en']) {
    test(`the notification panel's tabs, labels and buttons are in the UI language (${locale})`, async ({ page }) => {
        await page.addInitScript(streamThenWait, PANEL_EVENTS);
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await p.route('**/api/chat/confirm-tool', (route) => route.fulfill({ json: { status: 'ok', approved: false, granted: null } }));
        });
        await page.locator('textarea').first().fill('summarize my sales data');
        await page.keyboard.press('Enter');
        await expect(page.locator('.perm-card-title')).toBeVisible();
        await page.locator('.sb-bottom-actions .sb-icon-btn').first().click();
        const panel = page.locator('.notification-center');
        await expect(panel.locator('.notification-item')).toHaveCount(3);
        // Newest first, so the last permission item is the Python prompt.
        await panel.locator('.notification-item.notif-type-permission').last().locator('.notification-action-deny').click();
        await expect(panel.locator('.notification-response-badge')).toHaveCount(1);
        const ar = locale === 'ar';
        await expect(panel.locator('.notification-center-title')).toContainText(ar ? 'الإشعارات' : 'Notifications');
        await expect(panel.getByRole('tab').first()).toContainText(ar ? 'الكل' : 'All');
        await expect(panel.locator('.notification-response-badge')).toContainText(ar ? 'تم الرفض' : 'Denied');
        await expect(panel.locator('.notification-footer-btn').first()).toContainText(ar ? 'تعليم الكل كمقروء' : 'Mark all read');
        expect(await audit(page)).toEqual([]);
        // Agent names, titles, bodies and policy reasons are the notification's own text, not the panel's.
        if (ar) expect(await untranslated(page, '.notification-center', '.notification-agent, .notification-title, .notification-message, .notification-policy-reason')).toEqual([]);
        await shot(page, `notification-panel-${locale}`);
    });

    test(`the notification panel hides what is under it in the dark theme (${locale})`, async ({ page }) => {
        await page.addInitScript(streamThenWait, PANEL_EVENTS);
        await open(page, `#${ANSWER_SESSION}`, locale, undefined, 'dark');
        await page.locator('textarea').first().fill('summarize my sales data');
        await page.keyboard.press('Enter');
        await expect(page.locator('.perm-card-title')).toBeVisible();
        await page.locator('.sb-bottom-actions .sb-icon-btn').first().click();
        const panel = page.locator('.notification-center');
        await expect(panel.locator('.notification-item')).toHaveCount(3);
        // A see-through panel shows the side panel's text inside the list.
        const background = await panel.evaluate((el) => getComputedStyle(el).backgroundColor);
        expect(background).toMatch(/^rgb\(/);
        await shot(page, `notification-panel-dark-${locale}`);
    });
}

for (const locale of ['ar', 'en']) {
    test(`the notification panel opens at the bell, with tabs that fit (${locale})`, async ({ page }) => {
        await page.addInitScript(streamThenWait, PANEL_EVENTS);
        await open(page, `#${ANSWER_SESSION}`, locale);
        const bell = page.locator('.sb-bottom-actions .sb-icon-btn').first();
        // Empty: one line, no filter tabs.
        await bell.click();
        const panel = page.locator('.notification-center');
        await expect(panel.locator('.notification-empty')).toBeVisible();
        await expect(panel.getByRole('tab')).toHaveCount(0);
        await shot(page, `notification-panel-empty-${locale}`);
        await bell.click();

        await page.locator('textarea').first().fill('summarize my sales data');
        await page.keyboard.press('Enter');
        await expect(page.locator('.perm-card-title')).toBeVisible();
        await bell.click();
        await expect(panel.locator('.notification-item')).toHaveCount(3);
        // Even reduced motion renders the first, translated frame of notifSlideIn.
        // Wait for the panel itself, not the scroll timelines on its descendants.
        await panel.evaluate((el) => Promise.all(el.getAnimations().map((a) => a.finished)));
        // Anchored to the bell (#7416): it opens beside it, not across the window.
        const b = (await bell.boundingBox())!;
        const p = (await panel.boundingBox())!;
        const vw = page.viewportSize()!.width;
        const nearBell = locale === 'ar' ? vw - (p.x + p.width) < 40 : p.x < 40;
        expect(nearBell, 'the panel opens on the bell side of the window').toBe(true);
        expect(p.y + p.height).toBeLessThanOrEqual(b.y);
        // Every tab is whole: none cut off at the panel's edge.
        const bar = (await panel.locator('.notification-filter-bar').boundingBox())!;
        for (const tab of await panel.getByRole('tab').all()) {
            const box = (await tab.boundingBox())!;
            expect(box.x >= bar.x - 1 && box.x + box.width <= bar.x + bar.width + 1).toBe(true);
        }
        await shot(page, `notification-panel-anchored-${locale}`);
        expect(await audit(page)).toEqual([]);
    });

    test(`a scheduled task's failed and finished notices are in the UI language (${locale})`, async ({ page }) => {
        const before = { ...SCHEDULE_ROW, run_count: 8, error_count: 0, last_error: null };
        let loads = 0;
        await open(page, '', locale, async (p) => {
            await withSchedules(p);
            await p.route('**/api/schedules', (route) => {
                loads += 1;
                const rows = loads === 1
                    ? [before, { ...SCHEDULE_ROW, id: 's3', name: 'Inbox sweep', run_count: 4, error_count: 0, last_error: null }]
                    : [{ ...before, run_count: 9, error_count: 1, last_error: 'The model server stopped.' }, { ...SCHEDULE_ROW, id: 's3', name: 'Inbox sweep', run_count: 5, error_count: 0, last_error: null }];
                return route.fulfill({ json: { schedules: rows, total: rows.length } });
            });
        });
        await page.locator('.sb-tools-toggle').click();
        await page.locator('.sb').getByRole('button', { name: locale === 'ar' ? /المجدولة/ : /^Scheduled$/ }).click();
        await expect(page.locator('.schedule-modal')).toBeVisible();
        await page.keyboard.press('Escape');
        await page.locator('.sb-bottom-actions .sb-icon-btn').first().click();
        const titles = page.locator('.notification-center .notification-title');
        await expect(titles).toHaveCount(2);
        if (locale === 'ar') {
            await expect(titles.filter({ hasText: 'فشلت المهمة المجدولة' })).toHaveCount(1);
            await expect(titles.filter({ hasText: 'انتهت المهمة المجدولة' })).toHaveCount(1);
            expect(await untranslated(page, '.notification-center', '.notification-agent, .notification-message, .i18n-gloss, bdi')).toEqual([]);
        } else {
            await expect(titles.filter({ hasText: 'Scheduled task "Morning brief" failed' })).toHaveCount(1);
        }
        expect(await audit(page)).toEqual([]);
        await shot(page, `schedule-notices-${locale}`);
    });
}

/** A first message whose chat model isn't downloaded, on a disk too small for it. */
async function withMissingModel(page: Page): Promise<void> {
    await page.route('**/api/setup/needs/chat', (route) =>
        route.fulfill({
            json: {
                job: 'chat',
                needed: true,
                model: { id: 'Gemma-4-E4B-it-GGUF', name: 'Gemma 4 E4B (Multimodal)', size_gb: 5.97, source: 'huggingface.co/unsloth/gemma-4-E4B-it-GGUF' },
                disk_free_gb: 2.4,
                disk_reserve_gb: 10,
            },
        }),
    );
}

for (const locale of ['ar', 'en']) {
    test(`the missing-model prompt warns about disk space (${locale})`, async ({ page }) => {
        await open(page, '', locale, withMissingModel);
        await page.locator('textarea').first().fill('hello');
        await page.keyboard.press('Enter');
        const dialog = page.locator('.model-needed');
        await expect(dialog).toBeVisible();
        await expect(dialog.getByRole('alert')).toBeVisible();
        expect(await audit(page)).toEqual([]);
        await expect(dialog.getByRole('alert')).toContainText(locale === 'ar' ? 'حرّر' : 'Free 13.6 GB to keep 10.0 GB spare');
    });
}

/** The notice a chat shows when reading images is off because chat runs on the NPU. */
async function withImagesOffOnNpu(page: Page): Promise<void> {
    await page.route('**/api/setup/needs/chat', (route) =>
        route.fulfill({ json: { job: 'chat', needed: false, model: null, disk_free_gb: null, off: 'npu' } }),
    );
}

for (const locale of ['ar', 'en']) {
    test(`the NPU image notice says why and offers no download (${locale})`, async ({ page }) => {
        await open(page, '', locale, withImagesOffOnNpu);
        await page.locator('textarea').first().fill('hello');
        await page.keyboard.press('Enter');
        const dialog = page.locator('.model-needed');
        await expect(dialog).toBeVisible();
        await expect(dialog.getByRole('button')).toHaveCount(2);
        expect(await audit(page)).toEqual([]);
        await shot(page, `npu-image-notice-${locale}`);
    });
}

/** A measured context past half full and two turns from overflowing, so the meter, its popover and the warning all show. */
const MEASURED_CONTEXT = {
    available: true, window: 65536, reply_reserve: 4096, system: 3900, tools: 2600, documents: 4000, history: 29500,
    query: 0, used: 40000, history_budget: 30000, history_used: 29500, turns_in_view: 4, turns_hidden: 2,
    at_risk: ['لخّص تقرير الربع الثالث', 'من تأخر من الموردين؟'], at_risk_tokens: 3000,
    tokenizer: { exact: true, model: 'Gemma-4-E4B-it-GGUF' }, model: 'Gemma-4-E4B-it-GGUF',
};

async function withMeasuredContext(page: Page): Promise<void> {
    await page.route(`**/api/chat/context/${ANSWER_SESSION}`, (route) => route.fulfill({ json: MEASURED_CONTEXT }));
}

for (const locale of ['ar', 'en']) {
    test(`the context meter, its popover and its warning (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withMeasuredContext);
        const meter = page.locator('button.context-meter');
        await expect(meter).toBeVisible();
        const warning = page.locator('.context-warning');
        await expect(warning).toBeVisible();
        // One short line by default, so it never covers the end of the chat.
        expect((await warning.boundingBox())!.height).toBeLessThan(60);
        await shot(page, `context-warning-${locale}`);
        await warning.getByRole('button', { expanded: false }).click();
        await shot(page, `context-warning-details-${locale}`);
        expect(await audit(page)).toEqual([]);
        await meter.click();
        await expect(page.locator('.context-meter-panel')).toBeVisible();
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') {
            expect(await untranslated(page, '.context-meter-panel')).toEqual([]);
            expect(await untranslated(page, '.context-warning')).toEqual([]);
        }
    });
}

for (const locale of ['ar', 'en'] as const) {
    test(`the context meter counts summarized turns apart from hidden ones (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, (p) => p.route(`**/api/chat/context/${ANSWER_SESSION}`, json({
            ...MEASURED_CONTEXT, turns_in_view: 2, turns_hidden: 0, turns_summarized: 3, at_risk: [], at_risk_tokens: 0,
        })));
        await page.locator('button.context-meter').click();
        const note = page.locator('.context-meter-note');
        await expect(note).toBeVisible();
        await expect(note).toContainText(locale === 'ar' ? 'والأقدم الملخَّصة: 3' : '3 older are summarized');
        await expect(note).not.toContainText(locale === 'ar' ? 'خارج نطاق الرؤية' : 'out of view');
        expect(await audit(page)).toEqual([]);
        expect(await forcedLeftToRight(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.context-meter-panel')).toEqual([]);
        await shot(page, `context-meter-summarized-${locale}`);
    });
}

// The warning tells the truth about the oldest turns: summarized where the chat summarizes, dropped where it can't.
for (const summarizes of [true, false]) {
    for (const locale of ['ar', 'en'] as const) {
        const name = summarizes ? 'summarized' : 'dropped';
        test(`the context warning says older turns will be ${name} (${locale})`, async ({ page }) => {
            await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
                await withMeasuredContext(p);
                await p.route((url) => url.pathname === `/api/chat/context-fit/${ANSWER_SESSION}`, json({
                    ...CHAT_CONTEXT_FIT,
                    summaries: { available: summarizes, blocker: summarizes ? null : 'off' },
                }));
            });
            const warning = page.locator('.context-warning');
            await expect(warning).toBeVisible();
            const said = locale === 'ar'
                ? (summarizes ? 'سيلخّص GAIA أقدم أدوارها' : 'ستخرج أقدم أدوارها')
                : (summarizes ? 'GAIA will soon summarize its oldest turns' : "drop out of GAIA's view");
            await expect(warning).toContainText(said);
            expect((await warning.boundingBox())!.height).toBeLessThan(60);
            await warning.getByRole('button', { expanded: false }).click();
            expect(await audit(page)).toEqual([]);
            expect(await forcedLeftToRight(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.context-warning')).toEqual([]);
            await shot(page, `context-warning-${name}-${locale}`);
        });
    }
}

for (const locale of ['ar', 'en']) {
    test(`the context meter names GAIA's window on a cloud model (${locale})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await p.route(`**/api/chat/context/${ANSWER_SESSION}`, (route) => route.fulfill({ json: { ...MEASURED_CONTEXT, model_window: 1048576 } }));
        });
        await page.locator('button.context-meter').click();
        const cap = page.locator('.context-meter-cap');
        await expect(cap).toBeVisible();
        await expect(cap).toContainText(locale === 'ar' ? 'من أصل نافذة النموذج البالغة' : "of the model's");
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.context-meter-panel')).toEqual([]);
        await page.screenshot({ path: info.outputPath('context-meter-cloud.png') });
    });
}

for (const locale of ['en', 'ar']) {
    test(`the context meter says when most of its fill is GAIA's own set-up (${locale})`, async ({ page }) => {
        const fresh = { ...MEASURED_CONTEXT, system: 10000, tools: 25000, documents: 0, history: 300, used: 35300, at_risk: [], at_risk_tokens: 0 };
        await open(page, `#${ANSWER_SESSION}`, locale, (p) =>
            p.route(`**/api/chat/context/${ANSWER_SESSION}`, (route) => route.fulfill({ json: fresh })));
        await page.locator('button.context-meter').click();
        await expect(page.locator('.context-meter-note.is-setup')).toBeVisible();
        await shot(page, `context-meter-setup-${locale}`);
        expect(await audit(page)).toEqual([]);
    });

    test(`a reopened chat's composer shows no context meter, not a dash (${locale})`, async ({ page }) => {
        const served = await serveContext(page, locale, {
            available: false, reason: "Measured again with your next message: GAIA restarted or switched models since this chat's last answer.",
        });
        await expect.poll(served).toBeGreaterThan(0);
        await nextFrames(page);
        await expect(page.locator('.context-meter:not(.spend-meter)')).toHaveCount(0);
        await shot(page, `context-meter-unmeasured-${locale}`);
        expect(await audit(page)).toEqual([]);
    });

    test(`a chat under half full shows its context in the composer, in words (${locale})`, async ({ page }) => {
        const served = await serveContext(page, locale, { ...MEASURED_CONTEXT, history: 3250, used: 13750, history_used: 3250, at_risk: [], at_risk_tokens: 0 });
        await expect.poll(served).toBeGreaterThan(0);
        await nextFrames(page);
        await expect(page.locator('.context-meter:not(.spend-meter)')).toContainText(locale === 'ar' ? 'السياق' : 'Context');
        await shot(page, `context-meter-under-half-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

// Lemonade counted the request: the meter shows the server's load, thinking and formatting listed.
for (const locale of ['en', 'ar'] as const) {
    test(`the context meter shows the load Lemonade counted (${locale})`, async ({ page }) => {
        const counted = {
            ...MEASURED_CONTEXT, window: 1048576, history: 520000, thinking: 120000, other: 41000,
            used: 700000, estimated_used: 659000, at_risk: [], at_risk_tokens: 0,
            measured: { source: 'lemonade', model: 'Qwen4-35B-A3B-Loom', prompt_tokens: 698000, completion_tokens: 2000, window: 1048576 },
        };
        await open(page, `#${ANSWER_SESSION}`, locale, (p) =>
            p.route(`**/api/chat/context/${ANSWER_SESSION}`, (route) => route.fulfill({ json: counted })));
        await page.locator('button.context-meter').click();
        const panel = page.locator('.context-meter-panel');
        await expect(panel.locator('.swatch.part-thinking')).toBeVisible();
        await expect(panel.locator('.swatch.part-other')).toBeVisible();
        await expect(page.locator('.context-meter-note:not(.is-setup)')).toContainText(
            locale === 'ar' ? 'المجموع عدّه Lemonade' : 'Total counted by Lemonade',
        );
        expect(await audit(page)).toEqual([]);
        expect(await forcedLeftToRight(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.context-meter-panel')).toEqual([]);
        await shot(page, `context-meter-lemonade-${locale}`);
    });
}

// An online model has no Lemonade count: its provider's own is shown, and named as such.
for (const [locale, theme] of [['en', 'light'], ['en', 'dark'], ['ar', 'light']] as const) {
    test(`the context meter shows the load an online provider counted (${locale}, ${theme})`, async ({ page }) => {
        const counted = {
            ...MEASURED_CONTEXT, window: 200000, history: 98000, other: 9000, used: 142000, estimated_used: 133000,
            at_risk: [], at_risk_tokens: 0, history_budget: 0, history_used: 0,
            measured: { source: 'provider', model: 'fireworks.deepseek-v4p1-flash-1214', prompt_tokens: 141000, completion_tokens: 1000 },
        };
        await open(page, `#${ANSWER_SESSION}`, locale, (p) =>
            p.route(`**/api/chat/context/${ANSWER_SESSION}`, (route) => route.fulfill({ json: counted })), theme);
        await page.locator('button.context-meter').click();
        const note = page.locator('.context-meter-note:not(.is-setup)');
        await expect(note).toContainText(locale === 'ar' ? 'المجموع عدّه المزوّد' : 'Total counted by the online provider');
        await expect(note).not.toContainText('Lemonade');
        expect(await audit(page)).toEqual([]);
        expect(await forcedLeftToRight(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.context-meter-panel')).toEqual([]);
        await shot(page, `context-meter-provider-${locale}-${theme}`);
    });
}

/** Open the answered chat with its context endpoint answering `json`; returns how many times it was asked. */
async function serveContext(page: Page, locale: string, json: object): Promise<() => number> {
    let served = 0;
    await open(page, `#${ANSWER_SESSION}`, locale, (p) =>
        p.route(`**/api/chat/context/${ANSWER_SESSION}`, (route) => {
            served += 1;
            return route.fulfill({ json });
        }));
    return () => served;
}

test('composer chips stay whole at phone width', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 780 });
    await open(page);
    const row = page.locator('.composer-chip').first();
    await expect(row).toBeVisible();
    const boxes = await page.locator('.composer-chip, .composer-send').evaluateAll((els) =>
        els.map((el) => {
            const { left, right, width, top } = el.getBoundingClientRect();
            return { left, right, width, top };
        }).filter((box) => box.width > 0),
    );
    expect(boxes.filter((box) => box.width < 24)).toEqual([]);
    // The row wraps at this width, so only chips on one line can collide.
    const sorted = [...boxes].sort((x, y) => x.top - y.top || x.left - y.left);
    expect(sorted.filter((box, i) => i > 0 && box.top === sorted[i - 1].top && box.left < sorted[i - 1].right - 1)).toEqual([]);
});

/** Pick a row of the message box's plus menu. */
async function pickFromAdd(page: Page, key: string): Promise<void> {
    await page.locator('.composer-add').click();
    await page.locator(`.add-menu [data-add="${key}"]`).click();
}

for (const locale of ['en', 'ar']) {
    for (const width of [1440, 390]) {
        test(`Workspace on gaiacpp still explains when commands need approval (${locale}, ${width}px)`, async ({ page }) => {
            await page.setViewportSize({ width, height: 844 });
            const updates: unknown[] = [];
            await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
                await p.route(`**/api/chat/permissions/${ANSWER_SESSION}`, async (route) => {
                    if (route.request().method() !== 'PUT') return route.fallback();
                    updates.push(route.request().postDataJSON());
                    await route.fulfill({ json: {
                        session_id: ANSWER_SESSION, mode: 'workspace', grants: [],
                        workspace_folders: ['/home/me/gaia'], commands_ask: 'unsupported_os',
                    } });
                });
            });
            const chip = page.locator('.composer-chip-permission');
            await expect(chip).toContainText(/Ask/);
            await chip.click();
            const workspace = page.locator('.popover-item').filter({ hasText: /Workspace/ });
            await expect(workspace).toHaveAttribute('aria-pressed', 'false');
            expect(updates).toEqual([]);
            await workspace.click();
            await expect(workspace).toHaveAttribute('aria-pressed', 'true');
            expect(updates).toEqual([{ mode: 'workspace' }]);
            await expect(chip).toContainText(/Workspace/);
            const notice = page.locator('.popover-message[role="status"]');
            await expect(notice).toContainText(locale === 'ar' ? 'ما زالت الأوامر تحتاج إلى إذنك' : 'Commands still ask');
            await expect(notice).toBeInViewport({ ratio: 1 });
            await expect(workspace).toBeInViewport({ ratio: 1 });
            await shot(page, `composer-workspace-${width}-${locale}`);
            const problems = await audit(page);
            // The closed sidebar drawer is off screen by design at phone width.
            expect(width === 390 ? problems.filter((p) => /popover|composer|scrolls sideways/.test(p)) : problems).toEqual([]);
        });
    }
    for (const width of [1440, 1024, 390]) {
        test(`permission, model, size, context and cost are all on screen under the box (${locale}, ${width}px)`, async ({ page }) => {
            await page.setViewportSize({ width, height: 844 });
            await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
                await withMeasuredContext(p);
                await withCloudSpending(p);
                await withAgentPrograms(p, { current: 'gaiacpp' });
            });
            const status = page.locator('.composer-status');
            for (const part of ['.composer-chip-permission', '.run-mode-chip-wrap .composer-chip', '.context-meter:not(.spend-meter)', '.spend-meter']) {
                const control = status.locator(part).first();
                await expect(control, part).toBeInViewport({ ratio: 1 });
                expect((await control.innerText()).trim(), `${part} is a bare icon`).not.toBe('');
            }
            await expect(status.locator('.composer-chip-agent')).toHaveCount(0);
            const [gauge, cost] = [(await status.locator('.context-meter:not(.spend-meter)').boundingBox())!, (await status.locator('.spend-meter').boundingBox())!];
            expect(Math.abs(gauge.y - cost.y), 'the context gauge and the cost are apart').toBeLessThan(4);
            await shot(page, `composer-status-${width}-${locale}`);
            expect(await composerOverlaps(page)).toEqual([]);
        });
    }
}

// An online model reports its context and its cost separately; either may come alone.
for (const [shown, missing, prep] of [
    ['context', '.spend-meter', async (p: Page) => { await withCloudInUse(p); await withMeasuredContext(p); }],
    ['cost', '.context-meter:not(.spend-meter)', withCloudSpending],
] as const) {
    for (const width of [1440, 390]) {
        test(`with an online model, ${shown} keeps its place when it comes alone (${width}px)`, async ({ page }) => {
            await page.setViewportSize({ width, height: 844 });
            await open(page, `#${ANSWER_SESSION}`, 'en', prep);
            const status = page.locator('.composer-status');
            await expect(modeChip(page)).toContainText('Cloud');
            const meter = status.locator('.context-meter');
            await expect(meter).toHaveCount(1);
            await expect(meter).toBeInViewport({ ratio: 1 });
            await expect(status.locator(missing)).toHaveCount(0);
            await shot(page, `composer-online-${shown}-${width}`);
            if (width > 480) {
                const [row, end] = [(await status.boundingBox())!, (await meter.boundingBox())!];
                expect(row.x + row.width - (end.x + end.width), 'it left the end of the row').toBeLessThan(24);
            }
            expect(await composerOverlaps(page)).toEqual([]);
        });
    }
}

/** Composer controls that sit on top of one another, as readable lines. */
async function composerOverlaps(page: Page): Promise<string[]> {
    return page.locator('.composer-status > *').evaluateAll((els) => {
        const boxes = els
            .map((el) => ({ name: el.className.split(' ').pop() ?? '', box: el.getBoundingClientRect(), el }))
            .filter(({ box }) => box.width > 0)
            .sort((a, b) => a.box.top - b.box.top || a.box.left - b.box.left);
        return boxes
            .filter((b, i) => i > 0 && b.box.top < boxes[i - 1].box.bottom && !boxes[i - 1].el.contains(b.el) && b.box.left < boxes[i - 1].box.right - 1)
            .map((b) => `${b.name} starts at ${Math.round(b.box.left)}px, under the control before it`);
    });
}

for (const locale of ['en', 'ar']) {
    test(`a cloud chat with the side panel open keeps the run mode whole and clear of its neighbours (${locale})`, async ({ page }) => {
        // The row that cut "Cloud" to "Cl" and slid the customize button under Send.
        await page.setViewportSize({ width: 1280, height: 860 });
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await withMeasuredContext(p);
            await withCloudSpending(p);
        });
        await expect(page.locator('.spend-meter')).toBeAttached();
        const label = modeChip(page).locator('.composer-chip-label');
        await expect(label).toBeVisible();
        await shot(page, `composer-cloud-side-panel-${locale}`);
        expect(await label.evaluate((el) => el.scrollWidth <= el.clientWidth + 1), 'the run mode is cut').toBe(true);
        expect(await composerOverlaps(page)).toEqual([]);
        expect(await audit(page)).toEqual([]);
    });

    test(`a narrow new chat keeps the run mode readable (${locale})`, async ({ page }) => {
        await page.setViewportSize({ width: 800, height: 600 });
        await open(page, '', locale, (p) => withAgentPrograms(p, { current: 'gaiapy' }));
        const label = modeChip(page).locator('.composer-chip-label');
        await expect(label).toBeVisible();
        await expect(page.locator('.composer-chip-agent')).toHaveCount(0);
        const shown = await label.evaluate((el) => el.clientWidth);
        const full = await label.evaluate((el) => el.scrollWidth);
        expect(shown, `run mode cut to ${shown}px of ${full}px`).toBeGreaterThanOrEqual(full);
        expect(await audit(page)).toEqual([]);
    });
}

for (const locale of ['en', 'ar']) {
    test(`a narrow window keeps the run mode readable in the composer (${locale})`, async ({ page }) => {
        await page.setViewportSize({ width: 820, height: 640 });
        await open(page, `#${ANSWER_SESSION}`, locale, withMeasuredContext);
        await expect(page.locator('button.context-meter')).toBeVisible();
        const label = modeChip(page).locator('.composer-chip-label');
        await expect(label).toBeVisible();
        await shot(page, `composer-narrow-${locale}`);
        const shown = await label.evaluate((el) => el.clientWidth);
        const full = await label.evaluate((el) => el.scrollWidth);
        expect(shown, `run mode cut to ${shown}px of ${full}px`).toBeGreaterThanOrEqual(full);
        expect(await audit(page)).toEqual([]);
    });

    test(`a narrow window keeps the chat's spend and the run mode, on two lines if need be (${locale})`, async ({ page }) => {
        await page.setViewportSize({ width: 820, height: 640 });
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await withMeasuredContext(p);
            await withCloudSpending(p);
        });
        await expect(page.locator('button.context-meter:not(.spend-meter)')).toBeVisible();
        await expect(page.locator('.spend-meter')).toBeVisible();
        const label = modeChip(page).locator('.composer-chip-label');
        await expect(label).toBeVisible();
        await shot(page, `composer-narrow-cloud-${locale}`);
        const shown = await label.evaluate((el) => el.clientWidth);
        const full = await label.evaluate((el) => el.scrollWidth);
        expect(shown, `run mode cut to ${shown}px of ${full}px`).toBeGreaterThanOrEqual(full);
        const icon = label.locator('xpath=preceding-sibling::*[local-name()="svg"][1]');
        expect((await icon.boundingBox())?.width ?? 0, 'the cloud icon was squeezed').toBeGreaterThanOrEqual(12);
        expect(await audit(page)).toEqual([]);
    });
}

for (const locale of ['en', 'ar']) {
    test(`a folder's skipped files are named by reason in the document library (${locale})`, async ({ page }) => {
        await open(page, '', locale, async (p) => {
            await p.route('**/api/documents/upload-path', (route) => route.fulfill({
                status: 400,
                contentType: 'application/json',
                body: JSON.stringify({ detail: { status: 'is_folder', message: 'This is a folder' } }),
            }));
            await p.route('**/api/documents/index-folder', (route) => route.fulfill({ json: {
                indexed: 1, failed: 0, skipped: 3, skipped_images: 0, skipped_files_truncated: true, errors: [],
                documents: [{ id: 'd1', filename: 'notes.txt', filepath: '/docs/notes.txt', file_size: 12, chunk_count: 1, indexing_status: 'complete', indexed_at: NOW.toISOString(), last_accessed_at: null, sessions_using: 0 }],
                skipped_files: [
                    { file: 'program.exe', reason: 'unsupported_type' },
                    { file: 'ملاحظات.exe', reason: 'unsupported_type' },
                    { file: 'secrets.json', reason: 'credential_file' },
                    { file: 'song.mp3', reason: 'unsupported_type' },
                ],
            } }));
        });
        await page.locator('.sb').getByRole('button', { name: locale === 'en' ? /Documents/ : /المستندات/ }).click();
        await page.locator('.path-input').fill('/home/me/downloads');
        await page.locator('.path-input-form button[type="submit"]').click();

        const notice = page.locator('.doc-folder-notice[role="status"]');
        await expect(notice).toBeVisible();
        const text = stripIsolates(await notice.innerText());
        const reasonLabels = locale === 'en'
            ? ["Files GAIA can't add:", "Credential files GAIA won't add:", 'Showing the first 50 skipped files.']
            : ['الملفات التي لا يستطيع GAIA إضافتها:', 'ملفات بيانات الدخول التي لن يضيفها GAIA:', 'تُعرض أول 50 ملفًا متخطّى فقط.'];
        const names = locale === 'en'
            ? ['program.exe', 'ملاحظات.exe', 'song.mp3', 'secrets.json']
            : ['program.exe', 'song.mp3', 'secrets.json', 'ملاحظات.exe'];
        for (const label of [...reasonLabels, ...names]) {
            expect(text, `missing ${label} from: ${text}`).toContain(label);
        }
        expect(text.indexOf('program.exe')).toBeLessThan(text.indexOf('secrets.json'));
        await shot(page, `documents-skipped-files-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

test('the library path row fits a phone', async ({ page }) => {
    await open(page);
    await page.locator('.sb').getByRole('button', { name: /المستندات/ }).click();
    await page.setViewportSize({ width: 390, height: 780 });
    const form = page.locator('.path-input-form');
    await expect(form).toBeVisible();
    const clipped = await form.locator('button, input').evaluateAll((els) =>
        els.filter((el) => {
            const box = el.getBoundingClientRect();
            return box.left < 0 || box.right > innerWidth;
        }).length,
    );
    expect(clipped).toBe(0);
    // A row's muted line wraps on a phone; the part that wraps must not start its line with a dot.
    const leadingDots = await page.locator('.doc-meta').evaluateAll((metas) => metas.flatMap((meta) => {
        const box = meta.getBoundingClientRect();
        const rtl = getComputedStyle(meta).direction === 'rtl';
        const parts = [...meta.querySelectorAll('.doc-meta-items > *')];
        return parts.filter((part, i) => {
            const r = part.getBoundingClientRect();
            const dotShown = rtl ? r.right <= box.right + 0.5 : r.left >= box.left - 0.5;
            const afterAnother = parts.slice(0, i).some((p) => Math.abs(p.getBoundingClientRect().top - r.top) < 2);
            return dotShown && !afterAnother;
        }).map((part) => part.textContent);
    }));
    expect(leadingDots).toEqual([]);
    await shot(page, 'documents-ar-phone');
});

test('each line of an email being approved takes its own direction', async ({ page }) => {
    // The header becomes labelled rows; the body keeps a line per direction.
    const text = 'To: dana@example.com\nSubject: Hello\n\nHello Dana,\nمرحبا، هذا اختبار.';
    const event = { type: 'permission_request', tool: 'send_now', args: { _exact_text: text }, confirm_id: 'c1' };
    // The prompt lasts only while its stream is open, which a routed response can't do.
    await open(page, `#${ANSWER_SESSION}`, 'ar', (p) =>
        p.addInitScript((line) => {
            const realFetch = window.fetch;
            window.fetch = (input, init) =>
                String(input).endsWith('/chat/send')
                    ? Promise.resolve(new Response(new ReadableStream({
                        start: (controller) => controller.enqueue(new TextEncoder().encode(line)),
                    }), { headers: { 'Content-Type': 'text/event-stream' } }))
                    : realFetch(input, init);
        }, `data: ${JSON.stringify(event)}\n\n`),
    );
    await page.locator('textarea').last().fill('send it');
    await page.keyboard.press('Enter');
    const pre = page.getByTestId('perm-exact-text');
    await expect(pre).toBeVisible();
    const gaps = await pre.evaluate((el) => {
        const box = el.getBoundingClientRect();
        const node = el.firstChild as Text;
        const rectOf = (start: number, end: number) => {
            const range = document.createRange();
            range.setStart(node, start);
            range.setEnd(node, end);
            return range.getBoundingClientRect();
        };
        const source = node.data;
        const arabicAt = source.indexOf('مرحبا');
        return {
            english: rectOf(0, source.indexOf('\n')).left - box.left,
            arabic: box.right - rectOf(arabicAt, source.length).right,
        };
    });
    expect(gaps.english).toBeLessThan(40);
    expect(gaps.arabic).toBeLessThan(40);
});

for (const locale of ['en', 'ar']) {
    test(`an email being approved names its sending account on its own row (${locale})`, async ({ page }) => {
        const text = 'From: jane.work@example.com\nTo: priya@example.com\nSubject: The deck\n\nHi Priya, the deck is attached.';
        const event = { type: 'permission_request', tool: 'send_now', args: { _exact_text: text }, confirm_id: 'c1' };
        await open(page, `#${ANSWER_SESSION}`, locale, (p) =>
            p.addInitScript((line) => {
                const realFetch = window.fetch;
                window.fetch = (input, init) =>
                    String(input).endsWith('/chat/send')
                        ? Promise.resolve(new Response(new ReadableStream({
                            start: (controller) => controller.enqueue(new TextEncoder().encode(line)),
                        }), { headers: { 'Content-Type': 'text/event-stream' } }))
                        : realFetch(input, init);
            }, `data: ${JSON.stringify(event)}\n\n`),
        );
        await page.locator('textarea').last().fill('send it');
        await page.keyboard.press('Enter');
        const header = page.getByTestId('perm-mail-header');
        await expect(header).toBeVisible();
        await expect(header.locator('.perm-mail-from bdi')).toHaveAttribute('dir', 'ltr');
        if (locale === 'ar') await expect(header.locator('dt').first()).toContainText('من');
        await page.locator('.perm-card').scrollIntoViewIfNeeded();
        await shot(page, `approval-from-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

/** The desktop app's updater in a given state; the browser preview has none. */
function withUpdater(update: Record<string, unknown>) {
    return async (page: Page) => {
        await page.addInitScript((patch) => {
            const state = {
                status: 'idle', version: null, progress: 0, releaseNotes: null, error: null,
                currentVersion: '0.25.4', pinnedVersion: null, updateMode: 'ask', skippedVersion: null, includePrereleases: false,
                previousVersion: null, startFailed: false, installFailed: null, lastCheckError: null,
                ...patch,
            };
            const resolved = async () => state;
            // A refusal as Electron's IPC delivers it: the code inside the message.
            const refuse = async () => {
                throw new Error(
                    "Error invoking remote method 'gaia:update:restart': Error: gaia-update-error:" +
                        JSON.stringify({ code: 'diskSpace', params: { need: '1 GB', free: '412 MB' }, message: 'GAIA needs about 1 GB free' }),
                );
            };
            Object.defineProperty(window, 'gaiaUpdater', {
                value: {
                    getStatus: resolved, check: resolved, listReleases: async () => [],
                    restart: refuse, onStatusChange: () => () => undefined,
                    markSetupWorked: resolved,
                    revertToLastWorking: async () => {
                        throw new Error(
                            "Error invoking remote method 'gaia:update:revert-to-working': Error: gaia-update-error:" +
                                JSON.stringify({ code: 'downloadFailed', params: { version: '0.26.0-rc.12', reason: 'net::ERR_INTERNET_DISCONNECTED' }, message: 'x' }),
                        );
                    },
                },
            });
        }, update);
    };
}

const UPDATE_STATES: Record<string, Record<string, unknown>> = {
    available: { status: 'available', version: '0.25.5-rc.3' },
    downloading: { status: 'downloading', version: '0.25.5-rc.3', progress: 42 },
    preparing: { status: 'downloading', version: '0.25.5-rc.3', progress: 100, preparing: true },
    ready: { status: 'downloaded', version: '0.25.5-rc.3' },
    'ready, automatic': { status: 'downloaded', version: '0.25.5-rc.3', updateMode: 'auto' },
    'install failed': { installFailed: { target: '0.25.5-rc.3', from: '0.25.4' } },
    'did not start': { startFailed: true, previousVersion: '0.25.3' },
    'check failed': { status: 'error', error: 'net::ERR_INTERNET_DISCONNECTED' },
};

const LAST_WORKED = { currentVersion: '0.26.0-rc.13', lastWorking: { version: '0.26.0-rc.12', at: '2026-11-02T09:30:00.000Z' } };

/** Setup stopped on a broken engine, with an older version that finished setup here. */
const brokenBuild = (update: Record<string, unknown> = {}) => async (page: Page) => {
    await withSetup(page, { plan: PLAN_COLD, status: ENGINE_FAILED });
    await withUpdater({ ...LAST_WORKED, ...update })(page);
};

for (const locale of ['ar', 'en']) {
    test.describe(`setup failed, with a version that worked (${locale})`, () => {
        for (const theme of ['light', 'dark'] as const) {
            test(`the way back is offered (${theme})`, async ({ page }, info) => {
                await open(page, '', locale, brokenBuild(), theme);
                const offer = page.locator('.setup-card').filter({ has: page.locator('.btn-secondary') }).last();
                await expect(offer.getByRole('button')).toBeVisible();
                await expect(page.locator('.setup-result.is-failed')).toBeVisible();
                expect(await audit(page)).toEqual([]);
                await shot(page, `setup-${locale}-go-back-${theme}`);
                await page.screenshot({ path: info.outputPath('go-back.png'), fullPage: true });
            });
        }

        test('downloading the version that worked', async ({ page }, info) => {
            await open(page, '', locale, brokenBuild({ status: 'downloading', version: '0.26.0-rc.12', progress: 42 }));
            await expect(page.locator('.setup-card [role="status"]')).toBeVisible();
            expect(await audit(page)).toEqual([]);
            await shot(page, `setup-${locale}-go-back-downloading`);
            await page.screenshot({ path: info.outputPath('go-back-downloading.png'), fullPage: true });
        });

        test('downloaded, waiting for a restart', async ({ page }, info) => {
            await open(page, '', locale, brokenBuild({ status: 'downloaded', version: '0.26.0-rc.12', progress: 100, pinnedVersion: 'v0.26.0-rc12' }));
            await expect(page.locator('.setup-card .go-back-action')).toBeVisible();
            expect(await audit(page)).toEqual([]);
            await shot(page, `setup-${locale}-go-back-waiting`);
            await page.screenshot({ path: info.outputPath('go-back-waiting.png'), fullPage: true });
        });

        test('going back failed', async ({ page }, info) => {
            await open(page, '', locale, brokenBuild());
            await page.locator('.setup-card .btn-secondary').last().click();
            await expect(page.locator('.setup-card .setup-error')).toBeVisible();
            expect(await audit(page)).toEqual([]);
            await shot(page, `setup-${locale}-go-back-failed`);
            await page.screenshot({ path: info.outputPath('go-back-failed.png'), fullPage: true });
        });

        test('at phone width', async ({ page }) => {
            await page.setViewportSize({ width: 390, height: 844 });
            await open(page, '', locale, brokenBuild());
            await expect(page.locator('.setup-card .btn-secondary').last()).toBeVisible();
            expect(await audit(page)).toEqual([]);
            await shot(page, `setup-${locale}-go-back-phone`);
        });

        test('an engine update that failed offers it too', async ({ page }, info) => {
            await open(page, '', locale, async (p) => {
                await withSetup(p);
                await withUpdater(LAST_WORKED)(p);
                const failed = { state: 'failed', upgrade_embedded: true, steps: [], error: 'Lemonade Server 10.8.1 did not start: exit code 127.' };
                const at = (path: string) => (url: URL) => url.pathname === `/api/setup/${path}`;
                await p.route(at('check'), (route) => route.fulfill({ json: { ready: false, stage: 'upgrade', reasons: [], steps: [] } }));
                await p.route(at('status'), (route) => route.fulfill({ json: failed }));
                await p.route(at('run'), (route) => route.fulfill({ json: failed }));
            });
            await expect(page.locator('.app-go-back button')).toBeVisible();
            // Inset like the notice above it, not edge to edge across the pane.
            const [card, notice] = [await page.locator('.app-go-back').boundingBox(), await page.locator('.app-notice').first().boundingBox()];
            expect(Math.abs(card!.x - notice!.x)).toBeLessThan(1);
            expect(Math.abs(card!.width - notice!.width)).toBeLessThan(1);
            expect(await audit(page)).toEqual([]);
            await shot(page, `upgrade-${locale}-go-back`);
            await page.screenshot({ path: info.outputPath('upgrade-go-back.png') });
        });
    });
}

for (const locale of ['ar', 'en']) {
    test.describe(`updates (${locale})`, () => {
        for (const [name, update] of Object.entries(UPDATE_STATES)) {
            test(`chip: ${name}`, async ({ page }, info) => {
                await open(page, '', locale, withUpdater(update));
                await expect(page.locator('.update-chip')).toBeVisible();
                expect(await audit(page)).toEqual([]);
                await page.screenshot({ path: info.outputPath('chip.png') });
            });
        }

        test('chip: ready, phone width', async ({ page }, info) => {
            await page.setViewportSize({ width: 390, height: 844 });
            await open(page, '', locale, withUpdater(UPDATE_STATES.ready));
            await expect(page.locator('.update-chip')).toBeInViewport({ ratio: 1 });
            await expect(page.locator('.update-chip__dismiss')).toBeInViewport({ ratio: 1 });
            await expect(page.locator('.update-chip__action')).toBeInViewport({ ratio: 1 });
            // The closed sidebar sits off screen at this width, so the full audit doesn't apply.
            expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
            await page.screenshot({ path: info.outputPath('chip.png') });
        });

        for (const name of ['available', 'ready']) {
            test(`chip: ${name}, dark`, async ({ page }, info) => {
                await open(page, '', locale, withUpdater(UPDATE_STATES[name]), 'dark');
                await expect(page.locator('.update-chip')).toBeVisible();
                await expect(page.locator('.update-chip__dismiss')).toBeVisible();
                expect(await audit(page)).toEqual([]);
                await page.screenshot({ path: info.outputPath('chip.png') });
            });
        }

        test('settings, with the way back on offer', async ({ page }, info) => {
            await open(page, '', locale, withUpdater({
                previousVersion: '0.25.3',
                installFailed: { target: '0.25.5-rc.3', from: '0.25.4' },
                lastCheckError: 'net::ERR_INTERNET_DISCONNECTED',
            }));
            await page.getByRole('button', { name: /Settings/ }).first().click();
            await page.locator('#updates-label').scrollIntoViewIfNeeded();
            await expect(page.locator('#updates-back-hint')).toBeVisible();
            expect(await audit(page)).toEqual([]);
            await page.screenshot({ path: info.outputPath('settings.png') });
        });

        test('settings, after a restart refused for disk space', async ({ page }, info) => {
            await open(page, '', locale, withUpdater({ status: 'downloaded', version: '0.25.5-rc.3' }));
            await page.getByRole('button', { name: /Settings/ }).first().click();
            await page.locator('#updates-label').scrollIntoViewIfNeeded();
            await page.getByRole('button', { name: /Restart to install/ }).click();
            const error = page.locator('.settings-error').filter({ hasText: '412' });
            await expect(error).toBeVisible();
            await expect(error).toContainText(locale === 'ar' ? 'يحتاج GAIA إلى نحو' : 'needs about');
            // Isolated, a size reads "412 MB" in a right-to-left line, not "MB 412".
            if (locale === 'ar') await expect(error).toContainText('⁨412 MB⁩');
            await expect(error).not.toContainText('gaia-update-error');
            expect(await audit(page)).toEqual([]);
            await page.screenshot({ path: info.outputPath('settings-refused.png') });
        });
    });
}

/** Visible text on the Memory dashboard left in English; memories, names and codes sit in <bdi>. */
const memoryLeftovers = (page: Page): Promise<string[]> =>
    page.locator('.memory-dashboard-page').evaluate((root) => {
        const left = new Set<string>();
        const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
        for (let n = walker.nextNode(); n; n = walker.nextNode()) {
            const text = n.textContent?.trim() ?? '';
            const el = n.parentElement as Element;
            if (!/[A-Za-z]{3}/.test(text) || /[\u0600-\u06ff]/.test(text) || !el.checkVisibility()) continue;
            if (el.closest('.i18n-gloss, bdi, code, select, textarea')) continue;
            left.add(text.slice(0, 60));
        }
        for (const el of root.querySelectorAll('input[placeholder], textarea[placeholder]')) {
            const hint = el.getAttribute('placeholder') ?? '';
            // "global" is the default context's literal value, offered as the example to type.
            if (hint !== 'global' && /[A-Za-z]{3}/.test(hint) && !/[\u0600-\u06ff]/.test(hint)) left.add(`placeholder: ${hint}`);
        }
        return [...left];
    });

async function openMemory(page: Page, locale: string, state: MemoryState = {}, theme: 'light' | 'dark' = 'light'): Promise<void> {
    await open(page, '', locale, (p) => withMemory(p, state), theme);
    await showSidebar(page);
    await page.locator('.sb').getByRole('button', { name: /Memory/ }).first().click();
    await expect(page.locator('.memory-dashboard-page')).toBeVisible();
}

const memoryTab = (page: Page, name: RegExp) => page.getByRole('tab', { name }).click();

// Arabic can include the English gloss. Check the button itself as well as its label:
// a no-wrap button can grow past the sheet without overflowing its own content box.
async function checkNarrowMemoryActions(page: Page, sheet: Locator): Promise<void> {
    const original = page.viewportSize();
    await page.setViewportSize({ width: 320, height: 568 });
    await expect(sheet).toBeInViewport({ ratio: 1 });
    await expect(sheet.locator('.btn-secondary')).toBeFocused();
    await expect.poll(() => sheet.evaluate((panel) => {
        const bounds = panel.getBoundingClientRect();
        return Array.from(panel.querySelectorAll('button'), (button) => {
            const rect = button.getBoundingClientRect();
            return rect.left >= bounds.left - 1 && rect.right <= bounds.right + 1
                && button.scrollWidth <= button.clientWidth + 1
                && button.scrollHeight <= button.clientHeight + 1;
        });
    }), { message: 'Cancel and Delete should fit inside the sheet with their full labels' }).toEqual([true, true]);
    if (original) await page.setViewportSize(original);
}

/** The audit, plus no English left on an Arabic screen. */
async function checkMemory(page: Page, locale: string, name: string): Promise<void> {
    await shot(page, `memory-${locale}-${name}`);
    expect(await audit(page)).toEqual([]);
    if (locale === 'ar') expect(await memoryLeftovers(page)).toEqual([]);
}

for (const locale of ['ar', 'en']) {
    test.describe(`memory dashboard (${locale})`, () => {
        test('about you, with memories', async ({ page }) => {
            await openMemory(page, locale);
            await expect(page.getByText('Lives in Calgary and works at a hospital')).toBeVisible();
            await checkMemory(page, locale, 'about');
        });

        // The add field once had the browser's own inset border and no padding, and Undo was link blue.
        test('about you, the add field and a forgotten memory', async ({ page }) => {
            await openMemory(page, locale);
            await page.route('**/api/memory/knowledge/*', (route) =>
                route.request().method() === 'DELETE' ? route.fulfill({ json: { deleted: true } }) : route.fallback());
            const field = page.locator('.mem-about-add .mem-input');
            const look = await field.evaluate((el) => {
                const s = getComputedStyle(el);
                return { pad: parseFloat(s.paddingInlineStart), radius: parseFloat(s.borderTopLeftRadius), border: s.borderTopStyle, width: parseFloat(s.borderTopWidth) };
            });
            expect(look.pad).toBeGreaterThanOrEqual(8);
            expect(look.radius).toBeGreaterThan(0);
            expect(look).toMatchObject({ border: 'solid', width: 1 });
            const item = page.locator('.mem-about-item', { hasText: 'Lives in Calgary' });
            await item.locator('.mem-about-btn-remove').click();
            const undo = page.locator('.mem-about-forgotten .mem-about-link');
            await expect(undo).toBeVisible();
            const [undoColor, accent] = await undo.evaluate((el) => {
                const probe = document.createElement('span');
                probe.style.color = 'var(--accent)';
                el.parentElement!.appendChild(probe);
                const want = getComputedStyle(probe).color;
                probe.remove();
                return [getComputedStyle(el).color, want];
            });
            expect(undoColor).toBe(accent);
            await checkMemory(page, locale, 'about-forgotten');
        });

        test('advanced, a deleted memory offers Undo', async ({ page }) => {
            await openMemory(page, locale);
            await memoryTab(page, /Advanced/);
            const row = page.locator('.mem-knowledge-table tbody tr').first();
            await row.hover();
            await row.locator('.mem-row-action-btn.delete').click();
            const bar = page.locator('.undo-bar');
            await expect(bar.locator('.undo-bar-btn')).toBeFocused();
            await bar.scrollIntoViewIfNeeded();
            await checkMemory(page, locale, 'advanced-deleted');
            await bar.locator('.undo-bar-btn').click();
            await expect(bar).toHaveCount(0);
        });

        test('about you, editing a memory', async ({ page }) => {
            await openMemory(page, locale);
            const item = page.locator('.mem-about-item', { hasText: 'Lives in Calgary' });
            await item.locator('.mem-about-btn').first().click();
            await expect(item.locator('textarea')).toBeVisible();
            await checkMemory(page, locale, 'about-editing');
        });

        test('about you, more than one page', async ({ page }) => {
            await openMemory(page, locale, { more: true });
            await expect(page.locator('.mem-about-more .btn-secondary')).toBeVisible();
            await checkMemory(page, locale, 'about-more');
        });

        test('about you, empty', async ({ page }) => {
            await openMemory(page, locale, { empty: true });
            await expect(page.locator('.mem-about-empty')).toBeVisible();
            await checkMemory(page, locale, 'about-empty');
        });

        test('about you, memory off', async ({ page }) => {
            await openMemory(page, locale, { enabled: false });
            await expect(page.locator('.mem-about-empty .btn-secondary')).toBeVisible();
            await checkMemory(page, locale, 'about-off');
        });

        test('about you, failed to load', async ({ page }) => {
            await openMemory(page, locale, { failed: true });
            await expect(page.getByText('Memory store is locked', { exact: false })).toBeVisible();
            await checkMemory(page, locale, 'about-failed');
        });

        // Every read failing once looked like a memory with nothing in it.
        test('advanced, failed to load', async ({ page }) => {
            await openMemory(page, locale, { failed: true });
            await memoryTab(page, /Advanced/);
            await expect(page.locator('.memory-dashboard-body [role="alert"] .btn-secondary')).toBeVisible();
            await expect(page.locator('.mem-stat-cards')).toHaveCount(0);
            await checkMemory(page, locale, 'advanced-failed');
        });

        test('advanced, one panel failed to load', async ({ page }) => {
            await openMemory(page, locale);
            await page.route('**/api/memory/tools', (route) => route.fulfill({ status: 500, json: { detail: 'Memory store is locked by another process' } }));
            await page.locator('.memory-dashboard-page .btn-icon').last().click();
            await memoryTab(page, /Advanced/);
            await expect(page.locator('.mem-advanced-error .btn-secondary')).toBeVisible();
            await expect(page.locator('.mem-stat-cards')).toBeVisible();
            await checkMemory(page, locale, 'advanced-panel-failed');
        });

        test('gaiacpp goals, suggested and one open with its tasks', async ({ page }) => {
            await openMemory(page, locale);
            await memoryTab(page, /Goals/);
            await page.locator('.mem-goal-header', { hasText: 'Ship the Q3 report' }).click();
            await expect(page.locator('.mem-task-row')).toHaveCount(2);
            await page.locator('.mem-goals-toolbar .btn-primary').click();
            await expect(page.locator('.mem-goals-add-form')).toBeVisible();
            await checkMemory(page, locale, 'goals');
        });

        test('goals, empty', async ({ page }) => {
            await openMemory(page, locale, { empty: true });
            await memoryTab(page, /Goals/);
            await expect(page.locator('.mem-goals-tab .mem-empty')).toBeVisible();
            await checkMemory(page, locale, 'goals-empty');
        });

        // Create once did nothing and said nothing, and the banner said to restart.
        test('goals, a damaged goal list', async ({ page }) => {
            const damaged = "GAIA's goal list is damaged (file is not a database), so goals can't be shown or saved. Start a new goal list on this page; the damaged file is kept.";
            await openMemory(page, locale, {});
            await page.route('**/api/goals/health', (route) => route.fulfill({ json: { error: damaged, damaged: true } }));
            await page.route((url) => /\/api\/goals(\/stats)?$/.test(url.pathname), (route) =>
                route.fulfill({ status: 503, json: { detail: damaged } }));
            await memoryTab(page, /Goals/);
            await expect(page.getByRole('button', { name: locale === 'ar' ? /بدء قائمة أهداف جديدة/ : 'Start a new goal list' })).toBeVisible();
            await expect(page.locator('.mem-goals-tab .mem-empty')).toHaveCount(0);
            await page.locator('.mem-goals-toolbar .btn-primary').click();
            await page.locator('.mem-goals-add-form input').fill('Tidy my notes');
            await page.locator('.mem-goals-add-form .mem-goals-form-row .btn-primary').click();
            await expect(page.locator('.mem-goals-add-form [role="alert"]')).toContainText('file is not a database');
            await checkMemory(page, locale, 'goals-damaged');
        });

        test('a damaged memory file: named, a refused repair, then what came back', async ({ page }) => {
            const home = 'C:\\Users\\you\\.gaia\\';
            let repaired = false;
            await openMemory(page, locale);
            await page.route('**/api/memory/health', (route) => route.fulfill({
                json: repaired ? { damaged: false, path: null, reason: null }
                    : { damaged: true, path: `${home}memory.db`, reason: 'file is not a database' },
            }));
            await page.route('**/api/memory/knowledge?**', (route) => (repaired ? route.fallback()
                : route.fulfill({ status: 500, json: { detail: 'Internal server error' } })));
            let tries = 0;
            await page.route('**/api/memory/repair', (route) => {
                tries += 1;
                if (tries === 1) return route.fulfill({ status: 409, json: { detail: 'A reply is running. Repair the memory once it finishes.' } });
                repaired = true;
                return route.fulfill({ json: { kept_at: `${home}memory.damaged-20261221-131500.db`, memories: 48 } });
            });
            await page.locator('.sb-tools-toggle').click();
            await page.locator('.sb').getByRole('button', { name: /Usage|الاستخدام/ }).first().click();
            await expect(page.locator('.memory-dashboard-page')).toHaveCount(0);
            await page.locator('.sb').getByRole('button', { name: /Memory/ }).first().click();
            const box = page.locator('.mem-damaged');
            await expect(box.locator('.btn-primary')).toBeVisible();
            await checkMemory(page, locale, 'damaged');
            await box.locator('.btn-primary').click();
            await expect(box.locator('.mem-damaged-error')).toBeVisible();
            await checkMemory(page, locale, 'damaged-refused');
            await box.locator('.btn-primary').click();
            await expect(box).toContainText('memory.damaged-20261221-131500.db');
            await checkMemory(page, locale, 'damaged-repaired');
        });

        test('profile setup, before and after a discovery run', async ({ page }) => {
            await openMemory(page, locale);
            await memoryTab(page, /Profile setup/);
            await expect(page.locator('.mem-profile-card')).toHaveCount(2);
            await checkMemory(page, locale, 'profile');
            await page.locator('.mem-profile-run-btn').first().click();
            await expect(page.locator('.mem-review-item')).toHaveCount(2);
            await checkMemory(page, locale, 'profile-review');
        });

        test('delete all counts saved memories and focuses Cancel', async ({ page }) => {
            await openMemory(page, locale);
            await memoryTab(page, /Advanced/);
            const remove = page.getByRole('button', { name: locale === 'ar' ? /حذف الكل/ : /^Delete all$/ });
            await remove.focus();
            await remove.press('Enter');
            const sheet = page.getByRole('alertdialog');
            await expect(sheet).toHaveAccessibleName(/[7٧]/);
            await expect(sheet.locator('.btn-secondary')).toBeFocused();
            await shot(page, `memory-delete-all-${locale}`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.confirm-sheet', 'bdi')).toEqual([]);
            await checkNarrowMemoryActions(page, sheet);
            await page.keyboard.press('Escape');
            await expect(sheet).toHaveCount(0);
            await expect(remove).toBeFocused();
        });

        test('a new memory requires confirmation again with Cancel focused', async ({ page }) => {
            await openMemory(page, locale);
            await memoryTab(page, /Advanced/);
            const counts: string[] = [];
            await page.route('**/api/memory/all*', (route) => {
                counts.push(new URL(route.request().url()).searchParams.get('expected_count') ?? '');
                return route.fulfill({ status: 409, json: { detail: {
                    status: 'memory_count_changed', current_count: 8, message: 'The count changed.',
                } } });
            });
            const remove = page.getByRole('button', { name: locale === 'ar' ? /حذف الكل/ : /^Delete all$/ });
            await remove.focus();
            await remove.press('Enter');
            const sheet = page.getByRole('alertdialog');
            await expect(sheet).toHaveAccessibleName(/[7٧]/);
            await sheet.locator('.btn-danger').click();
            await expect(sheet).toHaveAccessibleName(/[8٨]/);
            await expect(sheet.locator('.btn-secondary')).toBeFocused();
            await shot(page, `memory-delete-changed-${locale}`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.confirm-sheet', 'bdi')).toEqual([]);
            await checkNarrowMemoryActions(page, sheet);
            await page.keyboard.press('Escape');
            await expect(remove).toBeFocused();
            expect(counts).toEqual(['7']);
        });

        test('reinitialize asks in the shared dialog', async ({ page }) => {
            await openMemory(page, locale);
            await memoryTab(page, /Advanced/);
            await page.locator('.memory-dashboard-body').evaluate((el) => { el.scrollTop = el.scrollHeight; });
            await page.getByRole('button', { name: locale === 'ar' ? /إعادة التهيئة/ : /^Re-initialize$/ }).click();
            const sheet = page.getByRole('alertdialog');
            await expect(sheet).toBeVisible();
            await expect(sheet).toContainText(locale === 'ar' ? 'إعادة تهيئة الذاكرة' : 'Re-initialize memory');
            await shot(page, `memory-reinit-${locale}`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.confirm-sheet', 'bdi')).toEqual([]);
            await page.keyboard.press('Escape');
            await expect(sheet).toHaveCount(0);
            await expect(page.locator('.memory-dashboard-page')).toBeVisible();
        });

        test('advanced, with stats, tables and settings', async ({ page }) => {
            await openMemory(page, locale);
            await memoryTab(page, /Advanced/);
            await expect(page.getByText('run_shell')).toBeVisible();
            // Unisolated, a percentage reads "%100" in a right-to-left line.
            if (locale === 'ar') await expect(page.locator('.mem-embedding-label')).toContainText('\u2068100%\u2069');
            await checkMemory(page, locale, 'advanced');
            await page.locator('.memory-dashboard-body').evaluate((el) => { el.scrollTop = el.scrollHeight; });
            await checkMemory(page, locale, 'advanced-end');
        });

        // The page once read as a developer console: monospace tabs and spaced capitals.
        test('advanced, in the app\'s own type', async ({ page }) => {
            await openMemory(page, locale);
            await memoryTab(page, /Advanced/);
            await expect(page.getByText('run_shell')).toBeVisible();
            const looks = await page.evaluate(() => [...document.querySelectorAll('.mem-tab-btn, .mem-section-title, .mem-knowledge-table th, .mem-stat-sub')]
                .map((el) => ({ cls: el.className, font: getComputedStyle(el).fontFamily, transform: getComputedStyle(el).textTransform })));
            expect(looks.length).toBeGreaterThan(8);
            expect(looks.filter((l) => /JetBrains|monospace/.test(l.font) || l.transform === 'uppercase')).toEqual([]);
            const cards = await page.locator('.mem-stat-card').evaluateAll((els) => new Set(els.map((el) => Math.round(el.getBoundingClientRect().top))).size);
            expect(cards).toBe(1);
        });

        test('advanced, a tool-recorded error next to one the user wrote', async ({ page }) => {
            await openMemory(page, locale);
            await memoryTab(page, /Advanced/);
            const badge = (text: string) => page.locator('.mem-knowledge-table tbody tr', { hasText: text }).locator('.mem-cat-badge');
            const learned = badge('note-taker');
            await expect(learned).toContainText(locale === 'ar' ? 'تعلّمه GAIA' : 'Learned by GAIA');
            await expect(badge('hotel wifi')).toContainText(locale === 'ar' ? 'خطأ' : 'Error');
            await expect(badge('hotel wifi')).not.toContainText(locale === 'ar' ? 'تعلّمه' : 'Learned');
            if (locale === 'ar') {
                // Read right to left: the Arabic verb sits right of "GAIA".
                const [verbLeft, gaiaLeft] = await learned.evaluate((el) => {
                    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
                    let node = walker.nextNode() as Text | null;
                    while (node && !node.data.includes('تعلّمه')) node = walker.nextNode() as Text | null;
                    if (!node) throw new Error('no Arabic label in the badge');
                    const at = (word: string) => {
                        const start = node!.data.indexOf(word);
                        const range = document.createRange();
                        range.setStart(node!, start);
                        range.setEnd(node!, start + word.length);
                        return range.getBoundingClientRect().left;
                    };
                    return [at('تعلّمه'), at('GAIA')];
                });
                expect(gaiaLeft).toBeLessThan(verbLeft);
            }
            await learned.scrollIntoViewIfNeeded();
            await checkMemory(page, locale, 'advanced-errors');
        });

        test('a backend without goals still shows all other memory tools', async ({ page }) => {
            const refused: string[] = [];
            page.on('response', (res) => { if (res.status() === 409) refused.push(new URL(res.url()).pathname); });
            await openMemory(page, locale, { goals: false });
            await expect(page.getByText('Lives in Calgary and works at a hospital')).toBeVisible();
            await expect(page.locator('.mem-store-only')).toHaveCount(0);
            await expect(page.locator('.mem-about-add option')).toHaveCount(4);
            await checkMemory(page, locale, 'native-about');

            for (const [tab, name] of [[/Profile setup/, 'profile'], [/Advanced/, 'advanced']] as const) {
                await memoryTab(page, tab);
                await expect(page.locator('.mem-store-only')).toHaveCount(0);
                // The tab's underline fades in; a shot taken mid-fade shows the previous tab lit.
                await page.waitForFunction(() => [...document.querySelectorAll('.mem-tab-btn')].every((tab) => tab.getAnimations().length === 0));
                await checkMemory(page, locale, `native-${name}`);
            }
            await expect(page.locator('.mem-knowledge-table')).toBeVisible();
            await memoryTab(page, /Goals/);
            await expect(page.locator('.mem-store-only')).toBeVisible();
            await page.waitForFunction(() => [...document.querySelectorAll('.mem-tab-btn')].every((tab) => tab.getAnimations().length === 0));
            await checkMemory(page, locale, 'native-goals');
            expect(refused).toEqual([]);
        });

        test('the page cannot tell whose memory this is', async ({ page }) => {
            await openMemory(page, locale, { storeFailed: true });
            await expect(page.getByRole('alert')).toContainText('gaiacpp is not running');
            await expect(page.locator('.mem-about')).toHaveCount(0);
            await checkMemory(page, locale, 'store-failed');
        });

        test('gaiacpp at phone width', async ({ page }) => {
            await page.setViewportSize({ width: 390, height: 844 });
            await openMemory(page, locale);
            // The closed drawer waits off screen by design; this test is about the dashboard.
            await page.addStyleTag({ content: '.sb:not(.is-open) { display: none; }' });
            await expect(page.getByText('Lives in Calgary and works at a hospital')).toBeVisible();
            await checkMemory(page, locale, 'native-about-phone');
        });

        test('advanced, a row open and the add form', async ({ page }) => {
            await openMemory(page, locale);
            await memoryTab(page, /Advanced/);
            await page.locator('.mem-knowledge-table tbody tr', { hasText: 'Lives in Calgary' }).locator('td').first().click();
            await expect(page.locator('.mem-detail-panel')).toBeVisible();
            await page.locator('.mem-section-add-btn').click();
            await expect(page.locator('.mem-inline-form')).toBeVisible();
            await checkMemory(page, locale, 'advanced-open');
        });

        test('advanced, empty', async ({ page }) => {
            await openMemory(page, locale, { empty: true });
            await memoryTab(page, /Advanced/);
            await expect(page.locator('.mem-stat-cards')).toBeVisible();
            await checkMemory(page, locale, 'advanced-empty');
        });

        test('advanced, memory off with the enable dialog open', async ({ page }) => {
            await openMemory(page, locale, { enabled: false });
            await memoryTab(page, /Advanced/);
            await page.locator('.mem-toggle').first().click();
            await expect(page.getByRole('dialog')).toBeVisible();
            await checkMemory(page, locale, 'advanced-dialog');
        });

        test('advanced in the dark theme', async ({ page }) => {
            await openMemory(page, locale, {}, 'dark');
            await memoryTab(page, /Advanced/);
            await expect(page.getByText('run_shell')).toBeVisible();
            await checkMemory(page, locale, 'advanced-dark');
        });

        test('phone width', async ({ page }) => {
            await page.setViewportSize({ width: 390, height: 844 });
            await openMemory(page, locale);
            // The closed drawer waits off screen by design; this test is about the dashboard.
            await page.addStyleTag({ content: '.sb:not(.is-open) { display: none; }' });
            await expect(page.getByText('Lives in Calgary and works at a hospital')).toBeVisible();
            await checkMemory(page, locale, 'about-phone');
            await memoryTab(page, /Advanced/);
            await expect(page.getByText('run_shell')).toBeVisible();
            await checkMemory(page, locale, 'advanced-phone');
        });
    });
}

const INDEXED_MANUAL = {
    id: 'd-manual', filename: 'plant_manual.md', filepath: 'C:\\Users\\you\\.gaia\\documents\\3f9a1c2b_plant_manual.md',
    file_size: 2_048, chunk_count: 3, indexed_at: NOW.toISOString(), last_accessed_at: null, sessions_using: 1,
    indexing_status: 'complete',
};

const COPY_NOTICE = 'plant_manual.md is outside the folders your documents are read from, so your documents hold a copy '
    + 'of it. Changes to D:\\gtest\\plant_manual.md won\'t reach the copy.';
const INDEX_REQUEST = 'Add D:\\gtest\\plant_manual.md to my documents';
const INDEX_ANSWER = 'Added plant_manual.md to your documents.';

/** "Add it to my documents" on a file outside the document folders, as the backend streams it. */
const INDEXED_OUTSIDE = [
    { type: 'tool_start', tool: 'index_document', detail: '', narration: '' },
    { type: 'tool_result', summary: 'Indexed plant_manual.md (3 chunks)', success: true },
    { type: 'status', status: 'warning', message: COPY_NOTICE },
    { type: 'chunk', content: INDEX_ANSWER },
    { type: 'done', message_id: 4, content: INDEX_ANSWER, documents_added: [INDEXED_MANUAL] },
];

/** The chat as saved once that turn ends, which the app reloads. */
const SAVED_AFTER_INDEXING = {
    messages: [
        ...MESSAGES.messages,
        { id: 3, session_id: ANSWER_SESSION, role: 'user', content: INDEX_REQUEST, created_at: NOW.toISOString(), rag_sources: null },
        {
            id: 4, session_id: ANSWER_SESSION, role: 'assistant', content: INDEX_ANSWER, created_at: NOW.toISOString(), rag_sources: null,
            agent_steps: [
                { id: 1, type: 'tool', label: 'Using tool', tool: 'index_document', result: 'Indexed plant_manual.md (3 chunks)', active: false, success: true, latencyMs: 900 },
            ],
        },
    ],
    total: 4,
};

for (const locale of ['ar', 'en']) {
    test(`a document the agent indexes joins the chat's document bar (${locale})`, async ({ page }) => {
        await page.addInitScript(streamThenWait, INDEXED_OUTSIDE);
        await open(page, `#${ANSWER_SESSION}`, locale);
        await page.locator('textarea').first().fill(INDEX_REQUEST);
        await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) => route.fulfill({ json: SAVED_AFTER_INDEXING }));
        await page.keyboard.press('Enter');
        await expect(page.locator('.doc-pill-name')).toHaveText('plant_manual.md');
        await expect(page.getByText(INDEX_ANSWER)).toBeVisible();
        expect(await audit(page)).toEqual([]);
        await shot(page, `agent-indexed-document-${locale}`);
    });
}

const ATTACHED_BRIEF = {
    id: 'd-brief', filename: 'private-brief.md', filepath: '/home/you/.gaia/chat/uploads/private-brief.md',
    file_size: 1_536, chunk_count: 0, indexed_at: NOW.toISOString(), last_accessed_at: null, sessions_using: 1,
    indexing_status: 'complete',
};
const ATTACH_REQUEST = 'What does the brief ask for?\n\n[private-brief.md](/api/files/uploads/private-brief.md)';
const ATTACH_ANSWER = 'The brief asks for a launch plan by Friday.';

/** A turn whose message linked a composer upload: the backend lists it as the chat's document (#8812). */
const ATTACHED_IN_COMPOSER = [
    { type: 'tool_start', tool: 'index_documents', detail: 'Indexing 1 document(s) for RAG' },
    { type: 'tool_result', title: 'Index Documents', summary: 'Indexed 1 document(s) in 0.4s', success: true },
    { type: 'chunk', content: ATTACH_ANSWER },
    { type: 'done', message_id: 4, content: ATTACH_ANSWER, documents_added: [ATTACHED_BRIEF] },
];

async function withAttachedBrief(page: Page): Promise<void> {
    await page.route(`**/api/sessions/${ANSWER_SESSION}/environment`, json({
        session_id: ANSWER_SESSION,
        folders: [
            { path: '/home/you/.gaia/documents', kind: 'folder', source: 'gaia_documents', removable: false },
            { path: ATTACHED_BRIEF.filepath, name: ATTACHED_BRIEF.filename, kind: 'file', source: 'document', removable: false },
        ],
        removed: [], internet: true, enforced: true, internet_enforced: true,
    }));
}

for (const locale of ['ar', 'en']) {
    test(`a file attached in the message box is listed for its chat (${locale})`, async ({ page }) => {
        await withPanelOpen(page);
        await page.addInitScript(streamThenWait, ATTACHED_IN_COMPOSER);
        await open(page, `#${ANSWER_SESSION}`, locale, withAttachedBrief);
        await page.locator('textarea').first().fill(ATTACH_REQUEST);
        await page.keyboard.press('Enter');
        await expect(page.locator('.doc-pill-name')).toHaveText('private-brief.md');
        await expect(page.getByText(ATTACH_ANSWER)).toBeVisible();
        const panel = page.locator('.session-panel');
        await expect(panel.locator('[data-section="documents"]')).toContainText('private-brief.md');
        expect(await audit(page)).toEqual([]);
        await shot(page, `composer-attachment-listed-${locale}`);
    });
}

for (const locale of ['ar', 'en']) {
    test(`the folders a chat was given stay in its message box (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, (p) => p.route(`**/api/sessions/${ANSWER_SESSION}/environment`, json({
            session_id: ANSWER_SESSION,
            folders: [
                { path: 'C:\\Users\\you\\Documents\\Harbor Coffee', kind: 'folder', source: 'added', removable: true },
                { path: '/home/you/projects/gaia', kind: 'folder', source: 'working_folder', removable: false },
            ],
            removed: [], internet: true, enforced: true, internet_enforced: true,
        })));
        await expect(page.locator('.folder-chip')).toHaveText('Harbor Coffee+1');
        expect(await audit(page)).toEqual([]);
        await shot(page, `composer-folder-chip-${locale}`);
    });
}

const PICKED = 'Qwen3.6-35B-A3B-GGUF';

/** The model list offers a downloaded Qwen; picking it starts its load, shown by *warmUp*. */
async function withPickedModelLoad(page: Page, warmUp: unknown): Promise<void> {
    await page.route('**/api/providers/local/models', (route) => route.fulfill({
        json: { models: [
            { id: 'Gemma-4-E4B-it-GGUF', name: 'Gemma-4-E4B-it-GGUF', downloaded: true, loaded: true, size_gb: 4.9 },
            { id: PICKED, name: PICKED, downloaded: true, loaded: false, size_gb: 23.3 },
        ] },
    }));
    await page.route('**/api/providers/select', (route) => route.fulfill({
        json: { provider: 'local', model: PICKED, label: `${PICKED} · local`, remote: false, is_default: false },
    }));
    await page.route('**/api/system/warm-up', (route) => route.fulfill({
        json: route.request().method() === 'GET' ? warmUp : SYSTEM_STATUS.warm_up,
    }));
}

const PICK_SCENES = [
    { name: 'loading', warmUp: { state: 'warming', elapsed_seconds: 12.4, model: PICKED, device: 'gpu' }, text: /12/ },
    {
        name: 'failed',
        warmUp: {
            state: 'failed', elapsed_seconds: 3, model: PICKED, device: 'gpu',
            error: `Not enough free memory to load ${PICKED} with a 65,536-token window: it needs about 33.0 GB and only 3.7 GB is free. Close apps that use a lot of memory (web browsers, games, other AI apps, or another Lemonade server and the models it holds), then try again.`,
        },
        text: /3\.7 GB/,
    },
    {
        // #11028: the backend's text quotes a Python repr; the banner words this cause itself.
        name: 'server-stopped',
        warmUp: {
            state: 'failed', elapsed_seconds: 9, model: PICKED, device: 'gpu', error_cause: 'model_server_down',
            error: `Could not load ${PICKED} before answering: Request failed: ('Connection aborted.', ConnectionResetError(10054))`,
        },
        text: /stopped while loading it|توقّف خادم النماذج/,
    },
];

for (const locale of ['ar', 'en']) {
    for (const { name, warmUp, text } of PICK_SCENES) {
        test(`a model picked from the list says how its load goes, with the message box open (${name}, ${locale})`, async ({ page }) => {
            await open(page, '', locale, (p) => withPickedModelLoad(p, warmUp));
            await modeChip(page).click();
            await page.getByRole('dialog').locator('.run-mode-expand').first().click();
            await page.getByRole('option', { name: new RegExp(PICKED) }).first().click();
            const banner = page.locator('.connection-banner');
            await expect(banner).toContainText(PICKED);
            await expect(banner).toContainText(text);
            await expect(page.getByLabel(locale === 'ar' ? /رسالة|Message/ : 'Message').first()).toBeEnabled();
            await shot(page, `pick-load-${locale}-${name}`);
            expect(await audit(page)).toEqual([]);
            // A long memory-switch label gives way; the run mode is not the chip that is cut.
            const mode = modeChip(page).locator('.composer-chip-label');
            expect(await mode.evaluate((el) => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
        });
    }
}

/** Text where an object arrives crashes the screen that renders it, so each placement's fallback shows. */
const BROKEN = { not: 'text' };
const CRASHES: Record<'main' | 'sidebar' | 'window', { hash: string; before: BeforeOpen }> = {
    main: {
        hash: `#${ANSWER_SESSION}`,
        before: (page) => page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
            route.fulfill({ json: { messages: [{ id: 1, session_id: ANSWER_SESSION, role: 'user', content: BROKEN, created_at: NOW.toISOString(), rag_sources: null }] } })),
    },
    sidebar: {
        hash: '',
        before: (page) => page.route((url) => url.pathname === '/api/sessions', (route) =>
            route.fulfill({ json: { sessions: [{ ...SESSIONS[0], title: BROKEN }], total: 1 } })),
    },
    window: {
        hash: '',
        before: (page) => page.route((url) => url.pathname === '/api/providers/active', (route) =>
            route.fulfill({ json: { provider: 'local', model: 'Gemma-4-E4B-it-GGUF', label: 'Gemma-4-E4B-it-GGUF · local', remote: false, is_default: true, restore: { status: 'failed', message: BROKEN, model: BROKEN, reason: 'it has no working key' } } })),
    },
};

for (const locale of ['ar', 'en']) {
    for (const [placement, crash] of Object.entries(CRASHES)) {
        test(`a crashed ${placement} shows its own fallback (${locale})`, async ({ page }, info) => {
            const errors: string[] = [];
            page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()); });
            await open(page, crash.hash, locale, crash.before);
            const fallback = page.getByRole('alert').filter({ has: page.locator('.error-boundary-title') });
            await expect(fallback).toBeVisible();
            await expect(fallback).toHaveCount(1);
            expect(errors.some((e) => e.includes(`[ErrorBoundary] ${placement === 'window' ? 'app' : placement} failed to render`))).toBe(true);

            const box = (await fallback.boundingBox())!;
            const title = (await fallback.locator('.error-boundary-title').boundingBox())!;
            if (placement === 'window') {
                await expect(fallback).toHaveText(locale === 'ar' ? /أعد التحميل للمتابعة/ : /Reload to continue/);
                expect(box.width).toBe(1400);
                expect(box.height).toBe(900);
                expect(Math.abs(title.y + title.height / 2 - 450)).toBeLessThan(80);
            } else {
                await expect(fallback).toHaveText(locale === 'ar' ? /بقية التطبيق لا تزال تعمل/ : /The rest of the app still works/);
            }
            if (placement === 'sidebar') {
                expect(box.width).toBeLessThanOrEqual(261);
                expect((await page.locator('.main-content').boundingBox())!.width).toBeGreaterThan(1100);
                await expect(page.getByLabel(locale === 'ar' ? /رسالة/ : 'Message').first()).toBeVisible();
            }
            if (placement === 'main') {
                await expect(page.locator('aside.sb')).toBeVisible();
                const main = (await page.locator('.main-content').boundingBox())!;
                expect(box.x).toBeGreaterThanOrEqual(main.x);
                expect(box.x + box.width).toBeLessThanOrEqual(main.x + main.width + 1);
            }
            expect(await audit(page)).toEqual([]);
            await page.screenshot({ path: info.outputPath(`crashed-${placement}-${locale}.png`) });
        });
    }
}


const SKILL_LINK = 'https://github.com/michael-denyer/pstack-claude';
const SKILL_LINK_PIN = `commit:${'4f2a9c1e'.repeat(5)}`;
const linkSkill = (name: string, description: string, over: Record<string, unknown> = {}) => ({
    name, description, path: `skills/${name}`, has_code: false, permissions: [], permissions_unreadable: false, verdict: 'ALLOW',
    findings: [], installed: false, update: false, error: null, ...over,
});
const SKILL_LINK_PREVIEW = {
    link: SKILL_LINK,
    source: 'michael-denyer/pstack-claude',
    pin: SKILL_LINK_PIN,
    warning: 'Skills from a link are written by someone else. A skill\'s instructions steer what GAIA does with your files, shell, and accounts, and a skill that ships code (tools.py or scripts/) runs that code on this PC. GAIA audits each skill and refuses anything the audit blocks, but an audit is not a guarantee. Only add skills from people you trust, and read what they do first.',
    skills: [
        linkSkill('design-review', 'Review a design doc for gaps before any code is written.'),
        linkSkill('docs-lookup', 'Look up library documentation and cite the page it came from.', {
            permissions: [{ grant: 'network:read:*.readthedocs.io', text: 'Read pages and data from sites matching *.readthedocs.io' }],
            verdict: 'REVIEW',
            findings: ['[REVIEW] network: fetches remote content — check what it sends'],
        }),
        linkSkill('ملخص-الاجتماع', 'يلخص محضر الاجتماع ويستخرج المهام.', { permissions: [{ grant: 'scratch:write', text: 'Write files in a temporary folder that is emptied after each use' }] }),
        linkSkill('ci-fix', 'Reproduce a red CI job locally and fix the cause.', {
            has_code: true,
            permissions: [{ grant: 'scratch:write', text: 'Write files in a temporary folder that is emptied after each use' }],
        }),
        linkSkill('pr-hygiene', 'Tidy a pull request before review.', { installed: true, update: true }),
        linkSkill('release-notes', 'Draft release notes from merged pull requests.', { installed: true }),
        linkSkill('gh-triage', 'Label and triage GitHub issues.', {
            permissions: [{ grant: 'shell:execute:gh', text: 'Run the \'gh\' command: GitHub CLI — reads issues, pull requests, releases, and runs; comments, pull requests, and labels only with your per-command approval.' }],
            error: 'Skill \'gh-triage\' declares permission(s) above the \'experimental\' ceiling: shell:execute:gh. This tier allows only network:read, scratch:write. Install a published copy signed at \'community\' or higher instead. See https://amd-gaia.ai/docs/plans/skill-format#security-tiers',
        }),
    ],
};
const SKILL_LINK_RESULT = {
    added: [
        { name: 'design-review', updated: false, verdict: 'ALLOW', has_code: false, findings: [] },
        { name: 'docs-lookup', updated: false, verdict: 'REVIEW', has_code: false, findings: [] },
        { name: 'pr-hygiene', updated: true, verdict: 'ALLOW', has_code: false, findings: [] },
    ],
    failed: { 'ملخص-الاجتماع': 'A skill with this name is already installed from somewhere else. Remove it first, or pass --force to replace it.' },
};

for (const locale of ['ar', 'en']) {
    test(`add skills from a link: preview and result (${locale})`, async ({ page }) => {
        const posted: Array<Record<string, unknown>> = [];
        await open(page, '', locale, async (p) => {
            await withSettingsPanes(p);
            await p.route('**/api/skills/link/*', async (route) => {
                const body = route.request().postDataJSON() as Record<string, unknown>;
                posted.push(body);
                await route.fulfill({ json: route.request().url().endsWith('/preview') ? SKILL_LINK_PREVIEW : SKILL_LINK_RESULT });
            });
        });
        await page.getByRole('button', { name: /Settings/ }).first().click();
        await openSection(page.getByRole('dialog'), 'skills');
        const field = page.locator('.skill-link-form input');
        await field.fill(SKILL_LINK);
        await field.press('Enter');

        const preview = page.locator('.skill-link-preview');
        await expect(preview).toBeVisible();
        await expect(preview.locator('.skill-link-perms')).toHaveCount(SKILL_LINK_PREVIEW.skills.length);
        await expect(preview.locator('.skill-link-perms code', { hasText: 'network:read:*.readthedocs.io' })).toBeVisible();
        await preview.locator('details:not([open]) > summary').evaluateAll((els) => els.forEach((el) => (el as HTMLElement).click()));
        await preview.scrollIntoViewIfNeeded();
        await shot(page, `skills-link-preview-${locale}`);
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.skill-link-preview')).toEqual([]);
        await scrollPane(page, 'bottom');
        await shot(page, `skills-link-preview-${locale}-bottom`);

        await preview.locator('.skill-link-actions .btn-primary').click();
        const result = page.locator('.skill-link-result');
        await expect(result).toBeVisible();
        expect(posted[posted.length - 1]).toMatchObject({ url: SKILL_LINK, pin: SKILL_LINK_PIN });
        await result.locator('details:not([open]) > summary').evaluateAll((els) => els.forEach((el) => (el as HTMLElement).click()));
        await result.scrollIntoViewIfNeeded();
        await shot(page, `skills-link-result-${locale}`);
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.skill-link-result')).toEqual([]);
    });
}

const QUEUED_CHAT = SESSIONS[1].id;

/** A second chat waits for the GPU and holds two messages typed while it waited. */
async function withQueuedChatAndUnsent(page: Page): Promise<void> {
    await page.route('**/api/chat/active', (route) =>
        route.fulfill({ json: { session_ids: [QUEUED_CHAT], queued: [QUEUED_CHAT], awaiting_user: {} } }));
    await page.addInitScript((id) => window.localStorage.setItem('gaia-chat-message-queues', JSON.stringify({
        [id]: [{ id: 1, text: 'one more thing', state: 'queued' }, { id: 2, text: 'and another', state: 'queued' }],
    })), QUEUED_CHAT);
}

for (const locale of ['ar', 'en']) {
    test(`a queued chat with unsent messages shows both notes in full at 800x500 (${locale})`, async ({ page }) => {
        await page.setViewportSize({ width: 800, height: 500 });
        await open(page, `#${ANSWER_SESSION}`, locale, withQueuedChatAndUnsent);
        const notes = page.locator('.sb-row-status .sb-row-detail, .sb-row-note');
        await expect(notes).toHaveCount(2);
        await expect(notes.first()).toContainText(locale === 'ar' ? 'التالي في الدور' : 'Next in line');
        await expect(notes.last()).toContainText('2');
        const cut = await notes.evaluateAll((els) => els.flatMap((el) => {
            const row = el.closest('.sb-row-main')!.getBoundingClientRect();
            const r = el.getBoundingClientRect();
            const problems: string[] = [];
            if (el.scrollWidth > el.clientWidth + 1) problems.push(`${el.textContent} is cut`);
            if (r.left < row.left - 1 || r.right > row.right + 1) problems.push(`${el.textContent} spills out of its row`);
            return problems;
        }));
        expect(cut).toEqual([]);
        await shot(page, `queued-chat-notes-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

/** A dictation saved to the user's folder: the card names the copy and the script. */
const DICTATION_CARD = {
    src: '/api/media/audio/dictation_q3_report_20261016_150000_ab12cd.wav',
    path: 'C:\\Users\\test\\.gaia\\cache\\audio\\generations\\dictation_q3_report_20261016_150000_ab12cd.wav',
    duration_seconds: 196.54,
    saved_to: 'C:\\Users\\test\\Documents\\Audio books\\Q3 report.mp3',
    script_path: 'C:\\Users\\test\\Documents\\Audio books\\Q3 report.script.md',
};

/** One second of silence, so the player loads instead of reporting a broken file. */
function oneSecondWav(): Buffer {
    const rate = 8000;
    const wav = Buffer.alloc(44 + rate * 2);
    wav.write('RIFF', 0); wav.writeUInt32LE(36 + rate * 2, 4); wav.write('WAVE', 8);
    wav.write('fmt ', 12); wav.writeUInt32LE(16, 16); wav.writeUInt16LE(1, 20); wav.writeUInt16LE(1, 22);
    wav.writeUInt32LE(rate, 24); wav.writeUInt32LE(rate * 2, 28); wav.writeUInt16LE(2, 32); wav.writeUInt16LE(16, 34);
    wav.write('data', 36); wav.writeUInt32LE(rate * 2, 40);
    return wav;
}

async function withDictationCard(page: Page): Promise<void> {
    await page.route((url) => url.pathname.startsWith('/api/media/audio/'), (route) =>
        route.fulfill({ status: 200, contentType: 'audio/wav', body: oneSecondWav() }),
    );
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                messages: [
                    { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'Turn Q3 report.pdf into audio', created_at: NOW.toISOString(), rag_sources: null },
                    {
                        id: 2, session_id: ANSWER_SESSION, role: 'assistant', content: 'The audio is ready.', created_at: NOW.toISOString(), rag_sources: null,
                        agent_steps: [
                            { id: 1, type: 'tool', tool: 'dictate_document', active: false, success: true, render: 'audio', data: DICTATION_CARD },
                        ],
                    },
                ],
                total: 2,
            },
        }),
    );
}

for (const locale of ['ar', 'en']) {
    test(`a dictation's audio card names the saved copy and the script (${locale})`, async ({ page }, info) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withDictationCard);
        const card = page.locator('.render-audio');
        await expect(card.locator('audio')).toBeVisible();
        await expect(card.locator('.render-audio__error')).toHaveCount(0);
        const where = card.locator('.render-audio__where');
        await expect(where).toHaveCount(2);
        // The label follows the interface language; the path stays left to right.
        await expect(where.nth(0)).toContainText(locale === 'ar' ? 'حُفظ في' : 'Saved to');
        await expect(where.nth(1)).toContainText(locale === 'ar' ? 'حُفظ النص في' : 'Script saved to');
        await expect(where.nth(0).locator('bdi[dir="ltr"]')).toHaveText(DICTATION_CARD.saved_to);
        await expect(card.locator('.render-audio__meta')).toContainText('3:17');
        expect(await audit(page)).toEqual([]);
        await card.screenshot({ path: info.outputPath(`dictation-card-${locale}.png`) });
    });
}

/** The share of the title bar band, sampled every 10 px, where a press drags the window. */
const dragShare = (page: Page): Promise<{ share: number; blockers: string[] }> =>
    page.evaluate(() => {
        const y = 14;
        const visible = [...document.querySelectorAll('*')].filter((el) => (el as HTMLElement).checkVisibility());
        const region = (el: Element) => getComputedStyle(el).getPropertyValue('-webkit-app-region');
        const noDrag = visible.filter((el) => region(el) === 'no-drag');
        const blockers = new Set<string>();
        let free = 0;
        let samples = 0;
        for (let x = 5; x < innerWidth; x += 10) {
            samples++;
            const over = noDrag.filter((el) => {
                const r = el.getBoundingClientRect();
                return x >= r.left && x <= r.right && y >= r.top && y <= r.bottom;
            });
            if (!over.length) free++;
            for (const el of over) blockers.add(`${el.tagName.toLowerCase()}.${(el as HTMLElement).className}`.slice(0, 60));
        }
        return { share: free / samples, blockers: [...blockers] };
    });

for (const titleBar of ['mac', 'overlay']) {
    // With Settings open the whole window once refused to move: its backdrop was marked no-drag.
    test(`the title bar drags the window in a chat and with Settings or a dialog open (${titleBar})`, async ({ page }) => {
        await open(page, '', 'en', async (p) => {
            await withSettingsPanes(p);
            await p.addInitScript((kind) => {
                Object.assign(window, { gaiaWindow: { titleBar: kind, setColors: async () => true } });
            }, titleBar);
        });
        await expect(page.locator(':root')).toHaveAttribute('data-titlebar', titleBar);
        const check = async (where: string) => {
            const { share, blockers } = await dragShare(page);
            expect(share, `${where}: only ${Math.round(share * 100)}% of the title bar drags; in the way: ${blockers.join(', ')}`).toBeGreaterThan(0.5);
        };
        await check('new chat');
        await page.locator('.sb').getByText('Rainier weather and Aug 28 action items').click();
        await expect(page.locator('.task-header')).toBeVisible();
        await check('open chat');
        await page.getByRole('button', { name: /^Settings$/ }).first().click();
        await expect(page.getByRole('dialog')).toBeVisible();
        await check('Settings open');
    });
}

// On macOS the mark and name once sat squeezed beside the window buttons, lower than them.
test('on macOS the window buttons get their own row and GAIA sits below them', async ({ page }) => {
    await open(page, '', 'en', async (p) => {
        await p.addInitScript(() => {
            Object.assign(window, { gaiaWindow: { titleBar: 'mac', setColors: async () => true } });
        });
    });
    await expect(page.locator(':root')).toHaveAttribute('data-titlebar', 'mac');
    // Stand-ins for the three native buttons, where services/window-frame.cjs puts them.
    await page.addStyleTag({ content: 'body::after { content: ""; position: fixed; left: 16px; top: 16px; width: 52px; height: 12px; border-radius: 6px; background: repeating-linear-gradient(90deg, #999 0 12px, transparent 12px 20px); z-index: 999; pointer-events: none; }' });
    const m = await page.evaluate(() => {
        const box = (sel: string) => document.querySelector(sel)!.getBoundingClientRect();
        const brand = box('.sb-brand');
        const toggle = box('.sb-top .sb-icon-btn');
        return { brandTop: brand.top, brandLeft: brand.left, toggleMid: toggle.top + toggle.height / 2 };
    });
    expect(m.brandTop, 'the mark is beside the window buttons, not below them').toBeGreaterThanOrEqual(40);
    expect(m.brandLeft, 'the mark is indented as if the buttons were on its row').toBeLessThan(24);
    expect(Math.abs(m.toggleMid - 22), 'the sidebar button is not level with the window buttons').toBeLessThanOrEqual(1);
    await shot(page, 'mac-titlebar-sidebar-en');
    expect(await audit(page)).toEqual([]);
});

// ── The document pane: a document the chat wrote, beside the chat ────────

const DOC_WORDS = {
    en: { open: 'Open action-items.md', edit: 'Edit', preview: 'Preview', saved: 'Saved', conflict: 'This file changed on disk while you were editing.', keep: 'Keep mine', writing: 'GAIA is writing', close: 'Close document', show: 'Show document', declined: 'You declined this write' },
    ar: { open: /فتح/, edit: /تحرير/, preview: /معاينة/, saved: /تم الحفظ/, conflict: /تغيّر هذا الملف على القرص/, keep: /الاحتفاظ بنسختي/, writing: /GAIA يكتب/, close: /إغلاق المستند/, show: /إظهار المستند/, declined: /رفضتَ هذه الكتابة/ },
} as const;

test('a paragraph wrapped in the file reads as one in the document pane, and a block of labels keeps its lines', async ({ page }) => {
    await open(page, `#${ANSWER_SESSION}`, 'en', async (p) => { await withDocument(p, { text: WRAPPED_DOCUMENT_TEXT }); });
    await page.locator('.doc-card').click();
    const paragraphs = page.locator('.document-pane.is-docked .dp-page p');
    await expect(paragraphs).toHaveCount(2);
    await expect(paragraphs.nth(0).locator('br')).toHaveCount(2);
    await expect(paragraphs.nth(1).locator('br')).toHaveCount(0);
    // A bullet's lines are shorter than the margin by its marker.
    await expect(page.locator('.document-pane.is-docked .dp-page li')).toContainText('before the crew meets today.');
    await expect(page.locator('.document-pane.is-docked .dp-page li br')).toHaveCount(0);
    await shot(page, 'document-pane-wrapped');
    expect(await audit(page)).toEqual([]);
});

for (const locale of ['ar', 'en'] as const) {
    const words = DOC_WORDS[locale];

    test(`a document the answer wrote opens beside the chat from its card (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => { await withDocument(p); });
        const card = page.locator('.doc-card');
        await expect(card).toBeVisible();
        await expect(page.locator('.document-pane')).toHaveCount(0);
        await shot(page, `document-card-${locale}`);
        expect(await audit(page)).toEqual([]);
        await card.click();
        const pane = page.locator('.document-pane.is-docked');
        await expect(pane.getByRole('heading', { name: 'Action items from Aug 28' })).toBeVisible();
        await expect(card).toHaveAttribute('aria-current', 'true');
        // The pane is a column of its own: the chat narrows, nothing slides under it.
        const [chat, doc] = await Promise.all([page.locator('.main-content').boundingBox(), pane.boundingBox()]);
        if (locale === 'ar') expect(doc!.x + doc!.width).toBeLessThanOrEqual(chat!.x + 1);
        else expect(chat!.x + chat!.width).toBeLessThanOrEqual(doc!.x + 1);
        // The file name reads left to right in either language.
        await expect(pane.locator('.dp-tab-name span')).toHaveAttribute('dir', 'ltr');
        expect(await pane.locator('.dp-page').evaluate((el) => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
        await shot(page, `document-pane-${locale}`);
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.document-pane', '.dp-page, .dp-tab-name')).toEqual([]);
        await page.getByRole('button', { name: words.close }).click();
        await expect(page.locator('.document-pane')).toHaveCount(0);
        // The header keeps a way back.
        await page.getByRole('button', { name: words.show }).click();
        await expect(pane).toBeVisible();
    });

    test(`an edit in the document pane saves itself, and a change on disk asks first (${locale})`, async ({ page }) => {
        let doc!: Awaited<ReturnType<typeof withDocument>>;
        // The change on disk rewrites the lines the user is typing in, so it can't be merged.
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => { doc = await withDocument(p, { changedText: '# Action items from Aug 28\n\nGAIA rewrote this file.\n' }); });
        await page.locator('.doc-card').click();
        const pane = page.locator('.document-pane.is-docked');
        await pane.getByRole('button', { name: words.edit }).click();
        const editor = pane.locator('.dp-editor');
        await editor.press('End');
        await editor.pressSequentially('\n- Maya: book the van.');
        await expect(pane.locator('.dp-status')).toContainText(words.saved);
        expect(doc.saved.at(-1)).toContain('- Maya: book the van.');
        await shot(page, `document-edit-${locale}`);
        expect(await audit(page)).toEqual([]);
        // GAIA (or another app) changes the file while the user has unsaved text.
        await editor.pressSequentially(' Twelve seats.');
        await doc.changeOnDisk();
        await expect(pane.getByRole('alert')).toContainText(words.conflict);
        const savedBefore = doc.saved.length;
        await page.waitForTimeout(1200);
        expect(doc.saved.length, 'nothing is saved over a version the user has not seen').toBe(savedBefore);
        await shot(page, `document-conflict-${locale}`);
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.document-pane', '.dp-page, .dp-tab-name, .dp-editor')).toEqual([]);
        await pane.getByRole('button', { name: words.keep }).click();
        await expect(pane.getByRole('alert')).toHaveCount(0);
        expect(doc.saved.at(-1)).toContain('Twelve seats.');
    });

    test(`a document opens itself while GAIA writes it, without taking the keyboard (${locale})`, async ({ page }) => {
        await page.addInitScript(holdOnDraft, [DOCUMENT_PATH, DOCUMENT_TEXT.slice(0, 260)] as [string, string]);
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => { await withDocument(p, { refusal: 'not_in_chat' }); });
        await expect(page.locator('.document-pane')).toHaveCount(0);
        const box = page.getByRole('textbox').first();
        await box.fill('Write up the action items');
        await box.press('Enter');
        const pane = page.locator('.document-pane.is-docked');
        await expect(pane.locator('.dp-status')).toContainText(words.writing);
        await expect(pane.getByRole('heading', { name: 'Action items from Aug 28' })).toBeVisible();
        await expect(page.locator('.doc-card.is-writing')).toBeVisible();
        expect(await page.evaluate(() => document.activeElement?.closest('.document-pane') ?? null)).toBeNull();
        await expect(pane.getByRole('button', { name: words.edit })).toBeDisabled();
        await shot(page, `document-writing-${locale}`);
        expect(await audit(page)).toEqual([]);
    });

    test(`a write the user declined says so on its card while the turn goes on (${locale})`, async ({ page }) => {
        await page.addInitScript(declineDraft, [DOCUMENT_PATH, DOCUMENT_TEXT.slice(0, 260)] as [string, string]);
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => { await withDocument(p, { refusal: 'not_in_chat' }); });
        const box = page.getByRole('textbox').first();
        await box.fill('Write up the action items');
        await box.press('Enter');
        const card = page.locator('.doc-card.is-declined');
        await expect(card).toContainText(words.declined);
        await expect(card).toBeDisabled();
        await expect(page.locator('.doc-card.is-stopped')).toHaveCount(0);
        await expect(page.locator('.document-pane').getByRole('heading', { name: 'Action items from Aug 28' })).toBeVisible();
        await card.scrollIntoViewIfNeeded();
        await shot(page, `document-declined-${locale}`);
        expect(await audit(page)).toEqual([]);
    });

    test(`on a narrow window the document waits for its card, then opens over the chat (${locale})`, async ({ page }) => {
        await page.setViewportSize({ width: 900, height: 800 });
        await page.addInitScript(holdOnDraft, [DOCUMENT_PATH, DOCUMENT_TEXT.slice(0, 260)] as [string, string]);
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => { await withDocument(p, { refusal: 'not_in_chat' }); });
        const box = page.getByRole('textbox').first();
        await box.fill('Write up the action items');
        await box.press('Enter');
        const card = page.locator('.doc-card.is-writing');
        await expect(card).toBeVisible();
        await expect(page.locator('.document-pane')).toHaveCount(0);
        await card.click();
        const pane = page.locator('.document-pane.is-overlay');
        await expect(pane).toHaveAttribute('role', 'dialog');
        await expect(pane.getByRole('heading', { name: 'Action items from Aug 28' })).toBeVisible();
        const box2 = await pane.boundingBox();
        expect(box2!.x).toBeGreaterThanOrEqual(0);
        expect(box2!.x + box2!.width).toBeLessThanOrEqual(900);
        await shot(page, `document-narrow-${locale}`);
        expect(await audit(page)).toEqual([]);
        await page.keyboard.press('Escape');
        await expect(page.locator('.document-pane')).toHaveCount(0);
    });
}

/** The page's rule breaks in the group itself; on a narrow window the closed sidebar is off screen by design. */
const groupAudit = async (page: Page): Promise<string[]> =>
    (await audit(page)).filter((found) => found.includes('class="doc-') || found.startsWith('the page '));

/** What breaks an even grid: unequal pages, cards off their row or column, or anything past the group's edge. */
const gridProblems = (page: Page): Promise<string[]> =>
    page.locator('.doc-group').evaluate((group) => {
        const problems: string[] = [];
        const edge = group.getBoundingClientRect();
        const pages = [...group.querySelectorAll('.doc-card .doc-page')].map((el) => el.getBoundingClientRect());
        const distinct = (values: number[]) => values.sort((a, b) => a - b).filter((v, i, all) => i === 0 || v - all[i - 1] > 1);
        if (distinct(pages.map((b) => b.width)).length !== 1) problems.push(`page widths differ: ${distinct(pages.map((b) => b.width)).join(', ')}`);
        const columns = distinct(pages.map((b) => b.left)).length;
        const rows = distinct(pages.map((b) => b.top)).length;
        if (rows !== Math.ceil(pages.length / columns)) problems.push(`${pages.length} pages on ${rows} rows of ${columns}`);
        for (const el of group.querySelectorAll('.doc-page, .doc-card, .doc-group-head')) {
            const box = el.getBoundingClientRect();
            if (box.left < edge.left - 1 || box.right > edge.right + 1) problems.push(`${el.className} runs past the group`);
        }
        const window = group.querySelector('.doc-group-window');
        if (window && window.scrollWidth > window.clientWidth + 1) problems.push('the grid scrolls sideways');
        return problems;
    });

for (const locale of ['en', 'ar'] as const) {
    const count = locale === 'ar' ? 'المستندات: 8' : '8 documents';

    for (const [where, width, height] of [['desktop', 1440, 900], ['phone', 390, 844]] as const) {
        test(`eight documents fold into one group that opens to an even grid (${locale}, ${where})`, async ({ page }) => {
            await page.setViewportSize({ width, height });
            await open(page, `#${ANSWER_SESSION}`, locale, async (p) => { await withDocumentGroup(p, GROUP_DOCUMENTS, ['a.md']); });
            const head = page.locator('.doc-group-head');
            await expect(head).toContainText(count);
            // DocumentCard only asks for previews near the viewport. On a
            // narrow screen the group can start above the transcript.
            await head.scrollIntoViewIfNeeded();
            await expect(page.locator('.doc-group-failed')).toBeVisible();
            await expect(page.locator('.doc-stack .doc-page-title').first()).toHaveText('Quarterly report: north basin');
            await expect(page.locator('.doc-card')).toHaveCount(0);
            await shot(page, `document-group-closed-${where}-${locale}`);
            expect(await groupAudit(page)).toEqual([]);
            // A name too long for the row loses its end, never its start.
            const cut = await page.locator('.doc-group-names').evaluate((el) => el.getBoundingClientRect().left - el.querySelector('bdi')!.getBoundingClientRect().left);
            expect(cut, 'the first name is cut at its start').toBeLessThan(1);
            // The stack sits on the side the text is read from, clear of the words.
            const [stack, words] = await Promise.all([page.locator('.doc-stack').boundingBox(), page.locator('.doc-group-text').boundingBox()]);
            if (locale === 'ar') expect(stack!.x).toBeGreaterThan(words!.x + words!.width);
            else expect(stack!.x + stack!.width).toBeLessThan(words!.x);

            const before = (await head.boundingBox())!.y;
            await head.press('Enter');
            await expect(page.locator('.doc-card')).toHaveCount(8);
            await expect(head).toBeFocused();
            expect(Math.abs((await head.boundingBox())!.y - before), 'the header moved when the group opened').toBeLessThan(1);
            expect(await gridProblems(page)).toEqual([]);
            await shot(page, `document-group-open-${where}-${locale}`);
            expect(await groupAudit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.doc-group', '.doc-page, .doc-card-name')).toEqual([]);
        });
    }

    test(`the group stays even beside an open document and says one is open once folded (${locale})`, async ({ page }) => {
        await page.setViewportSize({ width: 1200, height: 900 });
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => { await withDocumentGroup(p); });
        await page.locator('.doc-group-head').click();
        await page.locator('.doc-card').first().click();
        await expect(page.locator('.document-pane.is-docked').getByRole('heading', { name: 'Quarterly report: north basin' })).toBeVisible();
        await expect(page.locator('.doc-card').first()).toHaveAttribute('aria-current', 'true');
        expect(await gridProblems(page)).toEqual([]);
        await shot(page, `document-group-pane-${locale}`);
        expect(await groupAudit(page)).toEqual([]);
        await page.locator('.doc-group-head').click();
        await expect(page.locator('.doc-group-shown')).toBeVisible();
        await shot(page, `document-group-pane-closed-${locale}`);
        expect(await groupAudit(page)).toEqual([]);
    });
}

test('fifty documents scroll inside the group instead of filling the chat', async ({ page }) => {
    const fifty = Array.from({ length: 50 }, (_, i) => [`minutes-${String(i + 1).padStart(2, '0')}.md`, `# Minutes ${i + 1}\n\nAgreed.\n`] as const);
    await open(page, `#${ANSWER_SESSION}`, 'en', async (p) => { await withDocumentGroup(p, fifty); });
    await page.locator('.doc-group-head').click();
    await expect(page.locator('.doc-card')).toHaveCount(50);
    expect(await gridProblems(page)).toEqual([]);
    const window = page.locator('.doc-group-window');
    const size = await window.evaluate((el) => ({ shown: el.clientHeight, whole: el.scrollHeight }));
    expect(size.shown).toBeLessThanOrEqual(520);
    expect(size.whole).toBeGreaterThan(size.shown * 2);
    const faded = () => window.evaluate((el) => getComputedStyle(el).maskImage !== 'none');
    expect(await faded(), 'the cut row fades').toBe(true);
    await shot(page, 'document-group-fifty');
    expect(await audit(page)).toEqual([]);
    await page.locator('.doc-card').last().focus();
    await expect.poll(faded, { message: 'the last row is whole once scrolled to' }).toBe(false);
});

test('an Arabic document reads right to left inside the English app', async ({ page }) => {
    await open(page, `#${ANSWER_SESSION}`, 'en', async (p) => { await withDocument(p, { text: ARABIC_DOCUMENT_TEXT }); });
    await page.locator('.doc-card').click();
    const pane = page.locator('.document-pane.is-docked');
    const heading = pane.locator('.dp-page').getByRole('heading').first();
    await expect(heading).toBeVisible();
    expect(await heading.evaluate((el) => getComputedStyle(el).direction)).toBe('rtl');
    await expect(pane.locator('.dp-tab-name span')).toHaveAttribute('dir', 'ltr');
    expect(await pane.locator('.md-table').evaluate((t) => getComputedStyle(t).direction)).toBe('rtl');
    expect(await pane.locator('.dp-page').evaluate((el) => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
    await shot(page, 'document-arabic-in-english');
});

test('a document that can only be read says why Edit is off', async ({ page }) => {
    await open(page, `#${ANSWER_SESSION}`, 'en', async (p) => { await withDocument(p, { readOnlyReason: 'encoding' }); });
    await page.locator('.doc-card').click();
    const pane = page.locator('.document-pane.is-docked');
    await expect(pane.getByRole('button', { name: 'Edit' })).toBeDisabled();
    await expect(pane.getByRole('status').filter({ hasText: 'UTF-8' })).toBeVisible();
    expect(await audit(page)).toEqual([]);
});

// Seven files beside a chat squeezed every tab down to its icon.
const MANY_DOCUMENTS = [
    DOCUMENT_PATH,
    'C:\\Users\\me\\Documents\\a.md',
    'C:\\Users\\me\\Documents\\volunteer-schedule-september.md',
    'C:\\Users\\me\\Documents\\bear-locker-quotes-comparison.md',
    'C:\\Users\\me\\Documents\\trail-permit-renewal-county.md',
    'C:\\Users\\me\\Documents\\rainier-work-party-plan.md',
    'C:\\Users\\me\\Documents\\shed-inventory-loppers-saws.md',
    'C:\\Users\\me\\Documents\\meeting-notes-sep-25-draft.md',
];

for (const locale of ['en', 'ar'] as const) {
    test(`with many documents open each tab keeps its name readable and the open one in view (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await withDocument(p);
            await p.addInitScript(([chat, tabs]) => {
                localStorage.setItem('gaia.documentPane.chats', JSON.stringify([[chat, { tabs, active: tabs[tabs.length - 1], open: true, closedByUser: false }]]));
            }, [ANSWER_SESSION, MANY_DOCUMENTS] as const);
        });
        const pane = page.locator('.document-pane.is-docked');
        await expect(pane.locator('.dp-tab')).toHaveCount(MANY_DOCUMENTS.length);
        await expect(pane.locator('.dp-tab.active .dp-tab-name span')).toHaveText('meeting-notes-sep-25-draft.md');
        await nextFrames(page);
        const layout = await pane.locator('.dp-tabs').evaluate((row) => {
            const tabs = [...row.querySelectorAll<HTMLElement>('.dp-tab')].map((tab) => {
                const name = tab.querySelector<HTMLElement>('.dp-tab-name span')!;
                return { name: name.textContent, width: tab.getBoundingClientRect().width, whole: name.scrollWidth <= name.clientWidth + 1 };
            });
            return { scrolls: row.scrollWidth > row.clientWidth + 1, tabs };
        });
        expect(layout.scrolls, 'the tab row scrolls rather than squeezing its tabs').toBe(true);
        for (const tab of layout.tabs) {
            expect(tab.width >= 120 || tab.whole, `tab "${tab.name}" is ${Math.round(tab.width)}px with its name cut`).toBe(true);
        }
        const short = layout.tabs.find((tab) => tab.name === 'a.md')!;
        expect(short.whole && short.width < 120, 'a short name is not padded out').toBe(true);
        await expect.poll(() => pane.locator('.dp-tabs').evaluate((row) => {
            const strip = row.getBoundingClientRect();
            const active = row.querySelector('.dp-tab.active')!.getBoundingClientRect();
            const inView = active.left >= strip.left - 1 && active.right <= strip.right + 1;
            return inView ? 'in view' : `tab ${Math.round(active.left)}..${Math.round(active.right)} outside row ${Math.round(strip.left)}..${Math.round(strip.right)}, scrollLeft ${Math.round(row.scrollLeft)} of ${row.scrollWidth - row.clientWidth}`;
        }), { message: 'the open document\'s tab is scrolled into view' }).toBe('in view');
        await shot(page, `document-many-tabs-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

/** A chat with a docked document pane and the Windows window buttons, which sit over the pane. */
async function withPaneUnderControls(page: Page, locale: string, width: number): Promise<Locator> {
    await page.setViewportSize({ width, height: 900 });
    await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
        await withWindowsControls(p);
        await withDocument(p);
        await p.addInitScript(([chat, tabs]) => {
            localStorage.setItem('gaia.documentPane.chats', JSON.stringify([[chat, { tabs, active: tabs[2], open: true, closedByUser: false }]]));
        }, [ANSWER_SESSION, MANY_DOCUMENTS] as const);
    });
    await page.evaluate((w) => document.documentElement.style.setProperty('--titlebar-controls-w', `${w}px`), WINDOW_CONTROLS_W);
    await expect(page.locator('.document-pane.is-docked .dp-tab')).toHaveCount(MANY_DOCUMENTS.length);
    await nextFrames(page);
    return page.locator('.task-header');
}

const titleIsWhole = (header: Locator) => header.locator('.task-title > span').evaluate((el) => el.scrollWidth <= el.clientWidth + 1);

async function expectWindowsHeader(page: Page): Promise<void> {
    const actions = page.locator('.task-header-right');
    await expect(actions.locator('.sp-toggle')).toBeInViewport({ ratio: 1 });
    await nextFrames(page);
    const right = await actions.locator('button:visible').evaluateAll((buttons) =>
        Math.max(...buttons.map((b) => b.getBoundingClientRect().right)));
    expect(Math.round(right)).toBe(page.viewportSize()!.width - WINDOW_CONTROLS_W - 12);
}

test('Windows chat actions stop at the window controls and leave the model name whole', async ({ page }) => {
    await page.setViewportSize({ width: 1100, height: 640 });
    await open(page, `#${ANSWER_SESSION}`, 'en', async (p) => {
        await withWindowsControls(p);
        await withPanelOpen(p);
        await withMeasuredContext(p);
        await withCloudSpending(p);
    });
    await page.evaluate((w) => document.documentElement.style.setProperty('--titlebar-controls-w', `${w}px`), WINDOW_CONTROLS_W);
    await expect(page.locator('.session-panel.is-docked')).toBeVisible();
    for (const width of [1100, 820, 1440]) {
        await page.setViewportSize({ width, height: 640 });
        await expectWindowsHeader(page);
        const model = modeChip(page).locator('.composer-chip-detail.is-model');
        await expect(model).toContainText(/deepseek/i);
        await expect(model).toBeInViewport({ ratio: 1 });
        await expect(page.locator('.spend-meter')).toBeInViewport({ ratio: 1 });
        await expect(page.locator('.context-meter-label')).toBeInViewport({ ratio: 1 });
        expect(await model.evaluate((el) => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
        expect(await composerOverlaps(page)).toEqual([]);
        await shot(page, `windows-chat-controls-${width}`);
    }
});

for (const buttons of [5, 8]) {
    test(`a short chat title leaves room to type beside ${buttons} Windows chat actions`, async ({ page }) => {
        await page.setViewportSize({ width: 1440, height: 800 });
        await open(page, `#${ANSWER_SESSION}`, 'en', async (p) => {
            await withWindowsControls(p);
            if (buttons === 8) {
                await withFakeTerminal(p);
                await withBrowserPane(p);
                await withDocument(p);
            }
            const sessions = SESSIONS.map((s) => s.id === ANSWER_SESSION ? { ...s, title: 'Q3' } : s);
            await p.route((url) => url.pathname === '/api/sessions', (route) => route.fulfill({ json: { sessions, total: sessions.length } }));
            await p.addInitScript(() => localStorage.setItem('gaia-chat-sidebar-width', '420'));
        });
        await page.evaluate((w) => document.documentElement.style.setProperty('--titlebar-controls-w', `${w}px`), WINDOW_CONTROLS_W);
        if (buttons === 8) {
            await expect(page.locator('.browser-pane')).toBeVisible();
            await page.locator('.bp-toggle').click();
            await expect(page.locator('.browser-pane')).toHaveCount(0);
        }
        await expect(page.locator('.task-header-right button:visible')).toHaveCount(buttons);
        await page.locator('.task-title').click();
        const editor = page.locator('.title-edit');
        await expect(editor).toHaveValue('Q3');
        // Five icons at 820px or eight at 922px leave only 58px before More opens.
        for (const width of buttons === 8 ? [922, 820] : [820]) {
            await page.setViewportSize({ width, height: 640 });
            await expect(page.locator('.sb')).toHaveCSS('width', '420px');
            await expect(editor).toBeFocused();
            await expect(page.getByRole('button', { name: 'More for this chat' })).toBeVisible();
            await expectWindowsHeader(page);
            expect(await editor.evaluate((el) => el.clientWidth)).toBeGreaterThanOrEqual(120);
            await shot(page, `windows-chat-rename-${buttons}-${width}`);
        }
        await page.setViewportSize({ width: 533, height: 520 });
        await expect(editor).toBeFocused();
        await expectWindowsHeader(page);
        expect(await editor.evaluate((el) => el.clientWidth)).toBeGreaterThanOrEqual(120);
        await page.setViewportSize({ width: 820, height: 640 });
        await editor.fill('Q3 planning and follow-up notes for next year and the next fiscal quarter');
        await page.setViewportSize({ width: 1440, height: 800 });
        await expect(page.locator('.task-header-right button:visible')).toHaveCount(buttons);
        await expectWindowsHeader(page);
        await expect(editor).toBeFocused();
        await page.keyboard.press('Escape');
        await expect(page.locator('.task-title')).toContainText('Q3');
        await expectWindowsHeader(page);
        await page.setViewportSize({ width: 1440, height: 800 });
        await expect(page.getByRole('button', { name: 'Export chat', exact: true })).toBeVisible();
        await expectWindowsHeader(page);
    });
}

test('beside a docked pane the chat title is whole and every header control stays in view', async ({ page }) => {
    const header = await withPaneUnderControls(page, 'en', 1400);
    expect(await titleIsWhole(header)).toBe(true);
    // The window buttons are over the pane, so the chat's own row runs to its end.
    expect(await header.evaluate((el) => parseFloat(getComputedStyle(el).paddingRight))).toBeLessThan(20);
    for (const name of ['Resource usage', 'Turn on private chat', 'Browse files on this PC', 'Export chat', 'Hide document']) {
        await expect(header.getByRole('button', { name, exact: true })).toBeVisible();
    }
    await expect(header.getByRole('button', { name: 'More for this chat' })).toHaveCount(0);
});

for (const [locale, more, browse, save, usage] of [
    ['en', 'More for this chat', 'Browse files on this PC', 'Export as Markdown', 'Resource usage'],
    ['ar', 'المزيد لهذه المحادثة', 'تصفح الملفات على هذا الجهاز', 'تصدير بصيغة Markdown', 'استخدام الموارد'],
] as const) {
    test(`a header too narrow for the title names Browse and Export in a menu, never Resource usage (${locale})`, async ({ page }) => {
        const header = await withPaneUnderControls(page, locale, 1130);
        await expect(header.getByRole('button', { name: usage })).toBeVisible();
        const button = header.getByRole('button', { name: more });
        await button.focus();
        await page.keyboard.press('Enter');
        const menu = page.getByRole('dialog', { name: more });
        await expect(menu.getByRole('button', { name: browse })).toBeFocused();
        await expect(menu.getByRole('button', { name: save })).toBeVisible();
        expect(await audit(page)).toEqual([]);
        await page.keyboard.press('Escape');
        await expect(button).toBeFocused();
        // Widened, both come back to the row.
        await page.setViewportSize({ width: 1500, height: 900 });
        await expect(button).toHaveCount(0);
        await expect(header.getByRole('button', { name: browse })).toBeVisible();
    });
}

for (const locale of ['en', 'de', 'ar'] as const) {
    for (const isPrivate of [false, true]) {
        test(`on a phone the header's buttons stay in the window with a document open (${locale}, ${isPrivate ? 'private' : 'not private'})`, async ({ page }) => {
            await page.setViewportSize({ width: 360, height: 780 });
            await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
                await withDocument(p);
                await p.route('**/api/sessions?*', async (route) => {
                    const body = await (await route.fetch().catch(() => null))?.json().catch(() => null) ?? { sessions: SESSIONS, total: SESSIONS.length };
                    await route.fulfill({ json: { ...body, sessions: SESSIONS.map((s) => ({ ...s, private: isPrivate })) } });
                });
            });
            const header = page.locator('.task-header');
            await expect(header.locator('.task-header-private')).toHaveCount(1);
            if (isPrivate) await expect(header.locator('.task-header-private[data-private="true"]')).toBeVisible();
            // The document's own button joins the row late, and the row is fitted again after it.
            await expect(header.locator('.task-header-right button:visible')).toHaveCount(6);
            await expect.poll(() => header.locator('.task-header-right button').evaluateAll((els) => els.filter((el) => {
                const r = el.getBoundingClientRect();
                return r.left < 0 || r.right > innerWidth;
            }).map((el) => el.getAttribute('aria-label')))).toEqual([]);
        });
    }
}

for (const locale of ['en', 'ar'] as const) {
    for (const [width, pane] of [[390, false], [900, false], [1000, false], [1200, false], [900, true], [1000, true]] as const) {
        test(`chat buttons with aria-haspopup open clear of the sidebar${pane ? ' and browser pane' : ''} (${locale}, ${width}px)`, async ({ page }) => {
            await page.setViewportSize({ width, height: 640 });
            await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
                await RUN_MODE_STATES[0].before(p);
                if (pane) await withBrowserPane(p, 1, 360);
            });
            if (pane) {
                await expect(page.locator('.browser-pane')).toBeVisible();
                await expect.poll(() => page.locator('.main-content').evaluate((el) => el.clientWidth)).toBeLessThan(440);
            }
            await expect(page.locator('.run-mode-chip-wrap')).toBeVisible();
            const covered: string[] = [];
            const buttons = page.locator('.main-content button[aria-haspopup]:visible');
            const count = await buttons.count();
            expect(count).toBeGreaterThanOrEqual(3);
            for (let n = 0; n < count; n++) {
                await buttons.nth(n).click();
                const menu = page.locator('.popover').first();
                await expect(menu).toBeVisible();
                // The model menu is at its widest once its list is in.
                const isModel = await menu.evaluate((el) => el.matches('.model-menu'));
                if (isModel) {
                    if (!await menu.locator('.run-mode-models').count()) await menu.locator('.run-mode-expand').first().click();
                    await expect(menu.locator('.run-mode-models').first()).toBeVisible();
                }
                await menu.evaluate((el) => Promise.all(el.getAnimations().filter((a) => a.timeline === document.timeline).map((a) => a.finished)));
                await nextFrames(page);
                if (isModel && pane) {
                    // Check the contents too. A translated support tag could cover the info button
                    // and the ends of model names could disappear even when the menu itself fit.
                    const rows = menu.locator('.run-mode-models .popover-item');
                    await expect(rows.locator('.mc-chip').first()).toBeVisible();
                    const spills = await rows.locator('.mc-chip, .popover-item-title.is-model').evaluateAll((els) =>
                        els.filter((el) => {
                            const button = el.closest('.popover-item')!.getBoundingClientRect();
                            const r = el.getBoundingClientRect();
                            return r.left < button.left - 1 || r.right > button.right + 1 || el.scrollWidth > el.clientWidth + 1;
                        }).map((el) => el.textContent));
                    expect(spills).toEqual([]);
                }
                if (width === 390) {
                    await expectMenuAboveSidebarButton(menu);
                    if (await menu.evaluate((el) => el.matches('.add-menu'))) {
                        await shot(page, `add-menu-existing-chat-390-${locale}`);
                    }
                }
                if (width === 1000 && isModel) {
                    await shot(page, `model-menu-${locale}-${pane ? 'with-browser' : 'chat'}`);
                }
                covered.push(...await menu.evaluate((el) => {
                    const r = el.getBoundingClientRect();
                    const points = [r.left + 8, (r.left + r.right) / 2, r.right - 8].flatMap((x) => [r.top + 8, (r.top + r.bottom) / 2, r.bottom - 8].map((y) => [x, y]));
                    return points.filter(([x, y]) => !el.contains(document.elementFromPoint(x, y)))
                        .map(([x, y]) => `${el.getAttribute('aria-label')} is covered at ${Math.round(x)},${Math.round(y)}`);
                }));
                await page.keyboard.press('Escape');
                await expect(menu).toHaveCount(0);
            }
            expect(covered).toEqual([]);
        });
    }
}

test('the Add menu and sidebar button share the corner of a new chat', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 640 });
    await open(page, '', 'en');
    await page.locator('.composer-add').click();
    const menu = page.locator('.add-menu');
    await expect(menu).toBeVisible();
    await nextFrames(page);
    await expectMenuAboveSidebarButton(menu);
    await shot(page, 'add-menu-new-chat-390');
});

test('an open menu stays in the window when the message box grows', async ({ page }) => {
    await page.setViewportSize({ width: 760, height: 560 });
    await open(page, '', 'en');
    await page.locator('.composer-add').click();
    const menu = page.locator('.add-menu');
    await expect(menu).toBeVisible();
    await page.getByLabel('Message', { exact: true }).fill('A long line that wraps. '.repeat(24));
    await expect(menu).toBeVisible();
    await expect.poll(() => menu.evaluate((el) => {
        const box = el.getBoundingClientRect();
        return box.top >= 0 && box.bottom <= window.innerHeight;
    })).toBe(true);
});

for (const locale of ['en', 'ar'] as const) {
    test(`document tabs show no scrollbar, fade where more tabs wait, and move with the wheel (${locale})`, async ({ page }) => {
        await withPaneUnderControls(page, locale, 1400);
        const row = page.locator('.dp-tabs');
        await expect(row).toHaveCSS('scrollbar-width', 'none');
        const fades = () => row.evaluate((el) => {
            const style = getComputedStyle(el);
            return [style.getPropertyValue('--tabs-fade-left'), style.getPropertyValue('--tabs-fade-right')].map((v) => Math.round(parseFloat(v)));
        });
        await row.evaluate((el) => { el.scrollLeft = 0; });
        await expect.poll(fades).toEqual(locale === 'ar' ? [32, 0] : [0, 32]);
        await row.hover();
        await page.mouse.wheel(0, 5000);
        await expect.poll(fades).toEqual(locale === 'ar' ? [0, 32] : [32, 0]);
    });
}

/** Rows of a settings card that draw a box of their own inside it. */
const boxesInBoxes = (page: Page, rows: string): Promise<string[]> =>
    page.locator(rows).evaluateAll((els) => els.filter((el) => {
        const s = getComputedStyle(el);
        return ['Top', 'Bottom', 'Left', 'Right'].filter((side) => parseFloat(s.getPropertyValue(`border-${side.toLowerCase()}-width`)) > 0).length > 1;
    }).map((el) => el.textContent ?? ''));

test('rows inside a settings card are told apart by a line, not a box each', async ({ page }) => {
    await open(page, '', 'en', async (p) => { await withSettingsPanes(p); await withConnectors(p); });
    await page.locator('.sb').getByRole('button', { name: 'Settings', exact: true }).click();
    const dialog = page.getByRole('dialog');
    await dialog.getByRole('button', { name: 'Advanced', exact: true }).click();
    await expect(page.locator('.status-row').first()).toBeVisible();
    expect(await boxesInBoxes(page, '.settings-card .status-row')).toEqual([]);
    await dialog.getByRole('button', { name: 'Connectors', exact: true }).click();
    await expect(page.locator('.connector-tile').first()).toBeVisible();
    expect(await boxesInBoxes(page, '.connector-tile')).toEqual([]);
});

test('a document that is gone says so and offers the folder', async ({ page }) => {
    await open(page, `#${ANSWER_SESSION}`, 'en', async (p) => { await withDocument(p, { refusal: 'gone' }); });
    await page.locator('.doc-card').click();
    const pane = page.locator('.document-pane.is-docked');
    await expect(pane.getByRole('alert')).toContainText('no longer on disk');
    await expect(pane.getByRole('button', { name: 'Try again' })).toBeVisible();
    expect(await audit(page)).toEqual([]);
});

/** The desktop app's browser pane, open beside ANSWER_SESSION on *tabs* example tabs, at *width* when given. */
async function withBrowserPane(page: Page, tabs = 1, width?: number, acting = false): Promise<void> {
    await page.addInitScript(([chat, count, wide, agentActing]) => {
        localStorage.setItem('gaia.browserPane.openChats', JSON.stringify([chat]));
        if (wide) localStorage.setItem('gaia.browserPane.width', String(wide));
        const list = Array.from({ length: count as number }, (_, i) => ({
            id: `tab-${i + 1}`, url: 'https://example.com/', title: `Example Domain ${i + 1}`, loading: false,
            canGoBack: true, canGoForward: false, devToolsOpen: false, notice: null, openedBy: null,
            agentBusy: false, agentActing, control: 'shared', pauseReason: null, viewport: null, dialog: null,
        }));
        const state = { chat, visible: true, occluded: false, tabs: list, activeTabId: 'tab-1', recent: [], picking: false, devServers: [] };
        const done = () => Promise.resolve();
        const none = () => () => {};
        Object.assign(window, {
            gaiaBrowserPane: {
                getState: () => Promise.resolve(state), onState: none, onCommand: none, onPicked: none,
                setBounds: () => {}, setView: () => {}, claimDraft: () => {}, forgetChat: () => {},
                setOccluded: () => Promise.resolve(null), openTab: () => Promise.resolve('tab-2'),
                closeTab: done, selectTab: done, navigate: done, history: done, toggleDevTools: done,
                clearBrowsingData: done, listSignedInSites: () => Promise.resolve([]), signOutSite: () => Promise.resolve([]), openExternal: done, setControl: done, setViewport: done,
                togglePicking: done, stopDevServer: done,
            },
        });
    }, [ANSWER_SESSION, tabs, width ?? 0, acting] as const);
}

for (const [tabs, width] of [[1, undefined], [6, 360]] as const) test(`the browser pane keeps its address field wide and its buttons clear of the window controls (${tabs} tab${tabs > 1 ? 's' : ''})`, async ({ page }) => {
    await open(page, `#${ANSWER_SESSION}`, 'en', async (p) => {
        await withWindowsControls(p);
        await withBrowserPane(p, tabs, width);
    });
    await page.evaluate((w) => document.documentElement.style.setProperty('--titlebar-controls-w', `${w}px`), WINDOW_CONTROLS_W);
    const address = page.getByRole('textbox', { name: 'Address' });
    await expect(address).toHaveValue('https://example.com/');
    const controls = { left: (page.viewportSize()?.width ?? 1440) - WINDOW_CONTROLS_W, bottom: 48 };
    const boxes = await page.locator('.bp-toolbar').evaluate((el) =>
        [...el.querySelectorAll('button, input')].flatMap((n) => {
            const box = n.getBoundingClientRect();
            // A tab scrolled out of the tab row is clipped there; only its visible part counts.
            const row = n.closest('.bp-tabs')?.getBoundingClientRect();
            if (row && box.left >= row.right) return [];
            const right = row ? Math.min(box.right, row.right) : box.right;
            return [{ name: n.getAttribute('aria-label') ?? n.textContent, right, top: box.top }];
        }),
    );
    for (const box of boxes) {
        expect(box.right > controls.left && box.top < controls.bottom, JSON.stringify(box)).toBe(false);
    }
    expect((await address.boundingBox())?.width ?? 0).toBeGreaterThan(width ? 50 : 200);
    await page.locator('.bp-toolbar').screenshot({ path: test.info().outputPath(`browser-pane-toolbar-${tabs}-tabs-en.png`) });
});

// The desktop shell keeps `agentActing` up for ten seconds, to cover the model's thinking between two steps.
for (const theme of ['light', 'dark'] as const) {
    test(`the browser pane stops saying GAIA is using it when the answer is done (${theme})`, async ({ page }, info) => {
        let running = true;
        let finish = () => {};
        const over = new Promise<void>((done) => { finish = done; });
        await open(page, `#${ANSWER_SESSION}`, 'en', async (p) => {
            await p.route('**/api/chat/active', (route) => route.fulfill({ json: { session_ids: running ? [ANSWER_SESSION] : [], queued: [], awaiting_user: {} } }));
            // The answer's stream stays open for as long as GAIA works.
            await p.route('**/api/chat/attach**', async (route) => {
                await over;
                await route.fulfill({ status: 200, contentType: 'text/event-stream', body: '' });
            });
            await withBrowserPane(p, 1, undefined, true);
        }, theme);
        const strip = page.locator('.bp-agent-strip');
        await expect(strip).toContainText('GAIA is using this tab');
        await page.locator('.browser-pane').screenshot({ path: info.outputPath(`browser-pane-working-${theme}.png`) });
        running = false;
        finish();
        await expect(strip).toHaveCount(0, { timeout: 15_000 });
        await page.locator('.browser-pane').screenshot({ path: info.outputPath(`browser-pane-finished-${theme}.png`) });
    });
}

const SHELL_ANSWER = {
    messages: [MESSAGES.messages[0], {
        ...MESSAGES.messages[1],
        agent_steps: [{
            id: 1, type: 'tool', label: 'Using tool', tool: 'run_shell', detail: 'git status --short', result: 'Ran command', active: false, success: true, latencyMs: 210,
            commandOutput: { command: 'git status --short', stdout: ' M src/app.ts\n?? notes.md', stderr: '', returnCode: 0, cwd: 'C:\\Users\\me\\gaia', durationSeconds: 0.2 },
        }],
    }],
    total: 2,
};

for (const locale of ['en', 'ar']) {
    // The command and its output once mirrored in an Arabic window.
    test(`a terminal box reads left to right, its labels in the UI language (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, (p) => p.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) => route.fulfill({ json: SHELL_ANSWER })));
        const answer = page.locator('.msg-assistant').last();
        await answer.locator('.flow-tool-header').click();
        const box = answer.locator('.cmd-output');
        await expect(answer.locator('.flow-io-in')).toHaveCSS('direction', 'ltr');
        await expect(box.locator('.cmd-stdout')).toHaveCSS('direction', 'ltr');
        await expect(answer.locator('.flow-details-toggle')).toHaveCSS('direction', locale === 'ar' ? 'rtl' : 'ltr');
        await shot(page, `terminal-box-${locale}`);
        expect(await audit(page)).toEqual([]);
        expect(await forcedLeftToRight(page, '.cmd-output')).toEqual([]);
    });

    // The session panel's switch once stuck on "Starting…" after a failed start.
    test(`Phone access falls back to Off when mobile access fails to start (${locale})`, async ({ page }) => {
        await withPanelOpen(page);
        await open(page, `#${ANSWER_SESSION}`, locale, (p) => p.route('**/api/tunnel/start', (route) => route.fulfill({
            json: { active: false, url: null, token: null, startedAt: null, publicIp: null, error: 'ngrok could not start: authentication failed (ERR_NGROK_4018).' },
        })));
        const phone = page.getByRole('switch', { name: locale === 'ar' ? 'الوصول من الهاتف' : 'Phone access' });
        await phone.click();
        await expect(page.locator('.mobile-modal .tunnel-error')).toBeVisible();
        await shot(page, `phone-access-failed-dialog-${locale}`);
        await page.locator('.mobile-modal .btn-icon').click();
        await expect(phone).toBeEnabled();
        await expect(phone).not.toBeChecked();
        await expect(page.locator('.session-panel')).not.toContainText(locale === 'ar' ? 'جارٍ التشغيل' : 'Starting');
        await shot(page, `phone-access-failed-${locale}`);
        expect(await audit(page)).toEqual([]);
    });

    // The library's refusal names what to do instead, not only that it can't.
    for (const [file, mime] of [['IMG_2041.heic', 'image/heic'], ['Team call 2026-09-14.mp4', 'video/mp4']] as const) {
        const ext = file.split('.').pop();
        test(`the document library refuses .${ext} and says what to do (${locale})`, async ({ page }) => {
            await open(page, '', locale);
            await page.locator('.sb').getByRole('button', { name: /Documents|المستندات/ }).click();
            await page.locator('.doc-modal input[type="file"]').setInputFiles({ name: file, mimeType: mime, buffer: Buffer.from('x') });
            const toast = page.locator('.upload-error-toast');
            await expect(toast).toBeVisible();
            await expect(toast).toContainText(mime === 'video/mp4' ? (locale === 'ar' ? 'أرفق الفيديو' : 'Attach the video to a chat') : 'PNG');
            // Attaching a video already works, so there is nothing to request.
            await expect(toast.getByRole('link')).toHaveCount(mime === 'video/mp4' ? 0 : 1);
            await shot(page, `documents-refused-${ext}-${locale}`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.upload-error-toast', 'bdi')).toEqual([]);
        });
    }

    // A dismissed warning once came back on the next five-second recheck.
    test(`a dismissed restore warning stays dismissed through a recheck (${locale})`, async ({ page }) => {
        let reads = 0;
        await open(page, '', locale, (p) => p.route((url) => url.pathname === '/api/providers/active', (route) => {
            reads += 1;
            return route.fulfill({ json: {
                provider: 'local', model: 'Gemma-4-E4B-it-GGUF', label: 'Gemma-4-E4B-it-GGUF · local', remote: false, is_default: true,
                restore: { status: 'failed', retry: true, message: "Couldn't restore your last model, Qwen3.6-35B-A3B-GGUF: the model server is still starting." },
            } });
        }));
        const notice = page.locator('.app-notice.is-warning');
        await expect(notice).toBeVisible();
        await shot(page, `restore-warning-${locale}`);
        expect(await audit(page)).toEqual([]);
        await notice.locator('.app-notice-close').click();
        await expect(notice).toHaveCount(0);
        const seen = reads;
        await expect.poll(() => reads, { timeout: 8_000 }).toBeGreaterThan(seen);
        await page.waitForTimeout(300);
        await expect(notice).toHaveCount(0);
        await shot(page, `restore-warning-dismissed-${locale}`);
    });

    test(`a model moved off one its provider is retiring says so (${locale})`, async ({ page }) => {
        await open(page, '', locale, (p) => p.route((url) => url.pathname === '/api/providers/active', (route) =>
            route.fulfill({ json: {
                provider: 'fireworks', model: 'fireworks.deepseek-v4p1-flash-1214', label: 'deepseek-v4p1-flash-1214 · Fireworks AI', remote: true, is_default: false,
                restore: { status: 'restored', message: null, moved_from: 'deepseek-v4p1-flash', moved_to: 'deepseek-v4p1-flash-1214' },
            } })));
        const notice = page.locator('.app-notice').filter({ hasText: 'deepseek-v4p1-flash-1214' });
        await expect(notice).toBeVisible();
        expect(await audit(page)).toEqual([]);
        await shot(page, `retired-model-${locale}`);
        await notice.locator('.app-notice-close').click();
        await expect(notice).toHaveCount(0);
    });

    // A cloud model whose provider was removed once read "Local" everywhere, and "Not downloaded" in Settings.
    for (const known of [true, false]) test(`a cloud model that is gone is never called local (${known ? 'provider known' : 'not found'}, ${locale})`, async ({ page }) => {
        const id = 'venice.deepseek-v4-1-flash';
        const name = known ? 'deepseek-v4-1-flash' : id;
        const lost = known
            ? { reason_code: 'provider_gone', message: 'Venice is gone.', name, provider_name: 'Venice' }
            : { reason_code: 'not_found', message: 'Not found.', name, provider_name: null };
        await open(page, '', locale, async (p) => {
            await p.route((url) => url.pathname === '/api/providers/active', (route) => route.fulfill({ json: {
                provider: 'local', model: id, display_name: name, label: name, remote: known, is_default: false, downloaded: null,
                provider_name: known ? 'Venice' : null, place: known ? 'cloud' : null, inference_remote: known || null, lost,
                restore: { status: 'none', message: null },
            } }));
            await p.route('**/api/run-modes', (route) => {
                const view = runModes('cloud', id) as { active: string | null; modes: Array<{ active: boolean }> };
                if (!known) { view.active = null; for (const mode of view.modes) mode.active = false; }
                return route.fulfill({ json: view });
            });
        });
        const local = translateBare(locale, 'modelStatus.local', {});
        const notice = page.locator('.app-notice.is-warning');
        await expect(notice).toContainText(name);
        await expect(notice.locator('.link-btn')).toHaveCount(2);
        await expect(modeChip(page)).not.toContainText(local);
        await expect(page.locator('.sb-location')).not.toContainText(local);
        await shot(page, `lost-model-${known ? 'known' : 'unknown'}-${locale}`);
        expect(await audit(page)).toEqual([]);
        await notice.locator('.link-btn').last().click();
        await expect(page.locator('.run-mode-card').first()).toBeVisible();
        await expect(page.locator('.run-mode-badge')).toHaveCount(0);
        await shot(page, `lost-model-providers-${known ? 'known' : 'unknown'}-${locale}`);
        await openSection(page.getByRole('dialog'), 'agent');
        const card = page.locator('.model-in-use');
        await expect(card).toContainText(name);
        await expect(card.locator('.model-badge')).toHaveCount(0);
        await expect(card.locator('.model-in-use-actions button')).toHaveCount(2);
        await shot(page, `lost-model-settings-${known ? 'known' : 'unknown'}-${locale}`);
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.model-in-use', 'bdi')).toEqual([]);
    });

    // Beside a side panel, "Pick a model" and the X once dropped to a second row, away from "Reconnect".
    for (const theme of ['light', 'dark'] as const) test(`the lost-model notice keeps its actions together and its X in the corner (${locale}, ${theme})`, async ({ page }) => {
        const provider_name = 'Openrouter';
        const name = 'qwen-test-model';
        await page.setViewportSize({ width: 1400, height: 900 });
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await withPanelOpen(p);
            await p.route((url) => url.pathname === '/api/providers/active', (route) => route.fulfill({ json: {
                provider: 'local', model: `openrouter.${name}`, display_name: name, label: name, remote: true, is_default: false, downloaded: null,
                provider_name, place: 'cloud', inference_remote: true,
                lost: { reason_code: 'provider_gone', message: 'Openrouter is gone.', name, provider_name },
                restore: { status: 'none', message: null },
            } }));
        }, theme);
        const notice = page.locator('.app-notice.is-warning');
        await expect(notice.getByRole('button')).toHaveCount(3);
        for (const width of [1400, 1200, 1000, 900, 800, 390]) {
            await page.setViewportSize({ width, height: 900 });
            await nextFrames(page);
            await shot(page, `lost-model-notice-${width}-${locale}-${theme}`);
            const m = await notice.evaluate((el) => {
                const rtl = getComputedStyle(el).direction === 'rtl';
                const box = el.getBoundingClientRect();
                const [first, second, close] = [...el.querySelectorAll('button')].map((b) => b.getBoundingClientRect());
                return {
                    together: Math.abs(first.top - second.top) < 2
                        || Math.abs(rtl ? first.right - second.right : first.left - second.left) < 2,
                    closeFromTop: close.top - box.top,
                    closeFromEnd: rtl ? close.left - box.left : box.right - close.right,
                    clear: [first, second].every((b) => (rtl ? b.left >= close.right : b.right <= close.left)),
                };
            });
            expect.soft(m.together, `the two actions share a row, or a column when too wide, at ${width}px`).toBe(true);
            expect.soft(m.closeFromTop, `the X is at the top at ${width}px`).toBeLessThan(14);
            expect.soft(m.closeFromEnd, `the X is at the end at ${width}px`).toBeLessThan(16);
            expect.soft(m.clear, `the X is clear of the actions at ${width}px`).toBe(true);
        }
    });

    // A config error has no model to blame; the framing translates, the detail stays (#9189).
    test(`a config-error restore warning renders in the UI language (${locale})`, async ({ page }) => {
        await open(page, '', locale, (p) => p.route((url) => url.pathname === '/api/providers/active', (route) =>
            route.fulfill({ json: {
                provider: 'local', model: 'Gemma-4-E4B-it-GGUF', label: 'Gemma-4-E4B-it-GGUF · local', remote: false, is_default: true,
                restore: {
                    status: 'failed',
                    message: 'Your last model was not restored: config.json is not valid JSON. Pick a model.',
                    model: 'Gemma-4-E4B-it-GGUF',
                    reason: 'config.json is not valid JSON',
                    reason_code: 'config_error',
                    model_id: 'Gemma-4-E4B-it-GGUF',
                },
            } })));
        const notice = page.locator('.app-notice.is-warning');
        await expect(notice).toBeVisible();
        await expect(notice).toContainText(locale === 'ar' ? 'لم تتم استعادة آخر نموذج استخدمته' : 'Your last model was not restored: config.json is not valid JSON. Pick a model.');
        if (locale === 'ar') await expect(notice).toContainText('config.json is not valid JSON');
        expect(await audit(page)).toEqual([]);
        await shot(page, `restore-config-error-${locale}`);
    });
}

const FEEDBACK_DETAILS = { app_version: '0.28.2', os: 'Windows 11 (AMD64)', model: 'Qwen4-35B-A3B-GGUF', harness: 'gaiacpp', surface: 'desktop' };
const FEEDBACK_CHAT = 'Chat: تقرير الربع الثالث\n\n--- user (2026-08-28 10:00:00)\nلخّص ~\\Documents\\report.pdf\n\n--- assistant (2026-08-28 10:00:05)\nThe report covers Q3 revenue.\n(tools used: read_file)';
const FEEDBACK_SYSTEM = 'PC\n- OS: Windows 11 (10.0.26200), AMD64\n- Processor: AMD Ryzen AI Max+ 395, 32 logical cores\n- Memory: 64 GB\n- GPU: AMD Radeon 8060S, 48 GB\n- NPU: yes\n\nGAIA settings (config.json)\n{\n  "default_model": "Qwen4-35B-A3B-GGUF"\n}';

async function withFeedback(page: Page, { status = 200, blocked = null as string | null } = {}): Promise<void> {
    // Like the backend, the preview holds only what was asked for.
    await page.route('**/api/feedback/preview', (route) => {
        const asked = route.request().postDataJSON() as { error: string | null; message: string; leave_out: string[]; include_transcript: boolean; include_logs: boolean; include_system: boolean };
        const payload: Record<string, unknown> = {
            meta: Object.fromEntries(Object.entries(FEEDBACK_DETAILS).filter(([k]) => !asked.leave_out.includes(k))),
        };
        if (asked.message.trim()) payload.message = asked.message.trim();
        if (asked.include_transcript) payload.transcript = FEEDBACK_CHAT;
        if (asked.include_system) payload.system = FEEDBACK_SYSTEM;
        if (asked.error && !asked.include_logs) payload.logs = `Error shown:\n${asked.error}`;
        if (asked.include_logs) payload.logs = 'Error shown:\nModel ran out of context\n\n--- gaia log (gaia.log), last 1 lines\n[2026-08-28 10:00:05] | ERROR | gaia.agent | turn failed';
        return route.fulfill({ json: { destination: 'https://amd-gaia.ai/api/feedback', payload, details: FEEDBACK_DETAILS, blocked, token: asked.message.trim() ? 'preview-token' : null } });
    });
    await page.route('**/api/feedback', (route) => status === 200
        ? route.fulfill({ json: { id: 1234, duplicate: false } })
        : route.fulfill({ status, json: { detail: 'x' } }));
}

for (const locale of ['ar', 'en']) {
    const L = locale === 'ar'
        ? { open: 'إرسال ملاحظات', chat: 'هذه المحادثة', specs: 'مواصفات الجهاز والإعدادات', thanks: 'شكرًا! وصلت ملاحظاتك إلى فريق GAIA.' }
        : { open: 'Send feedback', chat: 'This chat', specs: 'PC specs and settings', thanks: 'Thanks! The GAIA team has your feedback.' };
    const start = async (page: Page, options?: Parameters<typeof withFeedback>[1], theme: 'light' | 'dark' = 'light', before?: (p: Page) => Promise<void>) => {
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => { await withFeedback(p, options); await before?.(p); }, theme);
        const sidebar = page.getByRole('button', { name: /Open sidebar|فتح الشريط الجانبي/ });
        if (await sidebar.isVisible()) await sidebar.click();
        await page.getByRole('button', { name: L.open }).click();
        const dialog = page.getByRole('dialog', { name: L.open });
        await expect(dialog.getByText('GAIA 0.28.2')).toBeVisible();
        return { dialog, text: dialog.locator('textarea'), send: dialog.locator('.feedback-actions .btn-primary') };
    };

    for (const theme of ['light', 'dark'] as const) {
        test(`send feedback with the chat and PC specs shown first (${locale}, ${theme})`, async ({ page }) => {
            const { dialog, text, send } = await start(page, {}, theme);
            await expect(text).toBeFocused();
            await shot(page, `feedback-${locale}-${theme}-empty`);
            expect(await audit(page)).toEqual([]);
            await text.fill(locale === 'ar' ? 'توقفت الإجابة في منتصفها بعد أن أرفقت report.pdf' : 'The answer stopped halfway after I attached report.pdf');
            await dialog.getByRole('button', { name: L.chat }).click();
            await dialog.getByRole('button', { name: L.specs }).click();
            await expect(dialog.locator('.feedback-part')).toHaveCount(2);
            await expect(dialog.locator('.feedback-part').last()).toContainText('AMD Ryzen AI Max+ 395');
            await expect(send).toBeEnabled();
            // Attachments scroll above it; Send never does.
            await expect(send).toBeInViewport({ ratio: 1 });
            await shot(page, `feedback-${locale}-${theme}-attached`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.feedback', 'bdi, pre, textarea')).toEqual([]);
            await send.click();
            await expect(page.getByText(L.thanks)).toBeVisible();
            await expect(page.getByText('#1234')).toBeVisible();
            await shot(page, `feedback-${locale}-${theme}-sent`);
            expect(await audit(page)).toEqual([]);
        });
    }

    for (const [name, options] of [['not-open', { status: 501 }], ['unreachable', { status: 502 }], ['local-only', { blocked: 'local_only' }]] as const) {
        test(`feedback that can't be sent keeps the text and says why (${name}, ${locale})`, async ({ page }) => {
            const { dialog, text, send } = await start(page, options);
            await text.fill('It froze');
            if ('blocked' in options) await expect(send).toBeDisabled();
            else await send.click();
            await expect(dialog.locator('.feedback-problem')).toBeVisible();
            await expect(text).toHaveValue('It froze');
            await shot(page, `feedback-${locale}-${name}`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.feedback', 'bdi, pre, textarea')).toEqual([]);
        });
    }

    test(`a long message at phone width stays inside the screen (${locale})`, async ({ page }) => {
        await page.setViewportSize({ width: 390, height: 844 });
        const { dialog, text, send } = await start(page);
        await text.fill(`${'word '.repeat(900)}${'x'.repeat(700)}`);
        await dialog.getByRole('button', { name: L.chat }).click();
        await expect(dialog.locator('.feedback-part')).toBeVisible();
        await expect(send).toBeDisabled();
        await shot(page, `feedback-${locale}-phone`);
        // The closed sidebar drawer waits off screen on a phone; judge the dialog.
        expect((await audit(page)).filter((p) => /feedback|placeholder|scrolls sideways/.test(p))).toEqual([]);
        const box = (await dialog.boundingBox())!;
        expect(box.x >= 0 && box.x + box.width <= 391 && box.y >= 0 && box.y + box.height <= 845, 'the dialog fits the phone').toBe(true);
        expect(await dialog.evaluate((el) => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
    });

    for (const theme of ['light', 'dark'] as const) {
        test(`feedback with a screenshot and files (${locale}, ${theme})`, async ({ page }) => {
            const { dialog, text, send } = await start(page, {}, theme, async (p) => {
                await withDesktopBridges(p);
                await p.addInitScript(() => {
                    const bridge = window as unknown as { gaiaAPI: Record<string, unknown> };
                    bridge.gaiaAPI.feedback = {
                        captureWindow: async () => {
                            const canvas = document.createElement('canvas');
                            canvas.width = 1200;
                            canvas.height = 750;
                            const ctx = canvas.getContext('2d')!;
                            ctx.fillStyle = '#f4f1ea';
                            ctx.fillRect(0, 0, 1200, 750);
                            ctx.fillStyle = '#c8492c';
                            ctx.fillRect(0, 0, 260, 750);
                            return canvas.toDataURL('image/jpeg', 0.8);
                        },
                    };
                });
            });
            await text.fill('It looks wrong');
            const shotBox = dialog.getByRole('checkbox');
            await expect(shotBox).not.toBeChecked();
            await expect(dialog.locator('.feedback-file')).toHaveCount(0);
            await shotBox.check();
            const picker = dialog.locator('input[type="file"]');
            await picker.setInputFiles('src/assets/gaia-eyes.png');
            await expect(dialog.getByText('gaia-eyes.jpg')).toBeVisible();
            await picker.setInputFiles([
                { name: 'a-very-long-name-for-the-quarterly-report-with-every-region.pdf', mimeType: 'application/pdf', buffer: Buffer.from('%PDF-1.7 x') },
                { name: 'تقرير.csv', mimeType: 'text/csv', buffer: Buffer.from('a,b') },
                { name: 'fifth.txt', mimeType: 'text/plain', buffer: Buffer.from('x') },
            ]);
            await expect(dialog.locator('.feedback-file')).toHaveCount(4);
            await expect(dialog.getByRole('alert')).toContainText('fifth.txt');
            // File names follow their own script, even when the surrounding row reads the other way.
            const names = dialog.locator('.feedback-file-name bdi');
            await expect(names.first()).toHaveCSS('direction', 'ltr');
            await expect(names.last()).toHaveCSS('direction', 'rtl');
            await shot(page, `feedback-${locale}-${theme}-files`);
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, '.feedback', 'bdi, pre, textarea')).toEqual([]);
            await dialog.locator('.feedback-thumb').first().click();
            await expect(dialog.locator('.feedback-large')).toBeVisible();
            await shot(page, `feedback-${locale}-${theme}-enlarged`);
            const sent = page.waitForRequest((r) => r.method() === 'POST' && r.url().endsWith('/api/feedback'));
            await send.click();
            const { files } = (await sent).postDataJSON() as { files: { name: string }[] };
            expect(files.map((f) => f.name).slice(0, 2)).toEqual(['gaia-window.jpg', 'gaia-eyes.jpg']);
        });
    }

    test(`an unexpected error offers feedback clear of the message box (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await withFeedback(p);
            await p.route('**/api/feedback/offer*', (route) => route.fulfill({ json: { enabled: true, blocked: null } }));
        });
        const composer = page.locator('textarea').first();
        await expect(composer).toBeVisible();
        const focused = await page.evaluate(() => document.activeElement?.tagName);
        await page.evaluate(() => window.dispatchEvent(new ErrorEvent('error', { error: new TypeError('x is undefined') })));
        const prompt = page.locator('.feedback-prompt');
        await expect(prompt).toBeVisible();
        expect(await page.evaluate(() => document.activeElement?.tagName)).toBe(focused);
        const [a, b] = [(await prompt.boundingBox())!, (await composer.boundingBox())!];
        expect(a.y + a.height, 'the prompt stays above the message box').toBeLessThanOrEqual(b.y);
        await shot(page, `feedback-${locale}-offer`);
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.feedback-prompt')).toEqual([]);
        await prompt.getByRole('button', { name: L.open }).click();
        const dialog = page.getByRole('dialog');
        await expect(dialog.locator('.feedback-part')).toContainText('x is undefined');
        await shot(page, `feedback-${locale}-offer-opened`);
        expect(await audit(page)).toEqual([]);
    });

    test(`Report this opens a bug report with nothing attached (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => { await withFailureReport(p); await withFeedback(p); });
        await page.getByRole('button', { name: locale === 'ar' ? /الإبلاغ عن هذا/ : 'Report this' }).click();
        const dialog = page.getByRole('dialog');
        await expect(dialog.getByRole('heading', { level: 2 })).toHaveText(locale === 'ar' ? /الإبلاغ عن هذه المشكلة/ : 'Report this problem');
        await expect(dialog.locator('.feedback-kind[aria-pressed="true"]')).toHaveCount(1);
        await expect(dialog.locator('.feedback-part')).toHaveCount(0);
        await expect(dialog.locator('textarea')).toHaveValue('');
        await shot(page, `feedback-${locale}-report`);
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.feedback', 'bdi, pre, textarea')).toEqual([]);
    });
}

// ── Terminal panel (desktop app) ─────────────────────────────────────────

const CLONE_COMMAND = 'git clone https://github.com/amd/gaia.git C:\\Users\\you\\Work\\gaia';

/** An answer that ends in a command to run, plus two blocks that are not one command. */
async function withCommandAnswer(page: Page): Promise<void> {
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                messages: [
                    { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'Clone the gaia repo into my Work folder', created_at: NOW.toISOString(), rag_sources: null },
                    {
                        id: 2, session_id: ANSWER_SESSION, role: 'assistant', created_at: NOW.toISOString(), rag_sources: null,
                        content: `A script is not one command:\n\n\`\`\`bash\ncd Work\ngit status\n\`\`\`\n\nNeither is code:\n\n\`\`\`python\nprint("hi")\n\`\`\`\n\nRun this yourself:\n\n\`\`\`\n${CLONE_COMMAND}\n\`\`\``,
                    },
                ],
                total: 2,
            },
        }),
    );
}

/**
 * The desktop app's terminal bridge with a scripted shell behind it: it echoes
 * what is typed and, on Enter, prints a result and the end-of-command marker
 * the real prompt hook prints. A command naming `nope` fails with exit 128.
 */
async function withFakeTerminal(page: Page): Promise<void> {
    await page.addInitScript(() => {
        const listeners = new Set<(e: { id: string; data: string }) => void>();
        const emit = (data: string) => listeners.forEach((cb) => cb({ id: 't1', data }));
        const prompt = (code: number) => `\x1b]133;D;${code}\x07PS C:\\Users\\you> `;
        let line = '';
        Object.assign(window, {
            gaiaTerminal: {
                open: async () => {
                    setTimeout(() => emit(prompt(0)), 0);
                    return { id: 't1', shellName: 'PowerShell', cwd: 'C:\\Users\\you', integrated: true };
                },
                write: (_id: string, data: string) => {
                    for (const ch of data) {
                        if (ch === '\r') {
                            const failed = line.includes('nope');
                            emit(failed
                                ? `\r\nfatal: repository 'nope' does not exist\r\n${prompt(128)}`
                                : `\r\nCloning into 'gaia'...\r\nReceiving objects: 100% (48213/48213), done.\r\n${prompt(0)}`);
                            line = '';
                        } else if (ch >= ' ') {
                            line += ch;
                            emit(ch);
                        }
                    }
                },
                resize: () => {},
                close: async () => {},
                onData: (cb: (e: { id: string; data: string }) => void) => { listeners.add(cb); return () => listeners.delete(cb); },
                onExit: () => () => {},
            },
        });
    });
}

const TERMINAL_WORDS = {
    en: { run: 'Run in terminal', offered: /Press Enter to run it/, finished: 'Finished', failed: 'Failed', send: 'Send result to GAIA', ask: 'Ask GAIA about this error', show: 'Show terminal' },
    ar: { run: 'تشغيل في الطرفية', offered: /اضغط Enter لتشغيله/, finished: 'انتهى', failed: 'فشل', send: 'إرسال النتيجة إلى GAIA', ask: 'اسأل GAIA عن هذا الخطأ', show: 'إظهار الطرفية' },
} as const;

for (const locale of ['ar', 'en'] as const) {
    const words = TERMINAL_WORDS[locale];

    test(`a command GAIA shows is typed in the terminal and waits for Enter (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => { await withCommandAnswer(p); await withFakeTerminal(p); });
        await page.route((url) => url.pathname === '/api/files/upload', (route) =>
            route.fulfill({ json: { filename: 't.txt', original_name: 'terminal.txt', url: '/api/files/uploads/t.txt', size: 5, content_type: 'text/plain', is_image: false } }));

        // Only the one-line command gets the button; the script and the Python don't.
        const run = page.locator('.code-run');
        await expect(run).toHaveCount(1);
        await expect(run).toContainText(words.run);
        await expect(page.locator('.terminal-panel')).toHaveCount(0);

        await run.click();
        const panel = page.locator('.terminal-panel');
        await expect(panel.locator('.terminal-status')).toHaveText(words.offered);
        await expect(panel.locator('.xterm-rows')).toContainText('git clone https://github.com/amd/gaia.git');
        // Typed, not run: the shell has printed nothing after the command.
        await expect(panel.locator('.xterm-rows')).not.toContainText('Cloning into');
        await shot(page, `terminal-offered-${locale}`);
        expect(await audit(page)).toEqual([]);

        await page.keyboard.press('Enter');
        await expect(panel.locator('.terminal-status')).toContainText(words.finished);
        await expect(panel.locator('.xterm-rows')).toContainText('Cloning into');
        // The terminal reads left to right in every language.
        await expect(panel.locator('.terminal-screen-slot')).toHaveAttribute('dir', 'ltr');
        await shot(page, `terminal-finished-${locale}`);
        expect(await audit(page)).toEqual([]);

        await panel.getByRole('button', { name: words.send }).click();
        await expect(page.locator('.composer-attachment')).toHaveCount(1);
        await expect(page.locator('.composer-attachment-name')).toHaveText(/^terminal-.*\.txt$/);
        await shot(page, `terminal-sent-${locale}`);
        expect(await audit(page)).toEqual([]);
    });

    test(`a failed terminal command says so and offers to ask GAIA (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => { await withCommandAnswer(p); await withFakeTerminal(p); });
        await page.getByRole('button', { name: words.show }).click();
        const panel = page.locator('.terminal-panel');
        await expect(panel.locator('.xterm-rows')).toContainText('PS C:\\Users\\you>');
        await page.keyboard.type('git clone nope');
        await page.keyboard.press('Enter');
        const status = panel.locator('.terminal-status');
        await expect(status).toContainText(words.failed);
        // The number is wrapped in direction marks.
        await expect(status).toContainText(/exit\D{0,2}128/);
        await expect(status.getByRole('button', { name: words.ask })).toBeVisible();
        await shot(page, `terminal-failed-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

test('a browser tab has no terminal: no header button and no Run on commands', async ({ page }) => {
    await open(page, `#${ANSWER_SESSION}`, 'en', withCommandAnswer);
    await expect(page.locator('.code-copy').first()).toBeVisible();
    await expect(page.locator('.code-run')).toHaveCount(0);
    await expect(page.locator('.terminal-toggle')).toHaveCount(0);
    await page.keyboard.press('Control+`');
    await expect(page.locator('.terminal-panel')).toHaveCount(0);
});

// ── GAIA's own commands in the terminal (Phase 2, off unless switched on) ──

/**
 * The desktop app's side of GAIA's commands, scripted: `window.__gaiaRuns.start(...)`
 * and friends play the events the desktop app sends while it runs one. Records
 * what the window asked of it (the switch, closes, keystrokes, resizes).
 */
async function withGaiaRuns(page: Page, { enabled = true, existing = [] as unknown[] } = {}): Promise<void> {
    await withFakeTerminal(page);
    await page.addInitScript(({ on, runs, shown }) => {
        if (on) window.localStorage.setItem('gaia.terminal.agentRuns', '1');
        const bridge = (window as unknown as { gaiaTerminal: Record<string, unknown> }).gaiaTerminal;
        const data = new Set<(e: { id: string; data: string }) => void>();
        const agent = new Set<(e: unknown) => void>();
        const userData = bridge.onData as (cb: (e: { id: string; data: string }) => void) => () => void;
        const userWrite = bridge.write as (id: string, d: string) => void;
        const userClose = bridge.close as (id: string) => Promise<void>;
        const record = { switched: [] as boolean[], closed: [] as string[], typed: [] as string[], resized: [] as unknown[] };
        Object.assign(window, {
            __gaiaRuns: {
                record,
                start: (id: string, display: string, sessionId = shown) => agent.forEach((cb) => cb({ kind: 'start', id, sessionId, display })),
                print: (id: string, text: string) => data.forEach((cb) => cb({ id, data: text })),
                end: (id: string, exitCode: number | null, stopped = false) => agent.forEach((cb) => cb({ kind: 'end', id, exitCode, stopped })),
                reveal: (id: string, sessionId = shown) => agent.forEach((cb) => cb({ kind: 'reveal', id, sessionId })),
            },
        });
        Object.assign(bridge, {
            onData: (cb: (e: { id: string; data: string }) => void) => { data.add(cb); const off = userData(cb); return () => { data.delete(cb); off(); }; },
            onAgent: (cb: (e: unknown) => void) => { agent.add(cb); return () => agent.delete(cb); },
            agentRuns: async (enabled: boolean) => { record.switched.push(enabled); return runs; },
            write: (id: string, d: string) => { if (id.startsWith('g')) record.typed.push(d); else userWrite(id, d); },
            resize: (id: string, cols: number, rows: number) => { if (id.startsWith('g')) record.resized.push([cols, rows]); },
            close: async (id: string) => {
                if (!id.startsWith('g')) return userClose(id);
                record.closed.push(id);
                // The desktop app stops it and says so.
                agent.forEach((cb) => cb({ kind: 'end', id, exitCode: null, stopped: true }));
                return undefined;
            },
        });
    }, { on: enabled, runs: existing, shown: ANSWER_SESSION });
}

type GaiaRunsRecord = { switched: boolean[]; closed: string[]; typed: string[]; resized: unknown[] };
const gaiaRuns = (page: Page, fn: string, ...args: unknown[]) =>
    page.evaluate(([name, rest]) => {
        const runs = (window as unknown as { __gaiaRuns: Record<string, (...a: unknown[]) => void> }).__gaiaRuns;
        runs[name as string](...(rest as unknown[]));
    }, [fn, args] as const);
const gaiaRecord = (page: Page) =>
    page.evaluate(() => (window as unknown as { __gaiaRuns: { record: GaiaRunsRecord } }).__gaiaRuns.record);

const GAIA_WORDS = {
    en: { show: /^Show terminal/, finished: 'Finished', failed: 'Failed', running: /GAIA is running this/, stop: 'Stop', stopped: 'Stopped' },
    ar: { show: /^إظهار الطرفية/, finished: 'انتهى', failed: 'فشل', running: /GAIA يشغّل هذا الأمر/, stop: 'إيقاف', stopped: 'تم الإيقاف' },
} as const;

for (const locale of ['ar', 'en'] as const) {
    const words = GAIA_WORDS[locale];

    test(`GAIA's command shows in its own tab, live, and how it ended (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, (p) => withGaiaRuns(p));
        await expect.poll(async () => (await gaiaRecord(page)).switched).toEqual([true]);
        await gaiaRuns(page, 'start', 'g1', 'git clone https://github.com/amd/gaia.git');
        await gaiaRuns(page, 'print', 'g1', "Cloning into 'gaia'...\r\nReceiving objects:  62% (29892/48213)\r\n");

        // Quiet by default: the panel did not open itself, but the header says a command runs.
        await expect(page.locator('.terminal-panel')).toHaveCount(0);
        await expect(page.locator('.terminal-toggle')).toHaveClass(/is-running/);
        await page.getByRole('button', { name: words.show }).click();
        const panel = page.locator('.terminal-panel');
        await expect(panel.getByRole('tab', { name: 'GAIA' })).toBeVisible();
        await expect(panel.locator('.xterm-rows')).toContainText('$ git clone https://github.com/amd/gaia.git');
        await expect(panel.locator('.xterm-rows')).toContainText('Receiving objects:  62%');
        await expect(panel.locator('.terminal-status')).toContainText(words.running);
        // The status names the command: the command's own screen clear scrolls the tab's label away.
        await expect(panel.locator('.terminal-status-command')).toHaveText('git clone https://github.com/amd/gaia.git');
        await shot(page, `terminal-gaia-running-${locale}`);
        expect(await audit(page)).toEqual([]);

        await gaiaRuns(page, 'print', 'g1', 'Receiving objects: 100% (48213/48213), done.\r\n');
        await gaiaRuns(page, 'end', 'g1', 0);
        await expect(panel.locator('.terminal-status')).toContainText(words.finished);
        await expect(page.locator('.terminal-toggle')).not.toHaveClass(/is-running/);
        // GAIA already has the result: nothing to send.
        await expect(panel.locator('.terminal-send')).toHaveCount(0);
        await shot(page, `terminal-gaia-ran-${locale}`);
        expect(await audit(page)).toEqual([]);

        // The next command reuses the same tab, below the last one.
        await gaiaRuns(page, 'start', 'g2', 'git status');
        await gaiaRuns(page, 'print', 'g2', 'fatal: not a git repository\r\n');
        await gaiaRuns(page, 'end', 'g2', 128);
        await expect(panel.getByRole('tab')).toHaveCount(1);
        await expect(panel.locator('.terminal-status')).toContainText(words.failed);
        await expect(panel.locator('.terminal-status')).toContainText(/exit\D{0,2}128/);
        await expect(panel.locator('.terminal-status-command')).toHaveText('git status');
        await expect(panel.locator('.xterm-rows')).toContainText('Receiving objects: 100%');

        // A long command is cut, fading out, inside the status bar.
        const long = `python -m pytest ${'tests/unit/test_shell_terminal_runs.py::test_case_with_a_long_name '.repeat(6)}-x`;
        await gaiaRuns(page, 'start', 'g3', long);
        const command = panel.locator('.terminal-status-command');
        await expect(command).toHaveAttribute('title', long);
        const fits = await command.evaluate((el) => {
            const bar = el.closest('.terminal-status')!.getBoundingClientRect();
            const box = el.getBoundingClientRect();
            return box.left >= bar.left - 0.5 && box.right <= bar.right + 0.5 && el.scrollWidth > el.clientWidth;
        });
        expect(fits).toBe(true);
        await shot(page, `terminal-gaia-long-command-${locale}`);
        expect(await audit(page)).toEqual([]);
    });

    test(`the user can stop GAIA's command from its tab (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, (p) => withGaiaRuns(p));
        await expect.poll(async () => (await gaiaRecord(page)).switched).toEqual([true]);
        await gaiaRuns(page, 'start', 'g1', 'npm run dev');
        await page.locator('.terminal-toggle').click();
        const status = page.locator('.terminal-panel .terminal-status');
        await status.getByRole('button', { name: words.stop }).click();
        await expect(status).toContainText(words.stopped);
        expect((await gaiaRecord(page)).closed).toEqual(['g1']);
    });
}

test("a command waiting for a password opens the terminal on GAIA's tab, ready to type", async ({ page }) => {
    await open(page, `#${ANSWER_SESSION}`, 'en', (p) => withGaiaRuns(p));
    await expect.poll(async () => (await gaiaRecord(page)).switched).toEqual([true]);
    // The user has their own tab open and in front.
    await page.locator('.terminal-toggle').click();
    await expect(page.locator('.terminal-panel .xterm-rows')).toContainText('PS C:\\Users\\you>');
    await page.locator('.terminal-panel .terminal-bar-btn').last().click();
    await expect(page.locator('.terminal-panel')).toHaveCount(0);

    await gaiaRuns(page, 'start', 'g1', 'git clone https://github.com/you/private.git');
    await gaiaRuns(page, 'print', 'g1', "Password for 'https://github.com': ");
    await gaiaRuns(page, 'reveal', 'g1');
    const panel = page.locator('.terminal-panel');
    await expect(panel).toBeVisible();
    await expect(panel.getByRole('tab', { name: 'GAIA' })).toHaveAttribute('aria-selected', 'true');
    // What the user types goes to GAIA's command, not their own shell.
    await expect(panel.locator('.terminal-status')).toContainText('This command is waiting for you');
    await page.keyboard.type('s3cret');
    await expect.poll(async () => (await gaiaRecord(page)).typed.join('')).toBe('s3cret');
    await shot(page, 'terminal-gaia-waiting-for-you-en');
    await page.keyboard.press('Enter');
    await expect(panel.locator('.terminal-status')).toContainText('GAIA is running this');
    await shot(page, 'terminal-gaia-answered-en');
    expect(await audit(page)).toEqual([]);
});

test("each chat's command keeps its own GAIA tab, and one in the background never takes the keyboard", async ({ page }) => {
    await open(page, `#${ANSWER_SESSION}`, 'en', (p) => withGaiaRuns(p));
    await expect.poll(async () => (await gaiaRecord(page)).switched).toEqual([true]);
    // A command left running in another chat, then one in the chat on screen.
    await gaiaRuns(page, 'start', 'g1', 'npm run dev', 'other-chat');
    await gaiaRuns(page, 'print', 'g1', 'ready on :5173\r\n');
    await gaiaRuns(page, 'start', 'g2', 'git status');
    await page.locator('.terminal-toggle').click();
    const panel = page.locator('.terminal-panel');
    await expect(panel.getByRole('tab')).toHaveText(['GAIA 1', 'GAIA 2']);
    // The user is typing a message when the other chat's command asks for a password.
    const composer = page.locator('textarea:not(.xterm-helper-textarea)').first();
    await composer.click();
    await gaiaRuns(page, 'print', 'g1', 'Password: ');
    await gaiaRuns(page, 'reveal', 'g1', 'other-chat');
    await page.keyboard.type('hello');
    await expect(composer).toHaveValue('hello');
    expect((await gaiaRecord(page)).typed).toEqual([]);
    // Its own tab says it waits, and its Stop reaches it; the other chat's command runs on.
    await panel.getByRole('tab', { name: 'GAIA 1' }).click();
    await expect(panel.locator('.terminal-status')).toContainText('waiting for you');
    await expect(panel.locator('.terminal-status-command')).toHaveText('npm run dev');
    await shot(page, 'terminal-gaia-two-chats-en');
    expect(await audit(page)).toEqual([]);
    await panel.locator('.terminal-status').getByRole('button', { name: 'Stop' }).click();
    await expect.poll(async () => (await gaiaRecord(page)).closed).toEqual(['g1']);
    await expect(panel.locator('.terminal-status')).toContainText('Stopped');
    await panel.getByRole('tab', { name: 'GAIA 2' }).click();
    await expect(panel.locator('.terminal-status')).toContainText('GAIA is running this');
});

test.describe('waiting for the terminal bundle', () => {
    // The service worker can serve this chunk before page.route sees it.
    // Hold the real request so the first write happens before the import resolves.
    test.use({ serviceWorkers: 'block' });

    test("what GAIA's command prints while the terminal is still loading is shown", async ({ page }) => {
        let load = () => {};
        const held = new Promise<void>((resolve) => { load = resolve; });
        let asked = false;
        await page.route(/\/assets\/agentRuns-[^/]*\.js$/, async (route) => { asked = true; await held; await route.continue(); });
        await open(page, `#${ANSWER_SESSION}`, 'en', (p) => withGaiaRuns(p));
        await expect.poll(async () => (await gaiaRecord(page)).switched).toEqual([true]);
        await expect.poll(() => asked).toBe(true);
        await gaiaRuns(page, 'start', 'g1', 'git clone https://github.com/amd/gaia.git');
        await gaiaRuns(page, 'print', 'g1', "Cloning into 'gaia'...\r\n");
        load();
        await expect(page.locator('.terminal-toggle')).toHaveClass(/is-running/);
        await gaiaRuns(page, 'print', 'g1', 'Receiving objects:  62% (29892/48213)\r\n');
        await page.locator('.terminal-toggle').click();
        const rows = page.locator('.terminal-panel .xterm-rows');
        await expect(rows).toContainText('Receiving objects:  62%');
        await expect(rows).toContainText("Cloning into 'gaia'...");
    });
});

test('after a reload the GAIA tab shows the command still running, with its screen so far', async ({ page }) => {
    const existing = [{ id: 'g7', sessionId: ANSWER_SESSION, display: 'npm install', running: true, exitCode: null, stopped: false, screen: 'added 12 packages\nresolving…' }];
    await open(page, `#${ANSWER_SESSION}`, 'en', (p) => withGaiaRuns(p, { existing }));
    await expect(page.locator('.terminal-toggle')).toHaveClass(/is-running/);
    await page.locator('.terminal-toggle').click();
    const panel = page.locator('.terminal-panel');
    await expect(panel.locator('.xterm-rows')).toContainText('added 12 packages');
    await gaiaRuns(page, 'print', 'g7', 'added 200 packages\r\n');
    await gaiaRuns(page, 'end', 'g7', 0);
    await expect(panel.locator('.terminal-status')).toContainText('Finished');
});

test("with the switch off the window tells the desktop app so, and shows no GAIA tab", async ({ page }) => {
    await open(page, `#${ANSWER_SESSION}`, 'en', (p) => withGaiaRuns(p, { enabled: false }));
    await expect.poll(async () => (await gaiaRecord(page)).switched).toEqual([false]);
    await expect(page.locator('.terminal-toggle')).not.toHaveClass(/is-running/);
});

/** POST /api/chat/send stays open and exposes `__send` to push events into the turn. */
function holdOpenTurn(): void {
    const real = window.fetch;
    window.fetch = (input, init) => {
        if (!String(input).includes('/chat/send')) return real(input, init);
        const body = new ReadableStream({
            start(controller) {
                (window as unknown as { __send: (e: unknown) => void }).__send = (event) =>
                    controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(event)}\n\n`));
            },
        });
        return Promise.resolve(new Response(body, { headers: { 'Content-Type': 'text/event-stream' } }));
    };
}

const shellCall = (n: number, ok = true) => [
    { type: 'tool_start', tool: 'run_shell_command', detail: `command: gh pr view ${n} --json title`, narration: `Ran command: gh pr view ${n} --json title` },
    { type: 'tool_end', success: ok, result: ok ? `PR ${n}` : 'exit code 1' },
];

/** The window's box, and whether its newest row sits fully inside it. */
const stepsWindowBox = (page: Page) => page.locator('.flow-steps-window').evaluate((win) => {
    const box = win.getBoundingClientRect();
    const last = win.querySelector('.flow-tool:last-child')!.getBoundingClientRect();
    return { height: box.height, overflows: win.scrollHeight > win.clientHeight, faded: win.classList.contains('scrolled'), moreBelow: win.classList.contains('more'), lastInside: last.top >= box.top - 1 && last.bottom <= box.bottom + 1, scrollTop: win.scrollTop };
});

for (const locale of ['en', 'ar']) {
    test(`a long running turn scrolls its steps in a capped window (${locale})`, async ({ page }) => {
        await page.addInitScript(holdOpenTurn);
        await open(page, `#${ANSWER_SESSION}`, locale);
        const send = (events: unknown[]) => page.evaluate((list) => {
            for (const e of list) (window as unknown as { __send: (e: unknown) => void }).__send(e);
        }, events);
        const box = page.getByRole('textbox').first();
        await box.fill('Triage my inbox');
        await box.press('Enter');
        await page.waitForFunction(() => '__send' in window);

        // Three calls: every row in view, nothing faded.
        await send([...shellCall(1), ...shellCall(2), shellCall(3)[0]]);
        const line = page.locator('.agent-activity.active .flow-live-row');
        await expect(line).toHaveAttribute('aria-expanded', 'false');
        await expect(page.locator('.flow-steps-window')).toHaveCount(0);
        await line.click();
        await expect(page.locator('.flow-steps-window .flow-tool')).toHaveCount(3);
        expect(await stepsWindowBox(page)).toMatchObject({ overflows: false, faded: false, lastInside: true });
        await shot(page, `steps-window-3-${locale}`);
        expect(await audit(page)).toEqual([]);

        // Sixty more: the window stays about seven rows tall and shows the newest.
        await send([shellCall(3)[1], ...Array.from({ length: 60 }, (_, i) => shellCall(i + 4)).flat()]);
        await expect(page.locator('.flow-steps-window .flow-tool')).toHaveCount(63);
        await expect.poll(async () => (await stepsWindowBox(page)).lastInside).toBe(true);
        const long = await stepsWindowBox(page);
        expect(long).toMatchObject({ overflows: true, faded: true, moreBelow: false });
        expect(long.height).toBeLessThanOrEqual(220);
        await shot(page, `steps-window-63-${locale}`);
        expect(await audit(page)).toEqual([]);

        // Scrolled up, the reader keeps their place as more calls land.
        await page.locator('.flow-steps-window').hover();
        await page.mouse.wheel(0, -300);
        await expect.poll(async () => (await stepsWindowBox(page)).lastInside).toBe(false);
        const held = (await stepsWindowBox(page)).scrollTop;
        await send(shellCall(64));
        await expect(page.locator('.flow-steps-window .flow-tool')).toHaveCount(64);
        expect((await stepsWindowBox(page)).scrollTop).toBe(held);

        // Back at the bottom, it follows again; a failed call lands in view.
        await page.mouse.wheel(0, 10_000);
        await expect.poll(async () => (await stepsWindowBox(page)).lastInside).toBe(true);
        await send(shellCall(65, false));
        await expect(page.locator('.flow-steps-window .flow-tool')).toHaveCount(65);
        await expect.poll(async () => (await stepsWindowBox(page)).lastInside).toBe(true);
        await shot(page, `steps-window-failed-call-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

const storedShellSteps = (n: number) => Array.from({ length: n }, (_, i) => ({
    id: i + 1, type: 'tool', label: 'Using tool', tool: 'run_shell_command', detail: `command: gh pr view ${i + 1} --json title`,
    narration: `Ran command: gh pr view ${i + 1} --json title`, result: `PR ${i + 1}`, active: false, success: true, timestamp: i + 1,
}));

function withStoredTurn(steps: unknown[], content: string) {
    return (page: Page) => page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                messages: [
                    { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'Triage my inbox', created_at: NOW.toISOString(), rag_sources: null },
                    { id: 2, session_id: ANSWER_SESSION, role: 'assistant', content, created_at: NOW.toISOString(), rag_sources: null, agent_steps: steps },
                ],
                total: 2,
            },
        }));
}

for (const locale of ['en', 'ar']) {
    test(`a finished long turn folds, and opens into the capped window (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withStoredTurn(storedShellSteps(60), 'Your inbox has 4 items that need a reply.'));
        const group = page.locator('.agent-activity.done').first();
        await expect(group).toHaveClass(/folded/);
        await expect(page.locator('.flow-steps-window')).toHaveCount(0);
        await shot(page, `steps-window-folded-${locale}`);
        expect(await audit(page)).toEqual([]);

        await group.locator('.flow-steps-summary').click();
        await expect(page.locator('.flow-steps-window .flow-tool')).toHaveCount(60);
        const opened = await stepsWindowBox(page);
        expect(opened).toMatchObject({ overflows: true, faded: false, moreBelow: true, scrollTop: 0 });
        expect(opened.height).toBeLessThanOrEqual(220);
        await shot(page, `steps-window-expanded-${locale}`);
        expect(await audit(page)).toEqual([]);
    });

    test(`a turn error stays in view below a long run's window (${locale})`, async ({ page }) => {
        const error = { id: 99, type: 'error', label: 'Error', detail: 'The model stopped responding. Send your message again.', active: false, success: false, timestamp: 99 };
        await open(page, `#${ANSWER_SESSION}`, locale, withStoredTurn([...storedShellSteps(30), error], ''));
        const group = page.locator('.agent-activity.done').first();
        await expect(group).toHaveClass(/open/);
        await expect(page.locator('.flow-steps-window .flow-error')).toHaveCount(0);
        await expect(group.locator('.flow-card > .flow-error')).toBeVisible();
        await shot(page, `steps-window-turn-error-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

// ── A turn that kept one memory save and had another refused ──

async function withMixedSaves(page: Page): Promise<void> {
    const save = { type: 'tool', label: 'Using tool', tool: 'remember', active: false, success: true };
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                messages: [
                    { id: 1, session_id: ANSWER_SESSION, role: 'user', content: 'Remember my Wi-Fi password and my flight to Lisbon', created_at: NOW.toISOString(), rag_sources: null },
                    {
                        id: 2, session_id: ANSWER_SESSION, role: 'assistant', created_at: NOW.toISOString(), rag_sources: null,
                        content: 'Saved your flight. I kept the Wi-Fi password out of memory.',
                        agent_steps: [
                            { ...save, id: 1, narration: 'Saving to memory: Wi-Fi password', skipped: true, result: 'skipped: credentials are not stored' },
                            { ...save, id: 2, narration: 'Saving to memory: flight TP 1351 to Lisbon', result: 'stored' },
                        ],
                    },
                ],
                total: 2,
            },
        }),
    );
}

for (const locale of ['en', 'ar'] as const) {
    test(`a turn with a refused and a kept memory save counts the refused one on the save (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withMixedSaves);
        const summary = page.locator('.flow-steps-text').first();
        await expect(summary).toBeVisible();
        await expect(summary).toHaveText(locale === 'en' ? 'Saved 1 thing to memory (1 not saved)' : /\(لم يُحفظ 1\)/);
        await shot(page, `memory-mixed-saves-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

// ── A turn that forgot a short, a long and a sensitive memory ──

const LONG_FORGOTTEN = 'User\'s favourite hiking trails are the Coastal Path, the Ridge Loop, the Old Mill Trail and the…';

const forgetSteps = [
    { narration: 'Deleting from memory: Allergic to shellfish', result: 'Deleted' },
    { narration: `Deleting from memory: ${LONG_FORGOTTEN}`, result: 'Deleted' },
    { narration: 'Deleting from memory: [private]', result: 'Deleted' },
].map((s, i) => ({
    ...s, id: i + 1, type: 'tool', label: 'Using tool', tool: 'forget', detail: `id: mc46ac16e8fd9764${i}`, active: false, success: true, timestamp: i + 1,
}));

for (const locale of ['en', 'ar'] as const) {
    test(`each finished forget names the memory it removed, a sensitive one only as sensitive (${locale})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, locale, withStoredTurn(forgetSteps, 'Done. I forgot those three.'));
        await page.locator('.flow-steps-summary').first().click();
        const rows = page.locator('.flow-tool-label');
        await expect(rows).toHaveCount(3);
        await expect(rows.nth(0)).toContainText('Allergic to shellfish');
        await expect(rows.nth(1)).toContainText('Coastal Path');
        await expect(rows.nth(2)).toContainText(locale === 'en' ? 'Deleted a private memory' : 'حذف ذكرى خاصة');
        await expect(page.locator('.msg-assistant')).not.toContainText('[private]');
        if (locale === 'ar') {
            // The memory is its own left-to-right island, so a long one loses its end, not its start.
            const memory = rows.nth(1).locator('.flow-tool-arg');
            await expect(memory).toHaveCSS('direction', 'ltr');
            expect(await memory.evaluate((el) => el.scrollLeft)).toBe(0);
        }
        await shot(page, `forget-names-memory-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

const MODEL_SERVER_EXPERIMENTAL = {
    reachable: true, error: null, base_url: 'http://127.0.0.1:13305', port: 13305, owner: 'gaia', version: '10.8.0',
    chat_model: null, embedding_model: null, loaded_models: [], embedding_note: null,
    default_backend: 'vulkan',
    available_backends: [
        { name: 'vulkan', state: 'installed', tested: true },
        { name: 'rocm', state: 'installed', tested: false },
        { name: 'cpu', state: 'installed', tested: false },
    ],
    preferred_backend: 'rocm', preferred_backend_tested: false, experimental_backends: true, system_info_error: null,
};

for (const locale of ['ar', 'en']) {
    for (const on of [true, false]) {
        test(`Experimental backends in Settings › Advanced › Model server, ${on ? 'on with untested backends tagged' : 'asking before it turns on'} (${locale})`, async ({ page }) => {
            const info = on ? MODEL_SERVER_EXPERIMENTAL : {
                ...MODEL_SERVER_EXPERIMENTAL, available_backends: MODEL_SERVER_EXPERIMENTAL.available_backends.slice(0, 1),
                preferred_backend: null, preferred_backend_tested: true, experimental_backends: false,
            };
            await open(page, '', locale, (p) => p.route('**/api/system/model-server', (route) => route.fulfill({ json: info })));
            await page.getByRole('button', { name: /Settings/ }).first().click();
            const dialog = page.getByRole('dialog');
            await openSection(dialog, 'advanced');
            await dialog.locator('[data-settings-target="model-server"] > summary').click();
            const toggle = dialog.getByRole('switch', { name: locale === 'en' ? 'Experimental backends' : /Experimental backends/ });
            await toggle.scrollIntoViewIfNeeded();
            if (on) {
                await expect(toggle).toBeChecked();
                await expect(dialog.locator('.model-server-backend .mc-chip.is-untested-backend')).toHaveCount(2);
                await shot(page, `model-server-experimental-on-${locale}`);
            } else {
                await expect(toggle).not.toBeChecked();
                await dialog.locator('.experimental-backends label.setting-row').click();
                await expect(page.getByRole('alertdialog')).toBeVisible();
                await shot(page, `model-server-experimental-confirm-${locale}`);
            }
            expect(await audit(page)).toEqual([]);
            if (locale === 'ar') expect(await untranslated(page, on ? '.experimental-backends, .model-server-backend .mc-chip' : '[role="alertdialog"]')).toEqual([]);
        });
    }
}

/** The send's stream dies after a policy block; the re-attach never answers, so the reconnecting line stays up. */
function dropStreamAfterPolicyBlock(): void {
    const realFetch = window.fetch.bind(window);
    window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
        if (url.includes('/api/chat/attach')) return new Promise<Response>(() => undefined);
        if (!url.includes('/api/chat/send')) return realFetch(input, init);
        const block = {
            type: 'policy_alert', tool: 'run_shell_command', decision: 'BLOCK', reason: 'Shell commands are blocked here.',
            rule_ids: ['no-shell'], policy_version: 'v7', receipt_id: 'rcpt-7',
        };
        const body = new ReadableStream<Uint8Array>({
            start(controller) {
                controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(block)}\n\n`));
                setTimeout(() => controller.error(new TypeError('network error')), 50);
            },
        });
        return new Response(body, { status: 200, headers: { 'content-type': 'text/event-stream' } });
    };
}

for (const locale of ['ar', 'en'] as const) {
    test(`a dropped stream says it is reconnecting, and what waits behind it is worded in the interface language (${locale})`, async ({ page }) => {
        const ar = locale === 'ar';
        await page.addInitScript(dropStreamAfterPolicyBlock);
        await open(page, `#${ANSWER_SESSION}`, locale);
        // The chat header's own labels.
        await expect(page.getByRole('button', { name: ar ? /تصفح الملفات على هذا الجهاز/ : 'Browse files on this PC' })).toBeVisible();
        await expect(page.getByRole('button', { name: ar ? /تصدير المحادثة/ : 'Export chat' })).toBeVisible();
        const box = page.getByRole('textbox').first();
        await box.fill('Summarize the minutes');
        await box.press('Enter');
        await expect(page.locator('.thinking-indicator-text').last()).toContainText(ar ? 'إعادة الاتصال' : 'Reconnecting (attempt 1 of 3)');
        const toast = page.locator('.policy-alert-toast');
        await expect(toast).toContainText(ar ? 'مقيّدة بموجب السياسة' : 'is restricted by policy');
        await expect(toast.getByRole('button')).toContainText(ar ? 'عرض الإيصال' : 'View receipt');
        await box.fill('And the action items');
        await box.press('Enter');
        const waiting = page.locator('.queued-message');
        await expect(waiting).toHaveCount(1);
        await expect(waiting.locator('.queued-message-state')).toContainText(ar ? 'في قائمة الانتظار' : 'Queued. Sends when this reply ends.');
        await expect(waiting.getByRole('button', { name: ar ? /أضِفها إلى هذا الرد/ : 'Add to this reply' })).toBeVisible();
        await expect(page.getByRole('list', { name: ar ? /رسائل تنتظر الإرسال/ : 'Messages waiting to send' })).toBeVisible();
        await shot(page, `reconnecting-queued-${locale}`);
        expect(await audit(page)).toEqual([]);
        if (ar) {
            expect(await untranslated(page, '.thinking-indicator')).toEqual([]);
            expect(await untranslated(page, '.policy-alert-toast')).toEqual([]);
            expect(await untranslated(page, '.queued-messages', '.queued-message-text')).toEqual([]);
        }
        await page.locator('.task-title').click();
        await expect(page.getByRole('textbox', { name: ar ? /عنوان المحادثة/ : 'Chat title' })).toBeVisible();
    });
}

for (const locale of ['en', 'ar'] as const) {
    test(`deleting a chat hides its row and offers Undo, which puts the row back (${locale})`, async ({ page }) => {
        await open(page, '', locale);
        const row = page.locator('.sb-row').filter({ hasText: 'Compare two lease PDFs' });
        await expect(row).toBeVisible();
        await row.hover();
        await row.locator('.sb-row-delete').click();

        await expect(row).toHaveCount(0);
        const toast = page.locator('.sb-delete-toast');
        await expect(toast).toContainText(translateBare(locale, 'sidebar.chatDeleted'));
        await expect(toast.getByRole('button')).toContainText(translateBare(locale, 'docs.undo'));
        await shot(page, `chat-delete-undo-${locale}`);
        expect(await audit(page)).toEqual([]);
        if (locale === 'ar') expect(await untranslated(page, '.sb-delete-toast')).toEqual([]);

        await toast.getByRole('button').click();
        await expect(page.locator('.sb-row').filter({ hasText: 'Compare two lease PDFs' })).toBeVisible();
        await expect(page.locator('.sb-delete-toast')).toHaveCount(0);
    });
}

const STATUS_CHATS = SESSIONS.map((s, i) => ({
    ...s,
    title: ['Plan the autumn trail workday', 'Fix the flaky upload test before the release', 'Weekly report', 'Weekly report', 'Order cedar posts for the ridge trail'][i],
    unread: i === 1 || i === 4,
    last_run_status: i === 4 ? 'failed' : 'done',
}));

/** Chats that work, ask, finished and failed, and a send that holds on the second of four stages. */
async function withStatusChats(page: Page): Promise<void> {
    await page.route((url) => url.pathname === '/api/sessions', (route) => (route.request().method() === 'GET'
        ? route.fulfill({ json: { sessions: STATUS_CHATS, total: STATUS_CHATS.length } }) : route.fallback()));
    await page.route('**/api/chat/active', (route) => route.fulfill({ json: {
        session_ids: [STATUS_CHATS[2].id], queued: [], awaiting_user: { [STATUS_CHATS[2].id]: 'permission' },
    } }));
    await page.addInitScript((texts) => {
        const real = window.fetch.bind(window);
        const plan = { type: 'plan', steps: texts, step_narrations: texts, stage_statuses: ['completed', 'in_progress', 'pending'] };
        const events = [{ ...plan, stage_statuses: ['in_progress', 'pending', 'pending'] }, { type: 'tool_start', tool: 'read_file', narration: 'Reading crew-minutes.md' },
            { type: 'tool_end', success: true }, plan, { type: 'tool_start', tool: 'fetch_page', narration: 'Reading web page: weather.gov' }];
        window.fetch = (input, init) => (String(input).includes('/chat/send')
            ? Promise.resolve(new Response(new ReadableStream({
                start(c) { for (const e of events) c.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(e)}\n\n`)); },
            }), { headers: { 'Content-Type': 'text/event-stream' } }))
            : real(input, init));
    }, STAGE_TEXTS);
}

/** Text under 4.5:1 and switches under 3:1 inside `roots`, measured as drawn, opacity included. */
const faint = (page: Page, roots: string[]) => page.evaluate((selectors) => {
    const ctx = document.createElement('canvas').getContext('2d', { willReadFrequently: true })!;
    const rgba = (c: string) => { ctx.clearRect(0, 0, 1, 1); ctx.fillStyle = c; ctx.fillRect(0, 0, 1, 1); const d = ctx.getImageData(0, 0, 1, 1).data; return [d[0], d[1], d[2], d[3] / 255]; };
    const over = (f: number[], b: number[]) => [0, 1, 2].map((i) => f[i] * f[3] + b[i] * (1 - f[3])).concat(1);
    const lum = (c: number[]) => [0.2126, 0.7152, 0.0722].reduce((sum, w, i) => { const v = c[i] / 255; return sum + w * (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4); }, 0);
    const ratio = (a: number[], b: number[]) => { const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x); return (hi + 0.05) / (lo + 0.05); };
    const ground = (e: Element | null): number[] => { if (!e) return [255, 255, 255, 1]; const c = rgba(getComputedStyle(e).backgroundColor); return c[3] === 1 ? c : over(c, ground(e.parentElement)); };
    const out: string[] = [];
    let read = 0;
    for (const e of document.querySelectorAll<HTMLElement>(selectors.map((r) => `${r} *`).join(','))) {
        if (e.closest(':disabled') || !e.checkVisibility({ opacityProperty: true, visibilityProperty: true })) continue;
        if (e.matches('[role="switch"]')) {
            const r = ratio(ground(e), ground(e.parentElement));
            if (r < 3) out.push(`switch ${e.getAttribute('aria-label')} ${r.toFixed(2)}`);
        }
        if (![...e.childNodes].some((n) => n.nodeType === 3 && n.textContent!.trim())) continue;
        let opacity = 1;
        for (let p: Element | null = e; p; p = p.parentElement) opacity *= Number(getComputedStyle(p).opacity);
        const b = ground(e);
        const f = rgba(getComputedStyle(e).color);
        f[3] *= opacity;
        read++;
        const r = ratio(over(f, b), b);
        if (r < 4.5) out.push(`${e.className} "${e.textContent!.slice(0, 24)}" ${r.toFixed(2)}`);
    }
    if (read < 20) out.push(`read only ${read} labels`);
    return out;
}, roots);

for (const [theme, palette, locale] of [['light', 'default', 'en'], ['dark', 'default', 'en'], ['dark', 'default', 'ar'], ['light', 'forest', 'en'], ['dark', 'dusk', 'en']] as const) {
    test(`statuses, steps and the side panel read clearly (${theme}, ${palette}, ${locale})`, async ({ page }) => {
        await withPanelOpen(page);
        await page.addInitScript((id) => window.localStorage.setItem('gaia-chat-palette', id), palette);
        await open(page, `#${ANSWER_SESSION}`, locale, withStatusChats, theme);
        const box = page.getByRole('textbox').last();
        await box.fill('Plan the workday');
        await box.press('Enter');
        await expect(page.locator('.flow-live-row')).toContainText('weather.gov');
        await expect(page.locator('.sb .status-ring.is-needs')).toHaveCount(1);
        await shot(page, `status-${theme}-${palette}-${locale}`);
        expect(await audit(page)).toEqual([]);
        expect(await faint(page, ['.sb', '.session-panel', '.agent-activity', '.composer'])).toEqual([]);

        const m = await page.evaluate(() => {
            const mid = (e: Element) => { const r = e.getBoundingClientRect(); return r.x + r.width / 2; };
            const start = (e: Element) => { const r = e.getBoundingClientRect(); return document.dir === 'rtl' || document.documentElement.dir === 'rtl' ? r.right : r.left; };
            const stages = [...document.querySelectorAll('.flow-stage')];
            return {
                marks: [...stages.map((s) => mid(s.querySelector('.status-ring')!)), mid(document.querySelector('.flow-live-row .step-glyph')!)],
                words: [...stages.map((s) => start(s.querySelector('.flow-stage-text')!)), start(document.querySelector('.flow-live-title')!)],
                lines: stages.map((s) => getComputedStyle(s, '::before').content !== 'none'),
                turning: document.querySelectorAll('.agent-activity .status-eyes').length,
                // A title gives up no width to a time.
                titles: [...document.querySelectorAll('.sb-row')].map((r) => r.querySelector('.sb-row-title')!.getBoundingClientRect().width / r.querySelector('.sb-row-text')!.getBoundingClientRect().width),
                cut: [...document.querySelectorAll('.sb-row')].filter((r) => { const t = r.querySelector('.sb-row-title')!; const time = r.querySelector('.sb-row-time'); return time && t.scrollWidth > t.clientWidth + 1 && Math.abs(time.getBoundingClientRect().top - t.getBoundingClientRect().top) < 8; }).length,
            };
        });
        for (const x of m.marks) expect(Math.abs(x - m.marks[0]), "a step's mark, or GAIA's eyes, is out of the column").toBeLessThan(1);
        for (const x of m.words) expect(Math.abs(x - m.words[0]), "a step's words don't line up").toBeLessThan(1);
        expect(m.lines, 'the connecting line runs past the last step, or misses one').toEqual([true, true, false]);
        expect(m.turning, "a list's small eyes compete with GAIA's own in the chat").toBe(0);
        expect(m.cut, 'a title is cut to fit a time').toBe(0);
    });
}

for (const theme of ['light', 'dark'] as const) {
    test(`colour stays rare in the conversation (${theme})`, async ({ page }) => {
        await open(page, `#${ANSWER_SESSION}`, 'en', withStatusChats, theme);
        await expect(page.locator('.sb-row.is-active')).toBeVisible();
        const sidebar = (await page.locator('.sb').boundingBox())!;
        const png = await page.screenshot({ clip: { x: sidebar.width, y: 0, width: 1440 - sidebar.width, height: 900 } });
        const share = await page.evaluate(async (data) => {
            const img = new Image();
            img.src = `data:image/png;base64,${data}`;
            await img.decode();
            const canvas = Object.assign(document.createElement('canvas'), { width: img.width, height: img.height });
            const ctx = canvas.getContext('2d')!;
            ctx.drawImage(img, 0, 0);
            const d = ctx.getImageData(0, 0, img.width, img.height).data;
            let strong = 0;
            for (let i = 0; i < d.length; i += 4) if (Math.max(d[i], d[i + 1], d[i + 2]) - Math.min(d[i], d[i + 1], d[i + 2]) > 60) strong++;
            return strong / (d.length / 4);
        }, png.toString('base64'));
        console.log(`strongly coloured pixels, ${theme}: ${(share * 100).toFixed(2)}%`);
        expect(share, 'strong colour covers too much of the conversation').toBeLessThan(0.05);
    });
}

const MINUTE_MS = 60_000;
const readStep = { kind: 'tool', tool: 'read_file', narration: 'Reading file: Halden.pdf' };

/** One chat in every state a row can show: [title, what the list says, what GET /chat/active says]. */
const WORKING_CHATS: Array<[string, Record<string, unknown>, Record<string, unknown> | null]> = [
    ['Holiday photo cleanup', {}, { elapsed_ms: 90_000, ask: { question: 'Delete 14 copies?' } }],
    ['Heat pump quotes', {}, { elapsed_ms: 20_000, step: readStep }],
    ['Tide tables to a chart for the harbour office wall', {}, { elapsed_ms: 64_000, step: { kind: 'tool', tool: 'write_file', narration: 'Writing file: tides-by-week-and-harbour-2026.svg' } }],
    ['Why the login test fails', {}, { elapsed_ms: 8_000, step: { kind: 'thinking' } }],
    ['Letter to the harbour master', {}, { elapsed_ms: 3_900_000, step: { kind: 'writing' } }],
    ['Sort the garden notes', {}, { elapsed_ms: 2_000 }],
    ['Names for a sailing club', {}, { elapsed_ms: 4_000 }],
    ['وصفة حساء العدس', {}, { elapsed_ms: 3_000 }],
    ['Budget for spring', { last_run_status: 'done', unread: true }, null],
    ['Mooring fees', { last_run_status: 'failed', unread: true }, null],
    ['Soup for six', { last_run_status: 'done', icon: 'food', icon_hue: 'gold' }, null],
];
const WORKING_QUEUE = [6, 7];

async function withWorkingChats(page: Page, chats = WORKING_CHATS, queue = WORKING_QUEUE): Promise<void> {
    const sessions = chats.map(([title, over], i) => ({
        ...SESSIONS[1], id: `work-${i}`, title, last_run_status: 'done', unread: false, icon: 'chat', icon_hue: 'sky',
        updated_at: new Date(NOW.getTime() - i * MINUTE_MS).toISOString(), ...over,
    }));
    const live = chats.flatMap(([, , run], i) => (run ? [[`work-${i}`, run] as const] : []));
    await page.route((url) => url.pathname === '/api/sessions', (route) => (route.request().method() === 'GET'
        ? route.fulfill({ json: { sessions, total: sessions.length } }) : route.fallback()));
    await page.route('**/api/chat/active', (route) => route.fulfill({ json: {
        session_ids: live.map(([id]) => id), queued: queue.map((i) => `work-${i}`),
        awaiting_user: Object.fromEntries(live.filter(([, run]) => run.ask).map(([id]) => [id, 'question'])), activity: Object.fromEntries(live),
    } }));
}

/** What is wrong with how the working rows are drawn. */
const workingRows = (page: Page) => page.evaluate(() => {
    const out: string[] = [];
    const rtl = document.documentElement.dir === 'rtl';
    const mid = (e: Element) => { const r = e.getBoundingClientRect(); return r.left + r.width / 2; };
    const ctx = document.createElement('canvas').getContext('2d', { willReadFrequently: true })!;
    const rgb = (c: string) => { ctx.clearRect(0, 0, 1, 1); ctx.fillStyle = c; ctx.fillRect(0, 0, 1, 1); return [...ctx.getImageData(0, 0, 1, 1).data]; };
    const lum = (c: number[]) => [0.2126, 0.7152, 0.0722].reduce((sum, w, i) => { const v = c[i] / 255; return sum + w * (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4); }, 0);
    const ground = (e: Element | null): number[] => { const c = e ? rgb(getComputedStyle(e).backgroundColor) : [255, 255, 255, 255]; return c[3] === 255 ? c : ground(e!.parentElement); };
    const marks = [...document.querySelectorAll('.sb-row-lead > *')];
    for (const m of marks) if (Math.abs(mid(m) - mid(marks[0])) > 1) out.push(`${m.className} is out of the icon column`);
    for (const e of document.querySelectorAll('.sb .status-eyes')) {
        const [hi, lo] = [lum(rgb(getComputedStyle(e).backgroundColor)), lum(ground(e.parentElement))].sort((x, y) => y - x);
        if ((hi + 0.05) / (lo + 0.05) < 3) out.push(`eyes too faint: ${((hi + 0.05) / (lo + 0.05)).toFixed(2)}`);
        if ((getComputedStyle(e).scale.startsWith('-1')) !== rtl) out.push('the eyes look the wrong way for this language');
    }
    for (const line of document.querySelectorAll('.sb-row-status')) {
        const box = line.getBoundingClientRect();
        const parts = [...line.children].map((c) => c.getBoundingClientRect());
        const text = line.textContent!;
        parts.forEach((r, i) => {
            if (r.left < box.left - 1 || r.right > box.right + 1) out.push(`"${text}" runs out of its row`);
            const next = parts[i + 1];
            if (next && (rtl ? next.right > r.left + 1 : next.left < r.right - 1)) out.push(`"${text}" overlaps itself`);
        });
        // A cut step loses its end, never its start, whatever script it is in.
        for (const e of line.querySelectorAll('.sb-row-detail')) {
            const first = document.createRange();
            const text = document.createTreeWalker(e, NodeFilter.SHOW_TEXT).nextNode()!;
            const at = text.textContent!.search(/[\p{L}\p{N}]/u);
            first.setStart(text, at);
            first.setEnd(text, at + 1);
            const [c, r] = [first.getBoundingClientRect(), e.getBoundingClientRect()];
            if (c.left < r.left - 1 || c.right > r.right + 1) out.push(`"${e.textContent}" lost its start`);
        }
        // The word and the time are the two parts that must be whole.
        for (const e of line.querySelectorAll('.status-word, .sb-row-elapsed')) if (e.scrollWidth > e.clientWidth + 1) out.push(`"${e.textContent}" is cut`);
    }
    if (document.querySelector('.ring-arc, .status-sweep')) out.push('a turning ring is back');
    return out;
});

const TWIN = 'Tea or coffee';
const LONG_TWIN = 'Compare the harbour tide tables with the ferry timetable';

/** Same-named chats this close together show their times to the second, the widest a time gets. */
const secondsAgo = (s: number) => new Date(NOW.getTime() - s * 1_000).toISOString();

/** A row of every kind: with and without a time, one line and two, each status, and what a row can carry. */
const STEADY_CHATS: typeof WORKING_CHATS = [
    [TWIN, { updated_at: secondsAgo(5) }, null], [TWIN, { updated_at: secondsAgo(9) }, null], [TWIN, { pinned: true, updated_at: secondsAgo(12) }, null],
    [LONG_TWIN, { updated_at: secondsAgo(70) }, null], [LONG_TWIN, { private: true, updated_at: secondsAgo(75) }, null],
    [LONG_TITLES.arabic, {}, null], [LONG_TITLES.arabic, {}, null], ['وصفة حساء العدس', {}, null],
    ['Soup for six', { id: ANSWER_SESSION }, null], [LONG_TITLES.latin, {}, null], ['Sleep and headaches', { private: true }, null],
    ['Holiday photo cleanup', {}, { elapsed_ms: 90_000, ask: { question: 'Delete 14 copies?' } }],
    ['Heat pump quotes', {}, { elapsed_ms: 20_000, step: readStep }],
    ['Names for a sailing club', {}, { elapsed_ms: 4_000 }],
    ['Budget for spring', { last_run_status: 'done', unread: true }, null],
    ['Mooring fees', { last_run_status: 'failed', unread: true }, null],
];

/** Hover, focus and right-click every chat: what moved, or lost a button or its title's start. */
async function unsteadyRows(page: Page): Promise<string[]> {
    const rows = page.locator('.sb-row');
    const boxes = () => rows.evaluateAll((els) => els.map((el) => {
        const r = el.getBoundingClientRect();
        return [r.top - el.closest('.sb-list')!.firstElementChild!.getBoundingClientRect().top, r.height];
    }));
    const away = () => page.mouse.move(900, 450);
    await away();
    const rest = await boxes();
    const out: string[] = [];
    const check = async (i: number, how: string) => {
        const now = await boxes();
        const name = `row ${i} "${(await rows.nth(i).locator('.sb-row-title').textContent())!.slice(0, 24)}" ${how}`;
        const grew = now[i][1] - rest[i][1];
        if (Math.abs(grew) > 0.5) out.push(`${name}: height ${rest[i][1].toFixed(1)} -> ${now[i][1].toFixed(1)}`);
        else if (now.some(([top, height], j) => Math.abs(top - rest[j][0]) > 0.5 || Math.abs(height - rest[j][1]) > 0.5)) out.push(`${name}: moved another row`);
    };
    const reachable = (i: number) => rows.nth(i).evaluate((li) => {
        const bad: string[] = [];
        const title = li.querySelector('.sb-row-title')!;
        const actions = li.querySelector('.sb-row-actions')!.getBoundingClientRect();
        const box = title.getBoundingClientRect();
        for (const b of li.querySelectorAll('.sb-row-actions button')) {
            const r = b.getBoundingClientRect();
            if (document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2)?.closest('button') !== b) bad.push(`${b.className} can't be pressed`);
        }
        for (const part of li.querySelectorAll('.sb-row-title, .sb-row-icon, .sb-draft')) {
            const rect = part.getBoundingClientRect();
            if (Math.min(rect.right, actions.right) - Math.max(rect.left, actions.left) > 0.5) bad.push('buttons cover the title');
        }
        for (const line of li.querySelectorAll('.sb-row-snippet, .sb-row-status, .sb-row-queue')) {
            for (const b of li.querySelectorAll('.sb-row-actions button')) {
                const [r, l] = [b.getBoundingClientRect(), line.getBoundingClientRect()];
                if (r.bottom - l.top > 3 && Math.min(r.right, l.right) - Math.max(r.left, l.left) > 1) bad.push('buttons cover the second line');
            }
        }
        const text = document.createTreeWalker(title, NodeFilter.SHOW_TEXT).nextNode()!;
        const first = document.createRange();
        first.setStart(text, 0);
        first.setEnd(text, 1);
        const c = first.getBoundingClientRect();
        if (c.left < box.left - 1 || c.right > box.right + 1) bad.push("the title's start is cut");
        return [...new Set(bad)];
    });
    for (let i = 0; i < rest.length; i++) {
        const row = rows.nth(i);
        await row.hover();
        await check(i, 'hovered');
        out.push(...(await reachable(i)).map((bad) => `row ${i} hovered: ${bad}`));
        await away();
        for (const part of ['.sb-row-main', '.sb-row-delete']) {
            await row.locator(part).focus();
            await check(i, `${part} focused`);
        }
        await page.evaluate(() => (document.activeElement as HTMLElement).blur());
    }
    for (const i of [0, rest.length - 1]) {
        // A scroll closes the menu, so let this one end first.
        await rows.nth(i).scrollIntoViewIfNeeded();
        await nextFrames(page);
        await rows.nth(i).click({ button: 'right' });
        await expect(page.getByRole('menu')).toBeVisible();
        await check(i, 'with its menu open');
        await page.keyboard.press('Escape');
        await expect(page.getByRole('menu')).toHaveCount(0);
        await page.evaluate(() => (document.activeElement as HTMLElement).blur());
    }
    return out;
}

for (const locale of ['en', 'ar']) {
    // A row with a time once grew to two lines under the pointer and pushed the list down.
    for (const [name, width, css] of [
        ['default width', 260, ''], ['narrowest', 200, ''], ['widest', 420, ''],
        ['zoomed in', 260, 'html { zoom: 1.5 }'], ['larger text', 260, ':root { --fs-body: 19px !important; --fs-label: 16px !important }'],
    ] as const) {
        test(`no chat row changes height or moves another when hovered, focused or right-clicked (${locale}, ${name})`, async ({ page }) => {
            await page.setViewportSize({ width: 1400, height: 1400 });
            await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
                await withWorkingChats(p, STEADY_CHATS, [13]);
                await p.addInitScript(([w]) => {
                    window.localStorage.setItem('gaia:draft:chat:work-4', 'a private draft');
                    window.localStorage.setItem('gaia:draft:chat:work-5', 'an Arabic title');
                    window.localStorage.setItem('gaia-chat-sidebar-width', w);
                    window.localStorage.setItem('gaia-chat-message-queues', JSON.stringify({
                        'work-13': [{ id: 1, text: 'one more thing', state: 'queued' }, { id: 2, text: 'and another', state: 'queued' }],
                    }));
                }, [String(width)]);
            });
            if (css) await page.addStyleTag({ content: css });
            await expect(page.locator('.sb-row')).toHaveCount(STEADY_CHATS.length);
            await expect(page.locator('.sb-row .sb-draft')).toHaveCount(2);
            await expect(page.locator('.sb-row.is-active')).toHaveCount(1);
            await expect(page.locator('.sb-row-time')).toHaveCount(7);
            await expect(page.locator('.sb-row-status')).toHaveCount(5);
            await expect(page.locator('.sb-row-queue')).toHaveCount(1);
            await page.evaluate(() => document.fonts.ready);
            await page.locator('.sb-row').filter({ hasText: TWIN }).last().hover();
            await shot(page, `steady-rows-${locale}-${name.replace(/ /g, '-')}`);
            expect(await unsteadyRows(page)).toEqual([]);

            await page.route((url) => url.pathname === '/api/sessions/search', (route) => route.fulfill({ json: {
                query: 'permit', truncated: false,
                results: [3, 9].map((i) => ({
                    session_id: `work-${i}`, title: STEADY_CHATS[i][0], field: 'message',
                    snippet: { before: 'Maya: send the trail-', match: 'permit', after: ' renewal to the county by Sep 5.' },
                })),
            } }));
            await page.locator('.sb-search input').fill('permit');
            await expect(page.locator('.sb-row-snippet')).toHaveCount(2);
            await page.locator('.sb-row').first().hover();
            await shot(page, `steady-rows-search-${locale}-${name.replace(/ /g, '-')}`);
            expect(await unsteadyRows(page)).toEqual([]);
        });
    }
}

for (const [theme, locale, width] of [
    ['light', 'en', 1440], ['dark', 'en', 1440], ['light', 'ar', 1440], ['light', 'de', 1440], ['light', 'en', 390], ['dark', 'en', 390], ['light', 'ar', 390],
] as const) {
    test(`a working chat acts out its step and says it (${theme} ${locale} ${width})`, async ({ page }) => {
        await page.setViewportSize({ width, height: 900 });
        await open(page, '', locale, (p) => withWorkingChats(p), theme);
        if (width === 390) await page.locator('.sidebar-toggle').click();
        const eyes = (title: string) => page.locator('.sb-row').filter({ hasText: title }).locator('.sb-row-lead > *');
        await expect(eyes('Heat pump quotes')).toHaveAttribute('data-eyes', 'read');
        await expect(eyes('Tide tables')).toHaveAttribute('data-eyes', 'tool');
        await expect(eyes('Why the login')).toHaveAttribute('data-eyes', 'think');
        await expect(eyes('Sort the garden')).toHaveAttribute('data-eyes', 'tool');
        await expect(eyes('Names for a sailing')).toHaveAttribute('data-eyes', 'sleepy');
        await expect(eyes('Holiday photo')).toHaveClass(/is-needs/);
        await expect(eyes('Budget for spring')).toHaveClass(/is-ready/);
        await expect(eyes('Mooring fees')).toHaveClass(/is-failed/);
        await expect(eyes('Soup for six')).toHaveClass(/chat-icon/);
        if (locale === 'en') {
            const says = (title: string) => page.locator('.sb-row').filter({ hasText: title }).locator('.sb-row-status');
            await expect(says('Heat pump quotes')).toHaveText('Reading·Halden.pdf·20 sec');
            await expect(says('Letter to the harbour')).toHaveText('Writing·1 hr 5 min');
            // Nobody said what it is doing, so nothing is made up.
            await expect(says('Sort the garden')).toHaveText('Working·2 sec');
            await expect(says('Names for a sailing')).toHaveText('Waiting·Next in line');
            await expect(says('Holiday photo')).toContainText('Delete 14 copies?');
        }
        await page.waitForTimeout(300);
        await shot(page, `working-chats-${theme}-${locale}-${width}`);
        expect(await workingRows(page)).toEqual([]);
        expect(await audit(page)).toEqual([]);
        expect(await faint(page, ['.sb'])).toEqual([]);
        // Reduced motion, as every scene here: nothing plays.
        await expect(page.locator('.status-eyes[data-playing]')).toHaveCount(0);
    });
}

for (const locale of ['en', 'ar'] as const) {
    test(`the collapsed sidebar marks a chat that needs you in its colour (${locale})`, async ({ page }) => {
        await open(page, '', locale, async (p) => {
            await p.addInitScript(() => window.localStorage.setItem('gaia-chat-sidebar-collapsed', 'true'));
            await withWorkingChats(p, WORKING_CHATS, [5, 6]);
        });
        const ring = page.locator('.sb.is-collapsed .sb-runs .status-ring.is-needs');
        const [drawn, wanted] = await ring.evaluate((el) => [getComputedStyle(el.querySelector('svg')!).color, getComputedStyle(el).color]);
        expect(drawn, 'the icon rule greyed the ring').toBe(wanted);
        await shot(page, `needs-you-collapsed-${locale}`);
        expect(await audit(page)).toEqual([]);
    });

    test(`a paused connector is not a bar across the row on a phone (${locale})`, async ({ page }) => {
        await page.setViewportSize({ width: 390, height: 844 });
        await open(page, '', locale, (p) => withConnectors(p));
        await page.locator('.sidebar-toggle').click();
        await page.locator('.sb-tools-toggle').click();
        await page.locator('.sb [data-destination="connectors"]').click();
        const paused = page.locator('.connector-status.disabled').first();
        await expect(paused).toBeVisible();
        expect(await paused.evaluate((el) => getComputedStyle(el).backgroundColor), 'the pill stretched').toBe('rgba(0, 0, 0, 0)');
        await shot(page, `connectors-paused-phone-${locale}`);
    });

    test(`the collapsed sidebar says how many chats are at work (${locale})`, async ({ page }) => {
        const working = WORKING_CHATS.filter(([, , run]) => !run?.ask);
        await open(page, '', locale, async (p) => {
            await p.addInitScript(() => window.localStorage.setItem('gaia-chat-sidebar-collapsed', 'true'));
            await withWorkingChats(p, working, [5, 6]);
        });
        const button = page.locator('.sb.is-collapsed .sb-runs');
        await expect(button.locator('.status-eyes')).toHaveAttribute('data-eyes', 'tool');
        await expect(button.locator('.sb-runs-count')).toHaveText('5');
        const off = await button.evaluate((el) => {
            const mid = (e: Element) => { const r = e.getBoundingClientRect(); return r.left + r.width / 2; };
            return Math.abs(mid(el.querySelector('.status-eyes')!) - mid(document.querySelector('.sb .sb-nav-item svg')!));
        });
        expect(off, 'the eyes are off the icon column').toBeLessThanOrEqual(1);
        await page.mouse.move(700, 450);
        await shot(page, `working-chats-collapsed-${locale}`);
        expect(await audit(page)).toEqual([]);
        await button.click();
        await expect(page.locator('.sb-row')).toHaveCount(working.length);
    });
}

test('only the working rows in view move, and none in a hidden window', async ({ page }) => {
    const many = Array.from({ length: 60 }, (_, i): (typeof WORKING_CHATS)[number] => [
        `Chat ${i}`, {}, [0, 2, 4, 50, 55].includes(i) ? { elapsed_ms: 5_000, step: i === 2 ? readStep : { kind: 'thinking' } } : null,
    ]);
    await open(page, '', 'en', async (p) => {
        await withWorkingChats(p, many, []);
        await p.addInitScript(() => {
            let hidden = false;
            Object.defineProperty(document, 'visibilityState', { get: () => (hidden ? 'hidden' : 'visible') });
            (window as unknown as { hide(v: boolean): void }).hide = (v) => { hidden = v; document.dispatchEvent(new Event('visibilitychange')); };
        });
    });
    // Set after the page loads, so load it again with motion on.
    await page.emulateMedia({ reducedMotion: 'no-preference' });
    await page.reload();
    await expect(page.locator('.sb .status-eyes')).toHaveCount(5);
    const playing = page.locator('.sb .status-eyes[data-playing]');
    await expect(playing).toHaveCount(3);

    /** New pictures shown, and rows redrawn, over a second and a half. */
    const watch = () => page.evaluate(() => new Promise<{ pictures: number; redrawn: number }>((done) => {
        const n = { pictures: 0, redrawn: 0 };
        const seen = new MutationObserver((all) => {
            for (const m of all) if (m.type === 'attributes' && (m.target as Element).matches('.status-eyes')) n.pictures++; else if (m.type === 'childList') n.redrawn++;
        });
        seen.observe(document.querySelector('.sb-list')!, { subtree: true, childList: true, attributes: true, attributeFilter: ['style'] });
        setTimeout(() => { seen.disconnect(); done(n); }, 1_500);
    }));
    const shown = await watch();
    expect(shown.pictures).toBeGreaterThan(10);
    expect(shown.redrawn, 'a new picture redrew the list').toBe(0);

    await page.locator('.sb-row').last().scrollIntoViewIfNeeded();
    await expect(playing).toHaveCount(2);

    await page.evaluate(() => (window as unknown as { hide(v: boolean): void }).hide(true));
    await expect(playing).toHaveCount(0);
    expect((await watch()).pictures).toBe(0);
    await page.evaluate(() => (window as unknown as { hide(v: boolean): void }).hide(false));
    await expect(playing).toHaveCount(2);
});

test('a finished chat smiles once, then shows the check, then its icon once read', async ({ page }) => {
    let running = true;
    const chat = { ...SESSIONS[1], id: 'work-0', title: 'Heat pump quotes', icon: 'home', icon_hue: 'rose', last_run_status: 'done', unread: false };
    await open(page, '', 'en', async (p) => {
        await p.route((url) => url.pathname === '/api/sessions', (route) => route.fulfill({ json: { sessions: [{ ...chat, unread: !running }], total: 1 } }));
        await p.route((url) => url.pathname === '/api/sessions/work-0', (route) => route.fulfill({ json: { ...chat, unread: !running } }));
        await p.route('**/api/chat/active', (route) => route.fulfill({ json: {
            session_ids: running ? ['work-0'] : [], queued: [], awaiting_user: {}, activity: running ? { 'work-0': { elapsed_ms: 20_000, step: readStep } } : {},
        } }));
    });
    await page.emulateMedia({ reducedMotion: 'no-preference' });
    await page.reload();
    const mark = page.locator('.sb-row-lead > *');
    await expect(mark).toHaveAttribute('data-eyes', 'read');
    // Between working and ready the row must never fall back to a plain one.
    await page.evaluate(() => {
        const w = window as unknown as { marks: string[] };
        w.marks = [];
        new MutationObserver(() => {
            const el = document.querySelector('.sb-row-lead > *');
            const now = el?.getAttribute('data-eyes') ?? el?.className ?? 'none';
            if (w.marks[w.marks.length - 1] !== now) w.marks.push(now);
        }).observe(document.querySelector('.sb-list')!, { subtree: true, childList: true, attributes: true, attributeFilter: ['data-eyes'] });
    });
    running = false;
    await expect(mark).toHaveAttribute('data-eyes', 'happy');
    await page.waitForTimeout(300);
    await shot(page, 'working-chats-smile');
    await expect(mark).toHaveClass(/is-ready/);
    expect(await page.evaluate(() => (window as unknown as { marks: string[] }).marks)).toEqual(['happy', 'status-ring is-ready']);
    await shot(page, 'working-chats-check');
});

for (const [locale, theme] of [['en', 'light'], ['en', 'dark'], ['ar', 'light']] as const) {
    // A long file being read is in sight everywhere: its row, the sidebar with the library closed, and its chat.
    test(`a file still being read shows with the library open and closed (${locale}, ${theme})`, async ({ page }) => {
        const row = (id: string, filename: string, reading: boolean) => ({
            id, filename, filepath: `C:/${filename}`, file_size: 10_485_760, chunk_count: reading ? 0 : 44, sessions_using: 1,
            indexing_status: reading ? 'indexing' : 'complete', indexed_at: '2026-07-01T10:00:00Z', last_accessed_at: null,
        });
        const listed = (reading: boolean) => json({
            documents: [row('d1', 'river-survey.pdf', reading), row('d2', 'notes.md', false)],
            total: 2, total_size_bytes: 20_971_520, total_chunks: 44,
        });
        const documents = (url: URL) => url.pathname === '/api/documents';
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            const sessions = SESSIONS.map((s) => (s.id === ANSWER_SESSION ? { ...s, document_ids: ['d1', 'd2'] } : s));
            await p.route('**/api/sessions?**', json({ sessions, total: sessions.length }));
            await p.route(documents, listed(true));
            await p.route('**/api/documents/d1/status', json({
                id: 'd1', indexing_status: 'indexing', chunk_count: 0, progress: { phase: 'embedding', done: 412, total: 1180 },
            }));
        }, theme);
        const reading = (label: string) => page.locator(label).locator('.status-eyes');
        await expect(reading('.doc-context-bar')).toHaveAttribute('data-eyes', 'read');
        await expect(reading('.doc-pill:has-text("notes.md")')).toHaveCount(0);
        await expect(reading('.sb-nav-item')).toHaveAttribute('data-eyes', 'read');
        await shot(page, `reading-closed-${locale}-${theme}`);
        expect(await audit(page)).toEqual([]);

        await page.locator('.sb-nav-item:has(.status-eyes)').click();
        await expect(page.getByRole('dialog').getByText(/412/)).toBeVisible();
        await shot(page, `reading-open-${locale}-${theme}`);
        expect(await audit(page)).toEqual([]);
        await page.keyboard.press('Escape');

        await page.keyboard.press('Control+b');
        await expect(page.locator('.sb.is-collapsed .sb-nav-item .status-eyes')).toHaveCount(1);
        await shot(page, `reading-collapsed-${locale}-${theme}`);
        expect(await audit(page)).toEqual([]);

        // Done while the library is closed: every mark goes without opening it.
        await page.route(documents, listed(false));
        await page.route('**/api/documents/d1/status', json({ id: 'd1', indexing_status: 'complete', chunk_count: 44, progress: null }));
        await expect(page.locator('.sb-nav-item .status-eyes, .doc-context-bar .status-eyes')).toHaveCount(0, { timeout: 10_000 });
    });
}

for (const locale of ['en', 'ar'] as const) {
    test(`documents and schedules at work show the eyes, not a spinner (${locale})`, async ({ page }) => {
        await open(page, '', locale, async (p) => {
            await withSchedules(p, SCHEDULE_ROWS.map((s, i) => ({ ...(s as object), running: i === 0 })));
            await p.route((url) => url.pathname === '/api/documents', (route) => route.fulfill({ json: {
                documents: [{ id: 'd1', filename: 'report.pdf', filepath: 'C:/report.pdf', file_size: 10_485_760, chunk_count: 0, indexing_status: 'indexing', indexed_at: null }],
                total: 1, total_size_bytes: 10_485_760, total_chunks: 0,
            } }));
            await p.route('**/api/documents/d1/status', json({ id: 'd1', indexing_status: 'indexing', chunk_count: 0 }));
        });
        await page.locator('.sb').getByRole('button', { name: locale === 'ar' ? /المستندات/ : /Documents/ }).click();
        const indexing = page.locator('.doc-indexing-status');
        await expect(indexing.locator('.status-eyes')).toHaveAttribute('data-eyes', 'read');
        await expect(indexing.locator('.spin, .doc-spin')).toHaveCount(0);
        const above = await indexing.locator('.doc-indexing-label').evaluate((el) => {
            const text = document.createRange();
            text.selectNodeContents(el.lastChild!);
            const [eyes, words] = [el.querySelector('.status-eyes')!.getBoundingClientRect(), text.getBoundingClientRect()];
            return Math.abs(eyes.top + eyes.height / 2 - words.top - words.height / 2);
        });
        expect(above, 'the eyes are not on the line of their words').toBeLessThan(5);
        await shot(page, `working-document-${locale}`);
        expect(await audit(page)).toEqual([]);
        await page.keyboard.press('Escape');
        await page.locator('.sb-tools-toggle').click();
        await page.locator('.sb [data-destination="schedules"]').click();
        const card = page.locator('.schedule-card').first();
        await expect(card.locator('.schedule-card-header .status-eyes')).toHaveAttribute('data-eyes', 'tool');
        await expect(page.locator('.schedule-card .status-eyes')).toHaveCount(1);
        await shot(page, `working-schedule-${locale}`);
        expect(await audit(page)).toEqual([]);
    });
}

/** Pairs of GAIA's eyes on screen; there is only ever one. */
const eyesOnScreen = (page: Page) => page.locator('.gaia-eyes:not([data-offstage])').evaluateAll((els) => els
    .map((el) => (el as HTMLElement).dataset.eyes!).filter((state) => ['think', 'read', 'tool', 'wait', 'happy', 'love'].includes(state)));

for (const locale of ['en', 'ar']) {
    for (const width of [1440, 390]) {
        test(`GAIA's eyes greet on the start screen and read along (${locale}, ${width}px)`, async ({ page }) => {
            await page.setViewportSize({ width, height: 844 });
            await open(page, '', locale);
            await expect.poll(() => eyesOnScreen(page)).toEqual(['happy']);
            await shot(page, `start-eyes-${width}-${locale}`);
            const [eyes, title] = [(await page.locator('.start-eyes .gaia-eyes').boundingBox())!, (await page.locator('.new-chat-greeting').boundingBox())!];
            expect(Math.abs(eyes.width - 48), 'three times their usual size').toBeLessThan(1);
            expect(Math.abs(eyes.x + eyes.width / 2 - title.x - title.width / 2), 'off centre').toBeLessThan(2);
            await page.locator('.composer-input').fill('Plan the trip');
            await expect.poll(() => eyesOnScreen(page)).toEqual(['read']);
        });
    }
}

test("GAIA's eyes turn amber while GAIA waits for an answer", async ({ page }) => {
    await page.addInitScript(streamThenWait, PYTHON_PROMPT);
    await open(page, `#${ANSWER_SESSION}`, 'en');
    const box = page.locator('.composer-input');
    await box.fill('Tidy my downloads');
    await box.press('Enter');
    const waiting = page.locator('.gaia-eyes[data-eyes="wait"]');
    await expect(waiting).toBeVisible();
    const amber = await page.evaluate(() => {
        const probe = document.body.appendChild(document.createElement('i'));
        probe.style.color = 'var(--accent-yellow)';
        return getComputedStyle(probe).color;
    });
    await expect(waiting).toHaveCSS('background-color', amber);
    await expect.poll(() => eyesOnScreen(page)).toEqual(['wait']);
    await shot(page, 'eyes-waiting');
});

// The footer must leave a full line for the selected model even at the narrowest sidebar width.
for (const [locale, theme, width] of [['en', 'light', 1440], ['en', 'dark', 1440], ['en', 'light', 390], ['de', 'light', 1440], ['ar', 'light', 1440]] as const) {
    test(`the default model's name takes one line without an engine picker (${locale}, ${theme}, ${width}px)`, async ({ page }) => {
        await page.setViewportSize({ width, height: 844 });
        // At 260px the name wrapped only at a fractional display scale; 240px wraps it at any.
        await page.addInitScript(() => localStorage.setItem('gaia-chat-sidebar-width', '240'));
        await open(page, `#${ANSWER_SESSION}`, locale, async (p) => {
            await p.route((url) => url.pathname === '/api/providers/active', (route) => route.fulfill({ json: {
                provider: 'local', model: 'Qwen4-35B-A3B-GGUF', display_name: 'Qwen4 35B A3B', label: 'Qwen4 35B A3B · local', remote: false, is_default: true, restore: { status: 'none', message: null },
            } }));
            await withAgentPrograms(p, { current: 'gaiacpp' });
        }, theme);
        await expect(page.locator('.composer-chip-agent')).toHaveCount(0);
        await expect(modeChip(page)).toBeVisible();
        expect(await composerOverlaps(page)).toEqual([]);
        await shot(page, `native-model-footer-${locale}-${theme}-${width}`);
        if (width < 500) await page.getByRole('button', { name: 'Open sidebar' }).click();
        const name = page.locator('.sb-location-name');
        await expect(name).toHaveText('Qwen4 35B A3B');
        expect(await name.evaluate((el) => {
            const text = document.createRange();
            text.selectNodeContents(el);
            return new Set([...text.getClientRects()].map((r) => Math.round(r.top))).size;
        }), 'lines the model name takes').toBe(1);
        await page.locator('.sb-bottom').screenshot({ path: test.info().outputPath(`footer-${locale}-${theme}-${width}.png`) });
        expect((await audit(page)).filter((p) => width > 500 || /sb-/.test(p))).toEqual([]);
    });
}

// The footer once cut a gateway model to "DeepSeek-V4.1-Fla…" (#10188).
for (const locale of ['en', 'ar']) {
    test(`the sidebar footer shows a long model name whole (${locale})`, async ({ page }) => {
        await open(page, '', locale, (p) => p.route((url) => url.pathname === '/api/providers/active', (route) =>
            route.fulfill({ json: {
                provider: 'amd', model: 'amd.DeepSeek-V4.1-Flash', display_name: 'DeepSeek-V4.1-Flash',
                label: 'DeepSeek-V4.1-Flash · AMD LLM Gateway', remote: true, is_default: false, restore: { status: 'none', message: null },
            } })));
        const name = page.locator('.sb-location-name');
        await expect(name).toHaveText('DeepSeek-V4.1-Flash');
        const cut = await name.evaluate((el) => el.scrollWidth > el.clientWidth + 1 || el.scrollHeight > el.clientHeight + 1);
        expect(cut, 'the model name is cut off').toBe(false);
        await expect(page.locator('.sb-location')).toHaveAttribute('title', /amd\.DeepSeek-V4\.1-Flash/);
        expect(await audit(page)).toEqual([]);
        await shot(page, `footer-long-model-${locale}`);
        // A name on several lines raises the bell; its panel must stay clear of it.
        await name.evaluate((el) => { el.textContent = 'DeepSeek-V4.1-Flash-Instruct-Preview-1214-Extended'; });
        await page.locator('.sb-bottom-actions .sb-icon-btn').first().click();
        const panel = page.locator('.notification-center');
        await panel.evaluate((el) => Promise.all(el.getAnimations().map((a) => a.finished)));
        const bell = (await page.locator('.sb-bottom-actions .sb-icon-btn').first().boundingBox())!;
        const box = (await panel.boundingBox())!;
        expect(box.y + box.height, 'the panel covers the bell').toBeLessThanOrEqual(bell.y);
        const label = (await page.locator('.sb-location').boundingBox())!;
        expect(box.y + box.height, 'the panel covers the model name').toBeLessThanOrEqual(label.y);
        expect(box.y, 'the panel runs off the top').toBeGreaterThanOrEqual(0);
        await shot(page, `footer-long-model-panel-${locale}`);
    });
}

for (const dir of ['ltr', 'rtl'] as const) {
    test(`the browser pane cursor's label stays whole at every edge (${dir} page)`, async ({ page }) => {
        const world = readFileSync(new URL('../services/browser-pane/cursor-world.js', import.meta.url), 'utf8');
        await page.setViewportSize({ width: 485, height: 500 });
        await page.setContent(`<!doctype html><html dir="${dir}"><body style="height:3000px"><h1>Page</h1></body></html>`);
        await page.evaluate((source) => {
            const attach = Element.prototype.attachShadow;
            Element.prototype.attachShadow = function () { return attach.call(this, { mode: 'open' }); };
            (0, eval)(`(${source})({})`);
        }, world);
        const look = () => page.evaluate(() => {
            const host = document.querySelector('gaia-agent-cursor')!;
            const box = (sel: string) => host.shadowRoot!.querySelector(sel)!.getBoundingClientRect();
            const [pill, tip, arrow, view] = [box('.pill'), box('.cursor'), box('.pointer'), host.getBoundingClientRect()];
            return {
                cut: pill.left < view.left || pill.top < view.top || pill.right > view.right || pill.bottom > view.bottom,
                tip: [tip.left, tip.top],
                // The arrow floats a few pixels around the spot it points at.
                onSpot: Math.hypot(arrow.left - tip.left, arrow.top - tip.top) < 8,
                side: [pill.left > tip.left ? 'right' : 'left', pill.top > tip.top ? 'below' : 'above'].join(' '),
            };
        });
        const call = (method: 'move' | 'setStatus', arg: object) => page.evaluate(([m, a]) => {
            (globalThis as unknown as { __gaiaAgentCursor: Record<string, (x: unknown) => void> }).__gaiaAgentCursor[m as string](a);
        }, [method, arg] as const);
        const labels = ['Thinking...', 'Liest die Seite...', 'جارٍ قراءة الصفحة...', 'Clicking the Documentation link in the page header', 'النقر على رابط الوثائق في أعلى الصفحة الرئيسية للموقع'];

        for (const width of [485, 160]) {
            await page.setViewportSize({ width, height: 500 });
            for (const label of labels) {
                for (const x of [0, Math.round(width / 2), width - 1]) {
                    for (const y of [0, 250, 499]) {
                        await call('move', { x, y, label });
                        const seen = await look();
                        expect(seen, `${label} at ${x},${y} in ${width}px`).toMatchObject({ cut: false, tip: [x, y], onSpot: true });
                    }
                }
            }
        }

        await page.setViewportSize({ width: 485, height: 500 });
        const at = async (x: number, y: number) => { await call('move', { x, y, label: 'Thinking...' }); return (await look()).side; };
        expect(await at(120, 100)).toBe('right below');
        expect(await at(120, 490)).toBe('right above');
        expect(await at(430, 60)).toBe('left below');
        await shot(page, `pane-cursor-right-edge-${dir}`);

        await call('move', { x: 330, y: 200, label: 'GAIA' });
        expect((await look()).side).toBe('right below');
        await call('setStatus', { label: labels[3] });
        expect(await look(), 'a longer label is placed again').toMatchObject({ cut: false, tip: [330, 200], side: 'left below' });
        await call('move', { x: 150, y: 200, label: labels[3] });
        await page.setViewportSize({ width: 300, height: 215 });
        await expect.poll(async () => (await look()).cut, 'a pane made smaller places it again').toBe(false);
    });
}
