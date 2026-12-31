// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { createRecordingFetch, jsonResponse } from '@/test-support/fakeFetch';

import { GaiaApiError } from './errors';
import { createHttpClient } from './http';
import type { SkillsClient } from './skills';

const BASE = 'http://192.168.1.20:4200';

const FILE = { uri: 'file:///cache/skill.zip', name: 'acme-tracker.zip' };

function record() {
    const { fetch, calls } = createRecordingFetch(() => jsonResponse({}));
    return { skills: createHttpClient({ baseUrl: BASE, token: 'tok', fetch }).skills, calls };
}

describe('the added-skill calls', () => {
    it.each<[string, (s: SkillsClient) => Promise<unknown>, string, string, unknown]>([
        ['listAdded', (s) => s.listAdded(), 'GET', '/api/skills/added', undefined],
        ['getFiles', (s) => s.getFiles(), 'GET', '/api/skills/files', undefined],
        ['setFiles', (s) => s.setFiles(false), 'PUT', '/api/skills/files', { enabled: false }],
        ['getReviewer', (s) => s.getReviewer(), 'GET', '/api/skills/package/reviewer', undefined],
        ['getCheck', (s) => s.getCheck('c/1'), 'GET', '/api/skills/package/checks/c%2F1', undefined],
        ['remove', (s) => s.remove('acme tracker'), 'DELETE', '/api/skills/acme%20tracker', undefined],
        ['getSetup', (s) => s.getSetup('acme'), 'GET', '/api/skills/acme/setup', undefined],
        ['runSetup', (s) => s.runSetup('acme', { action: 'install', step: 'cli', approval: 'a1' }), 'POST', '/api/skills/acme/setup', { action: 'install', step: 'cli', approval: 'a1' }],
        ['getAccess', (s) => s.getAccess('acme'), 'GET', '/api/skills/acme/access', undefined],
        ['getActivity', (s) => s.getActivity('acme'), 'GET', '/api/skills/acme/activity', undefined],
        ['setLevel', (s) => s.setLevel('acme', 'read-only'), 'PUT', '/api/skills/acme/access', { level: 'read-only', confirmed: false }],
        ['setLevel, confirmed', (s) => s.setLevel('acme', 'read-write', true), 'PUT', '/api/skills/acme/access', { level: 'read-write', confirmed: true }],
        ['dropAlwaysRun', (s) => s.dropAlwaysRun('acme', 'add comment', false), 'DELETE', '/api/skills/acme/always-run?action=add%20comment', undefined],
        ['dropAlwaysRun, every change', (s) => s.dropAlwaysRun('acme', '', true), 'DELETE', '/api/skills/acme/always-run?all_changes=true', undefined],
        ['sortCommand', (s) => s.sortCommand('acme', 'c/1', 'read', true), 'PUT', '/api/skills/acme/commands/c%2F1', { kind: 'read', confirmed: true }],
        ['useInstead', (s) => s.useInstead('acme', true), 'PUT', '/api/skills/acme/use-instead', { chosen: true }],
        ['trustCode', (s) => s.trustCode('acme'), 'POST', '/api/skills/acme/trust-code', undefined],
        ['getChatLevels', (s) => s.getChatLevels('c 1'), 'GET', '/api/sessions/c%201/environment/skills', undefined],
        ['setChatLevel', (s) => s.setChatLevel('c1', 'acme', null), 'PUT', '/api/sessions/c1/environment/skills', { skill: 'acme', level: null }],
    ])('%s', async (_name, call, method, path, body) => {
        const { skills, calls } = record();
        await call(skills);
        expect(calls.map((c) => [c.method, c.url, c.body && JSON.parse(c.body)])).toEqual([[method, `${BASE}${path}`, body]]);
    });

    it('sends the zip and the exact choice as a form, leaving its content type to the transport', async () => {
        const append = jest.spyOn(FormData.prototype, 'append').mockImplementation(() => undefined);
        try {
            const { skills, calls } = record();
            await skills.preview(FILE);
            await skills.add(FILE, 'pin-1', ['a', 'b'], ['b']);
            const part = { uri: FILE.uri, name: FILE.name, type: 'application/zip' };
            expect(append.mock.calls).toEqual([
                ['file', part],
                ['file', part], ['pin', 'pin-1'], ['names', 'a'], ['names', 'b'], ['replace', 'b'], ['allow_code', 'true'],
            ]);
            expect(calls.map((c) => [c.method, c.url])).toEqual([
                ['POST', `${BASE}/api/skills/package/preview`],
                ['POST', `${BASE}/api/skills/package/add`],
            ]);
            for (const c of calls) {
                expect(c.rawBody).toBeInstanceOf(FormData);
                expect(c.headers).toMatchObject({ 'X-Gaia-UI': '1', Authorization: 'Bearer tok' });
                expect(c.headers['Content-Type']).toBeUndefined();
            }
        } finally {
            append.mockRestore();
        }
    });

    it('keeps the 409 that asks to be confirmed', async () => {
        const { fetch } = createRecordingFetch(() => jsonResponse({ detail: { status: 'confirm', message: 'Confirm it.' } }, 409));
        const err = await createHttpClient({ baseUrl: BASE, fetch }).skills.setLevel('acme', 'read-write').catch((e: unknown) => e);
        expect(err).toBeInstanceOf(GaiaApiError);
        expect((err as GaiaApiError).body).toMatchObject({ status: 'confirm' });
    });
});
