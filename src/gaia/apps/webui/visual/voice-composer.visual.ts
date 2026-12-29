// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
import { expect, test } from '@playwright/test';
import { ANSWER_SESSION, mockApi, useLocale, useTheme } from './fixtures';

for (const width of [360, 1440]) {
    for (const chat of [false, true]) {
        test(`voice controls stay beside Send at ${width}px in ${chat ? 'chat' : 'new chat'}`, async ({ page }, info) => {
            await page.setViewportSize({ width, height: 840 });
            await mockApi(page);
            await useLocale(page, 'en');
            await useTheme(page, info.project.name === 'dark' ? 'dark' : 'light');
            await page.addInitScript(() => {
                navigator.mediaDevices.getUserMedia = () => Promise.reject(new DOMException('Denied', 'NotAllowedError'));
            });
            await page.goto(chat ? '/#' + ANSWER_SESSION : '/');
            const row = page.locator('.composer-row:visible');
            const command = row.locator('.voice-command');
            await expect(command).toBeVisible();
            const send = row.locator('.composer-send');
            const check = async () => {
                await expect(send).toBeInViewport({ ratio: 1 });
                expect(await row.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
                expect(Math.abs((await command.boundingBox())!.y - (await send.boundingBox())!.y)).toBeLessThan(3);
            };
            await check();
            await row.locator('..').screenshot({ path: info.outputPath('idle.png') });
            await command.click();
            await expect(row.getByRole('alert')).toBeVisible();
            await check();
            await row.locator('..').screenshot({ path: info.outputPath('denied.png') });
        });
    }
}
