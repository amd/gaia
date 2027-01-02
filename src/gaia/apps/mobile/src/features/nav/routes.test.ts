// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import fs from 'fs';
import path from 'path';

import { INITIAL_ROUTE } from './navigation';
import { PC_ROUTES, ROUTES } from './routes';

describe('routes', () => {
    it('sends back from any drawer destination to home, and home leaves the app', () => {
        const layout = fs.readFileSync(path.join(__dirname, 'AppNavigator.tsx'), 'utf8');
        expect(layout).toContain('backBehavior="initialRoute"');
        expect(ROUTES[0]).toBe(INITIAL_ROUTE);
        expect(INITIAL_ROUTE).toBe('index');
    });

    it('declares only pages that exist, and asks for a PC only on declared pages', () => {
        const app = path.join(__dirname, '..', '..', 'app');
        for (const name of ROUTES) {
            expect({ name, exists: fs.existsSync(path.join(app, `${name}.tsx`)) || fs.existsSync(path.join(app, name)) }).toEqual({ name, exists: true });
        }
        for (const name of PC_ROUTES) expect(ROUTES).toContain(name);
    });
});
