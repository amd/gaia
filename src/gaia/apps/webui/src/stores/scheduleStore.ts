// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Zustand store for schedule management state. */

import { create } from 'zustand';
import type { Schedule, ScheduleResult } from '../types';
import * as api from '../services/scheduleApi';
import { ref, type MessageRef } from '../i18n/registry';
import * as automationsApi from '../services/automationsApi';
import type { Automation } from '../services/automationsApi';
import { getT } from '../i18n/useT';
import { log } from '../utils/logger';
import { plainPreview } from '../utils/plainPreview';
import { useNotificationStore } from './notificationStore';

/** Extract a human-readable message from an API error. */
function parseApiError(err: unknown, fallback: MessageRef): string | MessageRef {
    if (!(err instanceof Error)) return fallback;
    const raw = err.message;
    // apiFetch throws "API 400: {\"detail\":\"...\"}" — extract the detail
    const jsonMatch = raw.match(/API \d+: (.+)/);
    if (jsonMatch) {
        try {
            const parsed = JSON.parse(jsonMatch[1]);
            if (parsed.detail) return parsed.detail;
        } catch { /* not JSON, use raw */ }
    }
    return raw;
}

const ANNOUNCED_ERRORS_KEY = 'gaia-schedule-announced-errors';

/** error_count per schedule id that the bell has already covered, from the last session. */
function loadAnnouncedErrors(): Record<string, number> {
    let raw: string | null;
    try {
        raw = localStorage.getItem(ANNOUNCED_ERRORS_KEY);
    } catch (err) {
        log.system.warn(
            'Announced schedule failures unreadable; failures from before launch may be announced again. ' +
                'localStorage is blocked -- check private-browsing or site-data settings.',
            err,
        );
        return {};
    }
    if (!raw) return {};
    try {
        const parsed: unknown = JSON.parse(raw);
        if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
            return Object.fromEntries(
                Object.entries(parsed).filter(([, v]) => typeof v === 'number'),
            ) as Record<string, number>;
        }
        log.system.warn(`Ignored malformed "${ANNOUNCED_ERRORS_KEY}"; failures from before launch may be announced again.`);
    } catch (err) {
        log.system.warn(`"${ANNOUNCED_ERRORS_KEY}" is corrupt; failures from before launch may be announced again.`, err);
    }
    return {};
}

function saveAnnouncedErrors(counts: Record<string, number>): void {
    try {
        localStorage.setItem(ANNOUNCED_ERRORS_KEY, JSON.stringify(counts));
    } catch (err) {
        log.system.warn(
            'Announced schedule failures not saved; they may be announced again on the next launch. ' +
                'localStorage is blocked -- check private-browsing or site-data settings.',
            err,
        );
    }
}

/** Raise an error notification for each schedule that failed since *seen* was taken. */
function notifyNewFailures(seen: Record<string, number>, list: Schedule[]): void {
    const { addNotification } = useNotificationStore.getState();
    for (const s of list) {
        if (s.error_count <= (seen[s.id] ?? 0) || !s.last_error) continue;
        addNotification({
            id: `schedule-error-${s.id}-${s.error_count}`,
            type: 'error',
            agentId: 'scheduler',
            agentName: 'GAIA',
            title: getT()('schedules.failed', { name: s.name }),
            message: s.last_error,
            timestamp: Date.now(),
            read: false,
            dismissed: false,
            priority: 'high',
            ...(s.session_id ? { sessionId: s.session_id } : {}),
        });
    }
}

/** Runs that have ended; a run in flight is already counted in run_count. */
function finishedRuns(s: Schedule): number {
    return s.run_count - (s.running ? 1 : 0);
}

/** Raise an info notification for each schedule that finished a run cleanly since the snapshots were taken. */
function notifyNewFinishes(seenErrors: Record<string, number>, seenFinished: Record<string, number>, list: Schedule[]): void {
    const { addNotification } = useNotificationStore.getState();
    for (const s of list) {
        const finished = finishedRuns(s);
        if (finished <= (seenFinished[s.id] ?? 0) || s.error_count > (seenErrors[s.id] ?? 0)) continue;
        addNotification({
            id: `schedule-done-${s.id}-${finished}`,
            type: 'info',
            agentId: 'scheduler',
            agentName: 'GAIA',
            title: getT()('schedules.finished', { name: s.name }),
            message: plainPreview(s.last_result ?? ''),
            timestamp: Date.now(),
            read: false,
            dismissed: false,
            priority: 'medium',
            ...(s.session_id ? { sessionId: s.session_id } : {}),
        });
    }
}

export interface ScheduleDraft { when: string; name: string; prompt: string }

interface ScheduleState {
    schedules: Schedule[];
    /** What GAIA set up when asked in chat (`/api/automations`), listed beside the schedules. */
    automations: Automation[];
    /** False when no paired Discord DM would receive the automations; null when unknown. */
    automationsDeliver: boolean | null;
    /** Why the automations could not be read; the schedules still show. */
    automationsError: string | MessageRef | null;
    loading: boolean;
    /** Why the last load failed. Owned by loadSchedules; replaces the list. */
    error: string | null;
    /** Why the last pause, resume, run now or delete failed: the server's own words, or a message ref the dialog translates when it shows. Shown above the list until dismissed, the next action succeeds, or the dialog closes. */
    actionError: string | MessageRef | null;

    /** Currently selected schedule (for viewing results). */
    selectedSchedule: string | null;
    results: ScheduleResult[];
    resultsLoading: boolean;
    /** error_count per schedule id at the last load; null before the first. */
    errorCounts: Record<string, number> | null;
    /** Finished runs per schedule id at the last load. */
    finishedCounts: Record<string, number>;
    /** What was typed in the New schedule form, kept so closing the dialog doesn't lose it. */
    draft: ScheduleDraft | null;
    setDraft: (draft: ScheduleDraft | null) => void;

    loadSchedules: () => Promise<void>;
    /** Reload the automations; the Scheduled dialog polls it while open. */
    loadAutomations: () => Promise<void>;
    createSchedule: (name: string, interval: string, prompt: string, allowDesktop?: boolean) => Promise<void>;
    /** Change when a schedule runs and what it asks; throws so the form can show why. */
    editSchedule: (name: string, interval: string, prompt: string, allowDesktop?: boolean) => Promise<void>;
    updateScheduleStatus: (name: string, status: string) => Promise<void>;
    runScheduleNow: (name: string) => Promise<void>;
    deleteSchedule: (name: string) => Promise<void>;
    setAutomationPaused: (id: string, paused: boolean) => Promise<void>;
    removeAutomation: (id: string) => Promise<void>;
    selectSchedule: (name: string | null) => void;
    loadResults: (name: string) => Promise<void>;
    dismissActionError: () => void;
}

/** Bumped by each pause, resume or delete, so a list fetched before it can't undo it. */
let automationsVersion = 0;

export const useScheduleStore = create<ScheduleState>((set, get) => ({
    schedules: [],
    automations: [],
    automationsDeliver: null,
    automationsError: null,
    loading: false,
    error: null,
    actionError: null,
    selectedSchedule: null,
    results: [],
    resultsLoading: false,
    errorCounts: null,
    finishedCounts: {},
    draft: null,
    setDraft: (draft) => set({ draft }),

    loadSchedules: async () => {
        // Only before the first load: an empty list must not flash Loading on every poll.
        const isInitial = get().errorCounts === null && !get().error;
        if (isInitial) set({ loading: true });
        set({ error: null });
        try {
            const data = await api.listSchedules();
            const schedules: Schedule[] = data.schedules || [];
            const loaded = get().errorCounts;
            const seenFinished = get().finishedCounts;
            // On the first load, compare against what the last session announced, so failures while the app was closed still reach the bell.
            const seen = loaded ?? loadAnnouncedErrors();
            notifyNewFailures(seen, schedules);
            // Finished runs at launch are not news.
            if (loaded) notifyNewFinishes(seen, seenFinished, schedules);
            const errorCounts = Object.fromEntries(schedules.map((s) => [s.id, s.error_count]));
            saveAnnouncedErrors(errorCounts);
            set({
                schedules,
                loading: false,
                errorCounts,
                // Max, because Run now marks a run in flight just before counting it.
                finishedCounts: Object.fromEntries(
                    schedules.map((s) => [s.id, Math.max(finishedRuns(s), seenFinished[s.id] ?? 0)]),
                ),
            });
        } catch (err) {
            log.api.error('Failed to load schedules', err);
            set({ error: getT()('schedules.loadFailed'), loading: false });
        }
    },

    createSchedule: async (name, interval, prompt, allowDesktop = false) => {
        try {
            const schedule = await api.createSchedule(name, interval, prompt, allowDesktop);
            set((state) => ({ schedules: [...state.schedules, schedule], actionError: null }));
        } catch (err) {
            // The create form shows this error itself, so don't repeat it above the list.
            log.api.error('Failed to create schedule', err);
            throw err;
        }
    },

    editSchedule: async (name, interval, prompt, allowDesktop = false) => {
        try {
            const updated = await api.editSchedule(name, interval, prompt, allowDesktop);
            set((state) => ({
                schedules: state.schedules.map((s) => (s.name === name ? updated : s)),
                actionError: null,
            }));
        } catch (err) {
            // The edit form shows this error itself.
            log.api.error(`Failed to edit schedule "${name}"`, err);
            throw err;
        }
    },

    updateScheduleStatus: async (name, status) => {
        try {
            const updated = await api.updateSchedule(name, status);
            set((state) => ({
                schedules: state.schedules.map((s) => (s.name === name ? updated : s)),
                actionError: null,
            }));
        } catch (err) {
            log.api.error(`Failed to update schedule "${name}"`, err);
            set({ actionError: parseApiError(err, ref('schedules.updateFailed')) });
        }
    },

    runScheduleNow: async (name) => {
        try {
            const updated = await api.runScheduleNow(name);
            set((state) => ({
                schedules: state.schedules.map((s) => (s.name === name ? updated : s)),
                actionError: null,
            }));
        } catch (err) {
            log.api.error(`Failed to run schedule "${name}" now`, err);
            set({ actionError: parseApiError(err, ref('schedules.runNowFailed')) });
        }
    },

    deleteSchedule: async (name) => {
        try {
            await api.deleteSchedule(name);
            set((state) => ({
                schedules: state.schedules.filter((s) => s.name !== name),
                selectedSchedule: state.selectedSchedule === name ? null : state.selectedSchedule,
                actionError: null,
            }));
        } catch (err) {
            log.api.error(`Failed to delete schedule "${name}"`, err);
            set({ actionError: parseApiError(err, ref('schedules.deleteFailed')) });
        }
    },

    loadAutomations: async () => {
        const version = automationsVersion;
        try {
            const list = await automationsApi.listAutomations();
            // A pause or delete landed while this list was in flight: it is older than the screen.
            if (version !== automationsVersion) return;
            set({ automations: list.automations, automationsDeliver: list.delivers, automationsError: null });
        } catch (err) {
            log.api.error('Failed to load automations', err);
            set({ automationsError: parseApiError(err, ref('schedules.automationsLoadFailed')) });
        }
    },

    setAutomationPaused: async (id, paused) => {
        try {
            const updated = await automationsApi.setAutomationPaused(id, paused);
            automationsVersion++;
            set((state) => ({
                automations: state.automations.map((a) => (a.id === id ? updated : a)),
                actionError: null,
            }));
        } catch (err) {
            log.api.error(`Failed to ${paused ? 'pause' : 'resume'} automation "${id}"`, err);
            set({ actionError: parseApiError(err, ref('schedules.automationUpdateFailed')) });
        }
    },

    removeAutomation: async (id) => {
        try {
            await automationsApi.removeAutomation(id);
            automationsVersion++;
            set((state) => ({ automations: state.automations.filter((a) => a.id !== id), actionError: null }));
        } catch (err) {
            log.api.error(`Failed to remove automation "${id}"`, err);
            set({ actionError: parseApiError(err, ref('schedules.automationRemoveFailed')) });
        }
    },

    selectSchedule: (name) => {
        set({ selectedSchedule: name, results: [], resultsLoading: false });
        if (name) get().loadResults(name);
    },

    loadResults: async (name) => {
        set({ resultsLoading: true });
        try {
            const data = await api.getScheduleResults(name);
            // A late response for a schedule that is no longer selected must not land.
            if (get().selectedSchedule !== name) return;
            set({ results: data.results || [], resultsLoading: false });
        } catch (err) {
            log.api.error(`Failed to load results for "${name}"`, err);
            if (get().selectedSchedule !== name) return;
            set({ results: [], resultsLoading: false });
        }
    },

    dismissActionError: () => set({ actionError: null }),
}));
