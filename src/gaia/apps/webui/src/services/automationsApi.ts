// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Settings > Abilities > Automations: what GAIA runs on its own (`/api/automations`). */

import { apiFetch, UI_HEADER } from './api';

export type AutomationKind = 'reminder' | 'summary' | 'alert' | 'trigger';

export interface Automation {
    id: string;
    name: string;
    kind: AutomationKind;
    /** An alert named "Heartbeat": the user's check-in checklist. */
    heartbeat: boolean;
    paused: boolean;
    /** 0 for a one-time reminder. */
    every_seconds: number;
    /** Epoch seconds. */
    next_at: number;
    last_run_at: number;
    runs: number;
    prompt: string;
    say: string;
    check: string;
    quiet: string;
    days: string;
    /** A trigger's failed checks in a row. */
    failures: number;
}

export interface AutomationList {
    automations: Automation[];
}

/** Something an automation told the user: a message in a chat, or a notification. */
export interface AutomationDelivery {
    id: string;
    name: string;
    /** '' for a notice from GAIA itself. */
    kind: AutomationKind | '';
    text: string;
    /** Epoch seconds. */
    due_at: number;
    delivered_at: number;
    late: boolean;
    failed: boolean;
    /** The chat it is a message in; null for a notification. */
    session_id: string | null;
    announced: boolean;
    read: boolean;
}

/** Notifications not dismissed, and chat messages not announced or not opened yet; oldest first. */
export async function listDeliveries(): Promise<AutomationDelivery[]> {
    return (await apiFetch<{ deliveries: AutomationDelivery[] }>('GET', '/automations/deliveries')).deliveries;
}

/** Resolves false when it was marked before, e.g. by another window. */
export async function markDelivery(id: string, mark: 'announce' | 'read' | 'dismiss'): Promise<boolean> {
    return (await apiFetch<{ first: boolean }>('POST', `/automations/deliveries/${encodeURIComponent(id)}/${mark}`, undefined, UI_HEADER)).first;
}

export function listAutomations(): Promise<AutomationList> {
    return apiFetch('GET', '/automations');
}

export function setAutomationPaused(id: string, paused: boolean): Promise<Automation> {
    return apiFetch('POST', `/automations/${encodeURIComponent(id)}/${paused ? 'pause' : 'resume'}`, undefined, UI_HEADER);
}

export function removeAutomation(id: string): Promise<Automation> {
    return apiFetch('DELETE', `/automations/${encodeURIComponent(id)}`, undefined, UI_HEADER);
}
