// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/** The window, the preload bridge, links, closing, quitting and a second launch. */

import type { Page } from '@playwright/test';

import { APP_VERSION, expect, test, type Proc } from './harness';

// update.desktop.ts covers updates; here the updater must not go online.
const NO_UPDATES = { GAIA_DISABLE_UPDATE: '1' };

/** An empty home's first screen, which the page draws only once the backend has answered it. */
async function atSetup(page: Page): Promise<void> {
    await expect(page.locator('#setup-title')).toBeVisible({ timeout: 180_000 });
}

/** The backend, not Electron's own helpers nor the daemon every GAIA app shares. */
const backend = (procs: Proc[]) => procs.filter((p) => /chat\W+--ui/.test(p.command));

test('opens its window on the UI, talking to the backend it started', async ({ desktop }) => {
    const page = await desktop.launch(NO_UPDATES);
    await atSetup(page);
    await desktop.shot(page, 'first-window');

    const [window, ...others] = await desktop.windows();
    expect(others).toEqual([]);
    expect(window.visible).toBe(true);
    expect(await page.title()).toContain('GAIA');

    const api = new URL(page.url()).searchParams.get('api');
    const state = await page.evaluate(() => (window as any).gaiaAPI.backend.getState());
    expect(state).toMatchObject({ status: 'running', apiBase: api });
    expect((await fetch(`${api}/health`)).status).toBe(200);
    expect(await page.evaluate(() => (window as any).gaiaUpdater.getStatus())).toMatchObject({ status: 'disabled', currentVersion: APP_VERSION });
    expect((await desktop.seen()).dialogs).toEqual([]);
});

test('gives the page the preload bridge and nothing of Node', async ({ desktop }) => {
    const page = await desktop.launch(NO_UPDATES);
    const prefs = await desktop.main.evaluate(({ BrowserWindow }) => {
        const contents = BrowserWindow.getAllWindows()[0].webContents as unknown as { getLastWebPreferences: () => Electron.WebPreferences };
        const { contextIsolation, nodeIntegration, sandbox, webSecurity } = contents.getLastWebPreferences();
        return { contextIsolation, nodeIntegration, sandbox, webSecurity };
    });
    expect(prefs).toEqual({ contextIsolation: true, nodeIntegration: false, sandbox: true, webSecurity: true });

    const inPage = await page.evaluate(() => {
        const w = window as any;
        return {
            node: ['require', 'process', 'module', 'Buffer', 'global', 'ipcRenderer'].filter((name) => typeof w[name] !== 'undefined'),
            bridges: Object.keys(w).filter((name) => name.startsWith('gaia')).sort(),
        };
    });
    expect(inPage.node).toEqual([]);
    expect(inPage.bridges).toEqual(['gaiaAPI', 'gaiaBrowserPane', 'gaiaInstall', 'gaiaTerminal', 'gaiaUpdater', 'gaiaWindow']);
});

test('opens links outside the app and never navigates its window', async ({ desktop }) => {
    const page = await desktop.launch(NO_UPDATES);
    await atSetup(page);
    const home = page.url();
    const click = async (href: string, target: string) => {
        await page.evaluate(([url, where]) => {
            const link = document.createElement('a');
            link.href = url;
            link.target = where;
            document.body.append(link);
            link.click();
            link.remove();
        }, [href, target]);
    };

    await click('https://example.com/new-window', '_blank');
    await expect.poll(async () => (await desktop.seen()).links).toEqual(['https://example.com/new-window']);
    await click('https://example.com/same-window', '_self');
    await expect.poll(async () => (await desktop.seen()).links).toEqual(['https://example.com/new-window', 'https://example.com/same-window']);

    // A link to a file on this PC is refused, and the user is told why.
    await click('file:///etc/hosts', '_self');
    await expect.poll(async () => (await desktop.seen()).dialogs.map((d) => d.title)).toEqual(['Link blocked']);

    expect((await desktop.seen()).links).toHaveLength(2);
    expect((await desktop.windows()).map((w) => w.url)).toEqual([home]);
    // Playwright's locators wait forever on a navigation the app cancelled, so ask the page itself.
    expect(await page.evaluate(() => document.getElementById('setup-title')?.checkVisibility())).toBe(true);
});

test('keeps running when the window is closed, and a second launch brings it back', async ({ desktop }) => {
    const page = await desktop.launch(NO_UPDATES);
    await atSetup(page);
    const before = backend(await desktop.children());
    expect(before.length).toBeGreaterThan(0);

    // Hidden in the tray; minimized on a Linux desktop that shows no tray icons.
    const gone = async () => (await desktop.windows()).map((w) => !w.visible || w.minimized);
    await desktop.closeWindow();
    await expect.poll(gone).toEqual([true]);
    await expect.poll(async () => (await desktop.seen()).dialogs.map((d) => d.title)).toEqual(['GAIA is still running']);
    expect(await desktop.stillRunning(before)).toEqual(before);

    expect(await desktop.launchAgain()).toBe(0);
    await expect.poll(gone).toEqual([false]);
    expect((await desktop.seen()).focused).toBe(1);
    expect(backend(await desktop.children())).toEqual(before);
    await atSetup(page);

    // Told once: closing again hides it without a word.
    await desktop.closeWindow();
    await expect.poll(gone).toEqual([true]);
    expect((await desktop.seen()).dialogs).toHaveLength(1);
});

test('quits when the window is closed and the tray setting is off', async ({ desktop }) => {
    desktop.gaiaFile('tray-config.json', { tray: { minimizeToTray: false } });
    const page = await desktop.launch(NO_UPDATES);
    await atSetup(page);
    const started = await desktop.children();
    expect(backend(started).length).toBeGreaterThan(0);

    await desktop.closeWindow();
    expect(await desktop.exited()).toBe(0);
    expect(backend(await desktop.stillRunning(started))).toEqual([]);
});

test('leaves no process behind after Quit', async ({ desktop }) => {
    const page = await desktop.launch(NO_UPDATES);
    await atSetup(page);
    const daemon = await desktop.daemon();
    const started = await desktop.children();
    expect(backend(started).length).toBeGreaterThan(0);

    expect(await desktop.quit()).toBe(0);
    const left = await desktop.stillRunning([...started, daemon]);
    // The daemon is shared: it waits 30 s for another GAIA app, then goes too.
    expect(left.filter((p) => !/gaia\.daemon/.test(p.command))).toEqual([]);
    await expect.poll(() => desktop.stillRunning([...started, daemon]), { message: 'the daemon exits once no app is left', timeout: 120_000, intervals: [2_000] }).toEqual([]);
});
