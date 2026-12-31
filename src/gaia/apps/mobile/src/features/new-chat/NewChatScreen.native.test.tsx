// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react-native';
import { Platform } from 'react-native';
import { SafeAreaProvider } from 'react-native-safe-area-context';

import type { SystemStatus } from '@/api/client.types';
import { createFakeClient } from '@/api/fake';
import { GaiaClientProvider, queryKeys } from '@/data';
import { translator } from '@/i18n/useT';
import { useNewChatPromptStore } from '@/state/newChatPrompt';
import { ThemeProvider } from '@/ui';

import { NewChatScreen } from './NewChatScreen';

jest.mock('@/features/nav/ScreenHeader', () => ({ ScreenHeader: () => null }));
// Its SVG package doesn't load under the web preset.
jest.mock('@/ui/controls/DotGrid', () => ({ DotGrid: () => null }));

const describeNative = Platform.OS === 'web' ? describe.skip : describe;
const t = translator('en');
const starting = { init_state: 'initializing' } as SystemStatus;
const ready = { init_state: 'ready', lemonade_running: true } as SystemStatus;

async function mount(takesPrompt?: boolean) {
    const client = createFakeClient();
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
    const setStatus = (status: SystemStatus) => act(async () => void queryClient.setQueryData(queryKeys.systemStatus, status));
    await setStatus(starting);
    await render(
        <QueryClientProvider client={queryClient}>
            <GaiaClientProvider client={client}>
                <SafeAreaProvider initialMetrics={{ frame: { x: 0, y: 0, width: 390, height: 800 }, insets: { top: 0, left: 0, right: 0, bottom: 0 } }}>
                    <ThemeProvider>
                        <NewChatScreen onOpen={jest.fn()} takesPrompt={takesPrompt} />
                    </ThemeProvider>
                </SafeAreaProvider>
            </GaiaClientProvider>
        </QueryClientProvider>,
    );
    return { client, setStatus };
}

async function sendText(text: string) {
    await fireEvent.changeText(screen.getByTestId('composer-input'), text);
    await fireEvent.press(screen.getByTestId('composer-send'));
}

describeNative('a message sent while GAIA is starting', () => {
    it('waits, then goes out once GAIA has started, and is not shown waiting at a later restart', async () => {
        const { client, setStatus } = await mount();
        await sendText('Plan my week');
        expect(screen.getByTestId('held-opening')).toBeTruthy();
        expect(screen.getByText(t('composer.heldUntilStarted'), { exact: false })).toBeTruthy();
        expect(client.sent).toEqual([]);

        await setStatus(ready);
        await waitFor(() => expect(client.sent).toEqual([{ sessionId: 'fake-1', message: 'Plan my week' }]));
        expect(screen.queryByTestId('held-opening')).toBeNull();

        await setStatus(starting);
        expect(screen.queryByTestId('held-opening')).toBeNull();
        await setStatus(ready);
        expect(client.sent).toHaveLength(1);
    });

    it('can be removed, which opens the box again', async () => {
        const { client, setStatus } = await mount();
        await sendText('Plan my week');
        await fireEvent.press(screen.getByTestId('held-opening-remove'));
        expect(screen.queryByTestId('held-opening')).toBeNull();
        await sendText('Plan my month');
        await setStatus(ready);
        await waitFor(() => expect(client.sent.map((s) => s.message)).toEqual(['Plan my month']));
    });
});

describeNative('a prompt another screen left', () => {
    const PROMPT = 'Load the acme-tracker skill';
    const leave = () => act(async () => useNewChatPromptStore.getState().leave(PROMPT));
    const box = () => screen.getByTestId('composer-input').props.value;
    afterEach(() => useNewChatPromptStore.getState().leave(null));

    it('goes after the draft in the box, once, and is not sent', async () => {
        const { client, setStatus } = await mount();
        await setStatus(ready);
        await fireEvent.changeText(screen.getByTestId('composer-input'), 'My draft');
        await leave();
        expect(box()).toBe(`My draft\n\n${PROMPT}`);
        await leave();
        expect(box()).toBe(`My draft\n\n${PROMPT}`);
        expect(useNewChatPromptStore.getState().prompt).toBeNull();
        expect(client.sent).toEqual([]);
    });

    it('is left for the screen in view', async () => {
        await mount(false);
        await leave();
        expect(box()).toBe('');
        expect(useNewChatPromptStore.getState().prompt).toBe(PROMPT);
    });
});
