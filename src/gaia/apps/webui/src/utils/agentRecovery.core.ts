// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** When a failed chat reply may offer the agent's two fixes. Pure, so the phone app can import it. */

export const FLAGSHIP_FAST = 'gaiacpp';

/** True while the Fast and light agent is the chosen flagship. */
export function isFastAgent(flagship: string | null | undefined): boolean {
    return flagship === FLAGSHIP_FAST;
}

/** Failure causes (`done.failure`) that are not the agent's doing. */
const NOT_THE_AGENTS_FAULT = new Set(['model_server_down', 'model_unavailable']);

/** The agent itself failed: not the model server or the model, whose own fixes switching agents wouldn't replace. */
export function agentsFault(msg: { failed?: boolean; failure?: string }): boolean {
    return msg.failed === true && !(msg.failure && NOT_THE_AGENTS_FAULT.has(msg.failure));
}

/** The newest failed reply the agent is at fault for that can be tried again. */
export function offersAgentRecovery(msg: { failed?: boolean; failure?: string }, canTryAgain: boolean): boolean {
    return agentsFault(msg) && canTryAgain;
}
