// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/**
 * How fast the Agent UI answers real input on a heavy profile: 400 chats in the
 * sidebar and two long, markdown-heavy conversations. Each scenario drives the
 * page with real mouse and keyboard events and reads three things:
 *
 * - latency: from the input event to the frame that shows its result
 * - Event Timing durations (what INP is built from) for every input
 * - main-thread time (script, style, layout) from the DevTools Performance domain
 *
 * Run with `npm run perf`; config in perf.playwright.config.ts.
 *
 * The tests tagged @gate run on every pull request (`npm run perf:gate`). They do
 * the same thing in a long chat and in a short one and compare the main-thread
 * time, so a slow runner slows both sides alike. Limits: eval/ux_gates.json.
 */

import * as fs from 'node:fs';
import * as path from 'node:path';
import { expect, test, type Browser, type CDPSession, type Page, type Route } from '@playwright/test';

import { ANSWER_SESSION, NOW, mockApi, useLocale, useTheme } from './fixtures';
import { uxGate } from './ux-gate';

const CPU_SLOWDOWN = Number(process.env.PERF_CPU ?? 4);
const LABEL = process.env.PERF_LABEL ?? 'run';
const OUT_DIR = path.join(import.meta.dirname, 'perf-results');

const iso = (minutesAgo: number) => new Date(NOW.getTime() - minutesAgo * 60_000).toISOString();
const sid = (n: number) => `b0000000-0000-4000-8000-${String(n).padStart(12, '0')}`;

const HEAVY_A = sid(1);
const HEAVY_B = sid(2);
const SHORT = sid(3);
const SHORT_TURNS = 2;
const TURNS = 80;

const TOPICS = ['kestrel trail crew', 'Q3 board deck', 'lease PDFs', 'flaky upload test', 'Rainier weather', 'volunteer schedule',
    'budget check-in', 'bear lockers', 'permit renewal', 'quarterly report', 'CI pipeline', 'release notes'];

const session = (n: number) => ({
    id: sid(n),
    title: n === 1 ? 'Long planning thread: kestrel trail season' : n === 2 ? 'Long research thread: Q3 board deck review'
        : `${['Draft', 'Summarize', 'Compare', 'Fix', 'Plan', 'Review'][n % 6]} ${TOPICS[n % TOPICS.length]} #${n}`,
    title_is_custom: false,
    created_at: iso(n * 37 + 5),
    updated_at: iso(n * 37),
    model: 'Gemma-4-E4B-it-GGUF',
    effective_model: 'Gemma-4-E4B-it-GGUF',
    system_prompt: null,
    message_count: n <= 2 ? TURNS * 2 : 4,
    document_ids: [],
    private: false,
    agent_type: 'gaia',
    device: 'gpu',
    mail_provider: null,
    inference_remote: false,
    inference_provider: 'lemonade',
    inference_provider_name: 'Lemonade on this machine',
    inference_description: 'Using Gemma-4-E4B-it-GGUF on this machine.',
});

const SESSIONS = Array.from({ length: 400 }, (_, i) => session(i + 1));

function answer(i: number, topic: string): string {
    return `## ${topic}: step ${i + 1}\n\n` +
        `Here is what I found about **${topic}**. The crew met at dawn and walked the ridge to check every marker post; ` +
        `three posts near the second switchback had rotted through and need replacing before the first snow.\n\n` +
        `- Replace posts 14, 15 and 17 (about 2 hours with two people)\n- Order 6 cedar posts from the county yard\n` +
        `- Re-flag the detour around the washout with \`orange tape\`\n\n` +
        `| Item | Owner | Due |\n|---|---|---|\n| Posts | Maya | Sep ${(i % 28) + 1} |\n| Tape | Devon | Sep ${(i % 27) + 2} |\n| Report | Sam | Oct ${(i % 25) + 1} |\n\n` +
        '```python\ndef posts_to_replace(survey):\n    return [p.id for p in survey.posts if p.rot > 0.6]\n```\n\n' +
        `> Note: the washout at mile ${(i % 9) + 1}.${i % 10} is still soft. Keep the detour open until it dries.\n\n` +
        `See [the trail map](https://example.org/map/${i}) for the full route.` + (i % 5 === 0 ? ` Math check: $x^2 + ${i} = y$.` : '');
}

function conversation(id: string, topic: string, turns = TURNS) {
    const messages: unknown[] = [];
    for (let i = 0; i < turns; i++) {
        messages.push({
            id: i * 2 + 1, session_id: id, role: 'user',
            content: `Turn ${i + 1}: what should we do next about the ${topic}? Keep it short and list owners.`,
            created_at: iso((turns - i) * 10 + 1), rag_sources: null,
        });
        messages.push({
            id: i * 2 + 2, session_id: id, role: 'assistant', content: answer(i, topic),
            created_at: iso((turns - i) * 10), rag_sources: null,
            agent_steps: [
                { id: 1, type: 'tool', label: 'Using tool', tool: 'fetch_page', detail: `example.org/report/${i}`, result: 'Fetched page', active: false, success: true, latencyMs: 1400 },
                { id: 2, type: 'tool', label: 'Using tool', tool: 'read_file', detail: `C:\\Users\\me\\Documents\\notes-${i}.md`, result: 'Read 14 KB', active: false, success: true, latencyMs: 300 },
                { id: 3, type: 'tool', label: 'Using tool', tool: 'write_file', detail: `C:\\Users\\me\\Documents\\plan-${i}.md`, result: 'Wrote 412 bytes', active: false, success: true, latencyMs: 40 },
            ],
            inference_stats: { tokens_per_second: 41.2, time_to_first_token: 0.9, output_tokens: 342, input_tokens: 2810 + i * 400 },
        });
    }
    return { messages, total: messages.length };
}

const CONVERSATIONS: Record<string, unknown> = {
    [HEAVY_A]: conversation(HEAVY_A, 'kestrel trail season'),
    [HEAVY_B]: conversation(HEAVY_B, 'Q3 board deck'),
    [SHORT]: conversation(SHORT, 'bear lockers', SHORT_TURNS),
};

/** The fixtures' answers plus a heavy profile: any session's per-chat calls reuse the fixture chat's shape. */
async function heavyApi(page: Page): Promise<string[]> {
    const unhandled = await mockApi(page);
    await page.route('**/api/**', async (route: Route) => {
        const url = new URL(route.request().url());
        const p = url.pathname.replace(/^\/api/, '');
        const method = route.request().method();
        if (method === 'GET' && p === '/sessions') {
            await route.fulfill({ json: { sessions: SESSIONS, total: SESSIONS.length } });
            return;
        }
        const m = /^\/sessions\/([0-9a-f-]{36})(\/.*)?$/.exec(p);
        if (m && method === 'GET' && m[2] === '/messages') {
            await route.fulfill({ json: CONVERSATIONS[m[1]] ?? { messages: [], total: 0 } });
            return;
        }
        if (m && method === 'GET' && !m[2]) {
            await route.fulfill({ json: SESSIONS.find((s) => s.id === m[1]) ?? SESSIONS[0] });
            return;
        }
        const anyId = /[0-9a-f]{8}-0000-4000-8000-[0-9a-f]{12}/;
        if (anyId.test(p) && !p.includes(ANSWER_SESSION)) {
            await route.fallback({ url: route.request().url().replace(anyId, ANSWER_SESSION) });
            return;
        }
        await route.fallback();
    });
    return unhandled;
}

/** In-page instruments: Event Timing entries, long animation frames, and the time of the last real input. */
function instrument(): void {
    const w = window as unknown as Record<string, unknown>;
    const events: Array<{ name: string; duration: number; start: number; processing: number }> = [];
    const loafs: Array<{ start: number; duration: number; blocking: number }> = [];
    w.__perf = { events, loafs, lastInput: 0 };
    const perf = w.__perf as { lastInput: number };
    for (const type of ['pointerdown', 'keydown']) {
        window.addEventListener(type, (e) => { perf.lastInput = e.timeStamp; }, true);
    }
    new PerformanceObserver((list) => {
        for (const e of list.getEntries() as PerformanceEventTiming[]) {
            events.push({ name: e.name, duration: e.duration, start: e.startTime, processing: e.processingEnd - e.processingStart });
        }
    }).observe({ type: 'event', durationThreshold: 16, buffered: true } as PerformanceObserverInit);
    try {
        new PerformanceObserver((list) => {
            for (const e of list.getEntries() as unknown as Array<{ startTime: number; duration: number; blockingDuration: number }>) {
                loafs.push({ start: e.startTime, duration: e.duration, blocking: e.blockingDuration });
            }
        }).observe({ type: 'long-animation-frame', buffered: true });
    } catch { /* older Chromium: LoAF unavailable, the bench reports none */ }
}

type Sample = Record<string, number>;
interface Scenario { name: string; what: string; samples: Sample[] }
const results: Scenario[] = [];

async function metrics(cdp: CDPSession): Promise<Sample> {
    const { metrics: list } = await cdp.send('Performance.getMetrics');
    const pick = (name: string) => {
        const entry = list.find((m) => m.name === name);
        if (!entry || !Number.isFinite(entry.value)) throw new Error('Missing performance counter ' + name);
        return entry.value * 1000;
    };
    return { script: pick('ScriptDuration'), style: pick('RecalcStyleDuration'), layout: pick('LayoutDuration'), task: pick('TaskDuration') };
}

/** With PERF_PROFILE set, record a CPU profile of `fn` to perf-results/<label>-<name>.cpuprofile. */
async function profiled<T>(cdp: CDPSession, name: string, fn: () => Promise<T>): Promise<T> {
    if (!process.env.PERF_PROFILE) return fn();
    await cdp.send('Profiler.enable');
    await cdp.send('Profiler.setSamplingInterval', { interval: 200 });
    await cdp.send('Profiler.start');
    const out = await fn();
    const { profile } = await cdp.send('Profiler.stop');
    fs.mkdirSync(OUT_DIR, { recursive: true });
    fs.writeFileSync(path.join(OUT_DIR, `${LABEL}-${name}.cpuprofile`), JSON.stringify(profile));
    return out;
}

const diff = (a: Sample, b: Sample): Sample => Object.fromEntries(Object.keys(b).map((k) => [k, Math.round((b[k] - a[k]) * 10) / 10]));

/** Clear the in-page buffers so the next action's entries stand alone. */
const resetBuffers = (page: Page) => page.evaluate(() => {
    const p = (window as unknown as { __perf: { events: unknown[]; loafs: unknown[] } }).__perf;
    p.events.length = 0;
    p.loafs.length = 0;
});

/** Start a rAF watcher that records, in `slot`, the first frame where `selector`'s text contains `text` (or it just exists). */
const watchFor = (page: Page, selector: string, text: string | null, slot = 'hit') => page.evaluate(([sel, txt, key]) => {
    const w = window as unknown as { __hits: Record<string, number | null>; __perf: { lastInput: number } };
    const previous = w.__perf.lastInput;
    w.__hits ??= {};
    w.__hits[key as string] = null;
    const check = () => {
        const el = document.querySelector(sel as string);
        // An existing textbox is already mounted before a key is pressed. Require
        // the new input and its exact value, or a dropped key looks instantaneous.
        const matches = el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement
            ? document.activeElement === el && el.value === txt
            : el && (txt === null || (el.textContent ?? '').includes(txt as string));
        if (w.__perf.lastInput > previous && matches) {
            // The frame after the DOM is ready is the one the user sees.
            requestAnimationFrame(() => { w.__hits[key as string] = performance.now(); });
            return;
        }
        requestAnimationFrame(check);
    };
    requestAnimationFrame(check);
}, [selector, text, slot] as const);

/** Milliseconds from the last real input to the frame `watchFor` recorded in `slot`. */
const readHit = async (page: Page, slot = 'hit'): Promise<number> => {
    await page.waitForFunction((key) => (window as unknown as { __hits: Record<string, number | null> }).__hits[key] != null, slot, { timeout: 30_000 });
    return page.evaluate((key) => {
        const w = window as unknown as { __hits: Record<string, number>; __perf: { lastInput: number } };
        return Math.round((w.__hits[key] - w.__perf.lastInput) * 10) / 10;
    }, slot);
};

/** The result of each keystroke must actually reach the focused field. */
async function measureTyping(page: Page, selector: string, text: string) {
    const field = page.locator(selector);
    await expect(field).toBeFocused();
    await expect(field).toHaveValue('');
    const waits: number[] = [];
    let prefix = '';
    for (const ch of text) {
        prefix += ch;
        await watchFor(page, selector, prefix);
        await page.keyboard.type(ch);
        await expect(field).toHaveValue(prefix);
        waits.push(await readHit(page));
    }
    return waits;
}

const inputStats = (page: Page) => page.evaluate(() => {
    const p = (window as unknown as { __perf: { events: Array<{ name: string; duration: number }>; loafs: Array<{ duration: number; blocking: number }> } }).__perf;
    const ds = p.events.map((e) => e.duration).sort((a, b) => a - b);
    return {
        maxEvent: ds.length ? ds[ds.length - 1] : 0,
        slowEvents: ds.filter((d) => d >= 50).length,
        loafCount: p.loafs.length,
        loafBlocking: Math.round(p.loafs.reduce((s, l) => s + l.blocking, 0)),
    };
});

async function openApp(page: Page, sessionId: string, turns = TURNS, slowdown = CPU_SLOWDOWN): Promise<CDPSession> {
    await page.addInitScript(instrument);
    await heavyApi(page);
    await useTheme(page, 'light');
    await useLocale(page, 'en');
    const cdp = await page.context().newCDPSession(page);
    await cdp.send('Performance.enable');
    await cdp.send('Emulation.setCPUThrottlingRate', { rate: slowdown });
    await page.goto(`/#${sessionId}`);
    await expect(page.locator(`[data-message-id="${turns * 2}"]`)).toBeAttached({ timeout: 60_000 });
    await page.waitForTimeout(1500);
    return cdp;
}

const lastRow = (id = TURNS * 2) => `[data-message-id="${id}"]`;

// The config uses one worker. Each gate should still run if another fails.

test('cold load of a long chat', async ({ page }) => {
    const samples: Sample[] = [];
    for (let run = 0; run < 3; run++) {
        const p = await page.context().newPage();
        await p.addInitScript(instrument);
        await heavyApi(p);
        await useTheme(p, 'light');
        await useLocale(p, 'en');
        const cdp = await p.context().newCDPSession(p);
        await cdp.send('Performance.enable');
        await cdp.send('Emulation.setCPUThrottlingRate', { rate: CPU_SLOWDOWN });
        const before = await metrics(cdp);
        await profiled(cdp, `load${run}`, async () => {
            await p.bringToFront();
            await p.goto(`/#${HEAVY_A}`);
            await expect(p.locator(lastRow())).toBeAttached({ timeout: 60_000 });
        });
        const ms = await p.evaluate(() => new Promise<number>((r) => requestAnimationFrame(() => r(Math.round(performance.now())))));
        await expect(p.locator('[data-message-id="1"]')).toBeAttached({ timeout: 60_000 });
        const settled = await p.evaluate(() => new Promise<number>((r) => requestAnimationFrame(() => r(Math.round(performance.now())))));
        const fcp = await p.evaluate(() => Math.round(performance.getEntriesByName('first-contentful-paint')[0]?.startTime ?? 0));
        await p.waitForTimeout(1000);
        samples.push({ latency: ms, settled, fcp, ...diff(before, await metrics(cdp)) });
        await p.close();
    }
    results.push({ name: 'Cold load', what: 'Open the app on a 160-message chat until its last message is painted; settled is when its first message is in the page too', samples });
});

test('switching between two long chats', async ({ page }) => {
    const cdp = await openApp(page, HEAVY_A);
    const samples: Sample[] = [];
    for (let run = 0; run < 8; run++) {
        const target = run % 2 === 0 ? HEAVY_B : HEAVY_A;
        const title = target === HEAVY_A ? 'kestrel trail season' : 'Q3 board deck';
        await resetBuffers(page);
        await watchFor(page, `.messages-scroll ${lastRow()}`, `${title}: step ${TURNS}`);
        // The whole history, oldest turn included, is in the page.
        await watchFor(page, '.messages-scroll [data-message-id="1"]', title, 'settled');
        const before = await metrics(cdp);
        const latency = await profiled(cdp, `switch${run}`, async () => {
            await page.locator(`.sb-row-main[title="${SESSIONS.find((s) => s.id === target)!.title}"]`).click();
            return readHit(page);
        });
        const settled = await readHit(page, 'settled');
        await page.waitForTimeout(800);
        samples.push({ latency, settled, ...diff(before, await metrics(cdp)), ...(await inputStats(page)) });
    }
    results.push({ name: 'Switch chat', what: 'Click a long chat in the sidebar until its last message is painted; settled is when its first message is in the page too', samples });
});

test('typing in the message box of a long chat', async ({ page }) => {
    const cdp = await openApp(page, HEAVY_A);
    const box = page.getByRole('textbox').first();
    await box.click();
    const samples: Sample[] = [];
    const text = 'Can you turn the action items into a checklist for Saturday?';
    for (let run = 0; run < 3; run++) {
        await box.fill('');
        await page.waitForTimeout(300);
        await resetBuffers(page);
        const before = await metrics(cdp);
        const keyLatency: number[] = [];
        await profiled(cdp, `type${run}`, async () => {
            keyLatency.push(...await measureTyping(page, 'textarea:focus', text));
        });
        await page.waitForTimeout(500);
        keyLatency.sort((a, b) => a - b);
        const m = diff(before, await metrics(cdp));
        samples.push({
            latency: keyLatency[Math.floor(keyLatency.length / 2)],
            p95: keyLatency[Math.floor(keyLatency.length * 0.95)],
            perKeyScript: Math.round((m.script / text.length) * 10) / 10,
            ...m, ...(await inputStats(page)),
        });
    }
    results.push({ name: 'Type in composer', what: `Type ${text.length} characters into the message box; latency is the median keystroke-to-paint`, samples });
});

test('filtering the sidebar', async ({ page }) => {
    const cdp = await openApp(page, HEAVY_A);
    const search = page.locator('.sb-search input');
    const samples: Sample[] = [];
    for (let run = 0; run < 3; run++) {
        await search.fill('');
        await page.waitForTimeout(500);
        await search.click();
        await resetBuffers(page);
        const before = await metrics(cdp);
        const keyLatency: number[] = [];
        await profiled(cdp, `search${run}`, async () => {
            keyLatency.push(...await measureTyping(page, '.sb-search input', 'kestrel'));
        });
        await page.waitForTimeout(800);
        keyLatency.sort((a, b) => a - b);
        samples.push({ latency: keyLatency[Math.floor(keyLatency.length / 2)], worst: keyLatency[keyLatency.length - 1], ...diff(before, await metrics(cdp)), ...(await inputStats(page)) });
    }
    results.push({ name: 'Search sidebar', what: 'Type "kestrel" into the sidebar search over 400 chats; latency is the median keystroke-to-paint', samples });
});

test('opening and closing settings', async ({ page }) => {
    const cdp = await openApp(page, HEAVY_A);
    const samples: Sample[] = [];
    for (let run = 0; run < 5; run++) {
        await resetBuffers(page);
        await watchFor(page, '[role="dialog"]', null);
        const before = await metrics(cdp);
        const latency = await profiled(cdp, `settings${run}`, async () => {
            await page.locator('.sb-icon-btn[aria-label^="Settings"]').click();
            return readHit(page);
        });
        await page.waitForTimeout(600);
        await page.keyboard.press('Escape');
        await expect(page.locator('[role="dialog"]')).toHaveCount(0);
        await page.waitForTimeout(400);
        samples.push({ latency, ...diff(before, await metrics(cdp)), ...(await inputStats(page)) });
    }
    results.push({ name: 'Open settings', what: 'Click Settings over a long chat until the dialog is painted, then close it', samples });
});

test('scrolling a long chat', async ({ page }) => {
    const cdp = await openApp(page, HEAVY_A);
    const list = page.locator('.messages-scroll');
    const box = await list.boundingBox();
    if (!box) throw new Error('no message list');
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    const samples: Sample[] = [];
    for (let run = 0; run < 3; run++) {
        await list.evaluate((el) => { el.scrollTop = el.scrollHeight; });
        await page.waitForTimeout(400);
        await resetBuffers(page);
        const before = await metrics(cdp);
        await page.evaluate(() => {
            const w = window as unknown as { __frames: number[] };
            w.__frames = [];
            const tick = (t: number) => { w.__frames.push(t); if (w.__frames.length < 2000) requestAnimationFrame(tick); };
            requestAnimationFrame(tick);
        });
        for (let i = 0; i < 30; i++) {
            await page.mouse.wheel(0, -400);
            await page.waitForTimeout(50);
        }
        await page.waitForTimeout(300);
        const frames = await page.evaluate(() => {
            const f = (window as unknown as { __frames: number[] }).__frames;
            const gaps = f.slice(1).map((t, i) => t - f[i]);
            return { worstFrame: Math.round(Math.max(...gaps)), jank: gaps.filter((g) => g > 50).length };
        });
        samples.push({ latency: frames.worstFrame, jankFrames: frames.jank, ...diff(before, await metrics(cdp)), ...(await inputStats(page)) });
    }
    results.push({ name: 'Scroll chat', what: 'Wheel up through a long chat; latency is the longest gap between frames', samples });
});

/** Answer every sent message with a reply that streams ~65 chunks a second until the page closes. */
const streamReplies = (page: Page) => page.addInitScript(() => {
    const realFetch = window.fetch.bind(window);
    const words = 'The trail crew met at dawn and walked the ridge to check every marker post. '.split(' ');
    window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
        if (!url.includes('/api/chat/send')) return realFetch(input, init);
        const enc = new TextEncoder();
        let timer: ReturnType<typeof setInterval>;
        const body = new ReadableStream<Uint8Array>({
            start(c) {
                let n = 0;
                timer = setInterval(() => {
                    const word = words[n++ % words.length];
                    const content = (n % 40 === 0 ? '\n\n' : ' ') + (n % 120 === 0 ? '**' + word + '**' : word);
                    c.enqueue(enc.encode(`data: ${JSON.stringify({ type: 'chunk', content })}\n\n`));
                }, 15);
            },
            cancel() { clearInterval(timer); },
        });
        return new Response(body, { status: 200, headers: { 'content-type': 'text/event-stream' } });
    };
});

test('a reply streaming into a long chat', async ({ page }) => {
    await streamReplies(page);
    const cdp = await openApp(page, HEAVY_A);
    const box = page.getByRole('textbox').first();
    await box.fill('Write a long field report');
    await box.press('Enter');
    await expect(page.locator('.streaming-bubble')).toBeAttached({ timeout: 30_000 });
    await page.waitForTimeout(1500);
    const samples: Sample[] = [];
    for (let run = 0; run < 3; run++) {
        await resetBuffers(page);
        const before = await metrics(cdp);
        const frames = await profiled(cdp, `stream${run}`, () => page.evaluate(() => new Promise<{ fps: number; worstFrame: number }>((resolve) => {
            const f: number[] = [];
            const start = performance.now();
            const tick = (t: number) => {
                f.push(t);
                if (t - start < 4000) requestAnimationFrame(tick);
                else {
                    const gaps = f.slice(1).map((x, i) => x - f[i]);
                    resolve({ fps: Math.round((f.length / ((t - start) / 1000)) * 10) / 10, worstFrame: Math.round(Math.max(...gaps)) });
                }
            };
            requestAnimationFrame(tick);
        })));
        const m = diff(before, await metrics(cdp));
        samples.push({ latency: frames.worstFrame, fps: frames.fps, busyPct: Math.round((m.task / 4000) * 1000) / 10, ...m, ...(await inputStats(page)) });
    }
    results.push({ name: 'Streaming reply', what: 'A reply streams at ~65 chunks/s for 4 s; latency is the longest frame, busyPct the share of main-thread time used', samples });
});

/** Main-thread milliseconds `act` costs in a long chat, over what it costs in a short one. */
async function longOverShort(browser: Browser, act: (page: Page, cdp: CDPSession) => Promise<number>): Promise<number> {
    const cost = async (id: string, turns: number) => {
        const page = await browser.newPage();
        try {
            await streamReplies(page);
            return await act(page, await openApp(page, id, turns, 1));
        } finally {
            await page.close();
        }
    };
    // The best of three each: a busy runner slows some runs, a regression slows all.
    const long: number[] = [];
    const short: number[] = [];
    for (let run = 0; run < 3; run++) {
        short.push(await cost(SHORT, SHORT_TURNS));
        long.push(await cost(HEAVY_A, TURNS));
    }
    console.log(`main-thread ms: long ${long.map(Math.round)}, short ${short.map(Math.round)}`);
    if ([...short, ...long].some((ms) => !Number.isFinite(ms) || ms <= 0)) {
        throw new Error('Could not measure main-thread work in both chats');
    }
    return Math.round((Math.min(...long) / Math.min(...short)) * 100) / 100;
}

/** Script, style and layout time since `before`. */
const spent = async (cdp: CDPSession, before: Sample) => {
    const used = diff(before, await metrics(cdp));
    return used.script + used.style + used.layout;
};

test('typing costs the same in a long chat @gate', async ({ browser }) => {
    uxGate('ui_typing_long_over_short', 'agent-ui', await longOverShort(browser, async (page, cdp) => {
        const box = page.getByRole('textbox').first();
        await box.click();
        const text = 'Can you turn the action items into a checklist for Saturday?';
        const before = await metrics(cdp);
        for (const ch of text) {
            await page.keyboard.type(ch);
            await page.evaluate(() => new Promise((r) => requestAnimationFrame(r)));
        }
        const cost = await spent(cdp, before);
        await expect(box).toHaveValue(text);
        return cost;
    }));
});

test('a streaming reply costs the same in a long chat @gate', async ({ browser }) => {
    uxGate('ui_streaming_long_over_short', 'agent-ui', await longOverShort(browser, async (page, cdp) => {
        const box = page.getByRole('textbox').first();
        await box.fill('Write a long field report');
        await box.press('Enter');
        const bubble = page.locator('.streaming-bubble');
        await expect(bubble).toBeVisible({ timeout: 30_000 });
        await page.waitForTimeout(500);
        const length = (await bubble.innerText()).length;
        const before = await metrics(cdp);
        await page.waitForTimeout(3000);
        const cost = await spent(cdp, before);
        await expect(bubble).toBeVisible();
        expect((await bubble.innerText()).length, 'The streamed reply stopped growing').toBeGreaterThan(length);
        return cost;
    }));
});

test('a key press shows up at once in a long chat @gate', async ({ page }) => {
    await openApp(page, HEAVY_A, TURNS, 1);
    await page.getByRole('textbox').first().click();
    const waits = await measureTyping(page, 'textarea:focus', 'Can you turn this into a checklist?');
    waits.sort((a, b) => a - b);
    uxGate('ui_key_press_ms', 'agent-ui', waits[Math.floor(waits.length / 2)]);
});

test('a long chat opens quickly from the sidebar @gate', async ({ page }) => {
    await openApp(page, SHORT, SHORT_TURNS, 1);
    const waits: number[] = [];
    for (const [target, title] of [[HEAVY_B, 'Q3 board deck'], [HEAVY_A, 'kestrel trail season'], [HEAVY_B, 'Q3 board deck']]) {
        await watchFor(page, `.messages-scroll ${lastRow()}`, `${title}: step ${TURNS}`);
        await page.locator(`.sb-row-main[title="${SESSIONS.find((s) => s.id === target)!.title}"]`).click();
        waits.push(await readHit(page));
        await page.waitForTimeout(500);
    }
    uxGate('ui_open_long_chat_ms', 'agent-ui', Math.min(...waits));
});

test.afterAll(() => {
    if (!results.length) return;
    fs.mkdirSync(OUT_DIR, { recursive: true });
    const median = (xs: number[]) => { const s = [...xs].sort((a, b) => a - b); return s[Math.floor(s.length / 2)]; };
    const summary = results.map((r) => ({
        name: r.name, what: r.what,
        median: Object.fromEntries(Object.keys(r.samples[0] ?? {}).map((k) => [k, median(r.samples.map((s) => s[k]))])),
        samples: r.samples,
    }));
    fs.writeFileSync(path.join(OUT_DIR, `${LABEL}.json`), JSON.stringify({ label: LABEL, cpuSlowdown: CPU_SLOWDOWN, at: new Date().toISOString(), scenarios: summary }, null, 2));
    for (const s of summary) console.log(`${s.name.padEnd(18)} ${JSON.stringify(s.median)}`);
});
