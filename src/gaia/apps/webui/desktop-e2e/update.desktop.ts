// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/**
 * The real electron-updater against a feed on this PC: what it finds, checks
 * and tells the user. No installer runs; the "installer" is random bytes.
 */

import { createHash, randomBytes } from 'node:crypto';
import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import { createServer, type Server } from 'node:http';
import { join } from 'node:path';

import type { Locator, Page } from '@playwright/test';

import { APP_VERSION, DesktopApp, expect, test as base } from './harness';

// electron-updater never replaces a macOS build of GAIA (#7061).
base.skip(process.platform === 'darwin', 'macOS updates are downloaded by hand');

const NEWER = '99.0.0';
const MANIFEST = process.platform === 'win32' ? 'latest.yml' : process.arch === 'arm64' ? 'latest-linux-arm64.yml' : 'latest-linux.yml';
const INSTALLER = process.platform === 'win32' ? 'gaia-e2e-setup.exe' : 'gaia-e2e.AppImage';

class Feed {
    /** What the manifest promises. */
    readonly release = randomBytes(256 * 1024);
    /** What a download gets. */
    served = this.release;
    version = NEWER;
    readonly requests: string[] = [];
    private server: Server | null = null;

    async start(): Promise<string> {
        const server = createServer((req, res) => {
            const name = new URL(req.url ?? '/', 'http://feed').pathname.slice(1);
            this.requests.push(name);
            if (name === MANIFEST) res.end(this.manifest());
            else if (name === INSTALLER) res.writeHead(200, { 'Content-Length': this.served.length }).end(this.served);
            else res.writeHead(404).end();
        });
        this.server = server;
        await new Promise<void>((done) => server.listen(0, '127.0.0.1', done));
        return `http://127.0.0.1:${(server.address() as { port: number }).port}`;
    }

    private manifest(): string {
        const sha512 = createHash('sha512').update(this.release).digest('base64');
        return [
            `version: ${this.version}`,
            'files:',
            `  - url: ${INSTALLER}`,
            `    sha512: ${sha512}`,
            `    size: ${this.release.length}`,
            `path: ${INSTALLER}`,
            `sha512: ${sha512}`,
            "releaseDate: '2026-01-01T00:00:00.000Z'",
        ].join('\n');
    }

    stop(): void {
        this.server?.close();
        this.server?.closeAllConnections();
    }
}

const test = base.extend<{ feed: Feed; page: Page }>({
    feed: async ({}, use) => {
        const feed = new Feed();
        await use(feed);
        feed.stop();
    },
    /** The app past first-run setup, taking its updates from *feed*. */
    page: async ({ desktop, feed }, use) => {
        const config = join(desktop.root, 'dev-app-update.yml');
        writeFileSync(config, 'provider: generic\nurl: http://127.0.0.1:1\nupdaterCacheDirName: gaia-e2e-updater\n');
        const appImage = join(desktop.root, 'running.AppImage');
        writeFileSync(appImage, 'the version now running');
        const page = await desktop.launch({
            GAIA_UPDATE_FEED_URL: await feed.start(),
            GAIA_DESKTOP_E2E_UPDATE_CONFIG: config,
            // A source build fetches the update's backend from PyPI ahead of the restart; this stops that.
            GAIA_LOCAL_WHEEL: 'none',
            ...(process.platform === 'linux' ? { APPIMAGE: appImage } : {}),
        });
        // Settings opens only past first-run setup, which setup.journey.ts walks for real.
        await page.route('**/api/setup/check*', (route) => route.fulfill({ json: { ready: true, stage: null, reasons: [], steps: [] } }));
        await page.reload();
        await use(page);
    },
});

const chip = (page: Page) => page.locator('.update-chip');

/** Settings → General → Updates, opened the way a user does. */
async function updatesSettings(page: Page): Promise<Locator> {
    await page.getByRole('button', { name: 'Settings', exact: true }).first().click();
    const section = page.locator('details').filter({ has: page.locator('#updates-label') });
    await expect(section).toBeVisible();
    if (!(await section.evaluate((d: HTMLDetailsElement) => d.open))) await section.locator('summary').click();
    return section;
}

/** The app checks by itself shortly after it starts. */
async function firstCheck(feed: Feed): Promise<void> {
    await expect.poll(() => feed.requests, { message: 'the app asks the feed by itself' }).toContain(MANIFEST);
}

/** The installer electron-updater kept, once it has accepted one. */
function kept(desktop: DesktopApp): Buffer | null {
    const cache = process.platform === 'win32' ? join(desktop.home, 'AppData', 'Local') : join(desktop.home, '.cache');
    const file = join(cache, 'gaia-e2e-updater', 'pending', INSTALLER);
    return existsSync(file) ? readFileSync(file) : null;
}

test('finds a newer version, downloads it and offers the restart', async ({ page, desktop, feed }) => {
    await expect(chip(page)).toContainText(`GAIA ${NEWER} is ready`);
    await expect(chip(page).getByRole('button', { name: 'Restart to update' })).toBeVisible();
    await desktop.shot(page, 'update-ready');
    expect(feed.requests.filter((name) => name === INSTALLER)).toHaveLength(1);
    expect(kept(desktop)?.equals(feed.release), 'the file kept is the one the feed published').toBe(true);

    const updates = await updatesSettings(page);
    await expect(updates).toContainText(`Running GAIA ${APP_VERSION}. GAIA ${NEWER} is ready`);
    expect((await desktop.seen()).dialogs).toEqual([]);
});

test('refuses a corrupted download, says so, and takes a good one later', async ({ page, desktop, feed }) => {
    feed.served = randomBytes(feed.release.length);
    const updates = await updatesSettings(page);

    // The check nobody asked for: no alarm, but never "up to date" either.
    await expect(updates).toContainText("The last check didn't finish: the download arrived damaged");
    await expect(updates).not.toContainText('GAIA is up to date');
    await expect(chip(page)).toHaveCount(0);

    await updates.getByRole('button', { name: 'Check for updates' }).click();
    await expect(chip(page)).toContainText('Update check failed');
    await expect(updates).toContainText('Update check failed: the download arrived damaged');
    await expect(page.getByRole('button', { name: 'Restart to update' })).toHaveCount(0);
    await desktop.shot(page, 'update-refused');
    expect(kept(desktop)).toBeNull();
    expect(desktop.log, 'the log names the check that failed').toContain('sha512 checksum mismatch');

    // Still the same working app: the next check gets the real file.
    feed.served = feed.release;
    await updates.getByRole('button', { name: 'Check for updates' }).click();
    await expect(chip(page)).toContainText(`GAIA ${NEWER} is ready`);
    expect(kept(desktop)?.equals(feed.release)).toBe(true);
    expect((await desktop.seen()).dialogs).toEqual([]);
});

test('says GAIA is up to date when the feed has this version', async ({ page, desktop, feed }) => {
    feed.version = APP_VERSION;
    const updates = await updatesSettings(page);
    await firstCheck(feed);
    const before = feed.requests.length;

    await updates.getByRole('button', { name: 'Check for updates' }).click();
    await expect.poll(() => feed.requests.length).toBeGreaterThan(before);
    await expect(updates).toContainText(`Running GAIA ${APP_VERSION}. GAIA is up to date.`);
    await expect(updates).not.toContainText("The last check didn't finish");
    await expect(chip(page)).toHaveCount(0);
    expect(feed.requests).not.toContain(INSTALLER);
    expect((await desktop.seen()).dialogs).toEqual([]);
});
