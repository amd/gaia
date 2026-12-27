// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect } from 'react';

import { normalizeBaseUrl } from '@/api/http';
import { dropAllTurns } from '@/data';
import { useChatAlertBannerStore } from '@/state/chatAlertBanner';
import { resetChatRuns } from '@/state/chatRuns';
import { pcOf, useConnectionStore, type ConnectionConfig } from '@/state/connection';
import { clearNotifications } from '@/state/notifications';

import { getPairingService } from './registry';
import type { PairedPc } from './service';

const PCS_KEY = ['pairing', 'pcs'] as const;

/** Read again whenever the PC in use changes: pairing another PC adds one, and the screen stays mounted in the drawer. */
export function usePairedPcs() {
    const connection = useConnectionStore((s) => s.connection);
    return useQuery({ queryKey: [...PCS_KEY, pcOf(connection), connection?.baseUrl ?? null], queryFn: () => getPairingService().list(), placeholderData: keepPreviousData });
}

/** Whether the app is talking to this PC now. Two PCs can have had the same address, so it decides only for a connection that names no PC. */
export function isCurrentPc(pc: PairedPc, connection: ConnectionConfig | null): boolean {
    if (!connection) return false;
    if (connection.pcId) return pc.id === connection.pcId;
    return normalizeBaseUrl(pc.connection.baseUrl) === normalizeBaseUrl(connection.baseUrl);
}

/** Chats, notifications and the rest belong to the PC they came from, so none outlive a change of PC, whatever changed it. */
export function useDropPcDataOnChange(): void {
    const queryClient = useQueryClient();
    useEffect(
        () =>
            useConnectionStore.subscribe((state, prev) => {
                if (pcOf(state.connection) === pcOf(prev.connection)) return;
                queryClient.removeQueries({ predicate: (q) => q.queryKey[0] !== 'pairing' });
                dropAllTurns();
                resetChatRuns();
                useChatAlertBannerStore.getState().dismiss();
                clearNotifications();
            }),
        [queryClient],
    );
}

export function useUsePc() {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: async (pc: PairedPc) => {
            await getPairingService().use(pc.id);
            useConnectionStore.getState().setConnection(pc.connection);
        },
        onSuccess: () => queryClient.invalidateQueries({ queryKey: PCS_KEY }),
    });
}

/** Forgetting the PC in use moves to another paired PC; with none left the app returns to the welcome screen. */
export function useForgetPc() {
    const queryClient = useQueryClient();
    return useMutation({
        mutationFn: async (pc: PairedPc) => {
            await getPairingService().forget(pc.id);
            if (isCurrentPc(pc, useConnectionStore.getState().connection)) useConnectionStore.getState().clearConnection();
        },
        onSuccess: () => queryClient.invalidateQueries({ queryKey: PCS_KEY }),
    });
}

/** After a pin mismatch: forget the PC in use, as `useForgetPc` does. */
export function usePairAgain() {
    const forget = useForgetPc();
    return useMutation({
        mutationFn: async () => {
            const pcs = await getPairingService().list();
            const pc = pcs.find((p) => isCurrentPc(p, useConnectionStore.getState().connection));
            if (pc) await forget.mutateAsync(pc);
            else useConnectionStore.getState().clearConnection();
        },
    });
}
