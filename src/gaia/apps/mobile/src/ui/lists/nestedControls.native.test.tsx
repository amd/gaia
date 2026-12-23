// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, screen } from '@testing-library/react-native';
import { Platform } from 'react-native';
import { SafeAreaProvider } from 'react-native-safe-area-context';

import type { GaiaNotification } from '@webui/types/agent';

import { NotificationCenterScreen } from '@/features/notifications/NotificationCenterScreen';
import { PairedPcsScreen } from '@/features/pairing/PairedPcsScreen';
import { setPairingService } from '@/features/pairing/registry';
import type { PairingService } from '@/features/pairing/service';
import { translator } from '@/i18n/useT';
import { IDLE_TURN, useChatStreamStore } from '@/state/chatStreams';
import { useConnectionStore } from '@/state/connection';
import { addNotification, useNotificationStore } from '@/state/notifications';
import { UIProvider } from '@/ui';

jest.mock('expo-router', () => ({ useRouter: () => ({}), useNavigation: () => ({}) }));
jest.mock('@/features/nav/ScreenHeader', () => ({ ScreenHeader: () => null }));

const describeNative = Platform.OS === 'web' ? describe.skip : describe;
const t = translator('en');

type Node = ReturnType<typeof screen.getByTestId>;

/** An accessible ancestor makes iOS read one element and skip everything inside it. */
function swallowedBy(node: Node): string | null {
    for (let up = node.parent; up; up = up.parent) if (up.props.accessible === true) return String(up.props.accessibilityLabel ?? up.props.testID ?? up.type);
    return null;
}

async function show(ui: React.ReactElement) {
    await render(
        <QueryClientProvider client={new QueryClient()}>
            <SafeAreaProvider initialMetrics={{ frame: { x: 0, y: 0, width: 390, height: 800 }, insets: { top: 0, left: 0, right: 0, bottom: 0 } }}>
                <UIProvider>{ui}</UIProvider>
            </SafeAreaProvider>
        </QueryClientProvider>,
    );
    await act(async () => undefined);
}

/** As the screen reader's double tap: iOS activates the element, Android sends its click action. */
async function activate(node: Node) {
    await act(async () => {
        if (Platform.OS === 'ios') fireEvent(node, 'accessibilityTap');
        else fireEvent(node, 'accessibilityAction', { nativeEvent: { actionName: 'activate' } });
    });
}

describeNative('controls inside a pressable row, to a screen reader', () => {
    afterEach(async () => {
        await act(async () => {
            useNotificationStore.setState({ items: [] });
            useChatStreamStore.setState({ turns: {} });
            useConnectionStore.setState({ connection: null });
        });
        setPairingService(null);
    });

    it('reaches Approve, Deny and Dismiss on an approval', async () => {
        addNotification({ id: 'n1', type: 'permission_request', title: 'Run it?', message: 'git status', sessionId: 'c1', confirmId: 'k1', agentName: 'GAIA', timestamp: Date.now(), read: false, dismissed: false } as unknown as GaiaNotification);
        useChatStreamStore.setState({ turns: { c1: { ...IDLE_TURN, pendingPermission: { confirm_id: 'k1' } as never } } });
        await show(<NotificationCenterScreen onBack={() => undefined} onOpenChat={() => undefined} />);
        for (const control of [screen.getByTestId('ntf-approve'), screen.getByTestId('ntf-deny'), screen.getByLabelText(t('notifications.dismiss'))]) {
            expect(swallowedBy(control)).toBeNull();
        }
    });

    it('opens the chat from the notification text, by touch or by screen reader', async () => {
        const onOpenChat = jest.fn();
        addNotification({ id: 'n2', type: 'status_change', title: 'Done', message: 'The report is ready', sessionId: 'c2', agentName: 'GAIA', timestamp: Date.now(), read: false, dismissed: false } as unknown as GaiaNotification);
        await show(<NotificationCenterScreen onBack={() => undefined} onOpenChat={onOpenChat} />);
        const item = screen.getByRole('button', { name: /The report is ready/ });
        expect(swallowedBy(item)).toBeNull();
        await activate(item);
        expect(onOpenChat).toHaveBeenCalledTimes(1);
        await act(async () => void fireEvent.press(screen.getByText('The report is ready')));
        expect(onOpenChat).toHaveBeenCalledTimes(2);
        expect(onOpenChat).toHaveBeenLastCalledWith('c2');
    });

    it("reaches each PC's menu, and switches from its Use button", async () => {
        const use = jest.fn(async () => undefined);
        const pc = (id: string, name: string, baseUrl: string) => ({ id, name, connection: { baseUrl, pcId: id, pinned: true as const } });
        const office = pc('office', 'Office PC', 'https://192.168.1.20:4243');
        setPairingService({ list: async () => [office, pc('home', 'Home PC', 'https://192.168.1.30:4243')], use } as unknown as PairingService);
        useConnectionStore.setState({ connection: office.connection, restored: true });
        await show(<PairedPcsScreen onAdd={() => undefined} />);
        expect(swallowedBy(await screen.findByTestId('pc-row-office-more'))).toBeNull();
        expect(swallowedBy(screen.getByTestId('pc-row-home-more'))).toBeNull();
        expect(swallowedBy(screen.getByTestId('pc-row-home-use'))).toBeNull();
        await act(async () => void fireEvent.press(screen.getByTestId('pc-row-home-use')));
        expect(use).toHaveBeenCalledWith('home');
    });
});
