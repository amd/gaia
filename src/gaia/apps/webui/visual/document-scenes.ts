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
            construct: (target, args: [string]) => (args[0].includes('/artifacts/events') ? new Watched(args[0]) : new target(args[0])),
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

/** A turn caught while GAIA's edit of the document is running: the tool call, and no result yet. */
export function holdOnEdit([path, find]: [string, string]): void {
    const realFetch = window.fetch.bind(window);
    window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
        if (!url.includes('/api/chat/send')) return realFetch(input, init);
        const events = [
            { type: 'tool_start', tool: 'edit_file', detail: '', narration: 'Editing file: action-items.md' },
            { type: 'tool_args', tool: 'edit_file', args: { file_path: path, old_content: find, new_content: `${find} (confirmed)` } },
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

export const PAGE_PATH = 'C:\\Users\\me\\Documents\\trail-report.html';

/** A dark page with a chart drawn in script and one image from the internet, which the policy blocks. */
const PAGE_HTML = `<!doctype html><html><head><meta charset="utf-8"><title>Trail report</title>
<script>addEventListener('securitypolicyviolation',function(e){parent.postMessage({gaiaArtifact:1,type:'blocked',uri:String(e.blockedURI)},'*')});</script>
<style>body{margin:0;padding:28px;background:#14201b;color:#e8efe9;font:15px/1.5 Georgia,serif}h1{font-size:30px;margin:0 0 6px}p{color:#a9b8ae}canvas{width:100%;height:180px}</style></head>
<body><h1>Kestrel trail, October</h1><p>Volunteer hours by week</p><canvas id="c" width="600" height="180"></canvas>
<img alt="" src="https://example.com/photo.jpg" width="1" height="1">
<script>var x=document.getElementById('c').getContext('2d');[12,19,8,23].forEach(function(v,i){x.fillStyle='#e0902d';x.fillRect(40+i*140,170-v*6,80,v*6)});</script>
</body></html>`;

/** The answer chat with a web page its answer wrote, served the way the backend serves it: sealed off. */
export async function withPage(page: Page): Promise<void> {
    const base = `/api/sessions/${ANSWER_SESSION}/artifacts`;
    const name = 'trail-report.html';
    await page.route((url) => url.pathname === `/api/sessions/${ANSWER_SESSION}/messages`, (route) =>
        route.fulfill({ json: { ...MESSAGES, messages: MESSAGES.messages.map((m) => (m.role === 'assistant' ? { ...m, turn_summary: summary(PAGE_PATH) } : m)) } }),
    );
    await page.route('**/api/files/status', (route) => route.fulfill({ json: { files: [{ path: PAGE_PATH, exists: true, mtime: null }] } }));
    await page.route((url) => url.pathname === base, (route) =>
        route.fulfill({ json: { session_id: ANSWER_SESSION, items: [{ path: PAGE_PATH, name, kind: 'html', message_id: 2, change: 'created', created_at: null }] } }),
    );
    await page.route((url) => url.pathname === `${base}/content`, (route) =>
        route.fulfill({ json: { path: PAGE_PATH, name, kind: 'html', content: PAGE_HTML, version: VERSION_1, size: PAGE_HTML.length, modified: 0, read_only_reason: null } }),
    );
    await page.route((url) => url.pathname === `${base}/page`, (route) =>
        route.fulfill({
            status: 200,
            contentType: 'text/html',
            headers: { 'content-security-policy': "sandbox allow-scripts allow-forms allow-modals allow-popups allow-downloads; default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; connect-src 'none'" },
            body: PAGE_HTML,
        }),
    );
    // The page has saved something, so the pane offers to clear it.
    await page.route((url) => url.pathname === `${base}/data`, (route) =>
        route.fulfill({ json: { path: PAGE_PATH, data: { 'localStorage:trail': '"Kestrel"' } } }),
    );
    await page.addInitScript(() => {
        const Real = window.EventSource;
        (window as unknown as { EventSource: unknown }).EventSource = new Proxy(Real, {
            construct: (target, args: [string]) => (args[0].includes('/artifacts/events') ? { close() {}, onmessage: null, onerror: null } : new target(args[0])),
        });
    });
}
