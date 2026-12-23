// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { ApiError } from '../services/api';
import * as documents from '../services/artifactApi';
import { useArtifactStore } from '../stores/artifactStore';
import { log } from './logger';

/**
 * Show *path* beside the chat when the chat may show it; otherwise do
 * *instead*, what selecting it did before there was a preview.
 */
export async function openBeside(chat: string | null, path: string, instead: () => void, page?: number): Promise<void> {
    if (chat) {
        try {
            const file = await documents.previewFile(chat, path);
            if (file?.path) {
                useArtifactStore.getState().show(chat, path, page);
                return;
            }
        } catch (err) {
            // A refusal is the answer to the question; anything else is worth a trace.
            if (!(err instanceof ApiError && err.reason)) log.ui.warn(`Could not ask whether ${path} has a preview`, err);
        }
    }
    instead();
}
