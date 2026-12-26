// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
/** A chat that wrote a Markdown document, for the document pane's snapshots. Fixture data only. */

import type { Page, Route } from '@playwright/test';

import { ANSWER_SESSION, MESSAGES } from './fixtures';

export const DOCUMENT_PATH = 'C:\\Users\\me\\Documents\\action-items.md';

export const DOCUMENT_TEXT =
    '# Action items from Aug 28\n\n' +
    'Kestrel trail crew, monthly meeting. Next meeting **Sep 25**.\n\n' +
    '## Owners\n\n' +
    '| Owner | Task | Due |\n| --- | --- | ---: |\n' +
    '| Maya | Send the trail-permit renewal to the county | Sep 5 |\n' +
    '| Devon | Get two quotes for the new bear lockers | Sep 12 |\n' +
    '| Everyone | Review the volunteer schedule | Sep 24 |\n\n' +
    '## Notes\n\n' +
    '- The county wants the renewal on the **2025 form**, not last year\'s.\n' +
    '- Bear lockers: budget is capped at `$2,400` for both.\n' +
    '- Rainier work party moves to Saturday if Sunday\'s rain holds.\n\n' +
    '> Bring gloves. Loppers and saws are in the shed.\n';

/** A file as a model often writes it: a block of labels, then prose wrapped at 80 columns. */
export const WRAPPED_DOCUMENT_TEXT =
    '# Community garden brief\n\n' +
    '**Project:** Maple Street Community Garden\n**Prepared for:** Neighborhood Association Board\n**Date:** 30 November\n\n' +
    'The Maple Street Community Garden will convert the vacant lot at 412 Maple Street\n' +
    '(approximately 0.4 acres) into a shared growing space for local residents. The\n' +
    'garden will provide individual plots, a communal herb and pollinator bed, and a\n' +
    'small tool shed.\n\n' +
    '- Review the volunteer schedule and confirm each single shift before the crew\n  meets today.\n';

export const ARABIC_DOCUMENT_TEXT =
    '# بنود العمل من اجتماع 28 أغسطس\n\n' +
    'فريق صيانة المسارات، الاجتماع الشهري. الاجتماع القادم **25 سبتمبر**.\n\n' +
    '## المسؤولون\n\n' +
    '| المسؤول | المهمة | الموعد |\n| --- | --- | ---: |\n' +
    '| مايا | إرسال تجديد تصريح المسار إلى المقاطعة | 5 سبتمبر |\n' +
    '| ديفون | الحصول على عرضي سعر لخزائن الدببة | 12 سبتمبر |\n\n' +
    '- أحضروا القفازات.\n';

const VERSION_1 = 'a'.repeat(64);
const VERSION_2 = 'b'.repeat(64);

const summary = (path: string) => ({
    pages: [], documents: [], sites: [], outputs: [], cost: { kind: 'local' }, live_data: { attempted: 0, failed: 0 },
    files: [{ path, name: path.split(/[\\/]/).pop(), openable: true, mtime: 0 }],
});

export interface DocumentScene {
    path?: string;
    text?: string;
    /** What the file holds once something else has changed it on disk. */
    changedText?: string;
    readOnlyReason?: 'encoding' | 'hard_link' | null;
    /** The read fails with this backend status. */
    refusal?: string;
}

/** What the page saved, and a way to say the file changed on disk. */
export interface DocumentHandle {
    saved: string[];
    changeOnDisk: () => Promise<void>;
}

/**
 * The answer chat with a document its answer wrote. Reads return the text,
 * saves are recorded, and the watcher stays quiet until `changeOnDisk`.
 */
export async function withDocument(page: Page, scene: DocumentScene = {}): Promise<DocumentHandle> {
    const path = scene.path ?? DOCUMENT_PATH;
    let text = scene.text ?? DOCUMENT_TEXT;
    let version = VERSION_1;
    const saved: string[] = [];
    const base = `/api/sessions/${ANSWER_SESSION}/artifacts`;
    const name = path.split(/[\\/]/).pop();

    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                ...MESSAGES,
                messages: MESSAGES.messages.map((m) => (m.role === 'assistant' ? { ...m, turn_summary: summary(path) } : m)),
            },
        }),
    );
    await page.route('**/api/files/status', (route) => route.fulfill({ json: { files: [{ path, exists: true, mtime: null }] } }));
    await page.route((url) => url.pathname === base, (route) =>
        route.fulfill({ json: { session_id: ANSWER_SESSION, items: [{ path, name, kind: 'markdown', message_id: 2, change: 'created', created_at: null }] } }),
    );
    await page.route((url) => url.pathname === `${base}/content`, async (route: Route) => {
        if (route.request().method() === 'PUT') {
            const body = route.request().postDataJSON() as { content: string; base_version: string };
            if (body.base_version !== version) {
                await route.fulfill({ status: 409, json: { detail: { message: 'changed on disk', status: 'conflict', version } } });
                return;
            }
            saved.push(body.content);
            text = body.content;
            version = VERSION_2;
            await route.fulfill({ json: { path, version, size: text.length, modified: 0 } });
            return;
        }
        if (scene.refusal) {
            await route.fulfill({ status: 404, json: { detail: { message: 'refused', status: scene.refusal } } });
            return;
        }
        await route.fulfill({
            json: { path, name, kind: /\.txt$/i.test(path) ? 'text' : 'markdown', content: text, version, size: text.length, modified: 0, read_only_reason: scene.readOnlyReason ?? null },
        });
    });
    await page.route((url) => url.pathname === `${base}/previews`, (route) =>
        route.fulfill({ json: { items: [{ path, status: scene.refusal === 'gone' ? 'gone' : 'ok', text: scene.refusal ? '' : text.slice(0, 2048) }] } }),
    );
    // The watcher is an EventSource the test drives by hand.
    await page.addInitScript(() => {
        const sources: Array<{ url: string; onmessage: ((e: MessageEvent) => void) | null }> = [];
        const Real = window.EventSource;
        class Watched {
            url: string;
            onmessage: ((e: MessageEvent) => void) | null = null;
            onerror: (() => void) | null = null;
            readyState = 1;
            constructor(url: string) {
                this.url = url;
                sources.push(this);
            }
            close() { this.readyState = 2; }
        }
        (window as unknown as { EventSource: unknown }).EventSource = new Proxy(Real, {
            construct: (target, args: [string]) => (/\/artifacts\/(preview\/)?events/.test(args[0]) ? new Watched(args[0]) : new target(args[0])),
        });
        (window as unknown as { __documentEvent: (event: unknown) => void }).__documentEvent = (event) => {
            for (const s of sources) if (s.readyState === 1) s.onmessage?.(new MessageEvent('message', { data: JSON.stringify(event) }));
        };
    });
    return {
        saved,
        changeOnDisk: async () => {
            text = scene.changedText ?? `${text}\n- Added by GAIA.\n`;
            version = 'c'.repeat(64);
            await page.evaluate((v) => (window as unknown as { __documentEvent: (event: unknown) => void }).__documentEvent({ type: 'changed', version: v, size: 1 }), version);
        },
    };
}

/** A turn that drafts *path*, has the write declined, and keeps working. Same shape as `holdOnDraft`. */
export function declineDraft([path, text]: [string, string]): void {
    const realFetch = window.fetch.bind(window);
    window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
        if (!url.includes('/api/chat/send')) return realFetch(input, init);
        const events = [
            { type: 'status', status: 'working', phase: 'tool_call', message: 'Writing action-items.md' },
            { type: 'tool_start', tool: 'write_file' },
            { type: 'draft', tool: 'write_file', text, target: path },
            // As the sidecar relays a gaiacpp decline: the outcome rides in data.
            { type: 'tool_result', tool: 'write_file', success: false, title: 'Write file', summary: 'Declined by user', data: { status: 'denied', summary: 'Declined by user' } },
            { type: 'status', status: 'working', phase: 'thinking', message: 'Thinking' },
        ];
        const encoder = new TextEncoder();
        const body = new ReadableStream<Uint8Array>({
            start(controller) {
                for (const event of events) controller.enqueue(encoder.encode(`data: ${JSON.stringify(event)}

`));
            },
        });
        return new Response(body, { status: 200, headers: { 'content-type': 'text/event-stream' } });
    };
}

/** A turn caught while GAIA is still writing the document: the draft so far, and nothing after it. */
export function holdOnDraft([path, text]: [string, string]): void {
    const realFetch = window.fetch.bind(window);
    window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
        if (!url.includes('/api/chat/send')) return realFetch(input, init);
        const events = [
            { type: 'status', status: 'working', phase: 'tool_call', message: 'Writing action-items.md' },
            { type: 'draft', tool: 'write_file', text, target: path },
        ];
        const encoder = new TextEncoder();
        const body = new ReadableStream<Uint8Array>({
            start(controller) {
                for (const event of events) controller.enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`));
            },
        });
        return new Response(body, { status: 200, headers: { 'content-type': 'text/event-stream' } });
    };
}

const FOLDER = 'C:\\Users\\me\\Documents\\harbour\\';

/** Eight documents one answer wrote, short and long names, each with its own first lines. */
export const GROUP_DOCUMENTS: ReadonlyArray<readonly [name: string, text: string]> = [
    ['quarterly-report-north.md', '# Quarterly report: north basin\n\nTraffic rose **6%** on last quarter, mostly weekend visitors.\n\n## Berths\n\n- 42 of 48 berths in use\n- Two pontoons due for repair\n\n## Next\n\nAgree the winter dredging dates.\n'],
    ['quarterly-report-south.md', '# Quarterly report: south basin\n\nA quiet quarter. Fuel sales held steady while the slipway was closed.\n\n| Month | Vessels |\n| --- | ---: |\n| October | 118 |\n| November | 96 |\n| December | 74 |\n'],
    ['crew-rota-january.md', '# Crew rota, January\n\n- Week 1: Maya, Devon\n- Week 2: Priya, Sam\n- Week 3: Maya, Sam\n- Week 4: Devon, Priya\n\nSwap shifts by the Friday before.\n'],
    ['a.md', '# A\n\nOne line.\n'],
    ['mooring-fees-and-discounts-for-visiting-vessels-2027.md', '# Mooring fees and discounts for visiting vessels\n\nFees are per metre, per night, and include water.\n\n## Discounts\n\n1. Three nights or more: 10%\n2. Club members: 15%\n'],
    ['tide-table.md', '# Tide table\n\n| Day | High | Low |\n| --- | --- | --- |\n| Mon | 06:12 | 12:20 |\n| Tue | 06:58 | 13:05 |\n| Wed | 07:44 | 13:51 |\n'],
    ['pilot-notes.txt', 'Approach from the east in anything over force 5.\nKeep the church tower open of the breakwater.\nVHF 12 before the fairway buoy.\n'],
    ['lighthouse-maintenance.md', '# Lighthouse maintenance\n\nLamp, lens and fog-signal checks carried out each quarter.\n\n## Lamp\n\nReplace the bulb at 4,000 hours.\n'],
];

const icon = (body: string): string => `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" fill="none" stroke="#2f3b46" stroke-width="3" stroke-linecap="round" stroke-linejoin="round">${body}</svg>`;
const CLOUD = '<path d="M18 42a10 10 0 0 1 1-20 14 14 0 0 1 27 3 9 9 0 0 1 0 17z"/>';

/** Eight icons one answer drew, as gaiacpp's own test job makes them. */
export const GROUP_ICONS: ReadonlyArray<readonly [name: string, text: string]> = [
    ['sun.svg', icon('<circle cx="32" cy="32" r="11" fill="#f5b83d" stroke="#d9942b"/><path stroke="#d9942b" d="M32 8v6M32 50v6M8 32h6M50 32h6M15 15l4 4M45 45l4 4M49 15l-4 4M19 45l-4 4"/>')],
    ['cloud.svg', icon(CLOUD)],
    ['rain.svg', icon(`${CLOUD}<path stroke="#3b82c4" d="M22 48l-3 8M33 48l-3 8M44 48l-3 8"/>`)],
    ['snow.svg', icon(`${CLOUD}<path stroke="#7fb2d9" d="M22 49v6M19 52h6M33 49v6M30 52h6M44 49v6M41 52h6"/>`)],
    ['wind.svg', icon('<path stroke="#3b82c4" d="M8 24h30a7 7 0 1 0-7-7M8 34h42a7 7 0 1 1-7 7M8 44h22"/>')],
    ['fog.svg', icon('<path stroke="#8b949c" d="M12 20h40M8 30h48M12 40h40M18 50h28"/>')],
    ['storm.svg', icon(`${CLOUD}<path fill="#f5b83d" stroke="#d9942b" d="M34 44l-7 9h7l-3 8 9-11h-7z"/>`)],
    ['moon.svg', icon('<path fill="#e9d9a8" stroke="#b59a4c" d="M42 44a18 18 0 1 1-6-32 15 15 0 0 0 6 32z"/>')],
];

/** One of each kind of file an answer can make, a document and a picture among them. */
export const GROUP_MIXED: ReadonlyArray<readonly [name: string, text: string]> = [
    ['harbour-budget-2027.xlsx', 'x'.repeat(48_230)],
    GROUP_DOCUMENTS[0],
    GROUP_ICONS[0],
    ['board-letter.docx', 'x'.repeat(22_100)],
    ['spring-briefing.pptx', 'x'.repeat(1_840_000)],
    ['berth-plan.pdf', 'x'.repeat(310_500)],
    ['tide_table.py', 'x'.repeat(2_340)],
    ['berths.json', 'x'.repeat(912)],
    ['foghorn.mp3', 'x'.repeat(640_000)],
    ['approach.mp4', 'x'.repeat(8_400_000)],
    ['charts.zip', 'x'.repeat(5_100_000)],
    ['Makefile', 'x'.repeat(310)],
];

export const groupPath = (name: string): string => FOLDER + name;

/** The answer chat whose answer wrote *documents*; *gone* names ones no longer on disk. */
export async function withDocumentGroup(
    page: Page,
    documents: ReadonlyArray<readonly [name: string, text: string]> = GROUP_DOCUMENTS,
    gone: readonly string[] = [],
): Promise<void> {
    const paths = documents.map(([name]) => groupPath(name));
    await withDocument(page, { path: paths[0], text: documents[0][1] });
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                ...MESSAGES,
                messages: MESSAGES.messages.map((m) => (m.role === 'assistant'
                    ? { ...m, turn_summary: { ...summary(paths[0]), files: paths.flatMap((path) => summary(path).files) } }
                    : m)),
            },
        }),
    );
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/artifacts/previews`, (route) =>
        route.fulfill({
            json: {
                items: new URL(route.request().url()).searchParams.getAll('path').map((path) => {
                    const found = documents.find(([name]) => groupPath(name) === path);
                    if (!found || gone.includes(found[0])) return { path, status: 'gone', text: '' };
                    const [name, text] = found;
                    return {
                        path, status: 'ok', size: text.length, modified: 1, picture: /\.svg$/.test(name),
                        text: /\.(md|txt)$/.test(name) ? text : '',
                        openable: /\.(md|txt|xlsx|docx|pptx|pdf|json|mp3)$/.test(name),
                    };
                }),
            },
        }),
    );
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/artifacts/image`, (route) => {
        const found = documents.find(([name]) => groupPath(name) === new URL(route.request().url()).searchParams.get('path'));
        return found ? route.fulfill({ contentType: 'image/svg+xml', body: found[1] }) : route.fulfill({ status: 404 });
    });
    await page.route('**/api/files/status', (route) => route.fulfill({ json: { files: paths.map((path) => ({ path, exists: true, mtime: null })) } }));
}

/** What the backend says of one file and what is in it, for the pane that only shows files. */
export interface PreviewScene {
    viewer: string;
    size?: number;
    openable?: boolean;
    content?: Record<string, unknown>;
    refusal?: string;
}

const PREVIEW_TEXT = { format: 'text', text: '', tables: [], pages: [], page_count: 0, truncated: false };

export const PREVIEW_FILES: Readonly<Record<string, PreviewScene>> = {
    ...Object.fromEntries(GROUP_ICONS.map(([name, text]) => [name, { viewer: 'image', size: text.length, openable: false }])),
    'visitors-2027.csv': {
        viewer: 'table', size: 48_230_000, content: {
            format: 'tables', truncated: true, tables: [{
                name: '', more_rows: true, more_columns: false,
                rows: [['Month', 'Vessels', 'Notes'], ...Array.from({ length: 60 }, (_, i) => [`2027-${String((i % 12) + 1).padStart(2, '0')}`, String(74 + i * 3), i % 7 ? '' : 'Slipway closed for repairs, so fewer visitors than the year before'])],
            }],
        },
    },
    'budget.xlsx': {
        viewer: 'table', size: 22_100, content: {
            format: 'tables', tables: [
                { name: 'Income', more_rows: false, more_columns: false, rows: [['Item', 'Q1', 'Q2'], ['Berths', '1200', '1350'], ['Fuel', '310', '298']] },
                { name: 'Costs', more_rows: false, more_columns: false, rows: [['Item', 'Q1'], ['Dredging', '900']] },
            ],
        },
    },
    'tide_table.py': { viewer: 'text', size: 214, openable: false, content: { text: '"""Print the next high tide."""\n\nTIDES = {"Mon": 6.2, "Tue": 6.97}  # hours after midnight\n\ndef next_tide(day: str) -> float:\n    if day not in TIDES:\n        return 0\n    return TIDES[day]\n' } },
    'approach.html': { viewer: 'html', size: 1_240, openable: false, content: { text: '<!doctype html><style>body{font:16px system-ui;padding:24px}h1{color:#0b6e69}</style><h1>Harbour approach</h1><p>Come in from the east.</p><script>document.body.textContent = "SCRIPT RAN"</script>' } },
    'board-letter.docx': { viewer: 'document', size: 22_100, content: { text: 'Dear members,\n\nThe slipway opens again on 4 March.\n\nThe Board' } },
    'spring-briefing.pptx': { viewer: 'document', size: 1_840_000, content: { format: 'slides', text: 'Spring briefing\nWhat changes in March\fBerths\n42 of 48 in use' } },
    'berth-plan.pdf': { viewer: 'pdf', size: 310_500, content: { format: 'pages', pages: [[420, 300], [420, 300]], page_count: 2 } },
    'foghorn.mp3': { viewer: 'audio', size: 640_000 },
    'charts.zip': { viewer: 'none', size: 5_100_000, openable: false },
    'broken.docx': { viewer: 'document', size: 12, refusal: 'damaged' },
};

/** The answer chat whose answer lists *names* in a table, with a preview of each. */
export async function withFilePreviews(page: Page, names: readonly string[] = GROUP_ICONS.map(([name]) => name)): Promise<void> {
    await withDocumentGroup(page, names.map((name) => [name, GROUP_ICONS.find(([icon]) => icon === name)?.[1] ?? 'x'] as const));
    const base = `/api/sessions/${ANSWER_SESSION}/artifacts`;
    const files = names.flatMap((name) => summary(groupPath(name)).files);
    const rows = names.map((name) => `| ${name} | ${name.split('.')[0].replace(/[-_]/g, ' ')} |`).join('\n');
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({
            json: {
                ...MESSAGES,
                messages: MESSAGES.messages.map((m) => (m.role === 'assistant'
                    ? { ...m, content: `Here is what I made:\n\n| File | What it is |\n| --- | --- |\n${rows}\n\nThe first one is \`${names[0]}\`.`, turn_summary: { ...summary(files[0].path), files } }
                    : m)),
            },
        }),
    );
    const asked = (route: Route) => new URL(route.request().url()).searchParams.get('path')!.split('\\').pop()!;
    await page.route((url) => url.pathname === `${base}/preview`, (route) => {
        const name = asked(route);
        const { viewer, size = 0, openable = true } = PREVIEW_FILES[name];
        return route.fulfill({ json: { path: groupPath(name), name, size, modified: 1, version: 'v1', viewer, openable } });
    });
    await page.route((url) => url.pathname === `${base}/preview/content`, (route) => {
        const { content, refusal } = PREVIEW_FILES[asked(route)];
        return refusal
            ? route.fulfill({ status: 415, json: { detail: { message: 'refused', status: refusal } } })
            : route.fulfill({ json: { ...PREVIEW_TEXT, ...content } });
    });
    await page.route((url) => url.pathname === `${base}/preview/page`, (route) =>
        route.fulfill({ contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 420 300"><path fill="none" stroke="#2f3b46" stroke-width="3" d="M30 40h360v220H30zM30 110h360M30 180h360M150 40v220M270 40v220"/></svg>' }));
    await page.route((url) => url.pathname === `${base}/preview/media`, (route) => route.fulfill({ contentType: 'audio/mpeg', body: '' }));
}

/** A turn that writes *documents*, then streams its answer until the page closes. `__pauseStream` holds the text. */
export function streamAfterDocuments(documents: ReadonlyArray<readonly [path: string, text: string]>): void {
    // A headless page under load counts as hidden, and Chromium then slows its timers to one a second.
    Object.defineProperty(document, 'visibilityState', { get: () => 'visible', configurable: true });
    Object.defineProperty(document, 'hidden', { get: () => false, configurable: true });
    const realFetch = window.fetch.bind(window);
    const w = window as unknown as { __pauseStream: boolean };
    w.__pauseStream = true;
    window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
        if (!url.includes('/api/chat/send')) return realFetch(input, init);
        const encoder = new TextEncoder();
        let timer: ReturnType<typeof setInterval>;
        const body = new ReadableStream<Uint8Array>({
            start(controller) {
                const send = (event: unknown) => controller.enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`));
                for (const [target, text] of documents) {
                    send({ type: 'tool_start', tool: 'write_file' });
                    send({ type: 'draft', tool: 'write_file', text, target });
                    send({ type: 'tool_result', tool: 'write_file', success: true, title: 'Write file', summary: 'Wrote it' });
                }
                timer = setInterval(() => {
                    if (!w.__pauseStream) send({ type: 'chunk', content: 'The crew checked every marker post along the ridge.\n\n' });
                }, 40);
            },
            cancel() { clearInterval(timer); },
        });
        return new Response(body, { status: 200, headers: { 'content-type': 'text/event-stream' } });
    };
}
