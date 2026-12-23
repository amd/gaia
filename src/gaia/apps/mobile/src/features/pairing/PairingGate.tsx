// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, type ReactNode } from 'react';
import { Platform } from 'react-native';

import { GaiaPinMismatchError } from '@/api/errors';
import { useQueryFailure, useSystemStatus } from '@/data';
import { describeError, useT } from '@/i18n/useT';
import { useConnectionStore } from '@/state/connection';
import { Screen, Spinner, Stack } from '@/ui';

import { useDropPcDataOnChange, usePairAgain } from './pairedPcs';
import { PairingFlow } from './PairingFlow';
import { PinMismatchScreen } from './PinMismatchScreen';

/**
 * The first-launch gate: with no PC connected the person sees the welcome and pairing screens, not the app.
 * A development build started with EXPO_PUBLIC_GAIA_URL already has a connection, so it skips this and
 * reaches GAIA over plain HTTP as before. At launch it waits for the saved paired PC to be read.
 */
export function PairingGate({ children }: { children: ReactNode }) {
    const connected = useConnectionStore((s) => s.connection !== null);
    const restored = useConnectionStore((s) => s.restored);
    useDropPcDataOnChange();
    // A browser can't pin a certificate: the web build uses the same-origin or seeded connection.
    if (Platform.OS === 'web') return <>{children}</>;
    if (connected) return <CertificateGate>{children}</CertificateGate>;
    if (!restored) {
        return (
            <Screen banner={null}>
                <Stack flex={1} justify="center">
                    <Spinner />
                </Stack>
            </Screen>
        );
    }
    return <PairingFlow />;
}

/** An unreachable PC is the connection banner's to show, never a reason to re-pair; a PC whose certificate changed is one. */
function CertificateGate({ children }: { children: ReactNode }) {
    const t = useT();
    const status = useSystemStatus();
    const held = useQueryFailure(status).error;
    const { refetch } = status;
    const pairAgain = usePairAgain(useCallback(() => void refetch(), [refetch]));
    if (!((status.error ?? held) instanceof GaiaPinMismatchError)) return <>{children}</>;
    const failure =
        pairAgain.state === 'unreachable'
            ? t('mobileApp.pairing.again.unreachable', { pc: pairAgain.pcName })
            : pairAgain.state === 'otherDevice'
              ? t('mobileApp.pairing.again.otherDevice.title', { pc: pairAgain.pcName })
              : pairAgain.forgetError
                ? describeError(pairAgain.forgetError, t)
                : undefined;
    return (
        <PinMismatchScreen onPairAgain={pairAgain.run} busy={pairAgain.state === 'checking'} failure={failure} />
    );
}
