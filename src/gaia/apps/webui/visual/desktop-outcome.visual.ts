// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
import { expect, test } from '@playwright/test';
import { ANSWER_SESSION, NOW, mockApi, useLocale, useTheme } from './fixtures';

test('a reopened desktop turn keeps the unverified outcome above its individual reads', async ({ page }, info) => {
    await page.clock.setFixedTime(NOW);
    await mockApi(page);
    await useTheme(page, info.project.name === 'dark' ? 'dark' : 'light');
    await useLocale(page, 'en');
    await page.emulateMedia({ reducedMotion: 'reduce' });
    const step = { type: 'tool', tool: 'pc_app', active: false, label: 'Desktop', success: true };
    const common = { session_id: ANSWER_SESSION, created_at: NOW.toISOString(), rag_sources: null };
    await page.route(url => url.pathname === '/api/sessions/' + ANSWER_SESSION + '/messages', route =>
        route.fulfill({ json: { total: 2, messages: [
            { ...common, id: 1, role: 'user', content: 'Find the Stopwatch button in Clock and click it once.' },
            { ...common, id: 2, role: 'assistant', content: "I couldn't verify the change. I stopped without trying again. Check the app before continuing.",
                agent_steps: [
                    { ...step, id: 1, timestamp: 1, tool: 'load_skill', detail: '{"name":"computer-use"}' },
                    ...Array.from({ length: 6 }, (_, i) => ({
                        ...step, id: i + 2, timestamp: i + 2, detail: '{"operation":"controls","app":"app:clock"}',
                    })),
                    { ...step, id: 8, timestamp: 8, success: false, desktopObservation: 'unconfirmed',
                        detail: '{"operation":"click","app":"app:clock","control":"Stopwatch [abcdef123456]"}' },
                ] },
        ] } }));
    await page.goto('/#' + ANSWER_SESSION);
    const answer = page.locator('.msg-assistant');
    await expect(answer.getByText('Click not verified', { exact: true })).toBeVisible();
    await expect(answer.getByText('Inspected controls')).not.toBeVisible();
    await expect(answer).not.toContainText('abcdef123456');
    await expect(answer).toBeInViewport();
    await page.evaluate(() => document.fonts.ready);
    await answer.screenshot({ path: info.outputPath('reopened.png'), animations: 'disabled' });
});
