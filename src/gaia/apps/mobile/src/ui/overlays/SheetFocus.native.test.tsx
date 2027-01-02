// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen } from '@testing-library/react-native';
import type { ReactElement } from 'react';
import { AccessibilityInfo, Platform, Text as RNText } from 'react-native';
import { SafeAreaProvider } from 'react-native-safe-area-context';

import { ThemeProvider } from '../theme/ThemeProvider';
import { Sheet } from './Sheet';
import { SheetHost } from './SheetHost';
import { sheetStore } from './sheetStore';

// The open animation's end, called by the test: the sheet must wait for it.
const mockAnimationEnds: ((finished: boolean) => void)[] = [];
jest.mock('react-native-reanimated', () => {
    const { View } = jest.requireActual('react-native');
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
jest.mock('react-native-gesture-handler', () => ({
    GestureDetector: ({ children }: { children: ReactElement }) => children,
    usePanGesture: () => ({}),
}));
jest.mock('react-native-keyboard-controller', () => ({
    KeyboardAvoidingView: ({ children }: { children: ReactElement }) => children,
    useKeyboardState: () => 0,
}));
// SheetHost reads react-native's lazy findNodeHandle export, which a spy on a test's own import of it doesn't reach.
const mockNodeHandle = jest.fn();
jest.mock('react-native/Libraries/ReactNative/RendererProxy', () => ({
    ...jest.requireActual('react-native/Libraries/ReactNative/RendererProxy'),
    findNodeHandle: (node: unknown) => mockNodeHandle(node),
}));

const describeNative = Platform.OS === 'web' ? describe.skip : describe;

const wrap = ({ children }: { children: ReactElement }) => (
    <SafeAreaProvider initialMetrics={{ frame: { x: 0, y: 0, width: 390, height: 800 }, insets: { top: 0, left: 0, right: 0, bottom: 0 } }}>
        <ThemeProvider>
            <SheetHost>{children}</SheetHost>
        </ThemeProvider>
    </SafeAreaProvider>
);

const layout = { nativeEvent: { layout: { x: 0, y: 0, width: 300, height: 40 } } };
// The nearest view that reports its layout: layout events don't bubble on a device.
type HostEl = ReturnType<typeof screen.getByTestId>;
const laidOut = (el: HostEl) => {
    let node: HostEl | null = el;
    while (node && !node.props.onLayout) node = node.parent;
    if (!node) throw new Error('no view with onLayout above this element');
    return node;
};
const endAnimations = () => act(() => mockAnimationEnds.splice(0).forEach((done) => done(true)));

describeNative('sheet screen-reader focus', () => {
    let focus: jest.SpyInstance;
    let nodes: unknown[];
    beforeEach(() => {
        sheetStore.reset();
        mockAnimationEnds.length = 0;
        nodes = [];
        mockNodeHandle.mockImplementation((node: unknown) => {
            if (node == null) return null;
            nodes.push(node);
            return 77;
        });
        focus = jest.spyOn(AccessibilityInfo, 'setAccessibilityFocus').mockImplementation(() => undefined);
        focus.mockClear();
    });
    afterEach(() => jest.restoreAllMocks());

    it('focuses the title once the sheet has finished opening and laid it out, and leaves the overlay unlabeled', async () => {
        await render(
            <Sheet open title="Pick a model" onClose={() => undefined}>
                <RNText>body</RNText>
            </Sheet>,
            { wrapper: wrap },
        );
        // A labeled overlay would be its own TalkBack stop, reading the title twice.
        expect(screen.getByTestId('sheet-host-overlay').props.accessibilityLabel).toBeUndefined();
        const title = screen.getByRole('header', { name: 'Pick a model' });
        await act(async () => {
            fireEvent(laidOut(title), 'layout', layout);
        });
        expect(focus).not.toHaveBeenCalled();
        await endAnimations();
        expect(focus).toHaveBeenCalledTimes(1);
        expect(focus).toHaveBeenCalledWith(77);
        // The title's own text, which carries the header role, takes the focus.
        expect(nodes).toHaveLength(1);
        expect((nodes[0] as { props: { accessibilityRole?: string; children?: unknown } }).props).toMatchObject({ accessibilityRole: 'header', children: 'Pick a model' });
        await act(async () => {
            fireEvent(laidOut(title), 'layout', layout);
        });
        expect(focus).toHaveBeenCalledTimes(1);
    });

    it('focuses the body of an untitled sheet when it is laid out after the animation ends', async () => {
        await render(
            <Sheet open onClose={() => undefined}>
                <RNText testID="first">first action</RNText>
            </Sheet>,
            { wrapper: wrap },
        );
        expect(screen.getByTestId('sheet-host-overlay').props.accessibilityLabel).toBeUndefined();
        await endAnimations();
        expect(focus).not.toHaveBeenCalled();
        await act(async () => {
            fireEvent(laidOut(screen.getByTestId('first')), 'layout', layout);
        });
        expect(focus).toHaveBeenCalledTimes(1);
        expect(focus).toHaveBeenCalledWith(77);
    });
});
