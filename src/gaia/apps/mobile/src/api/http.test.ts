// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { createRecordingFetch, jsonResponse, streamResponse, textResponse } from '@/test-support/fakeFetch';

import type { GaiaClient, StreamEvent } from './client.types';
import { SEND_HEADER_TIMEOUT_MS, SETUP_CHECK_HEADER_TIMEOUT_MS } from './constants';
import {
    GaiaApiError,
    GaiaAuthError,
    GaiaConfigError,
    GaiaNetworkError,
    GaiaStreamError,
    GaiaStreamTimeoutError,
} from './errors';
import { createHttpClient } from './http';

const BASE = 'http://192.168.1.20:4200';
const UI_HEADERS = { 'X-Gaia-UI': '1', 'X-Gaia-Client': 'agent-ui' };

async function collect(events: AsyncIterable<StreamEvent>): Promise<StreamEvent[]> {
    const out: StreamEvent[] = [];
    for await (const e of events) out.push(e);
    return out;
}

describe('createHttpClient requests', () => {
    it('uploadFile: a document goes as a multipart form, a recording as the raw file named in the query', async () => {
        const reply = { filename: 'f', original_name: 'f', url: '/api/files/uploads/f', size: 3, content_type: 'x', is_image: false };
        const { fetch, calls } = createRecordingFetch(() => jsonResponse(reply));
        const client = createHttpClient({ baseUrl: BASE, token: null, fetch });
        const blob = new Blob(['abc']);
        await client.uploadFile(blob, 'notes.pdf');
        await client.uploadFile(blob, 'talk 1.mp3');
        expect(calls[0]).toMatchObject({ url: `${BASE}/api/files/upload`, method: 'POST', headers: UI_HEADERS });
        expect(calls[0]!.rawBody).toBeInstanceOf(FormData);
        expect(calls[1]).toMatchObject({ url: `${BASE}/api/files/upload-media?name=talk%201.mp3`, headers: UI_HEADERS });
        expect(calls[1]!.rawBody).toBe(blob);
    });

    it("setLemonadeTarget: switching back to GAIA's own server posts mode gaia and nothing else", async () => {
        const { fetch, calls } = createRecordingFetch(() => jsonResponse({ mode: 'gaia', daemon: null }));
        const client = createHttpClient({ baseUrl: BASE, token: null, fetch });
        await client.setLemonadeTarget({ mode: 'gaia' });
        expect(calls[0]).toMatchObject({ url: `${BASE}/api/lemonade/target`, method: 'POST', headers: UI_HEADERS });
        expect(JSON.parse(calls[0]!.body as string)).toEqual({ mode: 'gaia' });
    });

    it('reads a library document as bytes through the client, with the chat named and no body', async () => {
        const { fetch, calls } = createRecordingFetch(() => streamResponse([new Uint8Array([1, 2]), new Uint8Array([3])]));
        const client = createHttpClient({ baseUrl: BASE, token: 'tok-1', fetch });
        expect(await client.getDocumentBytes('d 1', 's 1')).toEqual(new Uint8Array([1, 2, 3]));
        expect(calls[0]).toMatchObject({
            url: `${BASE}/api/documents/d%201/file?session_id=s%201`,
            method: 'GET',
            headers: { ...UI_HEADERS, Authorization: 'Bearer tok-1' },
            body: undefined,
        });
    });

    it('getGeneratedAudio reads only the fixed media path, and refuses a reply that is not audio', async () => {
        const wav = { ...streamResponse([new Uint8Array([1, 2])]), headers: { get: () => 'audio/wav' } };
        const { fetch, calls } = createRecordingFetch(() => wav);
        const client = createHttpClient({ baseUrl: BASE, token: 'tok-1', fetch });
        expect(await client.getGeneratedAudio('/api/media/audio/song%201.wav')).toEqual({ bytes: new Uint8Array([1, 2]), contentType: 'audio/wav' });
        expect(calls[0]).toMatchObject({ url: `${BASE}/api/media/audio/song%201.wav`, method: 'GET', headers: { ...UI_HEADERS, Authorization: 'Bearer tok-1' } });
        for (const src of ['https://evil.example/a.wav', '/api/media/image/a.png', '/api/media/audio/..%2Fsecret.wav']) {
            await expect(client.getGeneratedAudio(src)).rejects.toBeInstanceOf(GaiaConfigError);
        }
        expect(calls).toHaveLength(1);
        const html = createHttpClient({ baseUrl: BASE, fetch: createRecordingFetch(() => streamResponse(['<html>'])).fetch });
        await expect(html.getGeneratedAudio('/api/media/audio/a.wav')).rejects.toMatchObject({ messageKey: 'mobileApp.error.notAudio' });
    });

    it('a 429 carries the PC\'s Retry-After seconds', async () => {
        const res = { ...jsonResponse({ detail: 'This was just tried. Wait 7 s, then try again.' }, 429), headers: { get: (n: string) => (n.toLowerCase() === 'retry-after' ? '7' : null) } };
        const { fetch } = createRecordingFetch(() => res);
        await expect(createHttpClient({ baseUrl: BASE, fetch }).retryKeyStore()).rejects.toMatchObject({ status: 429, retryAfterSeconds: 7 });
    });

    it('a refused file read rejects with the PC status', async () => {
        const { fetch } = createRecordingFetch(() => jsonResponse({ detail: 'Access denied' }, 403));
        await expect(createHttpClient({ baseUrl: BASE, fetch }).getFilePreview('/x', 's1')).rejects.toMatchObject({ status: 403 });
    });

    it('addSkillsFromLink: sends the preview pin and names, and allow_code only when ticked', async () => {
        const { fetch, calls } = createRecordingFetch(() => jsonResponse({ added: [], failed: {} }));
        const client = createHttpClient({ baseUrl: BASE, token: null, fetch });
        const request = { url: 'https://github.com/acme/skills', names: ['a', 'b'], pin: 'abc123' };
        await client.addSkillsFromLink({ ...request, allowCode: false });
        await client.addSkillsFromLink({ ...request, allowCode: true });
        expect(calls[0]).toMatchObject({ url: `${BASE}/api/skills/link/add`, method: 'POST', headers: UI_HEADERS });
        expect(JSON.parse(calls[0]!.body as string)).toEqual(request);
        expect(JSON.parse(calls[1]!.body as string)).toEqual({ ...request, allow_code: true });
    });

    it('installAgent: POST /api/agents/install with just the agent id', async () => {
        const { fetch, calls } = createRecordingFetch(() => jsonResponse({ id: 'gaia', status: 'queued' }));
        await createHttpClient({ baseUrl: BASE, token: null, fetch }).installAgent('gaia');
        expect(calls[0]).toMatchObject({ url: `${BASE}/api/agents/install`, method: 'POST' });
        expect(JSON.parse(calls[0]!.body as string)).toEqual({ id: 'gaia' });
    });

    it('health: GET /api/health with the UI headers and no body', async () => {
        const { fetch, calls } = createRecordingFetch(() => jsonResponse({ status: 'ok', service: 'gaia-agent-ui' }));
        const result = await createHttpClient({ baseUrl: BASE, token: null, fetch }).health();
        expect(result.status).toBe('ok');
        expect(calls).toEqual([
            { url: `${BASE}/api/health`, method: 'GET', headers: UI_HEADERS, body: undefined, signal: undefined },
        ]);
    });

    it('sends Bearer only when a token is set', async () => {
        const { fetch, calls } = createRecordingFetch(() => jsonResponse({ status: 'ok', service: 's' }));
        await createHttpClient({ baseUrl: BASE, token: 'tok-1', fetch }).health();
        await createHttpClient({ baseUrl: BASE, token: '', fetch }).health();
        await createHttpClient({ baseUrl: BASE, fetch }).health();
        expect(calls[0]!.headers).toEqual({ ...UI_HEADERS, Authorization: 'Bearer tok-1' });
        expect(calls[1]!.headers).toEqual(UI_HEADERS);
        expect(calls[2]!.headers).toEqual(UI_HEADERS);
    });

    it('trims a trailing slash from the base URL', async () => {
        const { fetch, calls } = createRecordingFetch(() => jsonResponse({ status: 'ok', service: 's' }));
        await createHttpClient({ baseUrl: `${BASE}/`, fetch }).health();
        expect(calls[0]!.url).toBe(`${BASE}/api/health`);
    });

    it('listSessions: pages of 200 until the total is read, one copy of each chat', async () => {
        const mk = (id: string) => ({ id, title: id });
        const first = Array.from({ length: 200 }, (_, i) => mk(`s${i}`));
        const second = [mk('s199'), mk('s200')];
        const { fetch, calls } = createRecordingFetch((call) =>
            call.url.endsWith('offset=0')
                ? jsonResponse({ sessions: first, total: 202 })
                : jsonResponse({ sessions: second, total: 202 }),
        );
        const result = await createHttpClient({ baseUrl: BASE, token: 't', fetch }).listSessions();
        expect(calls.map((c) => [c.method, c.url])).toEqual([
            ['GET', `${BASE}/api/sessions?limit=200&offset=0`],
            ['GET', `${BASE}/api/sessions?limit=200&offset=200`],
        ]);
        expect(calls.every((c) => c.body === undefined && c.headers.Authorization === 'Bearer t')).toBe(true);
        expect(result.sessions).toHaveLength(201);
    });

    it('getMessages: encodes the id, pages of 100, bounded by the first total', async () => {
        const mk = (n: number) => ({ id: n, content: `m${n}` });
        const { fetch, calls } = createRecordingFetch((call) =>
            call.url.endsWith('limit=100&offset=0')
                ? jsonResponse({ messages: Array.from({ length: 100 }, (_, i) => mk(i)), total: 130 })
                : jsonResponse({ messages: Array.from({ length: 30 }, (_, i) => mk(100 + i)), total: 131 }),
        );
        const result = await createHttpClient({ baseUrl: BASE, fetch }).getMessages('a b/c');
        expect(calls.map((c) => c.url)).toEqual([
            `${BASE}/api/sessions/a%20b%2Fc/messages?limit=100&offset=0`,
            `${BASE}/api/sessions/a%20b%2Fc/messages?limit=30&offset=100`,
        ]);
        expect(result.messages).toHaveLength(130);
    });

    it('getMessages raises when a page comes back empty before the total', async () => {
        let n = 0;
        const { fetch } = createRecordingFetch(() =>
            jsonResponse(n++ === 0 ? { messages: [{ id: 1 }], total: 5 } : { messages: [], total: 5 }),
        );
        await expect(createHttpClient({ baseUrl: BASE, fetch }).getMessages('s')).rejects.toBeInstanceOf(GaiaApiError);
    });

    it('sendMessage: POST /api/chat/send with the JSON body and Content-Type', async () => {
        const { fetch, calls } = createRecordingFetch(() =>
            streamResponse(['data: {"type":"chunk","content":"hi"}\n\n', 'data: {"type":"done"}\n\n']),
        );
        const controller = new AbortController();
        const events = await collect(
            createHttpClient({ baseUrl: BASE, token: 'tok', fetch }).sendMessage('sid', 'hello', {
                signal: controller.signal,
            }),
        );
        expect(events.map((e) => e.type)).toEqual(['chunk', 'done']);
        expect(calls).toHaveLength(1);
        const call = calls[0]!;
        expect(call.url).toBe(`${BASE}/api/chat/send`);
        expect(call.method).toBe('POST');
        expect(call.headers).toEqual({
            ...UI_HEADERS,
            Authorization: 'Bearer tok',
            'Content-Type': 'application/json',
        });
        expect(JSON.parse(call.body!)).toEqual({ session_id: 'sid', message: 'hello', stream: true });
    });

    const JSON_HEADERS = { ...UI_HEADERS, 'Content-Type': 'application/json' };
    it.each<[string, (c: GaiaClient) => Promise<unknown>, string, string, Record<string, string>, unknown]>([
        ['getSession', (c) => c.getSession('a b'), 'GET', '/api/sessions/a%20b', UI_HEADERS, undefined],
        ['createSession', (c) => c.createSession({ title: 'Trip' }), 'POST', '/api/sessions', JSON_HEADERS, { title: 'Trip' }],
        ['createSession with no fields', (c) => c.createSession(), 'POST', '/api/sessions', JSON_HEADERS, {}],
        ['getCapabilities', (c) => c.getCapabilities('a b'), 'GET', '/api/sessions/a%20b/capabilities', UI_HEADERS, undefined],
        ['getChatPerformance', (c) => c.getChatPerformance('a b'), 'GET', '/api/chat/performance/a%20b', UI_HEADERS, undefined],
        ['listDocuments', (c) => c.listDocuments(), 'GET', '/api/documents', UI_HEADERS, undefined],
        ['cancelDocumentIndexing', (c) => c.cancelDocumentIndexing('d 1'), 'POST', '/api/documents/d%201/cancel', UI_HEADERS, undefined],
        ['deleteDocument', (c) => c.deleteDocument('d 1'), 'DELETE', '/api/documents/d%201', UI_HEADERS, undefined],
        ['getDocumentStatus', (c) => c.getDocumentStatus('d 1'), 'GET', '/api/documents/d%201/status', UI_HEADERS, undefined],
        ['reindexDocument', (c) => c.reindexDocument('d 1'), 'POST', '/api/documents/d%201/reindex', UI_HEADERS, undefined],
        ['cancelChat', (c) => c.cancelChat('s1'), 'POST', '/api/chat/cancel', JSON_HEADERS, { session_id: 's1' }],
        [
            'confirmTool, allow once',
            (c) => c.confirmTool({ session_id: 's1', approved: true, confirm_id: 'c1' }),
            'POST',
            '/api/chat/confirm-tool',
            JSON_HEADERS,
            { session_id: 's1', approved: true, always: false, confirm_id: 'c1' },
        ],
        [
            'confirmTool, always allow, no prompt id',
            (c) => c.confirmTool({ session_id: 's1', approved: true, always: true }),
            'POST',
            '/api/chat/confirm-tool',
            JSON_HEADERS,
            { session_id: 's1', approved: true, always: true },
        ],
        [
            'confirmTool, always allow in every chat',
            (c) => c.confirmTool({ session_id: 's1', approved: true, always: true, everywhere: true, confirm_id: 'c1' }),
            'POST',
            '/api/chat/confirm-tool',
            JSON_HEADERS,
            { session_id: 's1', approved: true, always: true, everywhere: true, confirm_id: 'c1' },
        ],
        [
            'confirmTool, always allow changes in the folder',
            (c) => c.confirmTool({ session_id: 's1', approved: true, always: true, changes: true, confirm_id: 'c1' }),
            'POST',
            '/api/chat/confirm-tool',
            JSON_HEADERS,
            { session_id: 's1', approved: true, always: true, changes: true, confirm_id: 'c1' },
        ],
        [
            'confirmTool, a deny never carries every chat or folder changes',
            (c) => c.confirmTool({ session_id: 's1', approved: false, everywhere: true, changes: true, confirm_id: 'c1' }),
            'POST',
            '/api/chat/confirm-tool',
            JSON_HEADERS,
            { session_id: 's1', approved: false, always: false, confirm_id: 'c1' },
        ],
        ['removeSavedGrants, one', (c) => c.removeSavedGrants('run_shell_command:git status'), 'DELETE', '/api/chat/permissions/saved?key=run_shell_command%3Agit%20status', UI_HEADERS, undefined],
        ['removeSavedGrants, all', (c) => c.removeSavedGrants(), 'DELETE', '/api/chat/permissions/saved', UI_HEADERS, undefined],
        [
            'sendUserInput',
            (c) => c.sendUserInput({ session_id: 's1', request_id: 'r1', value: 'Paris' }),
            'POST',
            '/api/chat/user-input',
            JSON_HEADERS,
            { session_id: 's1', request_id: 'r1', value: 'Paris' },
        ],
        ['getSystemStatus', (c) => c.getSystemStatus(), 'GET', '/api/system/status', UI_HEADERS, undefined],
        [
            'downloadModel',
            (c) => c.downloadModel('m', { force: true }),
            'POST',
            '/api/system/download-model',
            JSON_HEADERS,
            { model_name: 'm', force: true, load_after: false },
        ],
        [
            'dismissDownloadFailure',
            (c) => c.dismissDownloadFailure('m'),
            'POST',
            '/api/system/download-progress/dismiss',
            JSON_HEADERS,
            { model_name: 'm' },
        ],
        ['loadModel', (c) => c.loadModel('m', false), 'POST', '/api/system/load-model', JSON_HEADERS, { model_name: 'm', force: false }],
        ['listConnectors', (c) => c.listConnectors(), 'GET', '/api/connectors', UI_HEADERS, undefined],
        ['disableConnector', (c) => c.disableConnector('slack'), 'POST', '/api/connectors/slack/disable', JSON_HEADERS, {}],
        ['enableConnector', (c) => c.enableConnector('slack'), 'POST', '/api/connectors/slack/enable', JSON_HEADERS, {}],
        ['startConnectorDeviceSignIn, plain', (c) => c.startConnectorDeviceSignIn('microsoft', ['Mail.Read']), 'POST', '/api/connectors/microsoft/authorize-device', JSON_HEADERS, { scopes: ['Mail.Read'] }],
        ['startConnectorDeviceSignIn, adding another account', (c) => c.startConnectorDeviceSignIn('microsoft', ['Mail.Read'], { target: { addAccount: true } }), 'POST', '/api/connectors/microsoft/authorize-device', JSON_HEADERS, { scopes: ['Mail.Read'], add_account: true }],
        ['startConnectorDeviceSignIn, reconnecting one account', (c) => c.startConnectorDeviceSignIn('microsoft', ['Mail.Read'], { target: { account: 'id-b' } }), 'POST', '/api/connectors/microsoft/authorize-device', JSON_HEADERS, { scopes: ['Mail.Read'], account: 'id-b' }],
        ['setDefaultConnectorAccount, an address encoded in the path', (c) => c.setDefaultConnectorAccount('google', 'a+b@example.com'), 'PATCH', '/api/connectors/google/accounts/a%2Bb%40example.com', JSON_HEADERS, { is_default: true }],
        ['disconnectConnectorAccount, with no body', (c) => c.disconnectConnectorAccount('google', 'a+b@example.com'), 'DELETE', '/api/connectors/google/accounts/a%2Bb%40example.com', UI_HEADERS, undefined],
        ['cancelConnectorFlow', (c) => c.cancelConnectorFlow('f1'), 'DELETE', '/api/connectors/_flows/f1', UI_HEADERS, undefined],
        ['connectProvider, keeping the PC\'s key', (c) => c.connectProvider('fireworks'), 'POST', '/api/providers/fireworks/connect', JSON_HEADERS, {}],
        ['connectProvider, with a typed key', (c) => c.connectProvider('fireworks', { apiKey: 'fw-k-1' }), 'POST', '/api/providers/fireworks/connect', JSON_HEADERS, { api_key: 'fw-k-1' }],
        ['connectProvider, moving the gateway with a new key', (c) => c.connectProvider('amd', { apiKey: 'gw-k-1', gateway: { base_url: 'https://gw.example.com/v1', auth_header_name: 'X-Api-Key' } }), 'POST', '/api/providers/amd/connect', JSON_HEADERS, { api_key: 'gw-k-1', base_url: 'https://gw.example.com/v1', auth_header_name: 'X-Api-Key' }],
        ['connectProvider, never the gateway without a key', (c) => c.connectProvider('amd', { gateway: { base_url: 'https://gw.example.com/v1' } }), 'POST', '/api/providers/amd/connect', JSON_HEADERS, {}],
        ['forgetProviderKey', (c) => c.forgetProviderKey('fireworks'), 'DELETE', '/api/providers/fireworks/key', UI_HEADERS, undefined],
        ['addProvider, the key only in the body', (c) => c.addProvider({ name: 'Example AI', base_url: 'https://api.example.com/v1', api_key: 'sk-test-not-a-real-key' }), 'POST', '/api/providers', JSON_HEADERS, { name: 'Example AI', base_url: 'https://api.example.com/v1', api_key: 'sk-test-not-a-real-key' }],
        ['removeProvider', (c) => c.removeProvider('example-ai'), 'DELETE', '/api/providers/example-ai', UI_HEADERS, undefined],
        ['chooseSetupModelsFolder', (c) => c.chooseSetupModelsFolder('/Users/Shared/GAIA demo/hub'), 'POST', '/api/setup/models-folder', JSON_HEADERS, { path: '/Users/Shared/GAIA demo/hub' }],
        ['chooseSetupModelsFolder, back to the default', (c) => c.chooseSetupModelsFolder(null), 'POST', '/api/setup/models-folder', JSON_HEADERS, { path: null }],
        ['retryKeyStore, with the UI header the PC requires', (c) => c.retryKeyStore(), 'POST', '/api/providers/key-store/retry', UI_HEADERS, undefined],
        ['setMemoryEmbedder, a chosen device', (c) => c.setMemoryEmbedder('npu'), 'PUT', '/api/memory/embedder', JSON_HEADERS, { device: 'npu' }],
        ['setMemoryEmbedder, back to the default sends null', (c) => c.setMemoryEmbedder(null), 'PUT', '/api/memory/embedder', JSON_HEADERS, { device: null }],
        ['applyGpuMemory, confirmed', (c) => c.applyGpuMemory(96), 'POST', '/api/gpu-memory/apply', JSON_HEADERS, { setting_gb: 96, confirm: true }],
        ['revertGpuMemory, confirmed', (c) => c.revertGpuMemory(), 'POST', '/api/gpu-memory/revert', JSON_HEADERS, { confirm: true }],
        ['fixSetupNpuMemlock, with no body', (c) => c.fixSetupNpuMemlock(), 'POST', '/api/setup/npu/memlock-fix', UI_HEADERS, undefined],
        ['connectDiscord, the token only in the body', (c) => c.connectDiscord('bot-token-1'), 'POST', '/api/messaging/discord/connect', JSON_HEADERS, { token: 'bot-token-1' }],
        ['startDiscord, taking over', (c) => c.startDiscord(true), 'POST', '/api/messaging/discord/start', JSON_HEADERS, { take_over: true }],
        ['pairDiscord, with no body', (c) => c.pairDiscord(), 'POST', '/api/messaging/discord/pair', UI_HEADERS, undefined],
        ['disconnectDiscord, with no body', (c) => c.disconnectDiscord(), 'POST', '/api/messaging/discord/disconnect', UI_HEADERS, undefined],
    ])('%s: %s', async (_name, call, method, path, headers, body) => {
        const { fetch, calls } = createRecordingFetch(() => jsonResponse({ status: 'ok' }));
        await call(createHttpClient({ baseUrl: BASE, fetch }));
        expect(calls).toHaveLength(1);
        const sent = calls[0]!;
        expect([sent.method, sent.url, sent.headers]).toEqual([method, `${BASE}${path}`, headers]);
        expect(sent.body === undefined ? undefined : JSON.parse(sent.body)).toEqual(body);
    });

    it('disconnectConnector: listens on the connector events, deletes, and returns the revoke outcome', async () => {
        const event = { type: 'connector.disconnected', payload: { connector_id: 'google', revoke_supported: true, revoked_remotely: false, revoke_error: 'timeout' } };
        const { fetch, calls } = createRecordingFetch((call) =>
            call.method === 'DELETE' ? textResponse('', 204) : streamResponse([`data: ${JSON.stringify(event)}\n\n`]),
        );
        const outcome = await createHttpClient({ baseUrl: BASE, fetch }).disconnectConnector('google');
        expect(calls.map((c) => [c.method, c.url])).toEqual([
            ['GET', `${BASE}/api/connectors/events`],
            ['DELETE', `${BASE}/api/connectors/google`],
        ]);
        expect(outcome).toEqual(event.payload);
    });

    it('disconnectConnector with all: deletes with ?all=true', async () => {
        const { fetch, calls } = createRecordingFetch((call) => (call.method === 'DELETE' ? textResponse('', 204) : streamResponse([])));
        await createHttpClient({ baseUrl: BASE, fetch }).disconnectConnector('google', { all: true });
        expect(calls.filter((c) => c.method === 'DELETE').map((c) => c.url)).toEqual([`${BASE}/api/connectors/google?all=true`]);
    });

    it('watchConnectorSignIn with a flow: skips another flow\'s failure and reports this one replaced', async () => {
        const other = { type: 'connector.oauth.error', payload: { connector_id: 'google', flow_id: 'f0', reason: 'superseded', error: 'Old.' } };
        const mine = { type: 'connector.oauth.error', payload: { connector_id: 'google', flow_id: 'f1', reason: 'superseded', error: 'A newer sign-in replaced this one.' } };
        const { fetch } = createRecordingFetch(() => streamResponse([`data: ${JSON.stringify(other)}\n\n`, `data: ${JSON.stringify(mine)}\n\n`]));
        const end = await createHttpClient({ baseUrl: BASE, fetch }).watchConnectorSignIn('google', { flowId: 'f1' });
        expect(end).toEqual({ outcome: 'failed', reason: 'superseded', error: 'A newer sign-in replaced this one.' });
    });

    it('attachToRun: GET /api/chat/attach for the chat; no turn running ends with no events', async () => {
        const { fetch, calls } = createRecordingFetch(() => jsonResponse({ detail: 'No active run for this session.' }, 404));
        const events = await collect(createHttpClient({ baseUrl: BASE, fetch }).attachToRun('a b'));
        expect(events).toEqual([]);
        expect(calls.map((c) => [c.method, c.url, c.headers, c.body])).toEqual([
            ['GET', `${BASE}/api/chat/attach?session_id=a%20b`, UI_HEADERS, undefined],
        ]);
    });
});

describe('createHttpClient stream connections', () => {
    afterEach(() => jest.useRealTimers());

    it('a send GAIA never answers raises GaiaStreamTimeoutError and drops the request', async () => {
        jest.useFakeTimers({ doNotFake: ['nextTick', 'queueMicrotask'] });
        const { fetch, calls } = createRecordingFetch(() => new Promise<never>(() => {}));
        const outcome = collect(createHttpClient({ baseUrl: BASE, fetch }).sendMessage('s', 'm')).catch((e) => e);
        await jest.advanceTimersByTimeAsync(SEND_HEADER_TIMEOUT_MS);
        const err = await outcome;
        expect(err).toBeInstanceOf(GaiaStreamTimeoutError);
        expect([err.endpoint, err.params]).toEqual(['send', { seconds: SEND_HEADER_TIMEOUT_MS / 1000 }]);
        expect(calls[0]!.signal?.aborted).toBe(true);
    });

    it('a setup check GAIA never answers raises a network error and drops the request', async () => {
        jest.useFakeTimers({ doNotFake: ['nextTick', 'queueMicrotask'] });
        const { fetch, calls } = createRecordingFetch(() => new Promise<never>(() => {}));
        const outcome = createHttpClient({ baseUrl: BASE, fetch }).checkSetup(false).catch((e) => e);
        await jest.advanceTimersByTimeAsync(SETUP_CHECK_HEADER_TIMEOUT_MS);
        expect(await outcome).toBeInstanceOf(GaiaNetworkError);
        expect(calls[0]!.signal?.aborted).toBe(true);
    });

    it("the caller's abort drops the request and comes back as the abort, not a network error", async () => {
        const aborted = new Error('aborted');
        const { fetch, calls } = createRecordingFetch(
            (call) => new Promise<never>((_, reject) => call.signal?.addEventListener('abort', () => reject(aborted))),
        );
        const controller = new AbortController();
        const outcome = collect(createHttpClient({ baseUrl: BASE, fetch }).attachToRun('s', { signal: controller.signal }));
        controller.abort();
        await expect(outcome).rejects.toBe(aborted);
        expect(calls[0]!.signal?.aborted).toBe(true);
    });
});

describe('createHttpClient failures', () => {
    it('401 raises GaiaAuthError, a GaiaApiError', async () => {
        const { fetch } = createRecordingFetch(() => jsonResponse({ detail: 'bad token' }, 401));
        const err = await createHttpClient({ baseUrl: BASE, token: 'x', fetch }).listSessions().catch((e) => e);
        expect(err).toBeInstanceOf(GaiaAuthError);
        expect(err).toBeInstanceOf(GaiaApiError);
        expect(err.status).toBe(401);
        expect(err.detail).toBe('bad token');
    });

    it('500 with a JSON detail raises GaiaApiError carrying it', async () => {
        const { fetch } = createRecordingFetch(() => jsonResponse({ detail: 'database is locked' }, 500));
        const err = await createHttpClient({ baseUrl: BASE, fetch }).health().catch((e) => e);
        expect(err).toBeInstanceOf(GaiaApiError);
        expect(err).not.toBeInstanceOf(GaiaAuthError);
        expect(err.status).toBe(500);
        expect(err.detail).toBe('database is locked');
    });

    it('422 validation errors are joined, and a non-JSON body is kept as text', async () => {
        const a = createRecordingFetch(() => jsonResponse({ detail: [{ msg: 'too short' }, { msg: 'bad id' }] }, 422));
        const e1 = await createHttpClient({ baseUrl: BASE, fetch: a.fetch }).health().catch((e) => e);
        expect(e1.detail).toBe('too short; bad id');
        const b = createRecordingFetch(() => textResponse('<html>Bad gateway</html>', 502));
        const e2 = await createHttpClient({ baseUrl: BASE, fetch: b.fetch }).health().catch((e) => e);
        expect(e2.detail).toBe('<html>Bad gateway</html>');
    });

    it('a failed send raises before any event, with the server detail', async () => {
        const { fetch } = createRecordingFetch(() => jsonResponse({ detail: 'busy' }, 409));
        const err = await collect(createHttpClient({ baseUrl: BASE, fetch }).sendMessage('s', 'm')).catch((e) => e);
        expect(err).toBeInstanceOf(GaiaApiError);
        expect(err.detail).toBe('busy');
    });

    it('a network error raises GaiaNetworkError with the cause', async () => {
        const boom = new TypeError('Network request failed');
        const { fetch } = createRecordingFetch(() => {
            throw boom;
        });
        const err = await createHttpClient({ baseUrl: BASE, fetch }).health().catch((e) => e);
        expect(err).toBeInstanceOf(GaiaNetworkError);
        expect(err.cause).toBe(boom);
        expect(err.params).toEqual({ url: `${BASE}/api/health`, reason: 'Network request failed' });
    });

    it('a response that is not JSON raises instead of returning garbage', async () => {
        const { fetch } = createRecordingFetch(() => textResponse('<html>index</html>', 200));
        await expect(createHttpClient({ baseUrl: BASE, fetch }).health()).rejects.toBeInstanceOf(GaiaApiError);
    });

    it('a stream that ends without done raises', async () => {
        const { fetch } = createRecordingFetch(() => streamResponse(['data: {"type":"chunk","content":"a"}\n\n']));
        const seen: string[] = [];
        const run = async () => {
            for await (const e of createHttpClient({ baseUrl: BASE, fetch }).sendMessage('s', 'm')) seen.push(e.type);
        };
        await expect(run()).rejects.toBeInstanceOf(GaiaStreamError);
        expect(seen).toEqual(['chunk']);
    });

    it('a malformed event raises mid-stream', async () => {
        const { fetch } = createRecordingFetch(() => streamResponse(['data: oops\n\n']));
        const run = async () => collect(createHttpClient({ baseUrl: BASE, fetch }).sendMessage('s', 'm'));
        await expect(run()).rejects.toBeInstanceOf(GaiaStreamError);
    });

    it.each(['ftp://pc:4200', 'pc:4200', 'not a url', ''])('refuses the base URL %p at construction', (baseUrl) => {
        const { fetch } = createRecordingFetch(() => jsonResponse({}));
        expect(() => createHttpClient({ baseUrl, fetch })).toThrow(GaiaConfigError);
    });
});
