// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, type ReactNode } from 'react';
import { Platform, Text as RNText } from 'react-native';
import { SafeAreaProvider } from 'react-native-safe-area-context';

import { ThemeProvider } from '../theme/ThemeProvider';
import { Sheet } from './Sheet';
import { SheetHost } from './SheetHost';
import { sheetStore } from './sheetStore';

// The open animation's end, called by the test.
const mockAnimationEnds: ((finished: boolean) => void)[] = [];
jest.mock('react-native-reanimated', () => {
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    const { View } = require('react-native');
    return {
        __esModule: true,
        default: { View },
        Easing: { bezier: () => undefined },
        runOnJS: (fn: () => void) => fn,
        useAnimatedStyle: () => ({}),
        useReducedMotion: () => true,
        useSharedValue: (value: number) => ({ value }),
        withTiming: (value: number, _config: unknown, done?: (finished: boolean) => void) => {
            if (done) mockAnimationEnds.push(done);
            return value;
        },
    };
});

// react-native-web keeps a view's onLayout on its DOM node and calls it once a ResizeObserver sees the node; jsdom has
// none, so this one only collects the nodes, and the test reports their layout.
const observed: Element[] = [];
class TestResizeObserver {
    observe(node: Element) {
        observed.push(node);
    }
    unobserve() {}
    disconnect() {}
}
const LAYOUT = { nativeEvent: { layout: { x: 0, y: 0, width: 300, height: 40 } } };
const layoutHandlerOf = (node: Element) => (node as unknown as { __reactLayoutHandler?: (event: typeof LAYOUT) => void }).__reactLayoutHandler;

// RNTL can't mount react-native-web's DOM, so this mounts it with react-dom, as the browser does.
const describeWeb = Platform.OS === 'web' ? describe : describe.skip;

describeWeb('a sheet on the web', () => {
    beforeAll(() => {
        (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
        (globalThis as { ResizeObserver?: unknown }).ResizeObserver = TestResizeObserver;
    });

    it('opens, lays out and finishes its animation without trying to move screen-reader focus', async () => {
        sheetStore.reset();
        const container = document.createElement('div');
        document.body.appendChild(container);
        // The app has no react-dom types, and only the web project may load it.
        // eslint-disable-next-line @typescript-eslint/no-require-imports
        const { createRoot } = require('react-dom/client') as { createRoot(node: Element): { render(tree: ReactNode): void; unmount(): void } };
        const root = createRoot(container);
        await act(async () => {
            root.render(
                <SafeAreaProvider initialMetrics={{ frame: { x: 0, y: 0, width: 390, height: 800 }, insets: { top: 0, left: 0, right: 0, bottom: 0 } }}>
                    <ThemeProvider>
                        <SheetHost>
                            <Sheet open title="Pick a model" onClose={() => undefined}>
                                <RNText>Sheet body</RNText>
                            </Sheet>
                        </SheetHost>
                    </ThemeProvider>
                </SafeAreaProvider>,
            );
        });
        expect(observed.some((node) => layoutHandlerOf(node))).toBe(true);
        // Layout first, then the animation's end: the order a browser took when findNodeHandle threw.
        await act(async () => {
            observed.forEach((node) => layoutHandlerOf(node)?.(LAYOUT));
        });
        await act(async () => {
            mockAnimationEnds.splice(0).forEach((done) => done(true));
        });
        expect(container.textContent).toContain('Pick a model');
        expect(container.textContent).toContain('Sheet body');
        await act(async () => root.unmount());
        container.remove();
    });
});
