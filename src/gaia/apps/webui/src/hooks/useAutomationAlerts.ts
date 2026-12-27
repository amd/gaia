// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Tells the user, once, what their automations delivered, per Settings > Notifications. */

import { useEffect, useState } from 'react';
import { useChatStore } from '../stores/chatStore';
import { useAlertSettings, useNotificationStore } from '../stores/notificationStore';
import { listDeliveries, markDelivery, type AutomationDelivery } from '../services/automationsApi';
import { automationKind } from '../utils/automationNote.core';
import { getT } from '../i18n/useT';
import { plainPreview } from '../utils/plainPreview';
import { chatIsInView, type AutomationNews } from '../utils/chatAlerts';
import { log } from '../utils/logger';
import { showBanner, soundAndFlash } from '../utils/alertUser';

const POLL_MS = 5_000;

/** Claim each row's alert, so no other window or restart repeats it. */
async function claimAlerts(rows: AutomationDelivery[]): Promise<AutomationDelivery[]> {
    const mine: AutomationDelivery[] = [];
    for (const row of rows) {
        try {
            if (await markDelivery(row.id, 'announce')) mine.push(row);
        } catch (err) {
            log.system.warn(`Could not alert about "${row.name}"; trying again on the next check`, err);
        }
    }
    return mine;
}

function announce(rows: AutomationDelivery[]): void {
    const settings = useAlertSettings.getState();
    const focused = document.hasFocus();
    const { currentSessionId } = useChatStore.getState();
    const fresh = rows.filter((r) => !r.session_id || !chatIsInView(r.session_id, currentSessionId, focused));
    if (settings.modes.automation === 'off' || fresh.length === 0) return;
    soundAndFlash(settings, focused);
    if (settings.modes.automation !== 'banner') return;
    const t = getT();
    if (fresh.length === 1) {
        const [row] = fresh;
        const what = automationKind(row.kind, t);
        showBanner(row.session_id, row.kind === 'reminder' ? what : `${what} · ${row.name}`, plainPreview(row.text));
        return;
    }
    // Several at once, usually on opening the app: one banner, not a stack.
    const chats = new Set(fresh.map((r) => r.session_id));
    showBanner(chats.size === 1 ? fresh[0].session_id : null,
        t.bare('alerts.automations', { n: fresh.length }), fresh.map((r) => r.name).join(', '));
}

export function useAutomationAlerts(): AutomationNews {
    const [chats, setChats] = useState<readonly string[]>([]);
    const notifications = useNotificationStore(
        (s) => s.notifications.filter((n) => n.automation && !n.read && !n.dismissed).length);

    useEffect(() => {
        let stopped = false;
        let busy = false;
        let failing = false;
        let seen = new Set<string>();
        const poll = async () => {
            if (busy) return;
            busy = true;
            try {
                const rows = await listDeliveries();
                if (stopped) return;
                useNotificationStore.getState().syncAutomations(rows.filter((r) => !r.session_id));
                const unread = [...new Set(rows.flatMap((r) => (r.session_id ? [r.session_id] : [])))].sort();
                setChats((prev) => (prev.join() === unread.join() ? prev : unread));
                // A browser tab waits one pass: the desktop app's banner is the better one.
                const waiting = rows.filter((r) => !r.announced);
                const mine = await claimAlerts(window.gaiaAPI ? waiting : waiting.filter((r) => seen.has(r.id)));
                seen = new Set(waiting.map((r) => r.id));
                if (!stopped) announce(mine);
                failing = false;
            } catch (err) {
                // The server restarts and sleeps with the PC; the next pass shows what waits.
                if (!failing) log.system.warn('Could not check what automations delivered', err);
                failing = true;
            } finally {
                busy = false;
            }
        };
        void poll();
        const timer = setInterval(() => void poll(), POLL_MS);
        return () => { stopped = true; clearInterval(timer); };
    }, []);

    return { chats, notifications };
}
