// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/**
 * One desktop app and its world: an empty home, its own Electron profile and a
 * Lemonade address nothing answers on, all in a temp folder, so a run never
 * touches a GAIA already running on this PC.
 */

import { execFile, spawn, spawnSync, type ChildProcess } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { delimiter, dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import { _electron, expect, test as base, type ElectronApplication, type Page } from '@playwright/test';

const HERE = dirname(fileURLToPath(import.meta.url));
export const WEBUI = resolve(HERE, '..');
const HOOKS = join(HERE, 'main-hooks.cjs');
const SCREENS = process.env.GAIA_DESKTOP_E2E_SCREENS || join(HERE, 'test-results', 'screens');

const require = createRequire(import.meta.url);
const electronPath = require('electron') as string;
const processTree = require('../services/process-tree.cjs') as {
    listProcesses: (opts: { execFile: unknown }) => Promise<{ pid: number; ppid: number; command: string }[]>;
    descendantsFromTable: (table: unknown, root: number) => { descendants: Proc[]; skipped: Proc[] };
    pidAlive: (pid: number) => boolean;
    taskkillExe: () => string;
};

/** The OS process table. The app gives up on it after 20 s; a busy CI runner can need longer. */
const listProcesses = () =>
    processTree.listProcesses({
        execFile: (cmd: string, args: string[], opts: object, done: (err: Error | null, out: string) => void) => execFile(cmd, args, { ...opts, timeout: 120_000 }, done),
    });

export const APP_VERSION = (JSON.parse(readFileSync(join(WEBUI, 'package.json'), 'utf-8')) as { version: string }).version;

export interface Proc {
    pid: number;
    command: string;
}

/** What main-hooks.cjs recorded in the main process. */
export interface Seen {
    links: string[];
    dialogs: { title: string; message: string; detail?: string }[];
    focused: number;
}

function endTree(pid: number): void {
    if (process.platform === 'win32') spawnSync(processTree.taskkillExe(), ['/T', '/F', '/PID', String(pid)], { stdio: 'ignore', windowsHide: true });
    else process.kill(pid, 'SIGKILL');
}

/** The gaia program, as a path: dev QA mode takes nothing else. */
function gaiaProgram(): string {
    const name = process.platform === 'win32' ? 'gaia.exe' : 'gaia';
    const named = process.env.GAIA_DESKTOP_E2E_GAIA;
    const looked = named ? [named] : (process.env.PATH ?? '').split(delimiter).filter(Boolean).map((dir) => join(dir, name));
    const found = looked.find((path) => existsSync(path));
    if (!found) throw new Error(`No ${named ?? `${name} on PATH`}. Run \`pip install -e ".[ui]"\`, or set GAIA_DESKTOP_E2E_GAIA to a gaia program.`);
    return found;
}

/** A port nothing listens on. */
function closedPort(): Promise<number> {
    return new Promise((done, fail) => {
        const probe = createServer();
        probe.once('error', fail);
        probe.listen(0, '127.0.0.1', () => {
            const { port } = probe.address() as { port: number };
            probe.close(() => done(port));
        });
    });
}

export class DesktopApp {
    readonly root = mkdtempSync(join(tmpdir(), 'gaia-desktop-e2e-'));
    readonly home = join(this.root, 'home');
    private readonly userData = join(this.root, 'electron');
    private env: Record<string, string> = {};
    private app: ElectronApplication | null = null;
    private process: ChildProcess | null = null;
    /** Electron's own pid: on Windows Playwright's child is a wrapper around it. */
    private pid = 0;
    private others: ChildProcess[] = [];
    private started: Proc[] = [];

    constructor() {
        mkdirSync(join(this.home, '.gaia'), { recursive: true });
        mkdirSync(this.userData);
    }

    /** Write a file under ~/.gaia before the app starts. */
    gaiaFile(name: string, content: unknown): void {
        writeFileSync(join(this.home, '.gaia', name), JSON.stringify(content));
    }

    private async world(extra: Record<string, string>): Promise<Record<string, string>> {
        const nowhere = `http://127.0.0.1:${await closedPort()}`;
        const env: Record<string, string> = {};
        // Nothing of this machine's GAIA, Lemonade, proxy or Electron host may reach the app.
        for (const [name, value] of Object.entries(process.env)) {
            if (value === undefined || /^(GAIA_|LEMONADE_|ELECTRON_|APPIMAGE$|PYTHONPATH$|NODE_OPTIONS$)/i.test(name) || /^(all|https?|no)_proxy$/i.test(name)) continue;
            env[name] = value;
        }
        return {
            ...env,
            HOME: this.home,
            USERPROFILE: this.home,
            APPDATA: join(this.home, 'AppData', 'Roaming'),
            LOCALAPPDATA: join(this.home, 'AppData', 'Local'),
            XDG_CONFIG_HOME: join(this.home, '.config'),
            XDG_CACHE_HOME: join(this.home, '.cache'),
            GAIA_HOME: join(this.home, '.gaia'),
            GAIA_BIN: gaiaProgram(),
            // Dev QA mode keeps this run's backend out of any installed GAIA's records.
            GAIA_DESKTOP_E2E_USER_DATA: this.userData,
            LEMONADE_BASE_URL: `${nowhere}/api/v1`,
            // No request leaves this PC: one that tried fails fast instead.
            HTTP_PROXY: nowhere,
            HTTPS_PROXY: nowhere,
            NO_PROXY: '127.0.0.1,localhost',
            PYTHONUTF8: '1',
            // Keys never reach this PC's credential store.
            PYTHON_KEYRING_BACKEND: 'keyring.backends.null.Keyring',
            ...(process.env.GAIA_DESKTOP_E2E_PYTHONPATH ? { PYTHONPATH: process.env.GAIA_DESKTOP_E2E_PYTHONPATH } : {}),
            ...extra,
        };
    }

    /** Start the app the way `npm start` does, and wait for its window. */
    async launch(extra: Record<string, string> = {}): Promise<Page> {
        this.env = await this.world(extra);
        this.app = await _electron.launch({ executablePath: electronPath, args: this.args(), cwd: WEBUI, env: this.env, timeout: 60_000 });
        this.process = this.app.process();
        this.pid = await this.app.evaluate(() => process.pid);
        const page = await this.app.firstWindow({ timeout: 60_000 });
        // The window exists before main.cjs loads the UI into it.
        await page.waitForURL(/index\.html\?api=/, { timeout: 60_000 });
        return page;
    }

    private args(): string[] {
        // Chromium's sandbox needs a setuid helper no CI runner has; the .deb and AppImage pass this too.
        return ['-r', HOOKS, WEBUI, ...(process.platform === 'linux' ? ['--no-sandbox'] : [])];
    }

    /** Start the app again, as a second click on its icon does; resolves with how that one exited. */
    async launchAgain(): Promise<number | null> {
        const second = spawn(electronPath, this.args(), { cwd: WEBUI, env: this.env, stdio: 'ignore', windowsHide: true, detached: process.platform !== 'win32' });
        this.others.push(second);
        await expect.poll(() => second.exitCode ?? second.signalCode, { message: 'the second launch exits on its own', timeout: 60_000 }).not.toBeNull();
        return second.exitCode;
    }

    get main(): ElectronApplication {
        if (!this.app) throw new Error('The app has not been launched');
        return this.app;
    }

    get running(): boolean {
        return !!this.process && this.process.exitCode === null && this.process.signalCode === null;
    }

    seen(): Promise<Seen> {
        return this.main.evaluate(() => (globalThis as unknown as { desktopE2E: Seen }).desktopE2E);
    }

    /** Each window's state, as the OS has it. */
    windows(): Promise<{ visible: boolean; minimized: boolean; url: string }[]> {
        return this.main.evaluate(({ BrowserWindow }) =>
            BrowserWindow.getAllWindows().map((w) => ({ visible: w.isVisible(), minimized: w.isMinimized(), url: w.webContents.getURL() })),
        );
    }

    /** Press the window's own close button. */
    closeWindow(): Promise<void> {
        return this.main.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].close());
    }

    /** Every process the app has started and not yet stopped, Electron's own helpers included. */
    async children(): Promise<Proc[]> {
        const { descendants, skipped } = processTree.descendantsFromTable(await listProcesses(), this.pid);
        this.started = [...descendants, ...skipped];
        return this.started;
    }

    /** The app's process has ended by itself; resolves with its exit code. */
    async exited(): Promise<number | null> {
        await expect.poll(() => this.running, { message: 'the app quits', timeout: 90_000 }).toBe(false);
        return this.process?.exitCode ?? null;
    }

    /** Which of *procs* still run. A pid the OS gave to something else since is not one of them. */
    async stillRunning(procs: Proc[]): Promise<Proc[]> {
        if (!procs.some((p) => processTree.pidAlive(p.pid))) return [];
        const now = new Map((await listProcesses()).map((p) => [p.pid, p.command]));
        return procs.filter((p) => now.get(p.pid) === p.command);
    }

    /** Save the window for people to look at. */
    async shot(page: Page, name: string): Promise<void> {
        mkdirSync(SCREENS, { recursive: true });
        await page.screenshot({ path: join(SCREENS, `${process.platform}-${name}.png`) });
    }

    /** Quit the way the tray's Quit does, and wait for the app's process to end. */
    async quit(): Promise<number | null> {
        await this.main.evaluate(({ app }) => void setImmediate(() => app.quit()));
        return this.exited();
    }

    /** GAIA's daemon, which the backend starts in the background. It outlives the app on purpose, for a while. */
    async daemon(): Promise<Proc> {
        const record = join(this.home, '.gaia', 'host', 'instance.json');
        await expect.poll(() => existsSync(record), { message: 'the daemon records itself', timeout: 120_000 }).toBe(true);
        const { pid } = JSON.parse(readFileSync(record, 'utf-8')) as { pid: number };
        const proc = (await listProcesses()).find((p) => p.pid === pid);
        if (!proc) throw new Error(`${record} names pid ${pid}, which is not running`);
        return proc;
    }

    /** What a failed test left on screen; nothing when the app has gone. */
    async lastLook(path: string): Promise<void> {
        const page = this.running ? this.app?.windows()[0] : undefined;
        await page?.screenshot({ path, timeout: 10_000 }).catch((err: Error) => console.warn(`no screenshot of the window: ${err.message}`));
    }

    /** The app's own log, which holds its backend's output too. */
    get log(): string {
        const file = join(this.home, '.gaia', 'electron-main.log');
        return existsSync(file) ? readFileSync(file, 'utf-8') : `(${file} was never written)`;
    }

    /** End whatever the test left running, and delete its folder. */
    async dispose(): Promise<void> {
        for (const child of [this.process, ...this.others]) {
            if (!child?.pid || child.exitCode !== null || child.signalCode !== null) continue;
            if (process.platform === 'win32') endTree(child.pid);
            // Its own process group, which its backend shares.
            else process.kill(-child.pid, 'SIGKILL');
        }
        // What a failed quit left behind, and the daemon when nothing above reached it.
        const record = join(this.home, '.gaia', 'host', 'instance.json');
        const daemon = existsSync(record) ? (JSON.parse(readFileSync(record, 'utf-8')) as { pid: number }).pid : 0;
        if (daemon && processTree.pidAlive(daemon)) this.started.push(...(await listProcesses()).filter((p) => p.pid === daemon && /gaia/i.test(p.command)));
        for (const { pid } of await this.stillRunning(this.started)) endTree(pid);
        try {
            rmSync(this.root, { recursive: true, force: true, maxRetries: 10, retryDelay: 500 });
        } catch (err) {
            console.warn(`could not delete ${this.root}: ${(err as Error).message}`);
        }
    }
}

export const test = base.extend<{ desktop: DesktopApp }>({
    desktop: async ({}, use, info) => {
        const desktop = new DesktopApp();
        await use(desktop);
        if (info.status !== info.expectedStatus) {
            await desktop.lastLook(info.outputPath('window.png'));
            const log = info.outputPath('app.log');
            writeFileSync(log, desktop.log);
            await info.attach('app-log', { path: log, contentType: 'text/plain' });
        }
        await desktop.dispose();
    },
});

export { expect };
