// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useQueryClient } from '@tanstack/react-query';
import { usePathname } from 'expo-router';
import { useEffect, useRef } from 'react';
import { AppState } from 'react-native';

import { alertText, chatAlertEvents, chatIsInView, type ChatAlert } from '@webui/utils/chatAlerts.core';
import { isAutomated } from '@webui/utils/sessionGrouping';
import type { Session } from '@webui/types';

import { queryKeys, useGaiaClient, useSessions } from '@/data';
import { activeChatId } from '@/features/nav/navigation';
import { useT } from '@/i18n/useT';
import { playAlertSound } from '@/platform/alertSound';
import { useAlertSettings } from '@/state/alertSettings';
import { useChatAlertBannerStore } from '@/state/chatAlertBanner';
import { useChatRunsStore } from '@/state/chatRuns';
import { pcOf, useConnectionStore } from '@/state/connection';

/** How long a finished-chat banner stays; the web raises no in-app banner (its alerts are OS notifications), so this is the phone's own. */
export const FINISHED_ALERT_MS = 8000;

const PAUSE_OF = { needs_approval: 'permission', question: 'question' } as const;

function stillPaused({ sessionId, event }: ChatAlert): boolean {
    return event === 'finished' || useChatRunsStore.getState().phases[sessionId] === PAUSE_OF[event];
}

const TONE = { done: 'success', failed: 'danger' } as const;

function toneOf(event: ChatAlert['event'], session: Session | undefined) {
    if (event !== 'finished') return 'warning';
    return TONE[session?.last_run_status as keyof typeof TONE] ?? 'info';
}

/** Raises a banner in the app's one banner slot when a chat you aren't looking at finishes or needs you, as the Notifications settings say. */
export function ChatAlertFeed() {
    const t = useT();
    const pathname = usePathname();
    const sessions = useSessions().data?.sessions;
    const client = useGaiaClient();
    const queryClient = useQueryClient();
    const live = useRef({ t, pathname, sessions, client });
    useEffect(() => {
        live.current = { t, pathname, sessions, client };
    });
    const openId = activeChatId(pathname);

    // Looking at the chat is the answer to its banner.
    useEffect(() => {
        const { alert, dismiss } = useChatAlertBannerStore.getState();
        if (alert && alert.sessionId === openId) dismiss();
    }, [openId]);

    // A finished chat needs no answer, so its banner leaves on its own; approvals and questions stay until acted on.
    const shownAlert = useChatAlertBannerStore((s) => s.alert);
    useEffect(() => {
        if (!shownAlert || shownAlert.event !== 'finished') return;
        const timer = setTimeout(() => {
            if (useChatAlertBannerStore.getState().alert === shownAlert) useChatAlertBannerStore.getState().dismiss();
        }, FINISHED_ALERT_MS);
        return () => clearTimeout(timer);
    }, [shownAlert]);

    useEffect(() => {
        const inView = (sessionId: string) => chatIsInView(sessionId, activeChatId(live.current.pathname), AppState.currentState === 'active');

        /** The chat as the PC has it now: how its turn ended, or a chat the list doesn't hold yet. */
        const readSession = async (sessionId: string, listed: Session | undefined): Promise<Session> => {
            try {
                if (!live.current.client) throw new Error('No PC is connected.');
                return await live.current.client.getSession(sessionId);
            } catch (err) {
                console.error(`Could not read chat ${sessionId} for its alert`, err);
                return { ...listed, last_run_status: null } as Session;
            }
        };

        const raise = async (alerts: ChatAlert[]) => {
            const pc = pcOf(useConnectionStore.getState().connection);
            const { modes, sound } = useAlertSettings.getState();
            const fired = await Promise.all(
                alerts.map(async (alert) => {
                    const { sessionId, event } = alert;
                    const listed = live.current.sessions?.find((s) => s.id === sessionId);
                    if (modes[event] === 'off' || inView(sessionId) || (listed && isAutomated(listed))) return false;
                    const session = event !== 'finished' && listed ? listed : await readSession(sessionId, listed);
                    // Reading took a moment: the chat may have been opened or answered, or the PC changed, since.
                    if (isAutomated(session) || inView(sessionId) || !stillPaused(alert) || pcOf(useConnectionStore.getState().connection) !== pc) return false;
                    if (modes[event] === 'banner') {
                        const { title, body } = alertText(event, session, live.current.t);
                        useChatAlertBannerStore.getState().show({ sessionId, event, tone: toneOf(event, session), title, message: body });
                    }
                    return true;
                }),
            );
            if (sound && fired.includes(true)) playAlertSound();
        };

        return useChatRunsStore.subscribe((state, prev) => {
            if (state.phases === prev.phases) return;
            const { alert: shown, dismiss } = useChatAlertBannerStore.getState();
            // An approval or question answered elsewhere no longer needs the banner.
            if (shown && !stillPaused(shown)) dismiss();
            // What the first list adds is the state at launch, not news.
            const before = prev.list ? prev.phases : { ...state.phases, ...prev.phases };
            // Only a list says a turn ended; without one the phone has just left that PC.
            const alerts = chatAlertEvents(before, state.phases).filter(({ event }) => event !== 'finished' || state.list !== null);
            if (alerts.some(({ event }) => event === 'finished')) void queryClient.invalidateQueries({ queryKey: queryKeys.sessions });
            void raise(alerts);
        });
    }, [queryClient]);
    return null;
}
