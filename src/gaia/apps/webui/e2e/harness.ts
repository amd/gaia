// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/**
 * The world one setup journey runs in: an empty home, this checkout's backend,
 * and installer/headless/fake_model_server.py playing a Lemonade with nothing
 * downloaded. Everything lives in a temp folder and on ports the OS picked, so
 * a run never touches a real GAIA home or a Lemonade on this machine.
 */

import { spawn, spawnSync, type ChildProcess } from 'node:child_process';
import { chmodSync, createWriteStream, existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync, type WriteStream } from 'node:fs';
import { randomBytes } from 'node:crypto';
import { createRequire } from 'node:module';
import { createServer, type Server } from 'node:net';
import { networkInterfaces, tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import { expect, test as base, type Page } from '@playwright/test';

import { translate, type MessageKey, type Params } from '../src/i18n/registry';
import { HUB_URL } from './hub';

const HERE = dirname(fileURLToPath(import.meta.url));
export const REPO = resolve(HERE, '..', '..', '..', '..', '..');
const FAKE_SERVER = join(REPO, 'installer', 'headless', 'fake_model_server.py');
/** Holds journey_keyring.py, the keyring every GAIA process of a journey shares. */
const JOURNEY_PYTHON = join(REPO, 'src', 'gaia', 'apps', 'webui', 'e2e', 'python');
export const PYTHON = process.env.GAIA_E2E_PYTHON || 'python';
const UI_DIST = process.env.GAIA_E2E_UI_DIST || resolve(HERE, '..', 'dist');
const SCREENS = process.env.GAIA_E2E_SCREENS || join(HERE, 'test-results', 'screens');
/** A built gaiacpp for the journeys that choose it; unset, those journeys cannot run. */
export const GAIACPP = process.env.GAIA_E2E_GAIACPP || '';
const START_TIMEOUT_MS = 120_000;
/** How long one setup step may take. Real downloads on real hardware set GAIA_E2E_STEP_MINUTES. */
export const STEP_TIMEOUT_MS = Number(process.env.GAIA_E2E_STEP_MINUTES || 5) * 60_000;

const uiToken = createRequire(import.meta.url)('../services/ui-token.cjs') as { uiTokenPath: (opts?: { env?: NodeJS.ProcessEnv }) => string };
const { taskkillExe } = createRequire(import.meta.url)('../services/process-tree.cjs') as { taskkillExe: () => string };

export const CHAT_MODEL = 'Gemma-4-E4B-it-GGUF';
export const EMBEDDER = 'user.embeddinggemma-300m-GGUF';
export const UNTESTED_CHAT_MODEL = 'user.ggml-gpt-oss-20b-MXFP4-GGUF';

export type Lang = 'en' | 'ar';
export type Say = (key: MessageKey, params?: Params) => string;

export interface JourneyOptions {
    lang: Lang;
}

/** The app's own words, so a run in Arabic fails on a screen left in English. */
export function sayer(lang: Lang): Say {
    return (key, params) => translate(lang, key, params);
}

export interface FakeOptions {
    port?: number;
    /** Ids already downloaded when it starts. */
    models?: string[];
    /** `FAKE_LEMONADE_*` settings: see fake_model_server.py. */
    env?: Record<string, string>;
    /**
     * Run it as GAIA's own Lemonade: behind a key, and known only from the record
     * GAIA keeps in its home. The backend then gets no address for it, so GAIA and
     * its agents have to find it the way an installed GAIA does.
     */
    own?: boolean;
    /**
     * Serve it on this PC's network address, not loopback, so GAIA treats it as a
     * Lemonade on another PC: the setup the reporter of #10107 had.
     */
    remote?: boolean;
}

/** This PC's first non-loopback IPv4 address: what another PC would reach it by. */
export function networkAddress(): string {
    for (const list of Object.values(networkInterfaces())) {
        for (const nic of list ?? []) if (nic.family === 'IPv4' && !nic.internal) return nic.address;
    }
    throw new Error('This PC has no network address, so no journey can play a Lemonade on another PC.');
}

interface FakeRequest {
    method: string;
    path: string;
    status: number;
    model: string | null;
    body_keys: string[];
    /** A /load's llama.cpp flags, when it sent any. */
    llamacpp_args?: string;
    /** With a key set: whether the request carried it. */
    auth?: 'ok' | 'admin' | 'missing' | 'wrong';
    /** A chat request's user messages, oldest first, each cut short. */
    said?: string[];
}

/** One scripted reply of the fake model: see fake_model_server.py --script. */
export interface Rule {
    when: string;
    tool_calls?: Array<{ name: string; arguments: Record<string, unknown> }>;
    then: string;
    echo_results?: boolean;
    delay?: number;
}

/** The Lemonade version this GAIA targets, which its own server's record names. */
function lemonadeVersion(): string {
    const found = /LEMONADE_VERSION = "([^"]+)"/.exec(readFileSync(join(REPO, 'src', 'gaia', 'version.py'), 'utf-8'));
    if (!found) throw new Error('src/gaia/version.py has no LEMONADE_VERSION');
    return found[1];
}

async function freePort(): Promise<number> {
    return new Promise((done, fail) => {
        const probe = createServer();
        probe.once('error', fail);
        probe.listen(0, '127.0.0.1', () => {
            const address = probe.address();
            const port = typeof address === 'object' && address ? address.port : 0;
            probe.close(() => done(port));
        });
    });
}

function tail(path: string, lines = 40): string {
    if (!existsSync(path)) return `(${path} was never written)`;
    return readFileSync(path, 'utf-8').split(/\r?\n/).slice(-lines).join('\n');
}

const sleep = (ms: number) => new Promise((done) => setTimeout(done, ms));

/** One child with its log; killed with everything it started. */
class Service {
    private readonly log: WriteStream;
    private readonly child: ChildProcess;

    constructor(readonly name: string, readonly logPath: string, argv: string[], env: NodeJS.ProcessEnv, cwd: string) {
        this.log = createWriteStream(logPath, { flags: 'a' });
        // Its own process group on POSIX, so stop() reaches what it started.
        this.child = spawn(argv[0], argv.slice(1), { env, cwd, stdio: ['ignore', 'pipe', 'pipe'], windowsHide: true, detached: process.platform !== 'win32' });
        this.child.stdout?.pipe(this.log);
        this.child.stderr?.pipe(this.log);
    }

    get exited(): boolean {
        return this.child.exitCode !== null || this.child.signalCode !== null;
    }

    get pid(): number {
        if (!this.child.pid) throw new Error(`${this.name} has no pid: it did not start`);
        return this.child.pid;
    }

    async waitUntilServing(url: string, headers: Record<string, string> = {}): Promise<void> {
        const deadline = Date.now() + START_TIMEOUT_MS;
        while (Date.now() < deadline) {
            // Checked first: another process on this port must not pass for ours.
            if (this.exited) throw new Error(`${this.name} exited:\n${tail(this.logPath)}`);
            try {
                if ((await fetch(url, { headers, signal: AbortSignal.timeout(3_000) })).ok) return;
            } catch {
                // Not listening yet; the deadline below names the failure.
            }
            await sleep(250);
        }
        throw new Error(`${this.name} did not answer ${url} within ${START_TIMEOUT_MS / 1000} s:\n${tail(this.logPath)}`);
    }

    async stop(): Promise<void> {
        const pid = this.child.pid;
        // A setup run's `gaia init` must go too, or it outlives the test.
        if (pid && process.platform !== 'win32') {
            // The group, even when its leader already exited: what it started may not have.
            try {
                process.kill(-pid, 'SIGKILL');
            } catch (e) {
                if ((e as NodeJS.ErrnoException).code !== 'ESRCH') throw e;
            }
        } else if (pid && !this.exited) {
            spawnSync(taskkillExe(), ['/T', '/F', '/PID', String(pid)], { stdio: 'ignore' });
        }
        if (pid) {
            const deadline = Date.now() + 10_000;
            while (!this.exited && Date.now() < deadline) await sleep(50);
            if (!this.exited) throw new Error(`${this.name} (pid ${pid}) survived being killed`);
        }
        await new Promise<void>((done) => this.log.end(done));
    }
}

function alive(pid: number): boolean {
    try {
        process.kill(pid, 0);
        return true;
    } catch (e) {
        return (e as NodeJS.ErrnoException).code === 'EPERM';
    }
}

function readJson(path: string): unknown {
    if (!existsSync(path)) return null;
    try {
        return JSON.parse(readFileSync(path, 'utf-8'));
    } catch (e) {
        throw new Error(`${path} is not readable JSON: ${(e as Error).message}`);
    }
}

export class Journey {
    readonly root = mkdtempSync(join(tmpdir(), 'gaia-setup-journey-'));
    readonly home = join(this.root, 'home');
    readonly logs = join(this.root, 'logs');
    private readonly requestLog = join(this.logs, 'fake-requests.jsonl');
    private readonly script = join(this.logs, 'fake-script.json');
    private backend: Service | null = null;
    private fake: Service | null = null;
    private usersServer: Service | null = null;
    private readonly usersLog = join(this.logs, 'users-server-requests.jsonl');
    private backendPort = 0;
    private lemonadePort = 0;
    private lemonadeHost = '127.0.0.1';
    /** Set when the fake runs as GAIA's own server: the key it requires. */
    private ownKey = '';
    private readonly listeners: Server[] = [];

    constructor() {
        mkdirSync(this.home);
        mkdirSync(this.logs);
        // Keys go to a file in the journey's home, never this PC's credential store; keyring
        // reads this config even in a frozen agent (Windows: LOCALAPPDATA, else XDG_CONFIG_HOME).
        const config = `[backend]\ndefault-keyring = journey_keyring.JourneyKeyring\nkeyring-path = ${JOURNEY_PYTHON}\n`;
        for (const root of [join(this.home, 'AppData', 'Local', 'Python Keyring'), join(this.home, '.config', 'python_keyring')]) {
            mkdirSync(root, { recursive: true });
            writeFileSync(join(root, 'keyringrc.cfg'), config);
        }
    }

    get url(): string {
        return `http://127.0.0.1:${this.backendPort}`;
    }

    /** The API token file the backend writes into this journey's home. */
    get tokenFile(): string {
        return uiToken.uiTokenPath({ env: this.env() });
    }

    get lemonadeUrl(): string {
        return `http://${this.lemonadeHost}:${this.lemonadePort}/api/v1`;
    }

    private env(extra: Record<string, string> = {}): NodeJS.ProcessEnv {
        const env: NodeJS.ProcessEnv = { ...process.env };
        // Nothing of this machine's GAIA, Lemonade or proxy may reach the journey.
        for (const name of Object.keys(env)) {
            if (/^(GAIA_|LEMONADE_|PYTHONPATH$|VIRTUAL_ENV_DISABLE)/.test(name) || /^(all|http|https)_proxy$/i.test(name)) delete env[name];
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
            HF_HOME: join(this.home, '.cache', 'huggingface'),
            PYTHONUTF8: '1',
            PYTHONIOENCODING: 'utf-8',
            ...(process.env.GAIA_E2E_PYTHONPATH ? { PYTHONPATH: process.env.GAIA_E2E_PYTHONPATH } : {}),
            ...(HUB_URL ? { GAIA_HUB_URL: HUB_URL } : {}),
            // Where GAIA looks first for gaiacpp, so the journey tests this build, not a download.
            ...(GAIACPP ? { GAIA_GAIACPP_PATH: resolve(GAIACPP) } : {}),
            ...extra,
        };
    }

    /** A port nothing answers on until {@link startFake} or {@link listen} takes it. */
    closedPort(): Promise<number> {
        return freePort();
    }

    /** Answer TCP connections on *port*, which is all the gateway check asks of a host. */
    async listen(port: number): Promise<void> {
        const server = createServer((socket) => socket.end());
        await new Promise<void>((done) => server.listen(port, '127.0.0.1', done));
        this.listeners.push(server);
    }

    /** Install the GAIA agent the way setup does, so the home counts as set up. */
    installAgent(): void {
        const run = spawnSync(PYTHON, ['-m', 'gaia.cli', 'init', '--agent-only'], {
            env: this.env(), cwd: this.root, encoding: 'utf-8', timeout: 5 * 60_000, windowsHide: true,
        });
        expect(run.status, `gaia init --agent-only:\n${run.error ?? ''}${run.stdout}${run.stderr}`).toBe(0);
    }

    /**
     * A home setup has finished with, run by gaiacpp: the record the Agent UI looks
     * for, without the assistant's download. {@link GAIACPP} is the agent that runs.
     */
    markSetUp(settings: Record<string, unknown> = {}): void {
        const folder = join(this.home, '.gaia', 'agents', 'gaia');
        mkdirSync(folder, { recursive: true });
        writeFileSync(join(folder, '.installed'), JSON.stringify({
            id: 'gaia', version: '0.0.0', language: 'python', installed_at: '2026-01-01T00:00:00+00:00', artifact_sha256: '', artifact_kind: 'binary',
            executable: process.platform === 'win32' ? 'gaia-agent.exe' : 'gaia-agent',
        }));
        writeFileSync(join(this.home, '.gaia', 'config.json'), JSON.stringify({ default_model: CHAT_MODEL, flagship_agent: 'gaiacpp', ...settings }));
    }

    /** A folder of this journey's own, outside every folder GAIA may use unasked. */
    folder(name: string): string {
        const path = join(this.root, name);
        mkdirSync(path, { recursive: true });
        // As the app will name it: a Windows temp folder can be spelled RUNNER~1.
        return realpathSync.native(path);
    }

    /** What the fake model answers from now on. Give each turn words of its own. */
    play(rules: Rule[]): void {
        writeFileSync(this.script, JSON.stringify(rules));
    }

    /** The chat requests whose newest user message contains *text*: the agent's own, oldest first. */
    turnsAsking(text: string): FakeRequest[] {
        return this.requests().filter((r) => r.path.endsWith('/chat/completions') && r.said?.at(-1)?.includes(text));
    }

    async startFake({ port, models = [], env = {}, own = false, remote = false }: FakeOptions = {}): Promise<void> {
        this.lemonadePort = port ?? (await freePort());
        this.lemonadeHost = remote ? networkAddress() : '127.0.0.1';
        const argv = [PYTHON, FAKE_SERVER, '--catalog', '--host', this.lemonadeHost, '--port', String(this.lemonadePort), '--log', this.requestLog, '--script', this.script];
        for (const model of models) argv.push('--model', model);
        const pidFile = join(this.logs, 'fake.pid');
        if (own) {
            this.ownKey = randomBytes(16).toString('hex');
            argv.push('--api-key', this.ownKey, '--pid-file', pidFile);
        }
        this.fake = new Service('the fake Lemonade', join(this.logs, 'fake.log'), argv, this.env(env), this.root);
        await this.fake.waitUntilServing(`${this.lemonadeUrl}/health`, own ? { Authorization: `Bearer ${this.ownKey}` } : {});
        // The pid serving the port: GAIA stops its own server by it.
        if (own) this.recordOwnServer(Number(readFileSync(pidFile, 'utf-8')));
    }

    /** Stop the first fake, as if GAIA's own server had been stopped. */
    async stopFake(): Promise<void> {
        await this.fake?.stop();
        this.fake = null;
    }

    /**
     * A second fake: the user's own Lemonade on a port setup doesn't look at, behind
     * an API key and, with *adminKey*, Lemonade's separate admin key. Returns its address.
     */
    async startUsersServer({ apiKey, adminKey, models = [], env = {} }: { apiKey: string; adminKey?: string; models?: string[]; env?: Record<string, string> }): Promise<string> {
        const port = await freePort();
        const argv = [PYTHON, FAKE_SERVER, '--catalog', '--host', '127.0.0.1', '--port', String(port), '--log', this.usersLog, '--api-key', apiKey];
        if (adminKey) argv.push('--admin-key', adminKey);
        for (const model of models) argv.push('--model', model);
        this.usersServer = new Service("the user's fake Lemonade", join(this.logs, 'users-server.log'), argv, this.env(env), this.root);
        const url = `http://127.0.0.1:${port}`;
        await this.usersServer.waitUntilServing(`${url}/api/v1/health`, { Authorization: `Bearer ${apiKey}` });
        return url;
    }

    /** What reached the user's server, oldest first. */
    usersServerRequests(): FakeRequest[] {
        return this.readRequests(this.usersLog);
    }

    /**
     * What GAIA's embedded Lemonade leaves in the home once it runs: the record of
     * its port and key, and the unpacked server. Setup finds that server answering
     * and takes it as its own, so it downloads and starts no Lemonade, and the
     * `lemond` here is never run.
     */
    private recordOwnServer(pid: number): void {
        const version = lemonadeVersion();
        const lemonade = join(this.home, '.gaia', 'lemonade');
        const dist = join(lemonade, 'dist', version);
        mkdirSync(dist, { recursive: true });
        const lemond = join(dist, process.platform === 'win32' ? 'lemond.exe' : 'lemond');
        writeFileSync(lemond, '#!/bin/sh\nexit 1\n');
        chmodSync(lemond, 0o755);
        writeFileSync(join(lemonade, 'state.json'), JSON.stringify({ pid, port: this.lemonadePort, api_key: this.ownKey, version }));
        writeFileSync(join(lemonade, 'last_port.json'), JSON.stringify({ port: this.lemonadePort }));
    }

    async startBackend(env: Record<string, string> = {}, noServer = false): Promise<void> {
        this.backendPort = await freePort();
        const argv = [PYTHON, '-m', 'gaia.ui.server', '--host', '127.0.0.1', '--port', String(this.backendPort), '--ui-dist', UI_DIST];
        // GAIA's own server has no address to hand over: it is found from the home.
        const lemonade = this.ownKey || noServer ? env : { LEMONADE_BASE_URL: this.lemonadeUrl, ...env };
        this.backend = new Service('the GAIA backend', join(this.logs, 'backend.log'), argv, this.env(lemonade), this.root);
        await this.backend.waitUntilServing(`${this.url}/api/health`);
    }

    /**
     * A PC with no Lemonade at all: setup finds none, and GAIA's own can't be
     * downloaded (every request off this PC goes to a closed port), so it fails fast.
     */
    async startBackendOnEmptyPc(env: Record<string, string> = {}): Promise<void> {
        const blocked = `http://127.0.0.1:${await this.closedPort()}`;
        const local = ['127.0.0.1', 'localhost'].join(',');
        await this.startBackend({ HTTP_PROXY: blocked, HTTPS_PROXY: blocked, NO_PROXY: local, no_proxy: local, ...env }, true);
    }

    /** Point a backend at a Lemonade that isn't running yet. */
    async startBackendWithoutServer(env: Record<string, string> = {}): Promise<number> {
        this.lemonadePort = await this.closedPort();
        await this.startBackend(env);
        return this.lemonadePort;
    }

    async stopBackend(): Promise<void> {
        await this.backend?.stop();
        this.backend = null;
    }

    /** What reached the fake, oldest first. */
    requests(): FakeRequest[] {
        return this.readRequests(this.requestLog);
    }

    private readRequests(log: string): FakeRequest[] {
        if (!existsSync(log)) return [];
        return readFileSync(log, 'utf-8').split(/\r?\n/).filter(Boolean).map((line) => JSON.parse(line) as FakeRequest);
    }

    pulls(): FakeRequest[] {
        return this.requests().filter((r) => r.method === 'POST' && r.path.endsWith('/pull'));
    }

    /** Delete a model from the fake, as if it never finished downloading. */
    async deleteModel(model: string): Promise<void> {
        const reply = await fetch(`${this.lemonadeUrl}/delete`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ model_name: model }),
        });
        expect(reply.ok, `deleting ${model} from the fake`).toBe(true);
    }

    config(): Record<string, unknown> {
        const path = join(this.home, '.gaia', 'config.json');
        return existsSync(path) ? (JSON.parse(readFileSync(path, 'utf-8')) as Record<string, unknown>) : {};
    }

    hasGaiaFile(name: string): boolean {
        return existsSync(join(this.home, '.gaia', name));
    }

    /** The program the daemon runs as the GAIA agent, by its command line; null when none runs. */
    agentProgram(): 'gaiapy' | 'gaiacpp' | null {
        const sidecars = readJson(join(this.home, '.gaia', 'host', 'sidecars.json'));
        for (const entry of Array.isArray(sidecars) ? (sidecars as Array<{ agent_id?: string; pid?: number; argv?: string[] }>) : []) {
            if (entry.agent_id !== 'gaia' || typeof entry.pid !== 'number' || !alive(entry.pid)) continue;
            return /(^|[\\/])gaiacpp(\.exe)?$/i.test(entry.argv?.[0] ?? '') ? 'gaiacpp' : 'gaiapy';
        }
        return null;
    }

    /** A stand-in gaiacpp that runs the real one where it cannot see GAIA's home. POSIX only. */
    blindGaiacpp(): string {
        const folder = join(this.root, 'blind');
        mkdirSync(join(folder, 'home'), { recursive: true });
        const wrapper = join(folder, 'gaiacpp');
        const home = join(folder, 'home');
        writeFileSync(wrapper, `#!/bin/sh\nHOME="${home}" GAIA_HOME="${join(home, '.gaia')}" exec "${resolve(GAIACPP)}" "$@"\n`);
        chmodSync(wrapper, 0o755);
        return wrapper;
    }

    /** The backend's and fake's logs, for a failure's report. */
    describe(): string {
        return [join(this.logs, 'backend.log'), join(this.logs, 'fake.log'), join(this.logs, 'users-server.log')].filter((p) => existsSync(p)).map((p) => `--- ${p}\n${tail(p, 80)}`).join('\n');
    }

    /** Stop everything this journey started; throws, naming the pid, for any that outlives it. */
    async stop(): Promise<void> {
        await this.backend?.stop();
        await this.fake?.stop();
        await this.usersServer?.stop();
        await Promise.all(this.listeners.map((s) => new Promise((done) => s.close(done))));
        await this.stopDaemon();
    }

    /**
     * Delete the journey's folder once {@link stop} has run. Returns why it could
     * not, rather than throwing: a leftover temp folder is not a failed journey.
     */
    remove(): string | null {
        try {
            rmSync(this.root, { recursive: true, force: true, maxRetries: 10, retryDelay: 500 });
            return null;
        } catch (e) {
            return `could not delete ${this.root}: ${(e as Error).message}`;
        }
    }

    /**
     * The daemon and its sidecars. The backend or `gaia init` starts the daemon in
     * its own session, so stopping their process trees does not reach it.
     */
    private daemonPids(): number[] {
        const host = join(this.home, '.gaia', 'host');
        const pids: number[] = [];
        const instance = readJson(join(host, 'instance.json')) as { pid?: unknown } | null;
        if (typeof instance?.pid === 'number') pids.push(instance.pid);
        const sidecars = readJson(join(host, 'sidecars.json'));
        if (Array.isArray(sidecars)) {
            for (const entry of sidecars as Array<{ pid?: unknown }>) if (typeof entry?.pid === 'number') pids.push(entry.pid);
        }
        return pids.filter(alive);
    }

    /** `gaia daemon stop`, as a user would, then wait for each of its processes to exit. */
    private async stopDaemon(): Promise<void> {
        const pids = this.daemonPids();
        if (pids.length === 0) return;
        const run = spawnSync(PYTHON, ['-m', 'gaia.cli', 'daemon', 'stop'], {
            env: this.env(), cwd: this.root, encoding: 'utf-8', timeout: 90_000, windowsHide: true,
        });
        let left = pids;
        const deadline = Date.now() + 15_000;
        while (left.length > 0 && Date.now() < deadline) {
            await sleep(200);
            left = left.filter(alive);
        }
        // A pid the OS reused for something else since is not ours.
        const leaked = left.map((pid) => ({ pid, cmd: commandLine(pid) })).filter((p) => /gaia/i.test(p.cmd));
        if (leaked.length > 0) {
            throw new Error(
                `still running after \`gaia daemon stop\` (exit ${run.status}): ` +
                    leaked.map((p) => `pid ${p.pid} ${p.cmd}`).join('; ') +
                    `\n${run.error ?? ''}${run.stdout}${run.stderr}\n--- ${join(this.home, '.gaia', 'host', 'daemon.log')}\n` +
                    tail(join(this.home, '.gaia', 'host', 'daemon.log')),
            );
        }
    }
}

/** The command line of *pid*, or '' once it has exited. */
function commandLine(pid: number): string {
    const run =
        process.platform === 'win32'
            ? spawnSync('powershell', ['-NoProfile', '-Command', `(Get-CimInstance Win32_Process -Filter "ProcessId=${pid}").CommandLine`], { encoding: 'utf-8', windowsHide: true })
            : spawnSync('ps', ['-o', 'args=', '-p', String(pid)], { encoding: 'utf-8' });
    return (run.stdout ?? '').trim();
}

interface Fixtures {
    journey: Journey;
    say: Say;
    /** Save this screen for people to read, per language. */
    shot: (name: string) => Promise<void>;
    /** Open the app in the test's language. */
    open: () => Promise<void>;
}

export const test = base.extend<Fixtures & JourneyOptions>({
    lang: ['en', { option: true }],
    say: async ({ lang }, use) => {
        await use(sayer(lang));
    },
    journey: async ({ page }, use, info) => {
        const journey = new Journey();
        const crashes: string[] = [];
        page.on('pageerror', (e) => crashes.push(e.message));
        await use(journey);
        if (info.status !== info.expectedStatus) await info.attach('services', { body: journey.describe(), contentType: 'text/plain' });
        await journey.stop();
        const leftover = journey.remove();
        if (leftover) {
            console.warn(`[journey] ${leftover}`);
            info.annotations.push({ type: 'warning', description: leftover });
        }
        expect(crashes, 'uncaught errors in the page').toEqual([]);
    },
    shot: async ({ page, lang }, use, info) => {
        await use(async (name) => {
            const folder = join(SCREENS, lang);
            mkdirSync(folder, { recursive: true });
            const file = `${info.title.replace(/\W+/g, '-').toLowerCase()}--${name}.png`;
            await page.screenshot({ path: join(folder, file), animations: 'disabled' });
        });
    },
    open: async ({ page, lang, journey }, use) => {
        await page.addInitScript((code) => window.localStorage.setItem('gaia-chat-locale', code), lang);
        await use(async () => {
            await signIn(page, journey.url, journey.tokenFile);
        });
    },
});

export { expect };

/** Where an installed app's backend keeps its API token, as this process's env resolves it. */
export const installedTokenFile = (): string => uiToken.uiTokenPath();

/** Sign the page in the way `gaia chat --ui` does: open a single-use launch link, which sets the cookie and lands on /. */
export async function signIn(page: Page, base: string, tokenFile: string): Promise<void> {
    const token = readFileSync(tokenFile, 'utf-8').trim();
    const reply = await fetch(`${base}/api/auth/launch-code`, { method: 'POST', headers: { Authorization: `Bearer ${token}`, 'X-Gaia-UI': '1' } });
    const body = await reply.text();
    expect(reply.ok, `POST ${base}/api/auth/launch-code: HTTP ${reply.status} ${body}`).toBe(true);
    const { path } = JSON.parse(body) as { path: string };
    await page.goto(`${base}${path}`);
}

export const stepTitle = (page: Page) => page.locator('#setup-title');

/** The checks stop on what they found: check it is there, then Continue to the plan. */
export async function pastChecks(page: Page, say: Say, timeout = 2 * 60_000): Promise<void> {
    const found = page.getByRole('region', { name: say('setup.found.title') });
    // A Lemonade already on this PC is offered before the checks finish or after,
    // whichever it answers; its Continue keeps GAIA's own, as that user would.
    const offer = page.getByRole('form', { name: say('setup.offer.label') });
    const next = page.getByRole('button', { name: say('setup.continue') });
    await expect(found.or(offer).first()).toBeVisible({ timeout });
    let most = 0;
    const onePlace = () => expect(most, 'Continue buttons on screen at once').toBeLessThanOrEqual(1);
    try {
        await expect(async () => {
            const shown = await next.count();
            most = Math.max(most, shown);
            // A click can land as the button goes; the next pass looks again.
            if (shown === 1 && (await next.isEnabled())) await next.click({ timeout: 1_000 }).catch(() => undefined);
            await expect(stepTitle(page)).toHaveText(say('setup.plan.title'), { timeout: 1_000 });
        }).toPass({ timeout });
    } catch (err) {
        onePlace();
        throw err;
    }
    onePlace();
}

/** From the plan: press Download and start, watch the bar move, end on Ready. */
export async function downloadToReady(page: Page, say: Say, shot: (name: string) => Promise<void>): Promise<void> {
    await page.getByRole('button', { name: say('setup.plan.start') }).click();
    await expect(stepTitle(page)).toHaveText(say('setup.download.title'));
    await watchDownload(page, say, shot);
    await testToReady(page, say, shot);
}

/** The answers in the open chat, oldest first. */
export const answers = (page: Page) => page.locator('.msg-assistant');

export async function send(page: Page, say: Say, text: string): Promise<void> {
    await page.getByRole('textbox', { name: say('composer.message') }).fill(text);
    await page.keyboard.press('Enter');
}

/** The *turn*th answer is in and nothing is running. */
export async function finished(page: Page, say: Say, turn: number, timeout = 60_000): Promise<void> {
    await expect(answers(page)).toHaveCount(turn, { timeout });
    await expect(page.getByRole('button', { name: say('composer.stop'), exact: true })).toHaveCount(0, { timeout });
}

/** The overall bar must really move: seen partway, more than once, never backwards. */
export async function watchDownload(page: Page, say: Say, shot: (name: string) => Promise<void>): Promise<void> {
    const bar = page.getByRole('progressbar', { name: say('setup.progress.overallLabel') });
    const title = stepTitle(page);
    const seen: number[] = [];
    let shown = false;
    while ((await title.textContent()) === say('setup.download.title')) {
        // The bar appears after the run starts and goes when it ends: never wait on it.
        const value = (await bar.count()) ? Number(await bar.getAttribute('aria-valuenow', { timeout: 1_000 }).catch(() => 0)) : 0;
        if (value > 0 && value < 100) {
            if (seen.at(-1) !== value) seen.push(value);
            if (!shown) {
                await shot('downloading');
                shown = true;
            }
        }
        await sleep(100);
    }
    expect(seen.length, `overall progress seen: ${seen.join(', ')}`).toBeGreaterThanOrEqual(2);
    expect(seen).toEqual([...seen].sort((a, b) => a - b));
}

/** The Test step runs for real, and Ready comes only when it passed. */
export async function testToReady(page: Page, say: Say, shot: (name: string) => Promise<void>): Promise<void> {
    // The Download step stays up for as long as the models take.
    const title = stepTitle(page);
    const testing = say('setup.test.title');
    await expect
        .poll(async () => [testing, say('setup.ready.heading')].includes((await title.textContent()) ?? ''), { timeout: STEP_TIMEOUT_MS })
        .toBe(true);
    const ready = page.getByRole('button', { name: say('setup.ready.start') });
    // Quick tests can pass before the title is read: then Ready is already up.
    if ((await title.textContent()) === testing) {
        await expect(page.locator('.setup-result.is-running, .setup-result.is-passed').or(ready).first()).toBeVisible();
        await shot('testing');
    }
    const failed = page.locator('.setup-failure');
    await expect(ready.or(failed)).toBeVisible({ timeout: STEP_TIMEOUT_MS });
    if (await failed.count()) {
        // A run that stops before a test row fails keeps its reason in the collapsed Details.
        const why = [
            ...(await page.locator('.setup-result-error').allTextContents()),
            ...(await failed.locator('xpath=following-sibling::details[1]').allTextContents()),
        ];
        throw new Error(`the Test step failed: ${why.join('; ')}`);
    }
    await expect(stepTitle(page)).toHaveText(say('setup.ready.heading'));
}

/** Every Test row the backend ran, which must all have passed. */
export async function expectTestsPassed(page: Page, base: string, jobs: string[]): Promise<void> {
    const status = (await (await page.request.get(`${base}/api/setup/status`)).json()) as {
        tests: Array<{ job: string; state: string; error: string | null }>;
    };
    const failed = status.tests.filter((t) => t.state !== 'passed');
    expect(failed, 'Test rows that did not pass').toEqual([]);
    expect(status.tests.map((t) => t.job)).toEqual(expect.arrayContaining(jobs));
}
