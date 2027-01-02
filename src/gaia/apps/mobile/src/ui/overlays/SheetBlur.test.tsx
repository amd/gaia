// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act } from 'react';
import { NavigationContext } from 'expo-router/build/react-navigation/native/index';
import { createRoot } from 'test-renderer';
import { Sheet } from './Sheet';
import { sheetStore } from './sheetStore';

type Listener = () => void;

function fakeNavigation() {
    const listeners = new Set<Listener>();
    return {
        navigation: {
            addListener: (type: string, fn: Listener) => {
                if (type === 'blur') listeners.add(fn);
                return () => listeners.delete(fn);
            },
        },
        blur: () => listeners.forEach((fn) => fn()),
        count: () => listeners.size,
    };
}

describe('Sheet and navigation focus', () => {
    beforeEach(() => sheetStore.reset());

    it('calls onClose when its screen blurs, even if not dismissible, and does not reopen on refocus', async () => {
        const nav = fakeNavigation();
        const onClose = jest.fn();
        const root = createRoot();
        await act(async () => {
            root.render(
                <NavigationContext.Provider value={nav.navigation as any}>
                    <Sheet open onClose={onClose} dismissible={false} />
                </NavigationContext.Provider>,
            );
        });
        expect(nav.count()).toBe(1);
        await act(async () => nav.blur());
        expect(onClose).toHaveBeenCalledTimes(1);
        await act(async () => {
            root.render(
                <NavigationContext.Provider value={nav.navigation as any}>
                    <Sheet open={false} onClose={onClose} dismissible={false} />
                </NavigationContext.Provider>,
            );
        });
        await act(async () => nav.blur());
        expect(onClose).toHaveBeenCalledTimes(1);
        expect(Object.values(sheetStore.getState().entries).every((e) => !e.open)).toBe(true);
        await act(async () => root.unmount());
        expect(nav.count()).toBe(0);
    });

    it('renders without a navigator', async () => {
        const onClose = jest.fn();
        const root = createRoot();
        await act(async () => {
            root.render(<Sheet open onClose={onClose} />);
        });
        expect(Object.keys(sheetStore.getState().entries)).toHaveLength(1);
        await act(async () => root.unmount());
        expect(onClose).not.toHaveBeenCalled();
    });
});
