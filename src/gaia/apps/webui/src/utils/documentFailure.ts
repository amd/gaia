// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { Translate } from '../i18n/translator';

/**
 * Why a document failed when the model server, not the file, was the problem,
 * or null for any other failure. The server's own error stays in the log.
 */
export function serverFailureText(kind: string | null | undefined, t: Translate): string | null {
    if (kind === 'embedder_missing') return t('docs.embedderMissing');
    if (kind === 'model_server_down') return t('docs.serverDown');
    if (kind === 'model_server_busy') return t('docs.serverBusy');
    if (kind === 'model_server_failed') return t('docs.serverFailed');
    return null;
}

/** True when GAIA retries the document by itself once the model server is back; a busy one waits on the user's Retry. */
export function waitsForServerReturn(kind: string | null | undefined): boolean {
    return kind === 'model_server_down';
}

/** The file is readable and waits on the user's Retry, after a download if needed. */
export function needsRetry(kind: string | null | undefined): boolean {
    return kind === 'embedder_missing' || kind === 'model_server_busy' || kind === 'model_server_failed';
}

/** Chat drops and already attached documents show the same reason. */
export const CHAT_FAILURE_TITLES = {
    server: 'docsBar.serverTitle',
    busy: 'docsBar.busyTitle',
    embedder_missing: 'docs.notAddedEmbedderMissing',
    unreadable: 'docsBar.failedTitle',
} as const;

export function chatFailureStage(kind: string | null | undefined): keyof typeof CHAT_FAILURE_TITLES {
    if (kind === 'embedder_missing') return 'embedder_missing';
    if (waitsForServerReturn(kind)) return 'server';
    return needsRetry(kind) ? 'busy' : 'unreadable';
}

/** The "couldn't be added" line for a model-server failure, or null for any other failure. */
export function serverNotAddedText(kind: string | null | undefined, name: string, t: Translate): string | null {
    if (kind === 'embedder_missing') return t('docs.notAddedEmbedderMissing', { name });
    if (kind === 'model_server_down') return t('docs.notAddedServer', { name });
    if (kind === 'model_server_busy') return t('docs.notAddedServerBusy', { name });
    if (kind === 'model_server_failed') return t('docs.notAddedServerFailed', { name });
    return null;
}
