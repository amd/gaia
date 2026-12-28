// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { developer } from '../developer';
import { getApiBase } from '../../utils/apiBase';

vi.mock('../../utils/apiBase', () => ({ getApiBase: vi.fn() }));
vi.mock('../apiFetch', () => ({ UI_HEADER: { 'x-gaia-ui': '1' }, apiFetch: () => { throw Error('No body logging'); } }));

const send = vi.fn();
const id = '7'.repeat(32);
const url = 'http://gaia-' + id + '.localhost:2345/?launch=' + 'f'.repeat(32);
beforeEach(() => {
    vi.mocked(getApiBase).mockReturnValue('http://127.0.0.1:8821/api');
    send.mockReset();
    vi.stubGlobal('fetch', send);
});
afterEach(() => vi.unstubAllGlobals());

describe('Developer transport', () => {
    it('uses a private local POST and never reflects the server error in the UI', async () => {
        send.mockResolvedValue(new Response('sensitive-0457', { status: 422 }));
        await expect(developer.feedback({ text: 'sensitive-0457' })).rejects.toThrow(/^Developer request failed$/);
        expect(send).toHaveBeenCalledWith('http://127.0.0.1:8821/api/developer/feedback', expect.objectContaining({
            headers: expect.objectContaining({ 'x-gaia-ui': '1' }), cache: 'no-store', redirect: 'error',
            method: 'POST', body: JSON.stringify({ text: 'sensitive-0457' }),
        }));
    });

    it.each(['https://other.invalid/api', 'https://localhost.other.invalid/api', 'file:///api'])(
        'refuses to send feedback outside the local UI at %s', async base => {
            vi.mocked(getApiBase).mockReturnValue(base);
            await expect(developer.feedback({ text: 'private' })).rejects.toThrow(/local/);
            expect(send).not.toHaveBeenCalled();
        },
    );

    it('accepts only a loopback link for this preview', async () => {
        send.mockResolvedValueOnce(Response.json({ url }));
        expect(await developer.open(id)).toBe(url);
        for (const other of [
            url.replace('.localhost', '.localhost.example.org'), url.replace(id, 'b'.repeat(32)),
            url.replace('http://', 'http://other@'), url.replace('?launch=', 'open?launch='),
            url.replace('http:', 'file:'), url + '&other=1', url + '#fragment',
        ]) {
            send.mockResolvedValueOnce(Response.json({ url: other }));
            await expect(developer.open(id)).rejects.toThrow();
        }
    });

    it('rejects other media on a screenshot request', async () => {
        send.mockResolvedValue(new Response('<html/>', { headers: { 'content-type': 'text/html' } }));
        await expect(developer.screenshot('tests', id, 'scene', new AbortController().signal)).rejects.toThrow();
    });
});
