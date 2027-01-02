// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach, expect, it, vi } from 'vitest';
import { log } from '../../utils/logger';
import { apiFetch } from '../apiFetch';

afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
});

it('keeps project notes and output paths out of diagnostics on success or refusal', async () => {
    const info = vi.spyOn(log.api, 'info');
    const timed = vi.spyOn(log.api, 'timed');
    const error = vi.spyOn(log.api, 'error');
    const body = { projects: [{ notes: 'Confidential decision' }] };
    const lookup = vi.fn()
        .mockResolvedValueOnce(Response.json(body))
        .mockResolvedValueOnce(Response.json({ detail: body }, { status: 422 }))
        .mockResolvedValueOnce(Response.json({ items: [{ path: '/work/board.pdf' }] }));
    vi.stubGlobal('fetch', lookup);
    await expect(apiFetch('PUT', '/my-work', body)).resolves.toEqual(body);
    await expect(apiFetch('PUT', '/my-work', body)).rejects.toMatchObject({ httpStatus: 422 });
    await apiFetch('GET', '/my-work/creations');
    expect(lookup.mock.calls[0][1].body).toBe(JSON.stringify(body));
    const logs = JSON.stringify([info.mock.calls, timed.mock.calls, error.mock.calls]);
    expect(logs).not.toContain('Confidential decision');
    expect(logs).not.toContain('board.pdf');
});
