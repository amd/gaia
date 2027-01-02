// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { hasTailnetRoute, routeKindOf } from './routes';

const routes = [
    { kind: 'home' as const, origin: 'https://192.168.1.20:4243' },
    { kind: 'tailnet' as const, origin: 'https://100.101.102.103:4243' },
];

describe('routeKindOf', () => {
    it('names the kind of the address in use', () => {
        expect(routeKindOf({ baseUrl: 'https://192.168.1.20:4243', routes })).toBe('home');
        expect(routeKindOf({ baseUrl: 'https://100.101.102.103:4243', routes })).toBe('tailnet');
        expect(routeKindOf({ baseUrl: 'https://10.0.0.9:4243', routes })).toBeNull();
    });
});

describe('hasTailnetRoute', () => {
    it('is true only when a tailnet address is stored', () => {
        expect(hasTailnetRoute({ baseUrl: 'https://192.168.1.20:4243', routes })).toBe(true);
        expect(hasTailnetRoute({ baseUrl: 'https://192.168.1.20:4243', routes: [routes[0]] })).toBe(false);
    });
});
