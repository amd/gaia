// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { readFileSync } from 'node:fs';
import { join } from 'node:path';

import { routeOrigin, ROUTE_KINDS, TAILNET_NETWORK } from './homeNetwork';

describe('routeOrigin', () => {
    it.each([
        ['home', 'https://192.168.1.20:4243', 'https://192.168.1.20:4243'],
        ['home', 'https://10.0.0.5:4243/', 'https://10.0.0.5:4243'],
        ['tailnet', 'https://100.64.0.1:4243', 'https://100.64.0.1:4243'],
        ['tailnet', 'https://100.127.255.254:4243/', 'https://100.127.255.254:4243'],
    ])('accepts %s %s', (kind, origin, want) => {
        expect(routeOrigin(kind, origin)).toEqual({ kind, origin: want });
    });

    it.each([
        // Each kind accepts only its own addresses.
        ['home', 'https://100.64.0.1:4243'],
        ['tailnet', 'https://192.168.1.20:4243'],
        // tailnet: an IPv4 literal in 100.64.0.0/10, with a port, and nothing else.
        ['tailnet', 'https://100.63.255.255:4243'],
        ['tailnet', 'https://100.128.0.1:4243'],
        ['tailnet', 'https://100.64.0.1'],
        ['tailnet', 'http://100.64.0.1:4243'],
        ['tailnet', 'https://100.064.0.1:4243'],
        ['tailnet', 'https://100.64.0.1:4243/api'],
        ['tailnet', 'https://pc.tailnet-name.ts.net:4243'],
        ['tailnet', 'https://[fd7a:115c:a1e0::1]:4243'],
        // Unknown kinds and shapes.
        ['vpn', 'https://192.168.1.20:4243'],
        [undefined, 'https://192.168.1.20:4243'],
        ['home', 42],
    ])('refuses %s %s', (kind, origin) => {
        expect(routeOrigin(kind, origin)).toBeNull();
    });
});

describe('the native transport', () => {
    const mobile = join(__dirname, '../../..');
    const swift = readFileSync(join(mobile, 'modules/gaia-transport/ios/HomeNetwork.swift'), 'utf-8');

    it('checks the same route kinds and tailnet range', () => {
        const kinds = [...swift.matchAll(/^ {2}case "(\w+)": return/gm)].map((m) => m[1]);
        expect(kinds).toEqual([...ROUTE_KINDS]);
        expect(/^private let tailnetNetwork = "([\d./]+)"/m.exec(swift)?.[1]).toBe(TAILNET_NETWORK);
    });

    it('checks the same route kinds and networks on Android', () => {
        const kotlin = readFileSync(join(mobile, 'modules/gaia-transport/android/src/main/java/ai/amd/gaia/transport/HomeNetwork.kt'), 'utf-8');
        const kinds = [...kotlin.matchAll(/^ {2}"(\w+)" -> /gm)].map((m) => m[1]);
        expect(kinds).toEqual([...ROUTE_KINDS]);
        expect(/^private val OFFERED_NETWORKS = listOf\(([^)]*)\)/m.exec(kotlin)?.[1]).toBe(/^private let offeredNetworks = \[([^\]]*)\]/m.exec(swift)?.[1]);
        expect(/^private const val TAILNET_NETWORK = "([\d./]+)"/m.exec(kotlin)?.[1]).toBe(TAILNET_NETWORK);
    });
});
