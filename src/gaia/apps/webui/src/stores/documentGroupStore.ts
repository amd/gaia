// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The file groups under a chat's answers: which are open, and the first lines
 * of their documents. In memory only, so a chat loaded later starts folded.
 */

import { create } from 'zustand';
import { previewDocuments } from '../services/artifactApi';
import type { DocumentPreview } from '../types/artifact';
import { log } from '../utils/logger';
import { onSessionRemoved } from './chatStore';

/** The most documents one request may name; the server refuses more. */
export const PREVIEW_BATCH = 50;

interface DocumentGroupState {
    /** By `groupKey`: whether the user has that group open. */
    open: Record<string, boolean | undefined>;
    /** One chat's previews by path; another chat's replace them. */
    chat: string | null;
    previews: Record<string, DocumentPreview | undefined>;
    setOpen: (key: string, open: boolean) => void;
    load: (chat: string, paths: readonly string[]) => Promise<void>;
}

/** The running turn's group has no message of its own yet. */
export function groupKey(chat: string, message: number | null): string {
    return `${chat}\n${message ?? 'live'}`;
}

export const useDocumentGroupStore = create<DocumentGroupState>((set) => ({
    open: {},
    chat: null,
    previews: {},
    setOpen: (key, open) => set((s) => ({ open: { ...s.open, [key]: open } })),
    load: async (chat, paths) => {
        for (let at = 0; at < paths.length; at += PREVIEW_BATCH) {
            try {
                const { items } = await previewDocuments(chat, paths.slice(at, at + PREVIEW_BATCH));
                set((s) => ({
                    chat,
                    previews: { ...(s.chat === chat ? s.previews : {}), ...Object.fromEntries(items.map((item) => [item.path, item])) },
                }));
            } catch (err) {
                // The cards still open their files; they only lack the preview.
                log.ui.error(`Could not read previews of the files chat ${chat} wrote`, err);
                const unread = paths.slice(at).map((path) => [path, { path, status: 'unread', text: '' }]);
                set((s) => ({ chat, previews: { ...Object.fromEntries(unread), ...(s.chat === chat ? s.previews : {}) } }));
                return;
            }
        }
    },
}));

onSessionRemoved((id) => useDocumentGroupStore.setState((s) => ({
    open: Object.fromEntries(Object.entries(s.open).filter(([key]) => !key.startsWith(`${id}\n`))),
    ...(s.chat === id ? { chat: null, previews: {} } : {}),
})));
