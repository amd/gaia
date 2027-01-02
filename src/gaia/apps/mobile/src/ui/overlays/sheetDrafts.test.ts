// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import AsyncStorage from '@react-native-async-storage/async-storage';

import { sheetDrafts } from './sheetDrafts';

jest.mock('@react-native-async-storage/async-storage', () => ({
    __esModule: true,
    default: { setItem: jest.fn(), getItem: jest.fn(), multiSet: jest.fn(), mergeItem: jest.fn(), removeItem: jest.fn() },
}));

describe('the sheet draft store', () => {
    it('keeps drafts in memory only: nothing is written to storage', () => {
        sheetDrafts.set('a', 'private note');
        expect(sheetDrafts.get('a')).toBe('private note');
        sheetDrafts.delete('a');
        expect(sheetDrafts.has('a')).toBe(false);
        for (const fn of Object.values(AsyncStorage)) expect(fn).not.toHaveBeenCalled();
    });

    it('has no persistence import', () => {
        // eslint-disable-next-line @typescript-eslint/no-require-imports
        const source: string = require('fs').readFileSync(require.resolve('./sheetDrafts.ts'), 'utf8');
        const code = source.replace(/\/\/.*$/gm, '');
        expect(code).not.toMatch(/AsyncStorage|SecureStore|mmkv|persist|localStorage/i);
    });
});
