// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { GaiaApiError } from './errors';
import { isDeviceRefused, isRouteMissingError, isRouteMissingOnOldPc, routeAccess } from './routeAccess';

describe('isDeviceRefused', () => {
    it('matches plain paths and the method in any case', () => {
        expect(isDeviceRefused('GET', '/api/providers')).toBe(true);
        expect(isDeviceRefused('get', '/api/providers')).toBe(true);
        expect(isDeviceRefused('POST', '/api/devices/pairing')).toBe(true);
        expect(isDeviceRefused('POST', '/api/chat/send')).toBe(false);
        expect(isDeviceRefused('post', '/api/chat/send')).toBe(false);
        expect(isDeviceRefused('GET', '/api/devices')).toBe(false);
        expect(isDeviceRefused('POST', '/api/tunnel/start')).toBe(true);
    });

    it('matches {param} segments, one segment each', () => {
        expect(isDeviceRefused('POST', '/api/devices/abc123/allow')).toBe(true);
        expect(isDeviceRefused('POST', '/api/devices/a/b/allow')).toBe(false);
        expect(isDeviceRefused('DELETE', '/api/devices/abc123')).toBe(false);
        expect(isDeviceRefused('GET', '/api/sessions/abc123')).toBe(false);
        expect(isDeviceRefused('DELETE', '/api/devices/routes/chat')).toBe(true);
    });

    it('matches {param:path} across slashes', () => {
        expect(routeAccess('GET', '/api/schedules/daily/news')).toBe('remote');
        expect(routeAccess('GET', '/api/schedules/daily/news/results')).toBe('remote');
        expect(routeAccess('PATCH', '/api/schedules/daily/news')).toBe('pc');
        expect(isDeviceRefused('GET', '/api/schedules/daily/news')).toBe(false);
    });

    it('ignores the query string', () => {
        expect(isDeviceRefused('GET', '/api/connectors/eval-mailbox?limit=5')).toBe(true);
        expect(isDeviceRefused('GET', '/api/sessions?limit=5')).toBe(false);
        expect(isDeviceRefused('GET', '/api/devices/status#x')).toBe(false);
    });

    it('prefers a literal segment over a parameter, as the backend does', () => {
        expect(routeAccess('GET', '/api/devices/me/routes')).toBe('device');
        expect(routeAccess('DELETE', '/api/devices/me')).toBe('device_self');
        expect(routeAccess('DELETE', '/api/devices/abc123')).toBe('pc_or_device');
    });

    it('knows nothing of a path with no route', () => {
        expect(routeAccess('GET', '/api/nowhere')).toBeNull();
        expect(isDeviceRefused('GET', '/api/nowhere')).toBe(false);
    });
});

describe('isRouteMissingOnOldPc', () => {
    it('reads a 404 as an old PC', () => {
        expect(isRouteMissingOnOldPc('GET', '/api/goals/g1', 404)).toBe(true);
    });

    it('reads a 403 pc_only on a route the phone may call as an old PC', () => {
        expect(isRouteMissingOnOldPc('GET', '/api/goals/g1', 403, 'pc_only')).toBe(true);
        expect(isRouteMissingError(new GaiaApiError(403, 'no', undefined, undefined, null, null, 'pc_only'), 'GET', '/api/goals/g1')).toBe(true);
    });

    it('keeps a 403 pc_only on a PC-only route as a refusal', () => {
        expect(isRouteMissingOnOldPc('GET', '/api/providers', 403, 'pc_only')).toBe(false);
        expect(isRouteMissingError(new GaiaApiError(403, 'no', undefined, undefined, null, null, 'pc_only'), 'GET', '/api/providers')).toBe(false);
    });

    it('ignores other 403s and other errors', () => {
        expect(isRouteMissingOnOldPc('GET', '/api/goals/g1', 403, 'device_pending')).toBe(false);
        expect(isRouteMissingOnOldPc('GET', '/api/goals/g1', 403)).toBe(false);
        expect(isRouteMissingError(new Error('x'), 'GET', '/api/goals/g1')).toBe(false);
    });
});
