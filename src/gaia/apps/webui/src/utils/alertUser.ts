// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The ways an alert reaches the user: a banner, a chime, the taskbar. */

import { useChatStore } from '../stores/chatStore';
import { leaveWork } from '../stores/workStore';
import { useNotificationStore, type AlertSettings } from '../stores/notificationStore';
import { playChime } from './chatAlerts';
import { log } from './logger';

/** `sessionId` null: a click opens the notifications. */
export function showBanner(sessionId: string | null, title: string, body: string): void {
    const electron = window.gaiaAPI;
    if (electron) {
        electron.notification.show({ title, body, ...(sessionId ? { sessionId } : {}) })
            .then((shown) => { if (!shown) log.system.warn('This OS has no desktop notifications; the badge still counts it.'); })
            .catch((err) => log.system.error('Could not show the desktop notification', err));
        return;
    }
    if (typeof Notification === 'undefined') {
        log.system.warn('This browser has no notifications; the alert was not shown.');
        return;
    }
    if (Notification.permission !== 'granted') {
        log.system.warn(`Browser notifications are ${Notification.permission}; allow them in Settings → Notifications.`);
        return;
    }
    const n = new Notification(title, { body, tag: `gaia-${sessionId ?? 'automations'}` });
    n.onclick = () => {
        window.focus();
        if (sessionId) leaveWork(() => useChatStore.getState().setCurrentSession(sessionId));
        else useNotificationStore.getState().setShowPanel(true);
    };
}

/** The chime and taskbar flash that go with an alert, as the settings allow. */
export function soundAndFlash({ sound, flash }: Pick<AlertSettings, 'sound' | 'flash'>, focused: boolean): void {
    if (sound) {
        try {
            playChime();
        } catch (err) {
            log.system.warn('Alert sound not played', err);
        }
    }
    if (flash && !focused && window.gaiaAPI) {
        window.gaiaAPI.notification.flash()
            .catch((err) => log.system.error('Could not flash the taskbar button', err));
    }
}
