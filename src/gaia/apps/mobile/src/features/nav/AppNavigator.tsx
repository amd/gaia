// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { Slot } from 'expo-router';
import { Drawer } from 'expo-router/drawer';
import { createContext, useContext, type ReactNode } from 'react';
import { Platform, useWindowDimensions } from 'react-native';

import { useDirection, useT } from '@/i18n/useT';
import { useConnectionStore } from '@/state/connection';
import { NeedsPcRoute } from '@/features/pairing/NeedsPcRoute';
import { useLargeText } from '@/ui/theme/a11y';

import { AppDrawer } from './AppDrawer';
import { drawerScreenOptions } from './navigation';
import { PC_ROUTES, ROUTES } from './routes';
import { AppErrorBoundary } from '@/features/errors/AppErrorBoundary';

const DrawerPresent = createContext(true);

/** False while the app shows no drawer (no PC paired, and not looking around), so a header draws no menu button. */
export function useDrawerPresent(): boolean {
    return useContext(DrawerPresent);
}

/**
 * The app's navigator. With no PC paired every menu destination is out of reach, so the screens render
 * with no drawer at any width, as on the welcome screen; pairing a PC brings the drawer in, and unpairing
 * the last one removes it, open or not. Looking around with no PC keeps the drawer, and each route whose
 * content is on the PC shows the pair prompt in its place.
 */
export function AppNavigator() {
    const paired = useConnectionStore((s) => s.connection !== null);
    const browsing = useConnectionStore((s) => s.browsing);
    const { width } = useWindowDimensions();
    const largeText = useLargeText();
    const t = useT();
    const dir = useDirection();
    const webRtl = Platform.OS === 'web' && dir === 'rtl';
    const drawer = paired || browsing;

    if (!drawer) {
        return (
            <DrawerPresent.Provider value={false}>
                <Slot />
            </DrawerPresent.Provider>
        );
    }
    return (
        <Drawer
            drawerContent={(props) => (
                <AppErrorBoundary variant="compact">
                    <AppDrawer {...props} />
                </AppErrorBoundary>
            )}
            backBehavior="initialRoute"
            screenLayout={needsPcLayout}
            screenOptions={{ ...drawerScreenOptions({ width, largeText, webRtl }), overlayAccessibilityLabel: t('mobileApp.nav.closeDrawer') }}
        >
            {ROUTES.map((name) => (
                <Drawer.Screen key={name} name={name} />
            ))}
        </Drawer>
    );
}

function needsPcLayout({ children, route }: { children: ReactNode; route: { name: string } }) {
    return PC_ROUTES.includes(route.name) ? <NeedsPcRoute routeName={route.name}>{children}</NeedsPcRoute> : <>{children}</>;
}
