// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** First-run setup (`/api/setup/*`, the same `gaia init` the TUI runs) and the GPU memory split (`/api/gpu-memory`). */

import type { SetupCheck, SetupRunStatus, SetupPlan, StartScreen, PreflightReport, SetupConfirm, GpuMemoryStatus, ModelNeed, ModelNeedJob } from '../types';
import { ApiError, UI_HEADER, apiFetch } from './api';
import { getApiBase } from '../utils/apiBase';

/** The confirmation a setup choice's 409 asks for, or null for any other error. */
export function setupConfirmFrom(err: unknown): SetupConfirm | null {
    if (!(err instanceof ApiError) || err.httpStatus !== 409 || !err.body) return null;
    const { code, acknowledge } = err.body;
    if ((code === 'no_fit' || code === 'low_disk') && typeof acknowledge === 'string') {
        return err.body as unknown as SetupConfirm;
    }
    return null;
}

// -- First-run setup (same `gaia init` the TUI runs) ----------------------------

/** Hardware report (memory, disk, GPU, NPU) shown on the setup screen. */
export async function getOnboardingPreflight(): Promise<PreflightReport> {
    return apiFetch<PreflightReport>('GET', '/onboarding/preflight');
}

export async function checkSetup(skipChatModel = false): Promise<SetupCheck> {
    return apiFetch('GET', `/setup/check?skip_chat_model=${skipChatModel}`);
}

export interface SetupRunOptions {
    /** Download past a too-small model drive (the user confirmed the 409). */
    acknowledgeLowDisk?: boolean;
    /** Wait out a dropped connection for up to two minutes. Off unless the user ticks it. */
    keepTrying?: boolean;
    /** Models the user ticked beside the plan's. */
    extraModels?: string[];
    /** Only start the model server, so models are chosen against it. */
    serverOnly?: boolean;
    /** Replace GAIA's older embedded Lemonade without downloading models again. */
    upgradeEmbedded?: boolean;
}

/** `gaiaLemonade` sets up, and saves, GAIA's own Lemonade Server instead of the user's. */
export async function startSetup(skipChatModel: boolean, gaiaLemonade = false, options: SetupRunOptions = {}): Promise<SetupRunStatus> {
    return apiFetch('POST', '/setup/run', {
        skip_chat_model: skipChatModel,
        gaia_lemonade: gaiaLemonade,
        acknowledge_low_disk: !!options.acknowledgeLowDisk,
        keep_trying: !!options.keepTrying,
        extra_models: options.extraModels ?? [],
        server_only: !!options.serverOnly,
        upgrade_embedded: !!options.upgradeEmbedded,
    });
}

/** Stop the run, or one model's download; finished and partial files are kept. */
export async function cancelSetup(modelId?: string): Promise<{ cancelled: boolean }> {
    return apiFetch('POST', '/setup/cancel', modelId ? { model_id: modelId } : undefined);
}

/**
 * `skipChatModel` says where chat runs for the plan these return. Unset, the
 * server decides from the chat model in use: none is planned while it is a cloud
 * model. The setup screen passes false, for what a local setup downloads.
 */
function planQuery(skipChatModel?: boolean): string {
    return skipChatModel === undefined ? '' : `?skip_chat_model=${skipChatModel}`;
}

/** Skip one of setup's models, or take it back; returns the new plan. */
export async function skipSetupModel(modelId: string, skipped: boolean, skipChatModel?: boolean): Promise<SetupPlan> {
    return apiFetch('POST', `/setup/models/skip${planQuery(skipChatModel)}`, { model_id: modelId, skipped });
}

/** Download one model now (retry, resume, or one skipped at setup); follow it with getSetupStatus. */
export async function downloadSetupModel(
    modelId: string,
    options: { acknowledgeLowDisk?: boolean; keepTrying?: boolean } = {},
): Promise<SetupRunStatus> {
    return apiFetch('POST', '/setup/models/download', {
        model_id: modelId,
        acknowledge_low_disk: !!options.acknowledgeLowDisk,
        keep_trying: !!options.keepTrying,
    });
}

/** Delete a downloaded model at the user's request; it joins the skipped models. */
export async function removeSetupModel(modelId: string): Promise<SetupPlan & { freed_gb: number }> {
    return apiFetch('POST', '/setup/models/remove', { model_id: modelId });
}

export async function getSetupStatus(): Promise<SetupRunStatus> {
    return apiFetch('GET', '/setup/status');
}

/** The Lemonade, chat model and download setup will use. Loads nothing. */
export async function getSetupPlan(skipChatModel?: boolean, skipEmbeddingModel?: boolean): Promise<SetupPlan> {
    const query = new URLSearchParams(planQuery(skipChatModel));
    if (skipEmbeddingModel !== undefined) query.set('skip_embedding_model', String(skipEmbeddingModel));
    return apiFetch('GET', `/setup/plan${query.size ? '?' + query : ''}`);
}

/** Pick setup's chat model before it starts; returns the new plan. A 409 `no_fit` asks to confirm. */
export async function chooseSetupChatModel(modelId: string, acknowledgeNoFit = false, skipChatModel?: boolean): Promise<SetupPlan> {
    return apiFetch('POST', `/setup/chat-model${planQuery(skipChatModel)}`, { model_id: modelId, acknowledge_no_fit: acknowledgeNoFit });
}

/** Read the NPU's setup afresh, after the user fixed something; returns the new plan. */
export async function recheckSetupNpu(): Promise<SetupPlan> {
    return apiFetch('POST', '/setup/npu/recheck');
}

/**
 * Raise the locked-memory limit the NPU needs, behind the desktop's administrator
 * prompt (Linux). It applies after a restart. A refused prompt is a 409 whose
 * detail `code` is `cancelled` or `timeout`.
 */
export async function fixSetupNpuMemlock(): Promise<SetupPlan> {
    return apiFetch('POST', '/setup/npu/memlock-fix');
}

/** Pick the model that reads images, or null for GAIA's choice; returns the new plan. */
/** Keep GAIA's own Lemonade's models in a folder another Lemonade filled; null: the default. */
export async function chooseSetupModelsFolder(path: string | null, skipChatModel?: boolean): Promise<SetupPlan> {
    return apiFetch('POST', `/setup/models-folder${planQuery(skipChatModel)}`, { path });
}

export async function chooseSetupVisionModel(modelId: string | null, skipChatModel?: boolean): Promise<SetupPlan> {
    return apiFetch('POST', `/setup/vision-model${planQuery(skipChatModel)}`, { model_id: modelId });
}

/** Whether a job needs a model that isn't on this PC, and which. */
export async function getModelNeed(job: ModelNeedJob): Promise<ModelNeed> {
    return apiFetch('GET', `/setup/needs/${job}`);
}

// -- GPU memory split (integrated GPUs) -------------------------------------------

/** The split now, what a bigger share unlocks, and how to change it; `settingGb` renders its steps. */
export async function getGpuMemory(settingGb?: number): Promise<GpuMemoryStatus> {
    return apiFetch('GET', settingGb != null ? `/gpu-memory?setting_gb=${settingGb}` : '/gpu-memory');
}

/** Set the GPU's share after admin permission; takes effect after a restart. */
export async function applyGpuMemory(settingGb: number): Promise<GpuMemoryStatus> {
    return apiFetch('POST', '/gpu-memory/apply', { setting_gb: settingGb, confirm: true });
}

/** Put back the setting GAIA replaced; takes effect after a restart. */
export async function revertGpuMemory(): Promise<GpuMemoryStatus> {
    return apiFetch('POST', '/gpu-memory/revert', { confirm: true });
}

/** Remember a value the user sets by hand, so it is checked after the restart. */
export async function recordGpuMemoryPending(settingGb: number): Promise<GpuMemoryStatus> {
    return apiFetch('POST', '/gpu-memory/pending', { setting_gb: settingGb });
}

/** Stop reporting the pending change ("Keep current"); changes nothing on the PC. */
export async function dismissGpuMemoryPending(): Promise<GpuMemoryStatus> {
    return apiFetch('DELETE', '/gpu-memory/pending');
}

/** A new chat's task cards and working folder. */
export async function getStartScreen(): Promise<StartScreen> {
    return apiFetch('GET', '/onboarding/start');
}

/** A troubleshooting report: setup's record, GAIA's logs and a system snapshot, logs redacted. */
export interface SetupReport {
    name: string;
    /** Where the backend kept it, beside GAIA's logs. */
    path: string;
    size_bytes: number;
}

export async function createSetupReport(): Promise<SetupReport> {
    return apiFetch('POST', '/setup/report');
}

/** The report's bytes, to hand to the browser's save. */
export async function fetchSetupReport(name: string): Promise<Blob> {
    const res = await fetch(`${getApiBase()}/setup/report/${encodeURIComponent(name)}`, { headers: UI_HEADER });
    if (!res.ok) throw new ApiError(`Couldn't read the report (HTTP ${res.status}).`, res.status, await res.text().catch(() => ''), null);
    return res.blob();
}
