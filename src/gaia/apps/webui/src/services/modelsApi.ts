// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** AI providers and models, run modes and features (the TUI's /provider). */

import type { ProvidersResponse, ProviderInfo, ProviderModelsResponse, ActiveModel, ContextChoice, CustomModelReport, CustomModelRemoved, LocalModelStatus, ConnectProviderBody, RunModeId, RunModesView, HarnessUpdate, HarnessView, ComputerUseLevel, ComputerUseView } from '../types';
import type { ContextCap } from '../types/contextCap';
import { ApiError, apiFetch } from './api';

export async function listProviders(): Promise<ProvidersResponse> {
    return apiFetch('GET', '/providers');
}

export async function getActiveModel(): Promise<ActiveModel> {
    return apiFetch('GET', '/providers/active');
}

/** Register a cloud provider. A blank key keeps the one Lemonade or the OS store already has. */
export async function connectProvider(
    provider: string,
    body: ConnectProviderBody,
    signal?: AbortSignal,
): Promise<ProviderInfo & { remembered: boolean; remember_error: string | null }> {
    return apiFetch('POST', `/providers/${encodeURIComponent(provider)}/connect`, body, undefined, signal);
}

/** How often a connect held up by an OS credential prompt asks again. */
export const CONNECT_RETRY_MS = 2000;

/**
 * Connect, waiting out an OS credential-store prompt: a 409 tagged
 * `os_prompt_waiting` means the OS is still asking the user, so say so and ask
 * again until they answer. Any other 409 is a refusal and fails at once.
 * An aborted `signal` stops the wait and the request with an AbortError.
 */
export async function connectProviderWaitingForOs(
    provider: string,
    body: ConnectProviderBody,
    onWaiting: (message: string) => void,
    stopped: () => boolean = () => false,
    signal?: AbortSignal,
): Promise<ProviderInfo & { remembered: boolean; remember_error: string | null }> {
    for (;;) {
        if (signal?.aborted) throw new DOMException('The connect was cancelled.', 'AbortError');
        try {
            return await connectProvider(provider, body, signal);
        } catch (err) {
            if (!(err instanceof ApiError) || err.httpStatus !== 409 || err.reason !== 'os_prompt_waiting' || stopped()) throw err;
            onWaiting(err.detail);
            await new Promise((resolve) => setTimeout(resolve, CONNECT_RETRY_MS));
        }
    }
}

/** After the user closed the OS key store's unlock prompt: let GAIA ask once more. */
export async function retryKeyStore(): Promise<{ retrying: boolean }> {
    return apiFetch('POST', '/providers/key-store/retry');
}

export async function forgetProviderKey(provider: string): Promise<{ removed: boolean }> {
    return apiFetch('DELETE', `/providers/${encodeURIComponent(provider)}/key`);
}

export async function listProviderModels(provider: string, signal?: AbortSignal): Promise<ProviderModelsResponse> {
    return apiFetch('GET', `/providers/${encodeURIComponent(provider)}/models`, undefined, undefined, signal);
}

export async function getContextChoice(model: string): Promise<ContextChoice> {
    return apiFetch('GET', `/providers/local/context?model=${encodeURIComponent(model)}`);
}

/** Remember a context size for a model; null returns it to Automatic. */
export async function setContextChoice(model: string, ctxSize: number | null): Promise<ContextChoice> {
    return apiFetch('PUT', '/providers/local/context', { model, ctx_size: ctxSize });
}

/** The context cap; *model* is the model shown, so the reply can say whether the cap reaches it. */
export async function getContextCap(model: string | null): Promise<ContextCap> {
    return apiFetch('GET', `/providers/context-cap${model ? `?model=${encodeURIComponent(model)}` : ''}`);
}

/** Save the context cap; null removes it. */
export async function setContextCap(maxContextTokens: number | null, model: string | null): Promise<ContextCap> {
    return apiFetch('PUT', '/providers/context-cap', { max_context_tokens: maxContextTokens, model });
}

export async function getLocalModelStatus(): Promise<LocalModelStatus> {
    return apiFetch('GET', '/providers/local/status');
}

/** Start the model server if stopped, then reload the chat model. */
export async function restartLocalModel(confirm = false): Promise<{ status: string; model: string; starting_server: boolean }> {
    return apiFetch('POST', '/providers/local/restart', { confirm });
}

export async function selectModel(model: string): Promise<ActiveModel> {
    return apiFetch('POST', '/providers/select', { model });
}

// -- Run modes: Local, AMD LLM Gateway or Cloud ---------------------------------

export async function getRunModes(): Promise<RunModesView> {
    return apiFetch('GET', '/run-modes');
}

/** Switch to *mode* on its own chat model; refused, with the reason, when that can't run. */
export async function selectRunMode(mode: RunModeId): Promise<RunModesView> {
    return apiFetch('POST', '/run-modes/select', { mode });
}

/** Set a mode's chat model; in the mode in use this switches the model now. */
export async function updateRunMode(mode: RunModeId, chat: string): Promise<RunModesView> {
    return apiFetch('PUT', `/run-modes/${mode}`, { chat });
}

export async function resetRunMode(mode: RunModeId): Promise<RunModesView> {
    return apiFetch('POST', `/run-modes/${mode}/reset`);
}

// -- Features: how much of the agent runs ---------------------------------------

export async function getHarness(): Promise<HarnessView> {
    return apiFetch('GET', '/harness');
}

/** Refused with 409 while a chat answers or setup runs; applies from the next message. */
export async function updateHarness(body: HarnessUpdate): Promise<HarnessView> {
    return apiFetch('PUT', '/harness', body);
}

export async function postHarnessNotice(): Promise<HarnessView> {
    return apiFetch('POST', '/harness/notice');
}

// -- Computer use: read it, lower it, and make chat follow it. Turning it on is the desktop app's. --

export async function getComputerUse(): Promise<ComputerUseView> {
    return apiFetch('GET', '/computer-use');
}

/** Turn computer use off, or drop it to a lower level. A raise is refused with 403. */
export async function lowerComputerUse(level: ComputerUseLevel): Promise<ComputerUseView> {
    return apiFetch('POST', '/computer-use/lower', { level });
}

/** Make chat follow the level saved on this PC. Refused with 409 while a chat answers. */
export async function syncComputerUse(): Promise<ComputerUseView> {
    return apiFetch('POST', '/computer-use/sync');
}

/** Check a pasted Hugging Face link; nothing is saved or downloaded. */
/** `quant` is a quantization or one of its file names. */
export async function checkCustomModel(url: string, quant?: string): Promise<CustomModelReport> {
    return apiFetch('POST', '/providers/local/custom/check', { url, quant: quant || null });
}

/** Add the model a link names to the local model list (downloads on first use). */
export async function addCustomModel(url: string, quant?: string): Promise<{ report: CustomModelReport }> {
    return apiFetch('POST', '/providers/local/custom', { url, quant: quant || null });
}

/** Remove a model the user added, and its download. */
export async function removeCustomModel(model: string): Promise<CustomModelRemoved> {
    return apiFetch('DELETE', `/providers/local/custom/${encodeURIComponent(model)}`);
}
