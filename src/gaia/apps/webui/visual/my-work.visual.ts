// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/** My work tasks in a real browser: quick, slow, refused, crowded and by keyboard. */

import { expect, test, type Page } from '@playwright/test';

import { mockApi, NOW, useLocale, useTheme } from './fixtures';
import { calendarDay, emptyDesk, fullDesk, withWork, type WorkScene } from './work-scenes';

const later = (ms: number) => new Promise<void>((done) => { setTimeout(done, ms); });

async function tasks(page: Page, scene: WorkScene = {}, theme: 'light' | 'dark' = 'light') {
    await page.clock.setFixedTime(NOW);
    await mockApi(page);
    await useLocale(page, 'en');
    await useTheme(page, theme);
    const state = await withWork(page, scene);
    await page.goto('/');
    await page.locator('.new-chat .composer-input').waitFor();
    await page.locator('[data-destination="my-work"]').click();
    await page.locator('.work-tabs button').nth(1).click();
    const panel = page.locator('.work-panel');
    await expect(panel.getByRole('textbox', { name: 'Add a task' })).toBeVisible();
    return { state, panel, line: panel.getByRole('textbox', { name: 'Add a task' }) };
}

test('three quick ticks on a slow disk all stay ticked', async ({ page }) => {
    const { state, panel } = await tasks(page, { onSave: async () => { await later(500); } });
    for (const title of ['Send beta invites', 'Draft the press release', 'Measure the pantry']) {
        const box = panel.getByRole('checkbox', { name: `Complete “${title}”` });
        await box.click();
        // The tick shows at once, long before the save lands.
        await expect(panel.getByRole('checkbox', { name: new RegExp(`“${title}”`) })).toBeChecked({ timeout: 250 });
    }
    await expect.poll(() => state.desk.tasks!.filter((t) => t.status === 'done').length, { timeout: 8000 }).toBe(4);
});

test('five tasks typed in a row all arrive, in one new list', async ({ page }) => {
    const { state, panel, line } = await tasks(page, { desk: emptyDesk(), onSave: async () => { await later(300); } });
    const words = ['Water the ferns', 'Return the drill', 'Call mum', 'Book the dentist', 'Find the passport'];
    for (const word of words) {
        await page.keyboard.type(word);
        await page.keyboard.press('Enter');
        await expect(line).toHaveValue('');
        await expect(line).toBeFocused();
    }
    await expect.poll(() => state.desk.tasks!.map((t) => t.title).sort(), { timeout: 8000 }).toEqual([...words].sort());
    expect(state.desk.projects.map((p) => p.name)).toEqual(['My tasks']);
    for (const word of words) await expect(panel.getByRole('checkbox', { name: `Complete “${word}”` })).toBeVisible();
});

test('a refused task is kept and Try again saves it once', async ({ page }) => {
    let refuse = true;
    const { state, panel, line } = await tasks(page, { onSave: async () => refuse ? { status: 500 } : undefined });
    await line.fill('Pay the deposit');
    await line.press('Enter');
    const alert = panel.getByRole('alert').filter({ hasText: 'Pay the deposit' });
    await expect(alert).toBeVisible();
    refuse = false;
    await alert.getByRole('button').first().click();
    await expect(alert).toHaveCount(0);
    expect(state.desk.tasks!.filter((t) => t.title === 'Pay the deposit')).toHaveLength(1);
});

test('a tick that cannot be saved goes back and says which task', async ({ page }) => {
    const { panel } = await tasks(page, { onSave: async () => ({ status: 500 }) });
    await panel.getByRole('checkbox', { name: 'Complete “Measure the pantry”' }).click();
    await expect(panel.getByRole('alert').filter({ hasText: 'Measure the pantry' })).toBeVisible();
    await expect(panel.getByRole('checkbox', { name: 'Complete “Measure the pantry”' })).not.toBeChecked();
});

test('a task added while another window saves keeps both changes', async ({ page }) => {
    let clash = true;
    const { state, line } = await tasks(page, {
        onSave: async (_body, desk) => {
            if (!clash) return;
            clash = false;
            desk.projects[0].next_step = 'Changed in another window';
            desk.revision++;
        },
    });
    await line.fill('Order the cake');
    await line.press('Enter');
    await expect.poll(() => state.desk.tasks!.some((t) => t.title === 'Order the cake'), { timeout: 8000 }).toBe(true);
    expect(state.desk.projects.map((p) => p.next_step)).toContain('Changed in another window');
});

test('a list can be added to, ticked and undone without a mouse', async ({ page }) => {
    const { state, panel, line } = await tasks(page);
    await line.focus();
    await page.keyboard.type('Buy stamps');
    await page.keyboard.press('Tab');
    await expect(panel.getByRole('combobox', { name: 'When' })).toBeFocused();
    await page.keyboard.press('T');
    await line.focus();
    await page.keyboard.press('Enter');
    await expect.poll(() => state.desk.tasks!.find((t) => t.title === 'Buy stamps')?.planned_date).toBe(calendarDay(0));
    await panel.getByRole('checkbox', { name: 'Complete “Buy stamps”' }).focus();
    await page.keyboard.press('Space');
    await expect.poll(() => state.desk.tasks!.find((t) => t.title === 'Buy stamps')?.status).toBe('done');
    // Focus never falls back to the page.
    await expect.poll(() => page.evaluate(() => !!document.activeElement?.closest('.work-panel'))).toBe(true);
    await panel.getByRole('button', { name: 'Undo' }).press('Enter');
    await expect.poll(() => state.desk.tasks!.find((t) => t.title === 'Buy stamps')?.status).toBe('open');
});

test('a task refused after I moved on is still offered back, with the keyboard kept in place', async ({ page }) => {
    let refuse = true;
    const { state, panel, line } = await tasks(page, { onSave: async () => { await later(400); return refuse ? { status: 500 } : undefined; } });
    await line.fill('Pay the deposit');
    await line.press('Enter');
    await panel.locator('.work-tabs button').first().click();
    const alert = panel.getByRole('alert').filter({ hasText: 'Pay the deposit' });
    await expect(alert).toBeVisible();
    refuse = false;
    await alert.getByRole('button', { name: 'Try again' }).focus();
    await page.keyboard.press('Enter');
    await expect.poll(() => state.desk.tasks!.filter((t) => t.title === 'Pay the deposit').length).toBe(1);
    await expect(alert).toHaveCount(0);
    await expect.poll(() => page.evaluate(() => !!document.activeElement?.closest('.work-panel'))).toBe(true);
});

test('a double-click on Undo takes back one tick', async ({ page }) => {
    const { state, panel } = await tasks(page);
    const done = () => state.desk.tasks!.filter((t) => t.status === 'done').length;
    for (const title of ['Send beta invites', 'Measure the pantry']) await panel.getByRole('checkbox', { name: `Complete “${title}”` }).click();
    await expect.poll(done).toBe(3);
    await expect(panel.locator('.work-task-undo [role=status]')).toContainText('Measure the pantry');
    await panel.getByRole('button', { name: 'Undo' }).dblclick();
    await expect.poll(done).toBe(2);
    await later(600);
    expect(done()).toBe(2);
});

test('half a task survives a look at another tab', async ({ page }) => {
    const { panel, line } = await tasks(page);
    await line.pressSequentially('Call the pl');
    await panel.locator('.work-tabs button').first().click();
    await panel.locator('.work-tabs button').nth(1).click();
    await expect(line).toHaveValue('Call the pl');
});

test('a new task appears at the top of a crowded project', async ({ page }) => {
    const desk = fullDesk();
    const [first] = desk.tasks!;
    desk.tasks = Array.from({ length: 14 }, (_, i) => ({ ...first, id: `d0000000-0000-4000-8000-${String(i).padStart(12, '0')}`, title: `Task ${i + 1}` }));
    const { panel } = await tasks(page, { desk });
    await panel.locator('.work-tabs button').first().click();
    await panel.locator('.work-folder').first().click();
    await panel.getByRole('textbox', { name: 'Add a task' }).fill('Right here');
    await page.keyboard.press('Enter');
    await expect(panel.locator('.work-task-row').first()).toContainText('Right here');
    await expect(panel.locator('.work-task-row').first()).toBeInViewport();
    if (process.env.TOUR_OUT) await page.screenshot({ path: `${process.env.TOUR_OUT}/added-on-top.png` });
});

test('Escape clears the search before it closes My work', async ({ page }) => {
    const { panel } = await tasks(page);
    const search = panel.getByRole('searchbox');
    await search.fill('beta');
    await search.press('Escape');
    await expect(search).toHaveValue('');
    await expect(panel).toBeVisible();
    await search.press('Escape');
    await expect(panel).toHaveCount(0);
});

for (const [name, width, height, scheme] of [
    ['a short window', 1280, 560, 'light'], ['a phone', 390, 780, 'light'], ['dark', 1280, 800, 'dark'],
] as const) {
    test(`sixty tasks stay readable in ${name}`, async ({ page }) => {
        await page.setViewportSize({ width: 1280, height });
        const desk = fullDesk();
        const [first] = desk.tasks!;
        desk.tasks = Array.from({ length: 60 }, (_, i) => ({
            ...first, id: `d0000000-0000-4000-8000-${String(i).padStart(12, '0')}`, title: `Task ${i + 1}`,
            due_date: null, planned_date: i % 4 === 3 ? null : calendarDay((i % 4) - 1),
        }));
        const { panel, line } = await tasks(page, { desk }, scheme);
        await page.setViewportSize({ width, height });
        await expect(line).toBeInViewport();
        await expect(panel.locator('.work-task-row').first()).toBeInViewport();
        // Nothing scrolls sideways, whatever the width.
        expect(await panel.evaluate((el) => [el, ...el.querySelectorAll('.work-body')]
            .every((box) => box.scrollWidth <= box.clientWidth + 1))).toBe(true);
        if (process.env.TOUR_OUT) await page.screenshot({ path: `${process.env.TOUR_OUT}/sixty-${name.replace(/ /g, '-')}.png` });
        await panel.locator('.work-body').evaluate((el) => { el.scrollTop = el.scrollHeight; });
        if (process.env.TOUR_OUT) await page.screenshot({ path: `${process.env.TOUR_OUT}/sixty-${name.replace(/ /g, '-')}-end.png` });
    });
}

test('in a narrow panel the title, search, tabs and page share one edge', async ({ page }) => {
    const { panel } = await tasks(page);
    for (const width of [640, 500, 360]) {
        await page.setViewportSize({ width, height: 640 });
        const lefts = await panel.evaluate((el) => ['.work-head h1', '.work-search', '.work-tabs button', '.work-page']
            .map((part) => Math.round(el.querySelector(part)!.getBoundingClientRect().left)));
        expect(new Set(lefts).size, `${width}px: ${lefts}`).toBe(1);
    }
    expect(await panel.locator('.work-tabs').evaluate((el) => el.scrollWidth - el.clientWidth), 'every tab fits a 360px phone').toBeLessThanOrEqual(0);
    await page.setViewportSize({ width: 300, height: 640 });
    const last = panel.locator('.work-tabs button').last();
    await last.focus();
    const [tab, row] = [(await last.boundingBox())!, (await panel.locator('.work-tabs').boundingBox())!];
    expect(row.x + row.width - tab.x - tab.width, 'the last tab touches the edge').toBeGreaterThanOrEqual(12);
});

for (const width of [1280, 360]) {
    test(`a task refused after My work closed is said out loud (${width}px)`, async ({ page }) => {
        await page.setViewportSize({ width: 1280, height: 720 });
        const { panel, line } = await tasks(page, { onSave: async () => { await later(700); return { status: 500 }; } });
        await page.setViewportSize({ width, height: 720 });
        await line.fill('Pay the deposit');
        await line.press('Enter');
        await panel.getByRole('button', { name: 'Close' }).click();
        await expect(panel).toHaveCount(0);
        const notice = page.locator('.app-notice').filter({ hasText: 'wasn’t saved' });
        await expect(notice).toBeVisible();
        await expect(notice).not.toContainText('Pay the deposit');
        if (process.env.TOUR_OUT) await page.screenshot({ path: `${process.env.TOUR_OUT}/unsaved-away-${width}.png` });
        await notice.getByRole('button').click();
        await expect(panel.getByRole('alert').filter({ hasText: 'Pay the deposit' })).toBeVisible();
    });
}

test('Back names the page it returns to, and the header gets an edge once a page slides under it', async ({ page }) => {
    const { panel } = await tasks(page);
    await page.setViewportSize({ width: 1280, height: 600 });
    await panel.locator('.work-tabs button').first().click();
    await panel.locator('.work-body').getByText('Autumn release').first().click();
    await expect(panel.getByRole('button', { name: 'Back to My work' })).toBeVisible();
    const body = panel.locator('.work-body');
    const edge = () => body.evaluate((el) => getComputedStyle(el).borderTopColor);
    expect(await edge()).toBe('rgba(0, 0, 0, 0)');
    await body.evaluate((el) => { el.scrollTop = 200; });
    await expect.poll(edge).not.toBe('rgba(0, 0, 0, 0)');
    if (process.env.TOUR_OUT) await page.screenshot({ path: `${process.env.TOUR_OUT}/scrolled.png` });
    await panel.locator('[data-work-action="edit-task"]').first().click();
    const back = panel.getByRole('button', { name: 'Back to Autumn release' });
    if (process.env.TOUR_OUT) await page.screenshot({ path: `${process.env.TOUR_OUT}/back-to-project.png` });
    // The words are part of the button, not a label beside it.
    await back.getByText('Autumn release').click();
    await expect(panel.locator('.work-book h2')).toHaveText('Autumn release');
    // Coming back to the window checks the files again. The name must not blink away under the pointer.
    await panel.locator('[data-work-action="edit-task"]').first().click();
    await expect(back).toBeVisible();
    await page.route((url) => url.pathname.endsWith('/api/documents'), () => { /* never answers */ });
    await page.evaluate(() => window.dispatchEvent(new Event('focus')));
    await page.waitForTimeout(300);
    await expect(back).toBeVisible();
    await page.setViewportSize({ width: 390, height: 700 });
    expect((await back.boundingBox())!.height).toBeGreaterThanOrEqual(44);
});

test('an overdue task on Home is red, and followed things show what they are', async ({ page }) => {
    const { panel } = await tasks(page);
    await panel.locator('.work-tabs button').nth(4).click();
    const icons = await panel.locator('.work-follows .work-main > svg:first-child').evaluateAll((all) => all.map((el) => el.getAttribute('class')));
    expect(new Set(icons).size, icons.join()).toBeGreaterThan(1);
    if (process.env.TOUR_OUT) await page.screenshot({ path: `${process.env.TOUR_OUT}/following-icons.png` });
    await panel.getByRole('button', { name: 'Close', exact: true }).click();
    const label = page.locator('.day-paper[data-overdue] .day-label > span');
    await expect(label).toHaveText('Overdue');
    const danger = await page.evaluate(() => {
        const probe = document.body.appendChild(document.createElement('i'));
        probe.style.color = 'var(--danger)';
        const color = getComputedStyle(probe).color;
        probe.remove();
        return color;
    });
    await expect(label).toHaveCSS('color', danger);
});

for (const width of [1280, 390]) {
    test(`a Home card never shows its far side, even in a browser that would draw it (${width}px)`, async ({ page }) => {
        const { panel } = await tasks(page);
        await panel.getByRole('button', { name: 'Close', exact: true }).click();
        await page.setViewportSize({ width, height: 844 });
        const card = page.locator('.day-paper').first();
        // Safari ignores backface-visibility here, so the far side must be hidden outright.
        const drawn = () => card.evaluate((el) => ['.day-face', '.day-reverse'].filter((side) => {
            const style = getComputedStyle(el.querySelector(side)!);
            return style.visibility === 'visible' && style.opacity !== '0';
        }));
        await expect.poll(drawn).toEqual(['.day-face']);
        await card.locator('.day-turn').click();
        await expect.poll(drawn).toEqual(['.day-reverse']);
        await card.locator('.day-turn').click();
        await expect.poll(drawn).toEqual(['.day-face']);
    });
}

test('a followed file shows its own icon and plain words, and its question fills a phone', async ({ page }) => {
    const { panel } = await tasks(page);
    await panel.locator('.work-tabs button').nth(4).click();
    await panel.locator('.work-follows .work-main').filter({ hasText: 'Q3 budget.xlsx' }).click();
    await expect(panel.locator('.work-calendar svg')).toHaveClass(/lucide-file-text/);
    await expect(panel.locator('.work-follow')).toContainText('This file was updated in your library.');
    await panel.getByRole('button', { name: 'Ask about this file' }).click();
    await page.setViewportSize({ width: 390, height: 800 });
    expect(await page.locator('.work-panel').boundingBox()).toEqual({ x: 0, y: 0, width: 390, height: 800 });
    if (process.env.TOUR_OUT) await page.screenshot({ path: `${process.env.TOUR_OUT}/file-phone.png` });
});
