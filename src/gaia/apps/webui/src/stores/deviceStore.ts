// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Paired phones and tablets, as the PC sees them: shared by Settings, the sidebar and the event stream. */

import { create } from 'zustand';
import { ApiError } from '../services/api';
import { getDeviceFeature, getDeviceStatus, listDevices, type DeviceAccessStatus, type PairedDevice } from '../services/devicesApi';
import { log } from '../utils/logger';
import { getT, type Translate } from '../i18n/useT';
import { useNotificationStore } from './notificationStore';

interface DeviceState {
    /** null until the first read; false when this isn't the PC, which hides every trace of it. The PC always has the page. */
    available: boolean | null;
    /** Whether phones and tablets are turned on (`device_pairing`); null until the PC has read it. */
    enabled: boolean | null;
    status: DeviceAccessStatus | null;
    devices: PairedDevice[];
    loadError: string | null;
    refresh: () => Promise<void>;
    /** Read again only if the first read never got an answer (backend not up yet); a 403 answer stands. */
    refreshIfUnknown: () => Promise<void>;
    setStatus: (status: DeviceAccessStatus) => void;
}

const OFF = { status: null, devices: [], loadError: null };

export const useDeviceStore = create<DeviceState>((set, get) => ({
    available: null,
    enabled: null,
    status: null,
    devices: [],
    loadError: null,
    refresh: async () => {
        let enabled: boolean | null = null;
        try {
            // Only the PC gets an answer here, on or off; anyone else gets a 403.
            enabled = (await getDeviceFeature()).enabled;
            if (!enabled) {
                set({ available: true, enabled: false, ...OFF });
                return;
            }
            const [status, devices] = await Promise.all([getDeviceStatus(), listDevices()]);
            set({ available: true, enabled: true, status, devices, loadError: null });
        } catch (err) {
            if (err instanceof ApiError && err.httpStatus === 403) {
                // After the PC's answer, a 403 means it was turned off in between.
                set(enabled === null ? { available: false, enabled: null, ...OFF } : { available: true, enabled: false, ...OFF });
                return;
            }
            log.api.error('Reading paired devices failed', err);
            set({ loadError: err instanceof ApiError ? err.detail || err.message : String(err) });
        }
    },
    refreshIfUnknown: async () => {
        if (get().available === null) await get().refresh();
    },
    setStatus: (status) => set({ status }),
}));

/** What `/api/sessions/events` sends the PC about devices. */
export type DeviceEvent =
    | { type: 'device_paired'; device: PairedDevice | null; actions?: string[] }
    | { type: 'security_alert'; kind: string; address: string; at: string }
    | { type: 'device_granted'; device_id: string; session_id: string; title: string | null; folders: string[]; documents: number };

const DEVICE_EVENTS = new Set(['device_paired', 'security_alert', 'device_granted']);

/** What a paired device gave a new chat, in one line for its notice. */
function grantedText(event: Extract<DeviceEvent, { type: 'device_granted' }>, t: Translate): string {
    const parts: string[] = [];
    if (event.title) parts.push(t('notifications.devices.grantedChat', { title: event.title }));
    if (event.folders.length > 0) parts.push(t.plural('notifications.devices.grantedFolders', event.folders.length, { folders: event.folders.join(', ') }));
    if (event.documents > 0) parts.push(t.plural('notifications.devices.grantedDocuments', event.documents));
    return parts.join(' ');
}

/** A device event from the PC's event stream: a Security notice, and fresh state. False for any other event. */
export function handleDeviceEvent(data: { type?: string }): boolean {
    if (!DEVICE_EVENTS.has(data.type ?? '')) return false;
    const event = data as DeviceEvent;
    const store = useDeviceStore.getState();
    const notify = useNotificationStore.getState().addNotification;
    const t = getT();
    const base = { type: 'security_alert' as const, agentId: 'devices', agentName: 'GAIA', timestamp: Date.now(), read: false, dismissed: false, priority: 'high' as const };
    if (event.type === 'device_paired') {
        void store.refresh();
        const device = event.device;
        if (!device) {
            log.api.error('A device_paired event carried no device');
            return true;
        }
        const platform = t(`settings.devices.platform.${device.platform}`);
        notify({
            ...base,
            id: `device-paired-${device.id}`,
            title: t('notifications.devices.pairedTitle'),
            message: t('notifications.devices.pairedBody', { name: device.name, platform }),
            deviceId: device.id,
            actions: event.actions ?? ['review', 'deny'],
        });
        return true;
    }
    if (event.type === 'device_granted') {
        // A fresh list names a phone paired since the last read.
        void store.refresh().then(() => {
            const name = useDeviceStore.getState().devices.find((d) => d.id === event.device_id)?.name;
            notify({
                ...base,
                priority: 'medium',
                id: `device-granted-${event.session_id}`,
                title: name ? t('notifications.devices.grantedTitle', { name }) : t('notifications.devices.grantedTitleUnknown'),
                message: grantedText(event, t),
                sessionId: event.session_id,
                actions: ['open_chat'],
            });
        });
        return true;
    }
    void store.refresh().then(() => {
        const failures = useDeviceStore.getState().status?.failed_redemptions ?? [];
        const n = Math.max(1, failures.filter((f) => f.address === event.address).length);
        notify({
            ...base,
            id: `security-alert-${event.kind}-${event.address}-${event.at}`,
            title: t('notifications.devices.failedTitle'),
            message: t.plural('notifications.devices.failedBody', n),
        });
    });
    return true;
}
