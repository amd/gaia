// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { GaiaTransportMissingError } from '@/api/errors';

import { fetch as expoFetch } from 'expo/fetch';
import { Platform } from 'react-native';

import { platformFetch } from './fetch';

jest.mock('expo/fetch', () => ({ fetch: jest.fn() }));
jest.mock('../../modules/gaia-transport', () => ({ GaiaTransport: {}, transportAvailable: false }));

// Web has its own fetch.web.ts; this is the native module.
const describeNative = Platform.OS === 'web' ? describe.skip : describe;

describeNative('platformFetch outside a dev build', () => {
    const globals = globalThis as { __DEV__?: boolean };
    const dev = globals.__DEV__;
    beforeAll(() => {
        globals.__DEV__ = false;
    });
    afterAll(() => {
        globals.__DEV__ = dev;
    });

    it('refuses a request it cannot pin and never calls the plain fetch', async () => {
        await expect(platformFetch('http://192.168.1.5:4200/api/health', {})).rejects.toBeInstanceOf(GaiaTransportMissingError);
        expect(expoFetch).not.toHaveBeenCalled();
    });
});

describeNative('platformFetch in a dev build', () => {
    it('asks for revalidation on both a JSON and a FormData body', async () => {
        const call = (expoFetch as jest.Mock).mock.calls;
        const form = new FormData();
        form.append('note', 'hi');
        await platformFetch('http://192.168.1.5:4200/api/sessions', { headers: { Accept: 'application/json' } });
        await platformFetch('http://192.168.1.5:4200/api/upload', { method: 'POST', body: form });
        for (const [, init] of call.slice(-2)) {
            expect(init.headers).toMatchObject({ 'Cache-Control': 'no-cache', Pragma: 'no-cache' });
        }
        expect(call.at(-2)[1].headers.Accept).toBe('application/json');
        expect(call.at(-1)[1].headers['Content-Type']).toMatch(/^multipart\/form-data/);
    });
});
