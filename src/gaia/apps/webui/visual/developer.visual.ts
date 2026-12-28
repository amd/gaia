// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Local, synthetic round trip through the production Developer settings UI. */
import { test, expect, type Page } from '@playwright/test';
import { NOW, SETTINGS, mockApi, useTheme, useLocale, withSettingsPanes } from './fixtures';

const key = 'f'.repeat(32);
const revision = 'e'.repeat(40);
const task = 'Check inbox triage with two synthetic messages in one thread. Summarize each thread once.';
const finding = { code: 'inbox/duplicate', count: 2, task };
const checks = [{ suite: 'pytest', status: 'passed', passed: 18, failed: 0 }];
const repair = {
    fix_id: key, revision, status: 'verified', finding: finding.code, coder: 'gaia',
    attempts: 1, changed: 2, duration_s: 13.8, checks,
};
const review = {
    ...repair, base: 'c'.repeat(40), files: ['src/gaia/example.py', 'tests/unit/test_example.py'],
    diff: '@@ -6 +6 @@ def triage(messages):\n-    return messages\n+    return unique_threads(messages)\n',
    remote: 'https://github.com/example/gaia.git', target: 'amd/gaia:main', branch: 'gaia/engineering-' + key,
    title: 'Fix inbox triage', body: 'Exercises synthetic messages.', author: 'example',
    email: '1+example@users.noreply.github.com', approval: 'd'.repeat(64),
};
const readiness = {
    git: true, gh: true, gaiacpp: true, fireworks_configured: true,
    github_signed_in: true, writable_fork: true, repair_prerequisites: true, actions: [],
};

async function inspectPanel(page: Page) {
    const panel = page.locator('.repair-workspace');
    await expect(panel).toBeVisible();
    const clipped = await panel.evaluate(el => {
        const bounds = el.getBoundingClientRect();
        return [...el.querySelectorAll<HTMLElement>('label, button, select, input, textarea, pre, p, code')].filter(node => {
            const box = node.getBoundingClientRect();
            if (!box.width || !box.height) return false;
            return box.left < Math.max(0, bounds.left) - 1 || box.right > Math.min(innerWidth, bounds.right) + 1 ||
                (node.matches('button') && node.scrollWidth > node.clientWidth + 1);
        }).map(node => node.tagName + '.' + node.className);
    });
    expect(clipped).toEqual([]);
}

async function showPanel(page: Page) {
    await page.locator('.repair-workspace').evaluate(el => {
        el.scrollIntoView({ block: 'start', behavior: 'instant' });
        for (let p = el.parentElement; p; p = p.parentElement) {
            if (p.scrollHeight > p.clientHeight && /scroll|auto/.test(getComputedStyle(p).overflowY)) {
                p.scrollTop -= 90;
                break;
            }
        }
    });
    await page.evaluate(() => document.fonts.ready);
}

for (const [locale, width] of [['en', 1280], ['ar', 960], ['de', 820]] as const) {
    test('review a scoped repair at ' + width + ' in ' + locale, async ({ page }, info) => {
        await page.setViewportSize({ width, height: 960 });
        await page.emulateMedia({ reducedMotion: 'reduce' });
        await page.clock.setFixedTime(NOW);
        const missing = await mockApi(page);
        await useLocale(page, locale);
        await useTheme(page, info.project.name === 'light' ? 'light' : 'dark');
        await withSettingsPanes(page);
        const feedback = 'fixture-9057 Inbox triage listed a thread twice';
        let reported = false;
        let corrected = false;
        let recovered = false;
        const pendingId = 'd'.repeat(32);
        const previousPR = 'https://github.com/amd/gaia/pull/123';
        const pending = { ...repair, fix_id: pendingId, status: 'publishing', checks: [], needs_reconciliation: true };
        const found = { ...repair, fix_id: pendingId, status: 'published', pr: previousPR };
        const previous = 'a'.repeat(40);
        const failed = {
            ...repair, revision: previous, status: 'failed_checks', automatic: true, can_correct: true,
            checks: [{ suite: 'pytest', status: 'assertion', passed: 17, failed: 1 }],
        };
        const posted: string[] = [];
        const consoleMessages: string[] = [];
        page.on('console', message => consoleMessages.push(message.text()));
        await page.route('**/api/settings', route => route.fulfill({ json: {
            ...SETTINGS, developer_mode: true, developer_mode_blocked_by: '',
            developer_mode_chat_model: SETTINGS.developer_mode_recommended_model,
        } }));
        await page.route('**/api/developer/**', route => {
            const req = route.request();
            const path = new URL(req.url()).pathname.split('/developer/')[1];
            if (req.method() === 'POST') posted.push(path);
            if (path === 'status') return route.fulfill({ json: {
                readiness, proposals: { enabled: false, remaining: 2 }, findings: reported ? [finding] : [],
                repairs: [corrected ? repair : failed, recovered ? found : pending], self_tests: [], preview: null,
            } });
            if (path === 'feedback') {
                expect(req.postDataJSON()).toEqual({ text: feedback });
                reported = true;
                return route.fulfill({ json: finding });
            }
            if (path === 'repairs/' + key + '/review') return route.fulfill({ json: {
                fix_id: key, base: review.base, revision: previous, files: review.files, diff: review.diff,
            } });
            if (path === 'repairs/' + key + '/correct') {
                expect(req.postDataJSON()).toEqual({ revision: previous, allow_code: true, confirmation: 'CORRECT' });
                corrected = true;
                return route.fulfill({ json: repair });
            }
            if (path === 'repairs/' + key + '/submission') return route.fulfill({ json: review });
            if (path === 'repairs/' + pendingId + '/reconcile') {
                expect(req.postDataJSON()).toEqual({});
                recovered = true;
                return route.fulfill({ json: found });
            }
            missing.push(path);
            return route.abort();
        });
        await page.goto('/');
        await expect(page.locator('.sb-icon-btn').first()).toBeAttached();
        await page.keyboard.press('Control+,');
        await page.locator('.settings-nav [data-section="advanced"]').click();
        const routes = page.locator('.developer-coder-models');
        await expect(routes.getByRole('radio')).toHaveCount(2);
        await expect(routes.getByRole('radio', { checked: true })).toContainText('Ultra-fast');
        await routes.scrollIntoViewIfNeeded();
        expect(await routes.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
        await page.screenshot({ path: info.outputPath('coding-routes.png'), animations: 'disabled' });
        const panel = page.locator('.repair-workspace');
        await panel.locator('textarea').fill(feedback);
        await panel.locator('button[type="submit"]').click();
        await expect(panel.getByText(task)).toBeVisible();
        await expect(panel.locator('textarea')).toHaveValue('');
        await expect(panel.locator('input[type=checkbox]:checked')).toHaveCount(0);
        await showPanel(page);
        await inspectPanel(page);
        await page.screenshot({ path: info.outputPath('findings.png'), animations: 'disabled' });
        await panel.locator('.repair-panels button').nth(1).click();
        await inspectPanel(page);
        await showPanel(page);
        await page.screenshot({ path: info.outputPath('self-test.png'), animations: 'disabled' });
        await panel.locator('.repair-panels button').nth(2).click();
        const correct = panel.locator('button[aria-describedby^="correction-notice-"]');
        await expect(correct).toHaveCount(0);
        await panel.locator('.repair-buttons button').first().click();
        await expect(correct).toBeVisible();
        await expect(panel.locator('[id^="correction-notice-"]')).toContainText('Fireworks');
        await correct.scrollIntoViewIfNeeded();
        await inspectPanel(page);
        await page.screenshot({ path: info.outputPath('correction.png'), animations: 'disabled' });
        await correct.click();
        await expect(correct).toHaveCount(0);
        await panel.locator('.repair-buttons button').nth(1).click();
        await expect(panel.getByText(review.remote)).toBeVisible();
        await inspectPanel(page);
        await showPanel(page);
        await page.screenshot({ path: info.outputPath('review.png'), animations: 'disabled' });
        const submit = panel.locator('.repair-form .btn-primary');
        await expect(submit).toBeDisabled();
        await panel.locator('.repair-form input').fill('PUBLISH');
        await expect(submit).toBeEnabled();
        await panel.locator('.repair-form .btn-secondary').click();
        await expect(submit).toHaveCount(0);
        await panel.locator('select').selectOption(pendingId);
        await showPanel(page);
        await inspectPanel(page);
        const lookup = panel.locator('.repair-entry button');
        await expect(lookup).toHaveCount(1);
        await expect(panel.locator('pre')).toHaveCount(0);
        await page.screenshot({ path: info.outputPath('recovery.png'), animations: 'disabled' });
        await lookup.click();
        await expect(panel.locator('.repair-entry a')).toHaveAttribute('href', previousPR);
        expect(posted).toEqual([
            'feedback', 'repairs/' + key + '/correct', 'repairs/' + key + '/submission',
            'repairs/' + pendingId + '/reconcile',
        ]);
        expect(consoleMessages.join('\n')).not.toContain('fixture-9057');
        expect(missing).toEqual([]);
    });
}
