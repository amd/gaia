// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { ReactNode } from 'react';

import { NAV_ENTRIES } from '@/features/chats/navEntries';
import { ScreenHeader } from '@/features/nav/ScreenHeader';
import { useT } from '@/i18n/useT';
import { NeedsPcPage, usePcMissing } from './NeedsPc';

/** A whole screen in place of one that needs the PC, with the menu button so the person can go elsewhere. */
export function NeedsPcScreen({ title }: { title?: string }) {
    return <NeedsPcPage header={<ScreenHeader title={title} />} />;
}

/** The screen's name as the menu shows it; a route with no menu entry or fixed name (a chat) has none. */
function useRouteTitle(routeName: string | undefined): string | undefined {
    const t = useT();
    if (!routeName) return undefined;
    const entry = NAV_ENTRIES.find((e) => e.route === routeName);
    return entry ? t(entry.labelKey) : undefined;
}

/** Renders the screen, or `NeedsPcScreen` while no PC is connected; the drawer wraps every PC-only route in it. */
export function NeedsPcRoute({ children, routeName }: { children: ReactNode; routeName?: string }) {
    const title = useRouteTitle(routeName);
    return usePcMissing() ? <NeedsPcScreen title={title} /> : <>{children}</>;
}
