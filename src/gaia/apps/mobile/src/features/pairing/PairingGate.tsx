// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { Platform } from 'react-native';

import { GaiaApiError, GaiaPinMismatchError } from '@/api/errors';
import { useQueryFailure, useSystemStatus } from '@/data';
import { pcOf, useConnectionStore } from '@/state/connection';
import { Screen, Spinner, Stack } from '@/ui';

import { usePairAgain } from './pairedPcs';
import { PairingFlow } from './PairingFlow';
import { PinMismatchScreen } from './PinMismatchScreen';

/**
 * The first-launch gate: with no PC connected the person sees the welcome and pairing screens, not the app,
 * unless they chose to look around first, which lets them in until a PC is paired.
 * A development build started with EXPO_PUBLIC_GAIA_URL already has a connection, so it skips this and
 * reaches GAIA over plain HTTP as before. At launch it waits for the saved paired PC to be read.
 */
export function PairingGate({ children }: { children: ReactNode }) {
    const connected = useConnectionStore((s) => s.connection !== null);
    const restored = useConnectionStore((s) => s.restored);
    const browsing = useConnectionStore((s) => s.browsing);
    // A browser can't pin a certificate: the web build uses the same-origin or seeded connection.
    if (Platform.OS === 'web') return <>{children}</>;
    if (connected) return <CertificateGate>{children}</CertificateGate>;
    if (!restored) {
        return (
            <Screen banner={null}>
                <Stack flex={1} align="center" justify="center">
                    <Spinner />
                </Stack>
            </Screen>
        );
    }
    if (browsing) return <>{children}</>;
    return <PairingFlow />;
}

/** An unreachable PC is the connection banner's to show, never a reason to re-pair; a PC whose certificate changed is one. */
function CertificateGate({ children }: { children: ReactNode }) {
    const status = useSystemStatus();
    const held = useQueryFailure(status).error;
    const { refetch } = status;
    const onKnown = useCallback(() => void refetch(), [refetch]);
    const pc = useConnectionStore((s) => pcOf(s.connection));
    const [engaged, setEngaged] = useState<string | null>(null);
    const failure = status.error ?? held;
    // A poll that gets no answer must not drop a running check or an open confirmation; an answer from the PC ends it.
    const unanswered = !!failure && !(failure instanceof GaiaApiError);
    if (!pc || !(failure instanceof GaiaPinMismatchError || (unanswered && engaged === pc))) return <>{children}</>;
    // Its own instance per mismatch and per PC, so no earlier answer can offer Forget.
    return <PairAgain key={pc} pc={pc} onKnown={onKnown} onEngaged={setEngaged} />;
}

function PairAgain({ pc, onKnown, onEngaged }: { pc: string; onKnown: () => void; onEngaged: (pc: string | null) => void }) {
    const pairAgain = usePairAgain(onKnown);
    const engaged = pairAgain.state === 'checking' || pairAgain.otherDevice !== null || pairAgain.forgetting;
    useEffect(() => {
        onEngaged(engaged ? pc : null);
        return () => onEngaged(null);
    }, [engaged, pc, onEngaged]);
    return (
        <PinMismatchScreen
            onPairAgain={pairAgain.run}
            checking={pairAgain.state === 'checking'}
            unreachablePc={pairAgain.state === 'unreachable' ? pairAgain.pcName : null}
            otherDevicePc={pairAgain.otherDevice?.name ?? null}
            onForget={pairAgain.forget}
            forgetting={pairAgain.forgetting}
            forgetError={pairAgain.forgetError}
        />
    );
}
