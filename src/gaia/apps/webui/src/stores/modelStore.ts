// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The model new turns run on, and where it runs (this PC or a cloud provider). */

import { forgetModelChecks } from './modelNeededStore';
import { create } from 'zustand';
import * as api from '../services/api';
import { readModels } from '../services/modelReads';
import { useChatStore } from './chatStore';
import { log } from '../utils/logger';
import { distinctLabels, sameModelId, shortModelName } from '../utils/modelList.core';
import { tEn, useT, type Translate } from '../i18n/useT';
import { GATEWAY_PROVIDER } from '../utils/providerText';
import type { ActiveModel, LostModel, Session, WarmUpStatus } from '../types';
import type { RestoreFailure } from '../utils/restoreNotice';

/** Why a pick's load failed: the backend's own reason, or a translated one when GAIA lost track. */
export interface PickLoadError {
    key?: 'banner.pickLoad.noReason' | 'banner.pickLoad.lostTrack' | 'banner.pickLoad.startFailed' | 'banner.pickLoad.serverStopped';
    reason: string;
}

/** A local model picked from the list, loading in the background; `error` once that load failed. */
export interface PickLoad {
    model: string;
    seconds: number;
    error: PickLoadError | null;
}

interface ModelState {
    active: ActiveModel | null;
    error: string | null;
    /** One-line notice about restoring the last model, shown once per launch. */
    restoreNotice: ({ ok: boolean; lost?: LostModel } & RestoreFailure) | null;
    /** The saved model its provider is retiring, and the one GAIA now uses; null once dismissed. */
    retiredMove: { from: string; to: string } | null;
    dismissRetiredMove: () => void;
    /** A model picked while a reply was running; applied when that reply ends. */
    queued: string | null;
    /** Why applying the queued model failed, shown on the chip. */
    queueError: string | null;
    /** Friendly names the backend gave, by model id. */
    names: Record<string, string>;
    /** Last observed answer or provider 404, keyed by the exact model id including its provider. */
    providerReplies: ReadonlyMap<string, { id: number; missing: boolean }>;
    pickLoad: PickLoad | null;
    refresh: () => Promise<void>;
    retryNow: () => void;
    select: (model: string) => Promise<void>;
    queue: (model: string | null) => void;
    applyQueued: () => Promise<void>;
    rememberNames: (models: Array<{ id: string; display_name?: string }>) => void;
    dismissRestoreNotice: () => void;
    /** Ask for the failed pick's load again. */
    retryPickLoad: () => Promise<void>;
    dismissPickLoad: () => void;
}

export const PICK_LOAD_POLL_MS = 1_000;
const RESTORE_RETRY_MS = 5_000;
const RESTORE_RETRIES = 24;
/** A failed read is retried, doubling up to the cap: the backend may still be starting. */
export const MODEL_RETRY_INITIAL_MS = 1_000;
export const MODEL_RETRY_MAX_MS = 30_000;
let restoreRetries = 0;
const RETIRED_MOVE_SEEN_KEY = 'gaia.retired-move-seen';
let retiredMoveSeen = '';
let restoreTimer: ReturnType<typeof setTimeout> | null = null;
// The failure the user closed; rechecks that repeat it stay quiet until they pick a model.
let dismissedRestore: string | null = null;
let namesRequested = false;
let failRetryTimer: ReturnType<typeof setTimeout> | null = null;
let failRetryMs = MODEL_RETRY_INITIAL_MS;
// Bumped by each pick, so an older pick's watch stops.
let pickLoadWatch = 0;

function clearRestoreRetry(): void {
    if (restoreTimer) clearTimeout(restoreTimer);
    restoreTimer = null;
}

type RetiredMove = { from: string; to: string };
const moveKey = ({ from, to }: RetiredMove) => `${from}>${to}`;

/** Saved, so the notice stays closed after a reload and in a second window. */
function rememberRetiredMove(move: RetiredMove): void {
    retiredMoveSeen = moveKey(move);
    try {
        localStorage.setItem(RETIRED_MOVE_SEEN_KEY, retiredMoveSeen);
    } catch (err) {
        log.ui.warn('Could not remember that the retired model notice was closed', err);
    }
}

function sawRetiredMove(move: RetiredMove): boolean {
    if (retiredMoveSeen === moveKey(move)) return true;
    try {
        return localStorage.getItem(RETIRED_MOVE_SEEN_KEY) === moveKey(move);
    } catch (err) {
        log.ui.warn('Could not read whether the retired model notice was closed', err);
        return false;
    }
}

function clearFailRetry(): void {
    if (failRetryTimer) clearTimeout(failRetryTimer);
    failRetryTimer = null;
}

/** Forget pending retries and backoff, so each test starts from a fresh launch. */
export function resetModelRetryForTests(): void {
    clearFailRetry();
    clearRestoreRetry();
    failRetryMs = MODEL_RETRY_INITIAL_MS;
    restoreRetries = 0;
    dismissedRestore = null;
    retiredMoveSeen = '';
    namesRequested = false;
    pickLoadWatch += 1;
}

/** The pick's own warm-up: one on another model is still finishing, and the pick's runs next. */
function isPickWarmUp(w: WarmUpStatus, model: string): boolean {
    return !w.model || sameModelId(w.model, model);
}

/** Follow the backend's load of a picked local model until it is ready or has failed. */
function watchPickLoad(model: string, set: (s: Partial<ModelState>) => void): void {
    const watch = ++pickLoadWatch;
    set({ pickLoad: { model, seconds: 0, error: null } });
    const poll = async () => {
        const w: WarmUpStatus = await api.getWarmUp();
        if (watch !== pickLoadWatch) return;
        const seconds = Math.floor(w.elapsed_seconds ?? 0);
        if (w.state === 'warming') {
            set({ pickLoad: { model, seconds: isPickWarmUp(w, model) ? seconds : 0, error: null } });
            setTimeout(() => { void poll().catch(fail); }, PICK_LOAD_POLL_MS);
        } else if (w.state === 'failed' && isPickWarmUp(w, model)) {
            const error: PickLoadError = w.error_cause === 'model_server_down'
                ? { key: 'banner.pickLoad.serverStopped', reason: w.error ?? '' }
                : w.error ? { reason: w.error } : { key: 'banner.pickLoad.noReason', reason: '' };
            set({ pickLoad: { model, seconds, error } });
        } else {
            set({ pickLoad: null });
        }
    };
    // A watch that breaks says so rather than leave "Loading" up for good.
    const fail = (err: unknown) => {
        if (watch !== pickLoadWatch) return;
        log.system.warn(`Lost track of loading ${model}`, err);
        const reason = err instanceof Error ? err.message : String(err);
        set({ pickLoad: { model, seconds: 0, error: { key: 'banner.pickLoad.lostTrack', reason } } });
    };
    void poll().catch(fail);
}

/** Local models' friendly names, read once so every surface names a model as the chip does. */
async function loadLocalNames(remember: ModelState['rememberNames']): Promise<void> {
    try {
        const r = await readModels('local', true);
        if (r?.models) remember(r.models);
    } catch (err) {
        namesRequested = false;
        log.system.warn('Model names unavailable; raw model ids show until the model list loads', err);
    }
}

export const useModelStore = create<ModelState>((set, get) => ({
    active: null,
    error: null,
    restoreNotice: null,
    retiredMove: null,
    dismissRetiredMove: () => {
        const move = get().retiredMove;
        if (move) rememberRetiredMove(move);
        set({ retiredMove: null });
    },
    queued: null,
    queueError: null,
    names: {},
    providerReplies: new Map(),
    pickLoad: null,
    refresh: async () => {
        if (!namesRequested) {
            namesRequested = true;
            void loadLocalNames(get().rememberNames);
        }
        try {
            const active = await api.getActiveModel();
            clearFailRetry();
            failRetryMs = MODEL_RETRY_INITIAL_MS;
            const r = active.restore;
            // The server is still starting, or a cloud key may arrive: check the saved model again.
            const recheck = r?.status === 'pending' || (r?.status === 'failed' && r.retry);
            if (recheck && !restoreTimer && restoreRetries < RESTORE_RETRIES) {
                restoreRetries += 1;
                restoreTimer = setTimeout(() => { restoreTimer = null; void get().refresh(); }, RESTORE_RETRY_MS);
            }
            // Says more than a failed restore, and shows even when there was nothing to restore.
            const lost = active.lost ?? undefined;
            const recovered = !lost && (r?.status === 'restored' || r?.status === 'none') && !r.message
                && get().restoreNotice?.ok === false;
            const dismissed = r?.status !== 'restored' && !!r?.message && r.message === dismissedRestore;
            set({
                active,
                error: null,
                ...(r?.moved_from && r.moved_to && !sawRetiredMove({ from: r.moved_from, to: r.moved_to }) ? { retiredMove: { from: r.moved_from, to: r.moved_to } } : {}),
                ...(lost ? (lost.message === dismissedRestore ? {} : { restoreNotice: { ok: false, message: lost.message, lost } })
                    : r && r.status !== 'none' && r.message && !dismissed
                    ? { restoreNotice: { ok: r.status === 'restored', message: r.message, model: r.model, reason: r.reason, reasonCode: r.reason_code } }
                    : recovered ? { restoreNotice: null } : {}),
            });
        } catch (err) {
            set({ error: err instanceof Error ? err.message : String(err) });
            // Without this the chip says "Model" for the whole session when the
            // window loaded before the backend listened.
            if (!failRetryTimer) {
                failRetryTimer = setTimeout(() => { failRetryTimer = null; void get().refresh(); }, failRetryMs);
                failRetryMs = Math.min(failRetryMs * 2, MODEL_RETRY_MAX_MS);
            }
        }
    },
    /** Read the model now if the last read failed (the backend just became reachable). */
    retryNow: () => {
        if (!failRetryTimer) return;
        clearFailRetry();
        void get().refresh();
    },
    select: async (model) => {
        forgetModelChecks();
        clearRestoreRetry();
        const active = await api.selectModel(model);
        dismissedRestore = null;
        // Sessions name the model they run; refetch so the chip doesn't lag a poll behind.
        let sessions: Session[] | null = null;
        try {
            sessions = (await api.listSessions()).sessions;
        } catch (err) {
            log.system.error('Could not refresh chats after a model switch; the next poll will', err);
        }
        set({ active, error: null, restoreNotice: null });
        // The backend starts loading a local pick; follow it so the wait is visible.
        if (active.remote) {
            pickLoadWatch += 1;
            set({ pickLoad: null });
        } else {
            watchPickLoad(model, set);
        }
        // An empty list has no model to report, and must not wipe the sidebar.
        if (sessions?.length) useChatStore.getState().setSessions(sessions);
    },
    queue: (model) => {
        set({ queued: model, queueError: null });
        // The reply may have ended between the click and its render: apply now.
        if (model && !useChatStore.getState().isStreaming) void get().applyQueued();
    },
    applyQueued: async () => {
        const model = get().queued;
        if (!model) return;
        try {
            await get().select(model);
            set({ queued: null });
        } catch (err) {
            set({
                queued: null,
                queueError: `Couldn't switch to ${displayModelName(model)}: ${err instanceof Error ? err.message : String(err)}`,
            });
        }
    },
    rememberNames: (models) => {
        const next = { ...get().names };
        for (const m of models) if (m.display_name) next[m.id] = m.display_name;
        set({ names: next });
    },
    dismissRestoreNotice: () => {
        const notice = get().restoreNotice;
        if (notice && !notice.ok) dismissedRestore = notice.message;
        set({ restoreNotice: null });
    },
    retryPickLoad: async () => {
        const model = get().pickLoad?.model;
        if (!model) return;
        try {
            await api.requestWarmUp(true);
        } catch (err) {
            const reason = err instanceof Error ? err.message : String(err);
            set({ pickLoad: { model, seconds: 0, error: { key: 'banner.pickLoad.startFailed', reason } } });
            return;
        }
        watchPickLoad(model, set);
    },
    dismissPickLoad: () => {
        pickLoadWatch += 1;
        set({ pickLoad: null });
    },
}));

/**
 * A setting changed the model outside the picker (a custom model id, Local only):
 * re-read it everywhere a pick would, and follow the load the backend started.
 * *before* is the model in use before the change was sent.
 */
export async function syncModelAfterSettingChange(before?: string | null): Promise<void> {
    forgetModelChecks();
    await useModelStore.getState().refresh();
    const active = useModelStore.getState().active;
    // Only a change starts a load; an old warm-up's failure is not this one's.
    if (active?.model && !active.remote && !sameModelId(active.model, before)) {
        watchPickLoad(active.model, useModelStore.setState);
    }
    try {
        const sessions = (await api.listSessions()).sessions;
        if (sessions.length) useChatStore.getState().setSessions(sessions);
    } catch (err) {
        log.system.error('Could not refresh chats after a model setting change; the next poll will', err);
    }
}

// A pick made during a reply keeps that reply on its model, then applies.
useChatStore.subscribe((state, prev) => {
    if (prev.isStreaming && !state.isStreaming && useModelStore.getState().queued) {
        void useModelStore.getState().applyQueued();
    }
    if (state.messages === prev.messages) return;
    // Opening an older chat must not undo a newer answer from the same model.
    const known = useModelStore.getState().providerReplies;
    let next: Map<string, { id: number; missing: boolean }> | undefined;
    for (const msg of state.messages) {
        const model = msg.stats?.route?.model || msg.stats?.model;
        if (!model || msg.role !== 'assistant' || msg.stopState || msg.automation || msg.notSaved) continue;
        const missing = msg.failed === true && msg.failure === 'provider_model_missing';
        if (!missing && (msg.failed || msg.noAnswer || !msg.content || msg.turnSummary?.model?.remote === false)) continue;
        if (msg.id <= ((next ?? known).get(model)?.id ?? 0)) continue;
        next ??= new Map(known);
        next.set(model, { id: msg.id, missing });
    }
    if (next) useModelStore.setState({ providerReplies: next });
});

/** Re-render when friendly names arrive; pair with displayModelName in render. */
export function useModelNames(): Record<string, string> {
    return useModelStore((s) => s.names);
}

/** The friendly name the backend gave a model, else its short id. */
export function displayModelName(model: string): string {
    const state = useModelStore.getState();
    if (state.names[model]) return state.names[model];
    if (state.active?.model === model && state.active.display_name) return state.active.display_name;
    return shortModelName(model);
}

/** The backend's answer to where a session's chat is answered (`inference_remote: null` = unknown). */
export type InferenceLocation = Pick<
    Session,
    'inference_remote' | 'inference_provider' | 'inference_provider_name' | 'inference_description' | 'effective_model'
>;

/**
 * The open session's location, else the most recent one's. With no chat open the
 * UI names the pick, so a chat on another model can't say where that one runs.
 */
export function selectInferenceLocation(
    sessions: Session[],
    currentSessionId: string | null,
    picked?: string | null,
): InferenceLocation | undefined {
    const open = sessions.find((s) => s.id === currentSessionId);
    if (open) return open;
    const latest = sessions[0];
    return picked && latest?.effective_model && latest.effective_model !== picked ? undefined : latest;
}

/** Where new turns are answered, for the place-of-inference indicators. */
export interface InferencePlace {
    remote: boolean;
    /** Chat runs on the AMD LLM Gateway: remote, but never shown as Cloud. */
    gateway?: boolean;
    /** "Local" or the cloud provider's name. */
    label: string;
    /** The backend's full sentence, when it applies to the picked model. */
    description: string | null;
}

/**
 * Claims "Local" only when the backend says the chat stays on this PC. A cloud
 * pick counts at once, before the polled session list catches up. Null when
 * neither can tell, so the UI makes no claim.
 */
export function inferencePlace(
    active: ActiveModel | null,
    location: InferenceLocation | undefined,
    t: Translate = tEn,
): InferencePlace | null {
    const local = (backendSentence: string | null | undefined): InferencePlace => {
        const model = location?.effective_model || active?.model;
        return {
            remote: false,
            label: t.bare('modelStatus.local'),
            description: backendSentence && model ? t.bare('modelStatus.localNotice', { model: displayModelName(model) }) : null,
        };
    };
    // The chat names a model this window's pick doesn't (another window or the TUI
    // changed it): its own location goes with that name, or the chip contradicts itself.
    const pickIsStale =
        !!location?.effective_model && !!active?.model && location.effective_model !== active.model;
    if (active?.remote && !(pickIsStale && location?.inference_remote !== undefined)) {
        return {
            remote: true,
            ...(active.provider === GATEWAY_PROVIDER ? { gateway: true } : {}),
            label: active.provider_name || 'a cloud provider',
            description: null,
        };
    }
    if (location?.inference_remote === true) {
        return {
            remote: true,
            ...(location.inference_provider === GATEWAY_PROVIDER ? { gateway: true } : {}),
            label: location.inference_provider_name || 'a cloud provider',
            description: location.inference_description ?? null,
        };
    }
    if (location?.inference_remote === false) {
        return local(location.inference_description);
    }
    // No chat yet: the backend's answer for where a new chat would run.
    if (location === undefined && active?.inference_remote === false) {
        return local(active.inference_description);
    }
    return null;
}

export const UNKNOWN_PLACE_TITLE =
    "GAIA can't tell whether this chat is answered on this PC or by a cloud provider, so it isn't claiming either.";

/** Place of inference for the open chat, from the backend's session location and the picked model. */
export function useInferencePlace(): InferencePlace | null {
    const active = useModelStore((s) => s.active);
    const location = useChatStore((s) => selectInferenceLocation(s.sessions, s.currentSessionId, active?.model));
    const t = useT();
    return inferencePlace(active, location, t);
}

/**
 * The model the open chat's next turn runs, as the backend resolved it for that
 * session. With no chat open, the picked model, which a new chat starts on.
 */
export function selectChipModel(
    active: ActiveModel | null,
    sessions: Session[],
    currentSessionId: string | null,
): string | null {
    const session = sessions.find((s) => s.id === currentSessionId);
    return session?.effective_model || active?.model || null;
}

export { sameModelId, shortModelName };

/** A label per model for one list, keyed by id; see `distinctLabels`. */
export function distinctModelLabels(models: Array<{ id: string; display_name?: string | null }>): Record<string, string> {
    return distinctLabels(models, displayModelName);
}

export { cloudProviderName } from '../utils/contextPanel.core';
