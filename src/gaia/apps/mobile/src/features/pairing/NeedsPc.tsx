// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useGaiaClient } from '@/data/GaiaClientProvider';
import { openPairing } from '@/features/voice/pairRoute';
import { useT } from '@/i18n/useT';
import { useConnectionStore } from '@/state/connection';
import type { ComponentProps, ReactNode } from 'react';

import { Button, EmptyState, Screen, Stack, Text } from '@/ui';
import { Monitor } from '@/ui/icons';

/** True while no PC is connected: everything read from or sent to the PC waits for pairing. */
export function usePcMissing(): boolean {
    return useGaiaClient() === null;
}

/** The person chose "Look around first" and no PC is connected yet: the drawer's pair line shows. */
export function useLookingAround(): boolean {
    const browsing = useConnectionStore((s) => s.browsing);
    return usePcMissing() && browsing;
}

function pair() {
    void openPairing();
}

/** The calm empty state for a screen whose content lives on the PC. */
export function NeedsPc({ message }: { message?: string }) {
    const t = useT();
    return (
        <EmptyState
            icon={Monitor}
            title={t('mobileApp.noPc.needs')}
            message={message ?? t('mobileApp.noPc.needsBody')}
            action={{ label: t('mobileApp.noPc.pair'), onPress: pair }}
        />
    );
}

/** A whole screen of the pair prompt; it carries the Pair button. */
export function NeedsPcPage({ header, width = 'flow' }: { header?: ReactNode; width?: ComponentProps<typeof Screen>['width'] }) {
    return (
        <Screen width={width} header={header} banner={null}>
            <NeedsPc />
        </Screen>
    );
}

/** The one-line form, for a list inside the drawer. */
export function NeedsPcLine({ message }: { message: string }) {
    const t = useT();
    return (
        <Stack paddingX="gutter" paddingY="sm" gap="sm" align="start" testID="needs-pc-line">
            <Text role="label" tone="muted">{message}</Text>
            <Button label={t('mobileApp.noPc.pair')} onPress={pair} />
        </Stack>
    );
}
