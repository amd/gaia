// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
// The host copies this test into a disposable Agent UI export beside visual/fixtures.ts.
import { expect, test } from '@playwright/test';
import { writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { ANSWER_SESSION, NOW, SETTINGS, mockApi, useLocale, useTheme, withSettingsPanes } from './fixtures';

test.use({ serviceWorkers: 'block' });

for (const scene of ['chat', 'phone', 'developer'] as const) {
    test(scene, async ({ page, context, baseURL }, info) => {
        const directory = process.env.GAIA_PROBE_OUTPUT!;
        const theme = info.project.name === 'dark' ? 'dark' : 'light';
        const key = scene + '-' + theme;
        const issues = new Set<string>();
        const viewport = scene === 'phone' ? { width: 390, height: 844 } : { width: 1280, height: 800 };
        await page.setViewportSize(viewport);
        await page.emulateMedia({ reducedMotion: 'reduce' });
        await page.clock.setFixedTime(NOW);
        await context.route('**/*', route => {
            if (new URL(route.request().url()).origin === baseURL) return route.continue();
            return route.abort();
        });
        page.on('pageerror', () => issues.add('runtime'));
        const missing = await mockApi(page);
        await useLocale(page, 'en');
        await useTheme(page, theme);
        if (scene === 'developer') {
            await withSettingsPanes(page);
            await page.route('**/api/settings', route => route.fulfill({ json: {
                ...SETTINGS, developer_mode: true, developer_mode_blocked_by: '',
                developer_mode_chat_model: SETTINGS.developer_mode_recommended_model,
            } }));
            await page.route('**/api/developer/status', route => route.fulfill({ json: {
                readiness: { git: true, gaiacpp: true, fireworks_configured: true, gh: true, actions: [],
                    repair_prerequisites: true, github_signed_in: null, writable_fork: null },
                findings: [], repairs: [], self_tests: [], preview: null,
                proposals: { enabled: false, remaining: 2 },
            } }));
        }
        await page.goto(scene === 'developer' ? '/' : '/#' + ANSWER_SESSION);
        if (scene === 'developer') {
            await page.getByRole('button', { name: 'Settings', exact: true }).click();
            await page.locator('.settings-nav [data-section="advanced"]').click();
            const heading = page.locator('#developer-mode-title');
            await expect(heading).toBeVisible();
            await heading.evaluate(node => {
                node.scrollIntoView({ block: 'start', behavior: 'instant' });
                for (let parent = node.parentElement; parent; parent = parent.parentElement) {
                    if (parent.scrollHeight > parent.clientHeight && /auto|scroll/.test(getComputedStyle(parent).overflowY)) {
                        parent.scrollTop -= 110;
                        break;
                    }
                }
            });
            if (!await heading.evaluate(node => {
                const box = node.getBoundingClientRect();
                return node.contains(document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2));
            })) {
                issues.add('layout');
                issues.add('heading');
            }
        } else {
            await expect(page.getByText('Action items from Aug 28')).toBeVisible();
            await page.getByRole('textbox').first().focus();
        }
        await page.evaluate(() => document.fonts.ready);
        // A short screen can still be following the reply when the heading
        // appears. Assess the same end of the conversation in both themes.
        if (scene !== 'developer') {
            await page.locator('.messages-scroll').evaluate(list => {
                list.scrollTo({ top: list.scrollHeight, behavior: 'instant' });
            });
        }
        const { composerIssue, ...geometry } = await page.evaluate(isChat => {
            let composerIssue = false;
            if (isChat) {
                const list = document.querySelector('.messages-scroll')!.getBoundingClientRect();
                const replies = document.querySelectorAll('.msg-assistant');
                const reply = replies[replies.length - 1]?.getBoundingClientRect();
                const input = document.querySelector('.composer')?.getBoundingClientRect();
                composerIssue = !input?.height || !reply?.height || input.bottom > innerHeight + 1 ||
                    reply.bottom > Math.min(list.bottom, input.top) + 1 || reply.bottom <= list.top;
            }
            const targets = document.querySelectorAll<HTMLElement>(
                '.msg-assistant, [data-pane="developer"] .settings-card, [data-pane="developer"] button, textarea',
            );
            const visible = Array.from(targets).filter(node => node.offsetWidth && node.offsetHeight);
            const clipped = visible.filter(node => {
                const rect = node.getBoundingClientRect();
                return rect.left < -1 || rect.right > window.innerWidth + 1 ||
                    (node.matches('button') && node.scrollWidth > node.clientWidth + 2);
            });
            return { composerIssue, checked: visible.length, clipped: clipped.length,
                overflow: Math.max(0, document.documentElement.scrollWidth - window.innerWidth) };
        }, scene !== 'developer');
        if (composerIssue) issues.add('composer');
        if (composerIssue || geometry.clipped || geometry.overflow > 1) issues.add('layout');
        if (!geometry.checked) issues.add('empty');
        if (missing.length) issues.add('fixture');
        await page.screenshot({ path: join(directory, key + '.png'), animations: 'disabled', caret: 'hide' });
        await page.keyboard.press('Tab');
        if (!await page.evaluate(() => !!document.activeElement && document.activeElement !== document.body)) {
            issues.add('keyboard');
        }
        // No DOM content, response values, URLs or exception text in the assessment.
        await writeFile(join(directory, key + '.json'), JSON.stringify({
            ...viewport, ...geometry, issues: [...issues],
        }));
        expect([...issues]).toEqual([]);
    });
}
